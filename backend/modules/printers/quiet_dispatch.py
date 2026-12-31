"""Replay deferred idle transitions, using the normal dispatch gates."""
import asyncio
import logging

from sqlalchemy import Text, cast, select, text

from core import auto_start_gap, scheduler_settings
from core.auto_start_gap import (MARKER_PREFIX, config, gap_seconds, mark_deferred,
                                 marker_key as deferred_key, retry_at)
from core.monitor_observations import IDLE_STATES
from core.printer_presence import heartbeat_time, is_online
from modules.printers.plug_wake import WAKE_BUDGET_SECONDS, record_failure

log = logging.getLogger("odin.dispatch")


def save_marker(printer_id, *, after_plate_clear=False, idle_start=False, waking_job=None, waking_plug=None,
                only_if_absent=False):
    from core.db import engine
    try:
        with engine.begin() as conn:
            wake = {}
            if waking_job is not None:
                previous = conn.scalar(select(config.c.value).where(config.c.key == deferred_key(printer_id)))
                if isinstance(previous, dict):
                    # A booking deferred during this attempt must retain its stricter replay checks.
                    if "idle_start" in previous:
                        wake["idle_start"] = previous["idle_start"]
                    wake["waking_since"] = previous.get("waking_since")
                    after_plate_clear = after_plate_clear or previous.get("after_plate_clear") is True
                wake["waking_since"] = wake.get("waking_since") or auto_start_gap.now_utc().isoformat()
                wake["waking_plug"] = waking_plug
            mark_deferred(conn, printer_id, waking_job, after_plate_clear=after_plate_clear,
                          idle_start=idle_start, wake=wake, only_if_absent=only_if_absent)
    except Exception as exc:
        log.warning("Could not save quiet-hours retry marker for printer %s (%s)", printer_id, type(exc).__name__)


def _delete_marker(key, observed):
    from core.db import engine
    try:
        with engine.begin() as conn:
            delete = config.delete().where(config.c.key == key, cast(config.c.value, Text) == observed)
            return conn.execute(delete.returning(config.c.key)).first() is not None
    except Exception as exc:
        log.warning("Could not delete quiet-hours retry marker %s (%s)", key, type(exc).__name__)


def dispatch_after_idle(printer_id, *, after_plate_clear=False, replay=False, quiet=False):
    """Acknowledge a deferred transition only after the normal dispatch gates return."""
    from core import pending_print_ends
    if pending_print_ends.defer_dispatch(printer_id, lambda: dispatch_after_idle(
            printer_id, after_plate_clear=after_plate_clear, replay=replay, quiet=quiet)):
        return
    from modules.printers.dispatch import attempt_dispatch
    if not replay:
        try:
            enabled = scheduler_settings.auto_dispatch_enabled()
        except Exception as exc:
            log.warning("Could not read automatic sending setting (%s)", type(exc).__name__)
            save_marker(printer_id, after_plate_clear=after_plate_clear, only_if_absent=True)
            return
        if not enabled:
            attempt_dispatch(printer_id)
            return
    key = deferred_key(printer_id)
    idle_start = refused = expired = False
    saved = {}
    try:
        from core.db import engine
        with engine.connect() as conn:
            marker = conn.execute(select(cast(config.c.value, Text), config.c.value)
                                  .where(config.c.key == key)).first()
            # Older quiet-hour markers may be a bare boolean.
            saved = marker[1] if marker and isinstance(marker[1], dict) else {}
            since = heartbeat_time(saved["waking_since"]) if "waking_since" in saved else None
            if since is not None:
                row = conn.execute(text("SELECT gcode_state, last_seen FROM printers WHERE id=:id"),
                                   {"id": printer_id}).first()
                now = auto_start_gap.now_utc()
                online = row and is_online(row.gcode_state, row.last_seen, now)
                if online and row.gcode_state in IDLE_STATES:
                    # Finish the wake before quiet hours or the stagger clock can defer this start.
                    saved.pop("waking_since")
                    saved.pop("waking_plug", None)
                    marker = conn.execute(config.update().where(
                        config.c.key == key, cast(config.c.value, Text) == marker[0]
                    ).values(value=saved, updated_at=config.c.updated_at).returning(cast(config.c.value, Text))).first()
                    conn.commit()
                    if marker is None:
                        return
                elif row:
                    if (now - since).total_seconds() < WAKE_BUDGET_SECONDS:
                        return
                    expired = True
            if quiet and not expired:
                return
            idle_start = not expired and replay and "idle_start" in saved
            if idle_start:
                from modules.printers.idle_start import refusal
                refused = (saved["idle_start"] is not True or saved.get("after_plate_clear") is not True
                           or refusal(conn, printer_id, sending=True))
            if not expired and not refused and saved.get("job_id") is not None:
                due = retry_at(conn)
                if due and due > auto_start_gap.now_utc():
                    return
    except Exception as exc:
        log.warning("Could not read dispatch retry marker for printer %s (%s)", printer_id, type(exc).__name__)
        marker = None
    # A concurrent worker may have saved a new deferral while this attempt ran.
    if replay and marker is None:
        return
    if expired:
        if _delete_marker(key, marker[0]) and not online and saved.get("waking_plug"):
            record_failure(printer_id, saved.get("job_id"), "printer_silent", plug=saved["waking_plug"])
            log.warning("Printer %s did not come online within %s seconds of plug wake", printer_id, WAKE_BUDGET_SECONDS)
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
    if outcome is not False and marker:
        _delete_marker(key, marker[0])


def retry_quiet_dispatches():
    """Replay deferred idle transitions and discard obsolete markers."""
    from core.db import engine
    from core.scheduler_settings import is_in_quiet_hours

    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT c.key, p.id, c.updated_at, CAST(c.value AS TEXT) FROM system_config c LEFT JOIN printers p "
            "ON c.key = :prefix || CAST(p.id AS TEXT) WHERE c.key LIKE :pattern"
        ), {"prefix": MARKER_PREFIX, "pattern": MARKER_PREFIX + "%"}).all()
        # Read after the markers, so one saved once sending is on again is never dropped.
        # A pass with sending off writes nothing unless a marker is left.
        enabled = scheduler_settings.auto_dispatch_enabled(conn)
        gap = gap_seconds(conn) if enabled and rows else 0
    if gap:
        rows.sort(key=lambda row: (row.updated_at is not None, row.updated_at, row.key))
    pending = []
    for key, printer_id, _, observed in rows:
        if enabled and printer_id is not None:
            pending.append((printer_id, observed))
        else:
            if not enabled:
                log.info("Dispatch retry cancelled for printer %s (automatic_sending_off)", printer_id)
            _delete_marker(key, observed)
    if not pending:
        return
    with engine.connect() as conn:
        quiet = is_in_quiet_hours(conn)
    from modules.printers.idle_start import shutdown
    for printer_id, observed in pending:
        # Quiet hours block starts, but must not extend an outstanding wake budget.
        if quiet and '"waking_since"' not in observed:
            continue
        if shutdown.get().is_set():
            break
        try:
            dispatch_after_idle(printer_id, replay=True, quiet=quiet)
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
            await asyncio.sleep(60)
    finally:
        stop.set()
        shutdown.reset(token)
