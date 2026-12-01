"""Replay idle transitions that quiet hours deferred, using the normal dispatch gates."""
import asyncio
import logging

from sqlalchemy import text

from core.scheduler_settings import auto_dispatch_enabled

log = logging.getLogger("odin.dispatch")
_DEFERRED_PREFIX = "quiet-dispatch:"


def deferred_key(printer_id):
    return _DEFERRED_PREFIX + str(printer_id)


def save_marker(printer_id):
    from core.db import engine
    from core.durable_config import insert
    try:
        with engine.begin() as conn:
            insert(conn, deferred_key(printer_id), True)
    except Exception as exc:
        log.warning("Could not save quiet-hours retry marker for printer %s (%s)", printer_id, type(exc).__name__)


def _delete_marker(key):
    from core.db import engine
    try:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM system_config WHERE key=:key"), {"key": key})
    except Exception as exc:
        log.warning("Could not delete quiet-hours retry marker %s (%s)", key, type(exc).__name__)


def dispatch_after_idle(printer_id):
    """Acknowledge a deferred transition only after the normal dispatch gates return."""
    from modules.printers.dispatch import attempt_dispatch
    if attempt_dispatch(printer_id) is not False and auto_dispatch_enabled():
        _delete_marker(deferred_key(printer_id))


def retry_quiet_dispatches():
    """Replay deferred idle transitions and discard obsolete markers."""
    from core.db import engine
    from core.scheduler_settings import is_in_quiet_hours

    enabled = auto_dispatch_enabled()
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT c.key, p.id FROM system_config c LEFT JOIN printers p "
            "ON c.key = :prefix || CAST(p.id AS TEXT) WHERE c.key LIKE :pattern"
        ), {"prefix": _DEFERRED_PREFIX, "pattern": _DEFERRED_PREFIX + "%"}).all()
    pending = []
    for key, printer_id in rows:
        if enabled and printer_id is not None:
            pending.append(printer_id)
        else:
            _delete_marker(key)
    if not pending:
        return
    with engine.connect() as conn:
        if is_in_quiet_hours(conn):
            return
    for printer_id in pending:
        try:
            dispatch_after_idle(printer_id)
        except Exception as exc:
            log.warning("Quiet-hours dispatch retry for printer %s failed (%s)", printer_id, type(exc).__name__)


async def run():
    while True:
        try:
            await asyncio.to_thread(retry_quiet_dispatches)
        except Exception as exc:
            log.warning("Quiet-hours dispatch retry failed (%s)", type(exc).__name__)
        if not auto_dispatch_enabled():
            return
        await asyncio.sleep(60)
