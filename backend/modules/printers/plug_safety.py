"""Read-only plug grouping and last-minute checks. No reservation or command ordering."""
import hashlib
import json
from datetime import datetime, timezone
from urllib.parse import urlsplit

from sqlalchemy import bindparam, select, text
from sqlalchemy.orm import Session

from core.audit import log_audit
from core.db import concrete_engine
from core.models import AuditLog
from core.printer_presence import is_online
from core.printer_utils import PAUSED_STATES, PRINTING_STATES
from core.rbac import check_org_access
from modules.notifications.services import recovery_power_connection
from modules.printers.power_fence import _db_now, _destination, _utc


_BUSY_STATES = (*PRINTING_STATES, *PAUSED_STATES, 'PREPARE', 'PREPARING', 'HEATING', 'HOMING', 'LEVELING')
_UNKNOWN_STATES = ('', 'UNKNOWN', 'OFFLINE')


def plug_identity(kind, host, entity, *, broker=None, payloads=('ON', 'OFF')):
    """Different addresses for the same device are not recognised as aliases."""
    try:
        if kind == 'tasmota':
            return _destination({'type': kind, 'host': host})
        if kind == 'homeassistant' and host and entity:
            url = urlsplit(host)
            if url.hostname and url.scheme in ('http', 'https'):
                port = url.port or (443 if url.scheme == 'https' else 80)
                return kind, url.scheme, url.hostname.lower(), port, url.path.rstrip('/'), entity
        if kind == 'mqtt' and entity:
            # All printers currently publish literal ON/OFF via one global broker.
            address = (broker[0].lower(), broker[1]) if broker else None
            return kind, address, entity, payloads
    except ValueError:
        return None
    return None


def _broker(conn, kind):
    if kind == 'mqtt':
        snapshot = recovery_power_connection(conn)
        if snapshot:
            return snapshot.host, snapshot.port
    return None


def _members(conn, kind, host, entity, *, include_inactive=False):
    broker = _broker(conn, kind)
    key = plug_identity(kind, host, entity, broker=broker)
    if key is None:
        return None, {}
    rows = conn.execute(text("""
        SELECT id, name, org_id, shared, plug_host, plug_entity_id, gcode_state, last_seen
        FROM printers WHERE (is_active IS TRUE OR :include_inactive) AND plug_type=:kind ORDER BY id
    """), {'kind': kind, 'include_inactive': include_inactive})
    return key, {r.id: r for r in rows
                 if plug_identity(kind, r.plug_host, r.plug_entity_id, broker=broker) == key}


def dispatch_counts(engine):
    # Admission receipts are retained even after the claim and job go away.
    # Counts distinguish two dispatches within SQLite's one-second timestamp.
    with engine.connect() as conn:
        return dict(conn.execute(text(
            'SELECT printer_id, count(*) FROM dispatch_attempt_receipts GROUP BY printer_id'
        )).all())


def _reading_reason(row, now):
    state = (row.gcode_state or '').strip().upper()
    if state in _BUSY_STATES:
        # Age changes the explanation, never permission to cut power.
        return 'busy' if is_online(state, row.last_seen, now) else 'lost_contact'
    if state in _UNKNOWN_STATES:
        return 'unknown'
    return None


def busy_printers(conn, kind, host, entity, scheduled=None):
    # The Tasmota fence rejects any other configured destination match, even
    # on an inactive printer. Sharing takes precedence over a busy reading.
    relay = kind == 'tasmota' and scheduled is not None
    key, members = _members(conn, kind, host, entity, include_inactive=relay)
    if relay and len(members) > 1:
        return key, [], 'shared_relay'
    if not members:
        return key, [], None
    rows = conn.execute(text("""
        SELECT p.id, p.gcode_state, p.last_seen,
               (SELECT count(*) FROM dispatch_attempt_receipts r WHERE r.printer_id=p.id) AS admissions,
               (EXISTS (SELECT 1 FROM printer_dispatch_claims c WHERE c.printer_id=p.id)
                OR EXISTS (SELECT 1 FROM jobs j WHERE j.printer_id=p.id AND j.status IN ('printing','paused'))
                OR EXISTS (SELECT 1 FROM print_jobs j WHERE j.printer_id=p.id AND j.status='running')) AS busy
        FROM printers p WHERE p.id IN :ids ORDER BY p.id
    """).bindparams(bindparam('ids', expanding=True)), {'ids': list(members)})
    busy, reason = [], None
    now = _db_now(conn)
    for row in rows:
        if row.busy or (scheduled is not None and row.admissions > scheduled.get(row.id, 0)):
            cause = 'busy'
        else:
            cause = _reading_reason(row, now)
            if not cause or (cause == 'unknown' and scheduled is None):
                continue
        busy.append(members[row.id])
        reason = reason or cause
    return key, busy, reason


def visible(user, printer):
    return printer.shared or check_org_access(user, printer.org_id)


_started = datetime.now(timezone.utc)
_last_notice = {}


def _plug_digest(key):
    # Match across workers without exposing hosts, topics or entity names in the audit.
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def _record_skip(engine, printer_id, key, member_id, reason):
    stamp = datetime.now(timezone.utc)
    _last_notice[key] = stamp, member_id, reason
    details = {'plug_identity': _plug_digest(key), 'skipped_at': stamp.isoformat(), 'reason': reason}
    if member_id is not None:
        details['busy_printer_id'] = member_id
    with Session(concrete_engine(engine)) as db:
        log_audit(db, 'plug_auto_off_skipped', 'printer', printer_id, details)
        db.commit()


def allow_cooldown(engine, printer_id, config, scheduled):
    """Close the read before audit or I/O."""
    with engine.connect() as conn:
        key, busy, reason = busy_printers(conn, config['type'], config['host'], config['entity_id'], scheduled)
    if not key:
        return False
    if reason:
        _record_skip(engine, printer_id, key, busy[0].id if busy else None, reason)
        return False
    return True


def _cooldown_note(db, key, members, user):
    # A monitor and the API may be different processes. An audit is never
    # a control or dispatch predicate. Printers can move between plugs.
    note = _last_notice.get(key)
    details = db.execute(select(AuditLog.details).where(
        AuditLog.action == 'plug_auto_off_skipped',
        AuditLog.details['plug_identity'].as_string() == _plug_digest(key),
        AuditLog.timestamp >= _started.replace(tzinfo=None, microsecond=0),
    ).order_by(AuditLog.id.desc()).limit(1)).scalar_one_or_none()
    if details:
        stamp = _utc(details['skipped_at'])
        if stamp >= _started and (not note or stamp > note[0]):
            note = _last_notice[key] = stamp, details.get('busy_printer_id'), details.get('reason', 'busy')
    if not note:
        return None
    stamp, pid, reason = note
    prefix = f'Automatic power-off skipped at {stamp:%Y-%m-%d %H:%M:%S} UTC: '
    if reason == 'shared_relay':
        return prefix + 'ODIN does not switch shared Tasmota relays.'
    printer = members.get(pid)
    name = printer.name if printer and visible(user, printer) else None
    if reason in ('lost_contact', 'unknown'):
        target = name or 'another printer'
        message = (f'ODIN lost contact with {target} while it was printing.' if reason == 'lost_contact'
                   else f'ODIN could not check the status of {target}.')
        current = _reading_reason(printer, _db_now(db.connection())) if printer else None
        if current in ('lost_contact', 'unknown'):
            message += ' Automatic power-off for this plug is paused until that printer reports again.'
            if current == 'lost_contact':
                message += ' You can switch the plug off manually by confirming the power cut.'
        return prefix + message
    return prefix + f'{name or "Another printer"} was busy. ODIN will not switch this plug off automatically for this print.'


def status(db, printer_id, kind, host, entity, state, user):
    key, members = _members(db.connection(), kind, host, entity)
    skip = _cooldown_note(db, key, members, user) if key and members else None
    mismatch = False
    if key and kind != 'mqtt' and state is not None and not state:
        mismatch = db.execute(text("""
            SELECT 1 FROM print_jobs WHERE printer_id=:pid AND status='running' LIMIT 1
        """), {'pid': printer_id}).first() is not None
    return {'last_skip': skip, 'power_mismatch': mismatch}
