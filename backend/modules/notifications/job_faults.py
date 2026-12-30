"""Durable pause episodes and immediate filament-runout attention alerts."""
import hashlib
import json
import logging
from sqlalchemy import text
from core.base import AlertType, AlertSeverity


def _pause_claim(db, item):
    """Serialize episode state across telemetry lanes and daemon restarts."""
    from core.durable_config import insert
    from datetime import datetime, timezone
    key = 'pause_episode:' + str(item['printer'])
    insert(db.connection(), key, {})
    # SQLite takes its writer lock; PostgreSQL locks this printer's row.
    db.execute(text('UPDATE system_config SET value=value WHERE key=:key'), {'key': key})
    state = db.execute(text('SELECT value FROM system_config WHERE key=:key'), {'key': key}).scalar_one()
    while isinstance(state, str):
        state = json.loads(state)
    occurred = item.get('occurred') or datetime.now(timezone.utc)
    stamp = occurred.isoformat() if hasattr(occurred, 'isoformat') else str(occurred)
    if state.get('at', '') > stamp:
        return False
    if item['kind'] == 'runout':
        # A runout belongs to this physical print, never to a previous attempt.
        if state.get('attempt') and item.get('attempt') and state['attempt'] != item['attempt']:
            state = {'paused': False, 'attempt': item['attempt']}
        else:
            state['attempt'] = item.get('attempt') or state.get('attempt')
        state['runout_at'] = state.get('runout_at') or stamp
        from core.system_config_values import write_config_text
        write_config_text(db, key, json.dumps(state))
        return False
    paused = item['kind'] == 'paused'
    claimed = paused and (not state.get('paused') or state.get('attempt') != item.get('attempt'))
    # Missing physical identity can become known during a pre-print pause. That
    # does not constitute a second episode.
    if paused and state.get('paused') and (not state.get('attempt') or not item.get('attempt')):
        claimed = False
    from sqlalchemy import bindparam, JSON
    stmt = text('UPDATE system_config SET value=:value WHERE key=:key')
    if db.get_bind().dialect.name == 'postgresql':
        stmt = stmt.bindparams(bindparam('value', type_=JSON))
    attempt = item.get('attempt') if claimed or not paused else item.get('attempt') or state.get('attempt')
    same_print = state.get('attempt') == attempt
    updated = {'paused': paused, 'at': stamp, 'attempt': attempt}
    if paused:
        updated['since'] = stamp if claimed else state.get('since') or state.get('at') or stamp
        updated['context'] = item.get('context', {}) if claimed else state.get('context', {})
        updated['code'] = item.get('code') if claimed else state.get('code')
    # Idle telemetry closes episodes repeatedly. Keep a running print's runout
    # until its pause arrives, but clear it on a real resume or terminal event.
    keep_runout = paused or (item['kind'] == 'resumed' and not state.get('paused'))
    if same_print and keep_runout and state.get('runout_at'):
        updated['runout_at'] = state['runout_at']
    db.execute(stmt, {'key': key, 'value': json.dumps(updated)})
    return claimed


def stage(db, item):
    kind = item['kind']
    if kind in ('started', 'resumed', 'completed', 'cancelled', 'failed'):
        _pause_claim(db, item)
        return None
    if kind not in ('paused', 'runout'):
        return None
    from core.interfaces.education_policy import is_education_reserved_filename
    if is_education_reserved_filename(item.get('context', {}).get('filename')):
        return None
    from core.recipient_policy import education_notification_scope as education_scope
    # Query/classification failures propagate, so no generic delivery escapes.
    if education_scope(db, job_id=item.get('job'), printer_id=item['printer']):
        return None
    if kind == 'paused':
        if not _pause_claim(db, item):
            return None
    else:
        _pause_claim(db, item)
    if kind == 'runout' and item.get('attempt'):
        from core.durable_config import insert
        identity = [item.get('attempt') or item['printer'], kind, item.get('code')]
        key = 'job_fault:' + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        if not insert(db.connection(), key, {'sent': True}):
            return None
    from modules.notifications.alert_dispatcher import stage_alert
    return stage_alert(db, AlertType.PRINT_PAUSED if kind == 'paused' else AlertType.PRINTER_ERROR,
                       AlertSeverity.CRITICAL if kind == 'paused' else AlertSeverity.WARNING,
                       'Print needs attention', 'Print paused' if kind == 'paused' else 'Filament runout',
                       printer_id=item['printer'], job_id=item.get('job'),
                       metadata={**item.get('context', {}), 'code': item.get('code'),
                                 'fault': {'print_attempt_uid': item.get('attempt'), 'kind': kind, 'code': item.get('code')}})


def notify(printer_id, kind, code=None, *, occurred=None, context=None, print_job_id=None):
    """Separate attention lane: timeline backpressure cannot discard a fault.

    Telemetry callers submit without SQL or network I/O. Durable tuple claiming
    happens on the attention worker's private connection before delivery.
    """
    try:
        identity = {'print_job_id': print_job_id} if print_job_id is not None else {}
        _worker.submit(_notify, printer_id, kind, code, occurred=occurred, context=context, **identity)
    except RuntimeError:
        # Shutdown cannot escape into a telemetry producer.
        return False
    return True


# Only the attention worker writes this cache. Missing means first observation,
# None means a failed write. Both force the next observation to be recorded.
# The repeat filter below is safe because every observation is stamped with ODIN's
# own clock at the moment it is sent (job_timeline.for_printer, close_pause_episode)
# and one worker takes them in the order sent: a resume cannot arrive before its
# pause. It must stay: some monitors resend "not paused" on every reading while
# they retry, which would otherwise write a row per reading.
_last_logged = {}
_LOG_KINDS = {'paused': 'paused', 'resumed': 'resumed', 'started': 'started',
              'completed': 'ended', 'cancelled': 'ended', 'failed': 'ended'}


def _log_observation(printer_id, kind, occurred):
    kind = _LOG_KINDS.get(kind)
    if kind is None:
        return
    last = _last_logged.get(printer_id)
    try:
        from core.db import current_engine
        from core.job_timeline import PAUSE_LOG_PROCESS, now, utc
        at = now() if occurred is None else utc(occurred)
        if last is not None and at >= last[1]:
            if (kind == 'paused' and last[0] == 'paused') or (kind == 'resumed' and last[0] != 'paused'):
                return
        gap = last is None and printer_id in _last_logged
        with current_engine().begin() as conn:
            conn.execute(text("INSERT INTO printer_pause_log(printer_id,kind,occurred_at,gap_before,process) "
                              "VALUES(:printer,:kind,:at,:gap,:process)"),
                         dict(printer=printer_id, kind=kind, at=at.replace(tzinfo=None),
                              gap=int(gap), process=PAUSE_LOG_PROCESS))
        # A late row must not displace the latest state in observation order.
        if last is None or at >= last[1]:
            _last_logged[printer_id] = kind, at
    except Exception as exc:
        _last_logged[printer_id] = None
        logging.getLogger('odin.job_faults').warning('Pause observation failed (%s)', type(exc).__name__)


def _notify(printer_id, kind, code, *, occurred=None, context=None, print_job_id=None):
    # The pause log is written once per observation, on every path out of here, but never
    # ahead of the alert claim: a held database lock must not make a pause alert wait twice.
    pending = [True]

    def log():
        if pending:
            pending.clear()
            _log_observation(printer_id, kind, occurred)
    try:
        from core.db import current_engine
        from sqlalchemy.orm import Session
        from modules.notifications.alert_dispatcher import _deliver_staged_alert
        from core.interfaces.education_policy import is_education_reserved_filename
        engine = current_engine()
        with Session(engine) as db:
            rows = db.execute(text("SELECT scheduled_job_id,economic_uid,filename,id FROM print_jobs WHERE printer_id=:id AND status IN ('running','printing','paused') ORDER BY id DESC LIMIT 2"), {'id': printer_id}).all()
            if len(rows) > 1:
                return
            row = rows[0] if rows else None
            # A deferred fault must never claim a later print on this printer.
            if print_job_id is not None and (not row or row[3] != print_job_id):
                return
            if row and is_education_reserved_filename(row[2]):
                return
            if not db.execute(text('SELECT 1 FROM printers WHERE id=:id'), {'id': printer_id}).first():
                return
            from core.physical_print import pause_identity
            plan = stage(db, dict(job=row[0] if row else None, attempt=pause_identity(row[1], row[3]) if row else None,
                                  printer=printer_id, kind=kind, code=code, occurred=occurred, context=context or {}))
            db.commit()
            log()  # after the claim is durable, before a delivery that can take seconds
            if plan is not None:
                _deliver_staged_alert(db, plan)
    except Exception as exc:
        logging.getLogger('odin.job_faults').warning('Attention delivery deferred to durable history (%s)', type(exc).__name__)
    finally:
        log()


from concurrent.futures import ThreadPoolExecutor
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='job-attention')
