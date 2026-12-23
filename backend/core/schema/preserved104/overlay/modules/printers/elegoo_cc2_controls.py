"""Deliver a control to the monitor that owns the registered MQTT session.

The API and monitor can run in separate containers. A short-lived request in the
shared database names a particular session. Only its first claim may write to MQTT.
"""
import time
import uuid

from sqlalchemy import text

from core.db import live_engine as engine
from core.license_lock import LicenseLockError, require_send
from core.license_monitor import connection_fingerprint
from modules.printers.adapters.elegoo_cc2 import (RESUME_WAIT, STATUS_MAX_AGE, START_TIMEOUT,
                                                   START_UNKNOWN, Refusal, UNCONFIRMED)
from modules.printers.elegoo_cc2_store import get, put
from modules.printers.support_levels import (EXPERIMENTAL_MESSAGE, EXPERIMENTAL_NOT_ENABLED,
                                            experimental_enabled, dispatch_refusal)

START_WATCH = 60
OFFLINE = 'The printer has no active monitoring connection. Check its LAN Only setting.'


class StartRefused(Refusal):
    """The start was never queued, or the monitor confirmed it never attempted to publish it."""


def locked_printer(conn, pid):
    # Both databases serialize admission/claim with printer edits and opt-in changes.
    conn.execute(text('UPDATE printers SET is_active=is_active WHERE id=:id'), {'id': pid})
    return conn.execute(text("SELECT api_host,api_key FROM printers WHERE id=:id AND is_active IS TRUE "
                             "AND api_type='elegoo_cc2'"), {'id': pid}).first()


def authorize(conn, pid, fingerprint, *, start=False):
    row = locked_printer(conn, pid)
    if not row or connection_fingerprint(*row) != fingerprint:
        raise Refusal(OFFLINE)
    if start:
        from core.printer_maintenance import hold_reason
        reason = dispatch_refusal(conn, pid, 'elegoo_cc2') or hold_reason(conn, pid)
        if reason:
            raise Refusal(reason)
    elif not experimental_enabled(conn, pid, 'elegoo_cc2'):
        raise Refusal(EXPERIMENTAL_MESSAGE)


def send(pid, host, encrypted_key, action):
    return _send(pid, connection_fingerprint(host, encrypted_key), action)


def start(creds, live, filename):
    return _send(creds['printer_id'], creds['fingerprint'], 'start', expected_session=live['session'],
                 filename=filename, slots=live['slot_map'])


def _send(pid, fingerprint, action, *, expected_session=None, filename=None, slots=None):
    starting = action == 'start'
    # A start is new work for the licence; other controls act on the current print.
    require_send(pid, 'N' if starting else 'C')
    command = f'cc2_command:{pid}'
    identifier = uuid.uuid4().hex
    wait = RESUME_WAIT + 10 if action == 'resume' else 10
    if starting:
        wait = START_TIMEOUT + 5
    try:
        with engine.begin() as conn:
            authorize(conn, pid, fingerprint, start=starting)
            live = get(conn, f'cc2_live:{pid}')
            if not live.get('session') or live.get('fingerprint') != fingerprint or time.time() - live['at'] > STATUS_MAX_AGE:
                raise Refusal(OFFLINE)
            if starting and (live['session'] != expected_session or live.get('slot_map') != slots):
                raise Refusal(OFFLINE)
            existing = get(conn, command)
            if existing.get('phase') in ('pending', 'claimed') and existing['expires'] > time.time():
                raise Refusal('Another printer control is still in progress.')
            extra = dict(filename=filename, slots=slots) if starting else {}
            put(conn, command, dict(id=identifier, **extra, session=live['session'], action=action, phase='pending',
                                    claim_by=time.time() + 4, expires=time.time() + wait))
    except Refusal as exc:
        if starting:
            raise StartRefused(str(exc)) from None
        raise
    end = time.monotonic() + wait
    if starting:
        return _wait_for_start(pid, identifier, fingerprint, filename, end)
    while time.monotonic() < end:
        with engine.connect() as conn:
            result = get(conn, command)
        if result.get('id') != identifier:
            break
        if result['phase'] == 'done':
            if detail := result.get('license_error'):
                raise LicenseLockError.from_monitor(pid, detail)
            if result.get('error'):
                raise Refusal(result['error'])
            return
        time.sleep(.2)
    raise Refusal(UNCONFIRMED)


def _wait_for_start(pid, identifier, fingerprint, filename, reply_deadline):
    # MQTT waits up to ten seconds for 1020. The mailbox deadline also covers
    # claim and spacing. Keep watching across reconnects, never enqueue again.
    expected = connection_fingerprint(filename)
    watch_until = None
    while watch_until is None or time.monotonic() < watch_until:
        with engine.connect() as conn:
            result = get(conn, f'cc2_command:{pid}')
            live = get(conn, f'cc2_live:{pid}')
        same = result.get('id') == identifier
        done = result.get('phase') == 'done'
        if same and done and result.get('not_sent') is True and result.get('error'):
            if detail := result.get('license_error'):
                raise LicenseLockError.from_monitor(pid, detail)
            raise StartRefused(result['error'])
        if same and done and not result.get('error'):
            return True
        if live.get('fingerprint') == fingerprint and live.get('printing') == expected:
            return True
        if watch_until is None and (not same or done or time.monotonic() >= reply_deadline):
            watch_until = time.monotonic() + START_WATCH
        time.sleep(.2)
    raise Refusal(START_UNKNOWN)


def deliver(pid, session, fingerprint):
    key = f'cc2_command:{pid}'
    with engine.connect() as conn:
        pending = get(conn, key)
    if pending.get('phase') != 'pending' or pending.get('session') != session.client_id:
        return
    with engine.begin() as conn:
        locked_printer(conn, pid)
        if get(conn, key) != pending:
            return
        pending['phase'] = 'claimed'
        put(conn, key, pending)

    starting = pending['action'] == 'start'
    attempted = False

    def check(publish=None):
        nonlocal attempted
        if pending['claim_by'] < time.time():
            raise Refusal('The request expired before it could be sent.')
        require_send(pid, 'N' if starting else 'C')
        with engine.begin() as conn:
            authorize(conn, pid, fingerprint, start=starting)
            if starting and (get(conn, key) != pending
                             or get(conn, f'cc2_live:{pid}').get('session') != session.client_id
                             or time.time() > pending['claim_by']):
                raise Refusal(OFFLINE)
            if publish is not None:
                # Serialize the handoff to MQTT with opt-out, never the reply wait.
                attempted = True
                return publish()

    error = None
    try:
        check()
        if starting:
            session.start(pending['filename'], pending['slots'], check)
        else:
            session.control(pending['action'], check)
    except LicenseLockError as exc:
        if starting and not attempted:
            pending['not_sent'] = True
        pending['license_error'] = exc.detail
        error = exc.detail['message']
    except Refusal as exc:
        error = str(exc)
        if starting:
            pending['not_sent'] = not attempted
            error = START_UNKNOWN if attempted else error.removeprefix(EXPERIMENTAL_NOT_ENABLED + ': ')
    except Exception:
        error = START_UNKNOWN if starting else UNCONFIRMED
    with engine.begin() as conn:
        locked_printer(conn, pid)
        if get(conn, key).get('id') == pending['id']:
            put(conn, key, dict(pending, phase='done', error=error))
        if error:
            put(conn, f'cc2_refusal:{pid}', {'message': error})


async def route_control(db, printer, action, actor):
    import asyncio
    from fastapi import HTTPException
    from core.audit import log_audit

    pid, host, key = printer.id, printer.api_host, printer.api_key
    db.commit()  # Release the request transaction before waiting for the monitor.
    error = None
    try:
        await asyncio.to_thread(send, pid, host, key, action)
    except Refusal as exc:
        error = str(exc)
        put(db, f'cc2_refusal:{pid}', {'message': error})
    log_audit(db, f"printer.{action}_{'failed' if error else 'requested'}", 'printer', pid,
              {'actor_token_id': actor.get('_token_id')})
    db.commit()
    if error:
        raise HTTPException(409, detail=error)
    message = {'resume': 'The printer reports that it is resuming.',
               'pause': 'The printer accepted the pause request.', 'stop': 'The printer accepted the stop request.'}
    return {'success': True, 'message': message[action], 'printer_id': pid}
