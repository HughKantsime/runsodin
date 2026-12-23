"""Replay deferred idle transitions, using the normal dispatch gates."""
import asyncio
import logging

from sqlalchemy import Text, cast, select, text

from core import auto_start_gap
from core.auto_start_gap import (MARKER_PREFIX, config, gap_seconds, mark_deferred,
                                 marker_key as deferred_key, retry_at)
from core.scheduler_settings import auto_dispatch_enabled

log = logging.getLogger("odin.dispatch")


def save_marker(printer_id, *, after_plate_clear=False):
    from core.db import engine
    try:
        with engine.begin() as conn:
            mark_deferred(conn, printer_id, after_plate_clear=after_plate_clear)
    except Exception as exc:
        log.warning("Could not save quiet-hours retry marker for printer %s (%s)", printer_id, type(exc).__name__)


def _delete_marker(key, observed=None):
    from core.db import engine
    try:
        with engine.begin() as conn:
            delete = config.delete().where(config.c.key == key)
            if observed is not None:
                delete = delete.where(cast(config.c.value, Text) == observed)
            conn.execute(delete)
    except Exception as exc:
        log.warning("Could not delete quiet-hours retry marker %s (%s)", key, type(exc).__name__)


def dispatch_after_idle(printer_id, *, after_plate_clear=False, replay=False):
    """Acknowledge a deferred transition only after the normal dispatch gates return."""
    from modules.printers.dispatch import attempt_dispatch
    if not auto_dispatch_enabled() and not replay:
        attempt_dispatch(printer_id)
        return
    key = deferred_key(printer_id)
    idle_start = refused = False
    try:
        from core.db import engine
        with engine.connect() as conn:
            marker = conn.execute(select(cast(config.c.value, Text), config.c.value)
                                  .where(config.c.key == key)).first()
            # Older quiet-hour markers may be a bare boolean.
            saved = marker[1] if marker and isinstance(marker[1], dict) else {}
            idle_start = replay and "idle_start" in saved
            if idle_start:
                from modules.printers.idle_start import refusal
                refused = (saved["idle_start"] is not True or saved.get("after_plate_clear") is not True
                           or refusal(conn, printer_id))
            if not refused and saved.get("job_id") is not None:
                due = retry_at(conn)
                if due and due > auto_start_gap.now_utc():
                    return
    except Exception as exc:
        log.warning("Could not read dispatch retry marker for printer %s (%s)", printer_id, type(exc).__name__)
        marker = None
    # A concurrent worker may have saved a new deferral while this attempt ran.
    if replay and marker is None:
        return
    if refused:
        _delete_marker(key, marker[0])
        return
    if idle_start:
        outcome = attempt_dispatch(printer_id, after_plate_clear=True, replay=True, idle_start=True)
    elif after_plate_clear or (replay and saved.get("after_plate_clear")):
        outcome = attempt_dispatch(printer_id, after_plate_clear=True, replay=replay)
    else:
        outcome = attempt_dispatch(printer_id)
    if outcome is not False and marker and (idle_start or auto_dispatch_enabled()):
        _delete_marker(key, marker[0])


def retry_quiet_dispatches():
    """Replay deferred idle transitions and discard obsolete markers."""
    from core.db import engine
    from core.scheduler_settings import is_in_quiet_hours

    enabled = auto_dispatch_enabled()
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT c.key, p.id, c.updated_at FROM system_config c LEFT JOIN printers p "
            "ON c.key = :prefix || CAST(p.id AS TEXT) WHERE c.key LIKE :pattern"
        ), {"prefix": MARKER_PREFIX, "pattern": MARKER_PREFIX + "%"}).all()
        gap = gap_seconds(conn) if enabled and rows else 0
    if gap:
        rows.sort(key=lambda row: (row.updated_at is not None, row.updated_at, row.key))
    pending = []
    for key, printer_id, _ in rows:
        if enabled and printer_id is not None:
            pending.append(printer_id)
        else:
            if not enabled:
                log.info("Dispatch retry cancelled for printer %s (automatic_sending_off)", printer_id)
            _delete_marker(key)
    if not pending:
        return
    with engine.connect() as conn:
        if is_in_quiet_hours(conn):
            return
    from modules.printers.idle_start import shutdown
    for printer_id in pending:
        if shutdown.get().is_set():
            break
        try:
            dispatch_after_idle(printer_id, replay=True)
        except Exception as exc:
            log.warning("Quiet-hours dispatch retry for printer %s failed (%s)", printer_id, type(exc).__name__)


async def run():
    from threading import Event
    from modules.printers.idle_start import shutdown

    # Cancelling to_thread does not stop the replay worker. The copied
    # context keeps this run's event even if a new API lifespan begins.
    stop = Event()
    token = shutdown.set(stop)
    try:
        while True:
            try:
                await asyncio.to_thread(retry_quiet_dispatches)
            except Exception as exc:
                log.warning("Quiet-hours dispatch retry failed (%s)", type(exc).__name__)
            if not auto_dispatch_enabled():
                return
            await asyncio.sleep(60)
    finally:
        stop.set()
        shutdown.reset(token)
