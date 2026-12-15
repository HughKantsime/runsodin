"""Inspect and clear individual unknown plug outcomes. Never replay the command."""
import sys
import time
from math import ceil
from pathlib import Path
from time import monotonic
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from core.audit import log_audit
from core.license_lock import require_hardware
from core.power_target_operations import _history, _settlement_times, _settle_rows
from core.rbac import check_org_access, check_org_write, _is_platform_superadmin, is_interactive_session
from core.rbac_policy import action_roles
from modules.printers.power_fence import _destination, _utc
from modules.printers.services import configured_identity

_WAIT = 300
_UNKNOWN = ('command_started', 'cleanup_uncertain')
_CLOCK_MESSAGE = 'ODIN cannot measure the wait on this server. Try again later.'
_WAIT_MESSAGE = "ODIN may still be sending the command."
_SECOND = 1_000_000_000


def _linux_boot_offset():
    # Linux time namespaces share the kernel boot ID but can offset CLOCK_BOOTTIME.
    try:
        offsets = Path('/proc/self/timens_offsets').read_text(encoding='ascii')
    except FileNotFoundError:
        # Kernels without time namespaces have no offsets.
        if Path('/proc/self/ns/time').exists():
            raise
        return 0
    for line in offsets.splitlines():
        clock, seconds, nanos = line.split()
        if clock == 'boottime':
            return int(seconds) * _SECOND + int(nanos)
    raise ValueError('Missing boot clock offset')


def _boot_sample():
    """One clock domain per kernel boot. Never substitute wall time or process uptime."""
    try:
        if sys.platform == 'linux':
            raw = Path('/proc/sys/kernel/random/boot_id').read_text(encoding='ascii')
            now = time.clock_gettime_ns(time.CLOCK_BOOTTIME) - _linux_boot_offset()
        elif sys.platform == 'darwin':
            import ctypes
            value = ctypes.create_string_buffer(64)
            size = ctypes.c_size_t(len(value))
            if ctypes.CDLL(None).sysctlbyname(b'kern.bootsessionuuid', value, ctypes.byref(size), None, 0):
                return None
            raw = value.value.decode('ascii')
            # Darwin's clock_gettime(CLOCK_MONOTONIC) counts sleep, as in SenderDeadline.
            now = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
        else:
            return None
        boot = UUID(raw.strip())
        if boot.int and now >= 0:
            return boot.hex, now
    except (AttributeError, OSError, ValueError, OverflowError):
        return None


def _remaining(conn, row, now):
    sample = _boot_sample()
    if sample is None:
        return None, None
    boot, tick = sample
    # The caller holds the journal lock and has checked this row's visibility.
    # A first sighting never advances the sender's revision.
    key = dict(operation=row.operation_nonce, boot=boot)
    conn.execute(text("""
        INSERT INTO power_operation_observations(operation_nonce, host_boot_id, first_seen_boottime_ns)
        VALUES (:operation, :boot, :tick)
        ON CONFLICT (operation_nonce, host_boot_id) DO NOTHING"""), dict(key, tick=tick))
    first = conn.execute(text("""
        SELECT first_seen_boottime_ns FROM power_operation_observations
        WHERE operation_nonce=:operation AND host_boot_id=:boot"""), key).scalar_one()
    age = (_utc(now) - _utc(row.command_started_at)).total_seconds()
    elapsed = (tick - first) // _SECOND
    return max(0, _WAIT - elapsed, ceil(_WAIT - age)), int(age)


def _command(row):
    return row.purpose.rsplit('_', 1)[1].upper()


def _printer(db, pid):
    return db.execute(text('SELECT id,org_id,plug_type,plug_host FROM printers WHERE id=:pid'),
                      {'pid': pid}).first()


def _config(printer):
    config = dict(type=printer.plug_type, host=printer.plug_host)
    try:
        return config, _destination(config)
    except ValueError:
        return config, None


def _keys(db, printer):
    identity = configured_identity(printer.id, db.connection())
    return dict(pid=printer.id, target=identity.target_key if identity else None,
                destination=_config(printer)[1])


def _open(db, keys):
    return db.execute(text("""
        SELECT * FROM power_target_operations WHERE state<>'complete'
          AND (printer_id=:pid OR target_key=:target OR destination_key=:destination)
        ORDER BY command_started_at,operation_nonce"""), keys).all()


def _not_found():
    raise HTTPException(404, 'Smart plug command not found')


def _redaction(user, source):
    if source is None:
        return None if _is_platform_superadmin(user) else 'deleted_printer'
    if not check_org_access(user, source.org_id):
        return 'other_organisation'
    return None


def _select(db, printer, operation, user):
    row = db.execute(text("""
        SELECT * FROM power_target_operations WHERE operation_nonce=:operation
          AND (printer_id=:pid OR target_key=:target OR destination_key=:destination)"""),
        dict(_keys(db, printer), operation=operation)).first()
    if not row:
        _not_found()
    source = _printer(db, row.printer_id)
    if _redaction(user, source) or (source and not check_org_write(user, source.org_id, operate=False)):
        _not_found()
    return row, source


def _interactive(user):
    if not is_interactive_session(user):
        raise HTTPException(403, 'Sign in to ODIN in a browser to do this. API tokens cannot.')


def list_blockers(db, printer, user):
    keys = _keys(db, printer)
    if not _open(db, keys):
        return []
    conn = db.connection()
    _history(conn, settling=True)
    _settle_rows(conn, _open(db, keys))
    result = []
    for row in _open(db, keys):
        if row.state not in _UNKNOWN or row.command_started_at is None:
            continue
        source = _printer(db, row.printer_id)
        reason = _redaction(user, source)
        if reason:
            result.append(dict(redacted=True, reason=reason))
            continue
        now, _ = _settlement_times(conn)
        seconds, _ = _remaining(conn, row, now)
        result.append(dict(redacted=False, operation=row.operation_nonce, command=_command(row),
                           automatic=not row.purpose.startswith('manual_'),
                           command_started_at=_utc(row.command_started_at), seconds_remaining=seconds,
                           wait_message=_CLOCK_MESSAGE if seconds is None else _WAIT_MESSAGE if seconds else None,
                           revision=row.revision,
                           blocks_dispatch=row.printer_id == printer.id or row.target_key == keys['target'],
                           can_attest=user['role'] == 'admin' and is_interactive_session(user)
                           and check_org_write(user, printer.org_id, operate=False)
                           and (source is None or check_org_write(user, source.org_id, operate=False))
                           and (_is_platform_superadmin(user) or 'admin' in action_roles(db, 'printers.power_attest'))))
    db.commit()
    return result


def plug_state(db, printer, operation, user):
    from modules.printers.plug_power_acquisition import bounded_http_power_action
    _interactive(user)
    row, source = _select(db, printer, operation, user)
    if row.state not in _UNKNOWN or row.command_started_at is None:
        _not_found()
    if source is None:
        return 'unreadable'
    config, destination = _config(source)
    if destination != row.destination_key:
        return 'settings_changed'
    if config['type'] == 'mqtt':
        return 'not_readable_mqtt'
    require_hardware(db, source.id)
    db.rollback()
    receipt = bounded_http_power_action(config, monotonic() + 5, 'STATUS')
    if receipt.confirmed(True):
        return 'on'
    return 'off' if receipt.confirmed(False) else 'unreadable'


def _locked_user(db, user, pg):
    # Authentication ran before we waited for the journal. Recheck membership
    # and the fixed admin floor on the connection that owns the write.
    statement = """SELECT id,username,role,group_id,EXISTS (
        SELECT 1 FROM groups WHERE groups.id=users.group_id AND groups.is_org IS NOT TRUE
        ) AS _ordinary_group FROM users WHERE id=:id AND is_active IS TRUE"""
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- a literal statement plus a literal lock clause; the user id is bound
    actor = db.execute(text(statement + (' FOR SHARE' if pg else '')), {'id': user['id']}).mappings().first()
    if (not actor or actor['role'] != 'admin' or actor['group_id'] != user.get('group_id')
            or (not _is_platform_superadmin(actor) and 'admin' not in action_roles(db, 'printers.power_attest'))):
        raise HTTPException(403, 'Administrator access is required.')
    return actor


def _answer(db, row, now):
    if row.state == 'complete':
        if row.attested_at is not None:
            return dict(status='already_cleared', attested_at=_utc(row.attested_at),
                        attested_by_name=row.attested_by_name)
        return dict(status='finished_by_odin')
    if row.command_started_at is None:
        raise HTTPException(409, dict(code='nothing_sent', message='Nothing was sent. ODIN clears this by itself.'))
    if row.state == 'release_pending':
        raise HTTPException(409, dict(code='release_pending', message='ODIN is finishing this command. It clears itself.'))
    seconds, age = _remaining(db.connection(), row, now)
    if seconds != 0:
        # A refused first attempt still starts the wait for this boot.
        db.commit()
        if seconds is None:
            raise HTTPException(409, dict(code='clock_unavailable', message=_CLOCK_MESSAGE))
        raise HTTPException(409, dict(code='too_young', seconds_remaining=seconds, message=_WAIT_MESSAGE))
    return age


def attest(db, printer_id, operation, user, revision):
    _interactive(user)
    db.rollback()
    try:
        conn = db.connection()
        pg = conn.dialect.name == 'postgresql'
        if pg:
            conn.exec_driver_sql("SET LOCAL lock_timeout='2000ms'")
            # Wait briefly for a concurrent attestation so the loser can read
            # its recorded name and time instead of returning a generic conflict.
            conn.exec_driver_sql('LOCK TABLE power_target_operations,printers IN SHARE ROW EXCLUSIVE MODE')
        _history(conn)
        actor = _locked_user(db, user, pg)
        printer = _printer(db, printer_id)
        if not printer or not check_org_write(actor, printer.org_id, operate=False):
            _not_found()
        for attempt in range(2):
            row, _ = _select(db, printer, operation, actor)
            now, _ = _settlement_times(conn)
            answer = _answer(db, row, now)
            if isinstance(answer, dict):
                return answer
            if attempt or row.revision != revision:
                raise HTTPException(409, dict(code='changed', message='Refresh the printer and check the command again.'))
            try:
                with db.begin_nested():
                    result = db.execute(text("""
                        UPDATE power_target_operations SET state='complete',revision=revision+1,
                        completed_at=:now,changed_at=:now,attested_at=:now,attested_by=:uid,
                        attested_by_name=:name,cleanup_reason=NULL,release_pending_at=COALESCE(release_pending_at,:now),
                        outcome=COALESCE(outcome,'operator_attested')
                        WHERE operation_nonce=:operation AND revision=:revision AND state=:state"""),
                        dict(now=now, uid=actor['id'], name=actor['username'], operation=operation,
                             revision=row.revision, state=row.state))
            except IntegrityError:
                continue
            if result.rowcount == 1:
                log_audit(db, 'power_operation_attested', 'printer', row.printer_id,
                          dict(operation=operation, command=_command(row), from_state=row.state,
                               age=answer, path_printer=printer_id))
                db.commit()
                return dict(status='cleared')
    except OperationalError:
        db.rollback()
        raise HTTPException(409, 'The printer is busy. Refresh and try again.') from None
