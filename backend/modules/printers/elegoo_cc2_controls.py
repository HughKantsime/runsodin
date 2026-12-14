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
from modules.printers.adapters.elegoo_cc2 import RESUME_WAIT, STATUS_MAX_AGE, Refusal, UNCONFIRMED
from modules.printers.elegoo_cc2_store import get, put
from modules.printers.support_levels import EXPERIMENTAL_MESSAGE, experimental_enabled

OFFLINE = 'The printer has no active monitoring connection. Check its LAN Only setting.'


def locked_printer(conn, pid):
    # Both databases serialize admission/claim with printer edits and opt-in changes.
    conn.execute(text('UPDATE printers SET is_active=is_active WHERE id=:id'), {'id': pid})
    return conn.execute(text("SELECT api_host,api_key FROM printers WHERE id=:id AND is_active IS TRUE "
                             "AND api_type='elegoo_cc2'"), {'id': pid}).first()


def authorize(conn, pid, fingerprint):
    row = locked_printer(conn, pid)
    if not row or connection_fingerprint(*row) != fingerprint:
        raise Refusal(OFFLINE)
    if not experimental_enabled(conn, pid, 'elegoo_cc2'):
        raise Refusal(EXPERIMENTAL_MESSAGE)


def send(pid, host, encrypted_key, action):
    require_send(pid, 'C')
    fingerprint = connection_fingerprint(host, encrypted_key)
    command = f'cc2_command:{pid}'
    identifier = uuid.uuid4().hex
    wait = RESUME_WAIT + 10 if action == 'resume' else 10
    with engine.begin() as conn:
        authorize(conn, pid, fingerprint)
        live = get(conn, f'cc2_live:{pid}')
        if not live.get('session') or live.get('fingerprint') != fingerprint or time.time() - live['at'] > STATUS_MAX_AGE:
            raise Refusal(OFFLINE)
        existing = get(conn, command)
        if existing.get('phase') in ('pending', 'claimed') and existing['expires'] > time.time():
            raise Refusal('Another printer control is still in progress.')
        put(conn, command, dict(id=identifier, session=live['session'], action=action, phase='pending',
                                claim_by=time.time() + 4, expires=time.time() + wait))
    end = time.monotonic() + wait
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

    def check():
        if pending['claim_by'] < time.time():
            raise Refusal('The request expired before it could be sent.')
        require_send(pid, 'C')
        with engine.begin() as conn:
            authorize(conn, pid, fingerprint)

    error = None
    try:
        check()
        session.control(pending['action'], check)
    except LicenseLockError as exc:
        pending['license_error'] = exc.detail
        error = exc.detail['message']
    except Refusal as exc:
        error = str(exc)
    except Exception:
        error = UNCONFIRMED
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
