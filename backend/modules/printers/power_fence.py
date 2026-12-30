"""Standalone 027 command admission. No restart adoption, TTL or retry.

Configured-target exclusion covers participating ODIN processes, not external
controllers, DNS aliases or arbitrary configuration writers. Stable mappings only:
configuration writers do not yet all acquire old/new target locks. HTTP results
report relay state, not electrical measurement. HA readback/MQTT PUBACK cannot
prove queued-command quiescence and are refused before publication.
"""
from datetime import datetime, timezone
import hmac
import json
import time
from urllib.parse import urlsplit
from sqlalchemy import text
from core.dispatch_identity import build_identity, ownership_refusal, _host
from core.dispatch_target_lock import acquire_target_lock, warn_storage_once
from core.bounded_table_lock import lock_refused, lock_tables
from core.dispatch_target_guard import DATABASE_BUSY, target_blocker, UNCONFIRMED_POWER, UNCONFIRMED_PLUG
from core.power_sender_deadline import SenderDeadline
from core.power_target_operations import PowerFacts, _AdmissionHistory, _stage_operation, _stage_transition, _finish_unsent

_uncertain_handles = []
PLUG_BUSY = 'The database is busy. Try the plug command again in a moment.'


class PowerBusy(Exception):
    pass


class UnconfirmedPower(Exception):
    pass


class PowerStorageRefusal(Exception):
    def __init__(self, target):
        super().__init__(target.message)
        self.reason = target.reason


def _key():
    from core.auth import SECRET_KEY
    return SECRET_KEY.encode() if isinstance(SECRET_KEY, str) else SECRET_KEY


def _digest(value):
    return hmac.digest(_key(), b'ODIN power fence v1\0' + json.dumps(
        value, sort_keys=True, default=str, separators=(',', ':')).encode(), 'sha256').hex()


def _destination(config):
    # Match the actual direct Tasmota URL builder; reject path/query/userinfo
    # injection and ambiguous endpoints rather than invent alias equivalence.
    if config['type'] != 'tasmota':
        return None
    host = config['host']
    if (not isinstance(host, str) or host != host.strip()
            or any(char.isspace() or ord(char) < 33 for char in host)
            or any(char in host for char in ('?', '#', '@')) or host.endswith(':')):
        return None
    parsed = urlsplit('http://' + host)
    if (not parsed.hostname or parsed.username or parsed.password or parsed.path
            or parsed.query or parsed.fragment or parsed.port == 0):
        return None
    return _digest(['tasmota', 'http', _host(parsed.hostname), parsed.port or 80, 'Power'])


def _utc(value):
    stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)


def _db_now(conn):
    clock = ('SELECT clock_timestamp()' if conn.dialect.name == 'postgresql'
             else "SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')")
    return _utc(conn.execute(text(clock)).scalar_one())


def _snapshot(module, printer_id, purpose, physical_id=None, *, admission=True):
    from modules.printers.dispatch import _get_printer_info, _load_job, _authorize_education_hardware_action
    creds = _get_printer_info(printer_id)
    identity = build_identity(creds, _key())
    config = module.get_plug_config(printer_id, include_storage_identity=True)
    if identity is None or not creds['is_active'] or not config:
        return None
    destination = _destination(config)
    if destination is None:
        return None
    config.pop('power_state', None)
    automatic = purpose in ('observed_on', 'cooldown_off')
    if automatic and not config['auto_on' if purpose == 'observed_on' else 'auto_off']:
        return None
    with module.engine.connect() as conn:
        # Predicate discovery rejects duplicate configured targets and shared
        # destinations. This is not a fence against nonparticipating writers.
        rows = conn.execute(text('SELECT id FROM printers WHERE plug_type IS NOT NULL')).scalars().all()
        for other in rows:
            if other == printer_id:
                continue
            other_config = module.get_plug_config(other, include_storage_identity=True)
            other_identity = build_identity(_get_printer_info(other), _key())
            if (other_config and _destination(other_config) == destination
                    or other_identity and other_identity.target_key == identity.target_key):
                return None
        observation = None
        scheduled_id = None
        if automatic:
            if type(physical_id) is not int or physical_id <= 0:
                return None
            row = conn.execute(text('SELECT * FROM print_jobs WHERE id=:id AND printer_id=:pid'),
                               {'id': physical_id, 'pid': printer_id}).mappings().first()
            if row is None or row['observed_received_at'] is None:
                return None
            observation = dict(row)
            # Education/reserved observations never become generic permits.
            if any('odin-' in str(row.get(n) or '').lower()
                    for n in ('filename', 'job_name')):
                return None
            scheduled_id = row['scheduled_job_id']
            if scheduled_id is not None:
                job = _load_job(scheduled_id)
                expected_status = 'printing' if purpose == 'observed_on' else 'completed'
                if (not job or job['printer_id'] != printer_id or job['status'] != expected_status
                        or job.get('education_submission_id') is not None
                        or ownership_refusal(job, creds)
                        or _authorize_education_hardware_action(job, creds) is not None):
                    return None
                observation = {'physical': observation, 'scheduled': job}
            if conn.execute(text("SELECT 1 FROM education_monitor_claims WHERE printer_id=:pid AND state='running'"), {'pid': printer_id}).first():
                return None
            if admission:
                telemetry = conn.execute(text('SELECT gcode_state,last_seen FROM printers WHERE id=:pid'), {'pid': printer_id}).first()
                now = _db_now(conn)
                if not telemetry or not telemetry[1] or not 0 <= (now - _utc(telemetry[1])).total_seconds() <= 90:
                    return None
                if purpose == 'observed_on':
                    if conn.execute(text("SELECT 1 FROM print_jobs WHERE printer_id=:pid AND status='running' AND id<>:id LIMIT 1"), {'pid': printer_id, 'id': physical_id}).first():
                        return None
                    if (row['status'] != 'running' or telemetry[0] not in ('RUNNING', 'PRINTING')
                            or not 0 <= (now - _utc(row['observed_received_at'])).total_seconds() <= 90):
                        return None
                elif row['status'] not in ('completed', 'finished', 'success') or not module._auto_off_safe(printer_id):
                    return None
    # Cache/telemetry changes are not configuration changes. Full observation
    # identity is captured separately and must remain exact at each boundary.
    mapping = {k: v for k, v in config.items() if k != 'power_state'}
    facts = PowerFacts(printer_id=printer_id, target_key=identity.target_key,
                       config_key=_digest([identity.configuration_key, mapping]),
                       destination_key=destination, purpose=purpose,
                       physical_job_id=physical_id if automatic else None,
                       scheduled_job_id=scheduled_id,
                       observation_key=_digest(observation) if automatic else None)
    return facts, config


def _confirm(engine, owner, facts, state, revision):
    with engine.connect() as conn:
        names = tuple(PowerFacts.__dataclass_fields__)
        row = conn.execute(text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe: internal constant SQL fragments only; all values bound
            'SELECT ' + ','.join(names) + ',state,revision,owner_nonce FROM power_target_operations WHERE operation_nonce=:n'),
                           {'n': owner.operation_nonce}).first()
        return row is not None and tuple(row) == (*(getattr(facts, n) for n in names), state, revision, owner.owner_nonce)


def run(module, printer_id, purpose, *, physical_id=None, expected=None, timer=None, authority=None, scheduled=None):
    """One owned command. Every ambiguous commit leaves a durable blocking row.

    30s covers target/local acquisition, worker/result admission; DB/pool and OS
    waits keep their configured bounds. Cleanup may add two fixed one-second joins.
    """
    deadline = time.monotonic() + 30
    sender_deadline = SenderDeadline.capture(deadline)
    handle = lock = owner = None
    acquired = False
    state, revision = 'preparing', 0
    result = None
    release_ready = False
    retain_handle = False
    sending = False
    unsent = False
    pg = False
    try:
        if authority is not None:
            from modules.printers.power_authority import ManualPowerAuthority
            if type(authority) is not ManualPowerAuthority:
                return None
        def licensed():
            # Checked before any lock and again in fresh(), outside the DB
            # transaction, immediately before the plug command (B2b-2).
            from core import license_lock
            from core.db import concrete_engine
            if not license_lock.enabled():
                return True
            bound = concrete_engine(module.engine)  # ORM sessions never bind the live proxy
            if purpose == 'cooldown_off':
                return license_lock.completion_allowed(bound, printer_id, physical_id, 'cooldown_off')
            return license_lock.printer_refusal(bound, printer_id) is None
        initial = _snapshot(module, printer_id, purpose, physical_id)
        if initial is None or not licensed():
            return None
        facts, config = initial
        if authority is not None:
            facts = authority.facts(facts)
        if expected is not None and initial != expected:
            return None
        target = acquire_target_lock(module.engine, facts.target_key)
        if target.status != 'acquired':
            if target.message:
                if authority is not None:
                    raise PowerStorageRefusal(target)
                warn_storage_once(module.log, target)
            elif target.status == 'conflict' and authority is None:
                module.log.info('Another sender is using this printer. No power command was sent.')
            return None
        handle = target.handle
        if not handle.held():
            return None
        lock = module._printer_power_lock(printer_id)
        acquired = lock.acquire(timeout=max(0, deadline - time.monotonic()))
        if not acquired:
            return None
        admission = None

        def blocked(conn=None):
            reason = target_blocker(module.engine, printer_id, facts.target_key, include_claims=True,
                                    power_owner=owner, connection=conn, destination_key=facts.destination_key,
                                    admission=admission if conn is not None else None)
            if reason == DATABASE_BUSY:
                raise PowerBusy()
            if authority is not None and reason in (UNCONFIRMED_POWER, UNCONFIRMED_PLUG):
                raise UnconfirmedPower(reason)
            return reason is not None

        def fresh(*, journal_checked=False):
            return (time.monotonic() < deadline and handle.held() and licensed()
                    and (timer is None or module._cooldown_timers.get(printer_id) is timer)
                    and _snapshot(module, printer_id, purpose, physical_id) == initial
                    and (authority is None or authority.valid())
                    and (journal_checked or not blocked()))
        if not fresh():
            return None
        if authority is None:
            # A repeated producer event is not a fresh command authorization,
            # even after known success. Completed history never grants replay.
            with module.engine.connect() as conn:
                if conn.execute(text('SELECT 1 FROM power_target_operations WHERE printer_id=:pid AND purpose=:purpose AND physical_job_id=:physical LIMIT 1'),
                                {'pid': printer_id, 'purpose': purpose, 'physical': physical_id}).first():
                    return None
        if authority is not None:
            from core.power_target_operations import _lookup_replay
            with module.engine.begin() as conn:
                replay = _lookup_replay(conn, facts)
            if replay is not None:
                return module.ReplayedPower(replay == 'on_observed')
        # The target lock now excludes dispatch, and every fresh() through
        # send rechecks this printer and rejects any shared destination.
        # Check intervening admissions before creating even a preparing row:
        # a crash during this read must never strand a new power operation.
        from modules.printers import plug_safety
        if purpose == 'cooldown_off' and not plug_safety.allow_cooldown(module.engine, printer_id, config, scheduled):
            return None

        def admit_in(conn):
            # Revalidate under the SAME short transaction that stages the CAS.
            # The guard obtains the 027 predicate boundary (SQLite writer/PG
            # table fence); selected credential locks stay until caller commit.
            if blocked(conn):
                return False
            return (handle.held() and time.monotonic() < deadline
                    and (timer is None or module._cooldown_timers.get(printer_id) is timer)
                    and _snapshot(module, printer_id, purpose, physical_id) == initial
                    and (authority is None or authority.valid(conn)))

        # No session or row lock survives these short transactions into I/O.
        with module.engine.begin() as conn:
            pg = conn.dialect.name == 'postgresql'
            if pg:
                admission = _AdmissionHistory()
                conn.execute(text("SET LOCAL lock_timeout='2000ms'"))
                lock_tables(conn, ('power_target_operations', 'printers'), 'SHARE ROW EXCLUSIVE')
            if not admit_in(conn):
                return None
            owner = _stage_operation(conn, facts, deadline=sender_deadline, admission=admission)
        if not _confirm(module.engine, owner, facts, state, revision) or not fresh():
            return None
        with module.engine.begin() as conn:
            if not admit_in(conn):
                return None
            _stage_transition(conn, owner, revision, state, 'command_started', admission=admission)
            # On PostgreSQL check the journal while the staged transition
            # can still roll back. A competing writer after commit could
            # otherwise prevent both the last check and the unsent cleanup.
            if pg and blocked(conn):
                conn.rollback()
                return None
        state, revision = 'command_started', 1
        if not _confirm(module.engine, owner, facts, state, revision) or not fresh(journal_checked=pg):
            return None
        from modules.printers.plug_power_acquisition import bounded_http_power_action, _OwnedHttpResult
        action = 'TOGGLE' if purpose == 'manual_toggle' else 'OFF' if purpose in ('cooldown_off', 'manual_off') else 'ON'
        sending = True
        receipt = bounded_http_power_action(config, owner.deadline, action)
        observed = receipt.attempt.power_state if type(receipt) is _OwnedHttpResult else None
        expected_state = observed if action == 'TOGGLE' else action == 'ON'
        retain_handle = type(receipt) is _OwnedHttpResult and not receipt.attempt.reaped
        if type(receipt) is not _OwnedHttpResult or not receipt.confirmed(expected_state) or not fresh():
            return None
        if not module._conditional_power_observation(printer_id, observed, config,
                enable_flag='auto_on' if purpose == 'observed_on' else 'auto_off' if purpose == 'cooldown_off' else None):
            return None
        with module.engine.begin() as conn:
            _stage_transition(conn, owner, revision, state, 'release_pending',
                              outcome='on_observed' if observed else 'off_observed')
        state, revision = 'release_pending', 2
        release_ready = True
        result = observed
    except (PowerStorageRefusal, UnconfirmedPower):
        raise
    except Exception as exc:
        if not sending and (isinstance(exc, PowerBusy) or lock_refused(exc)):
            # Only this owner knows the worker was never called. A refusal
            # during readback must leave the normal uncertain-outcome fence.
            unsent = state == 'command_started' and pg
            if authority is not None and (owner is None or pg):
                raise PowerBusy(PLUG_BUSY) from exc
        # Never log raw configuration, credentials, DB exception parameters or IPC.
        module.log.warning('Power fence command was refused or remains unresolved')
    finally:
        if acquired:
            if timer is not None and module._cooldown_timers.get(printer_id) is timer:
                del module._cooldown_timers[printer_id]
            lock.release()
        released = False
        if handle is not None and retain_handle:
            _uncertain_handles.append(handle)
        elif handle is not None:
            try:
                released = handle.close().released is True
            except Exception:
                pass
            if not released:
                _uncertain_handles.append(handle)
        if owner is not None:
            try:
                with module.engine.begin() as conn:
                    if state == 'preparing' or unsent:
                        _finish_unsent(conn, owner, printer_id, state=state, revision=revision)
                    elif release_ready and released:
                        _stage_transition(conn, owner, revision, state, 'complete')
                    else:
                        _stage_transition(conn, owner, revision, state, 'cleanup_uncertain',
                                          reason='command_uncertain')
                if not (release_ready and released):
                    result = None
            except Exception:
                # Never retry a command after an ambiguous CAS or commit.
                # Only the durable journal can establish what may be closed.
                result = None
    return result
