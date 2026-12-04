"""Detect a first-layer crossing in monitor telemetry, once per running attempt."""
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from sqlalchemy import JSON, bindparam, text

from core.alert_preferences import preferences_for
from core.base import AlertSeverity, AlertType
from core.db import live_engine
from modules.notifications.alert_copy import human_name
from modules.notifications.alert_dispatch import dispatch_alert
from modules.notifications.deferred_deliveries import webhook_destination_exists


@dataclass
class _Crossing:
    above_first: bool = False
    retry_at: float = 0


_armed = {}
_pending = set()
_lock = Lock()
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="first-layer")
# The single worker refreshes this snapshot. Digest recipients use the same selections.
_interest = (0, False)


def _has_interest():
    global _interest
    expires, enabled = _interest
    now = monotonic()
    if now >= expires:
        with live_engine.connect() as conn:
            prefs = preferences_for(conn, "first_layer_done")
            enabled = (any(p.in_app or p.email or p.browser_push for p in prefs)
                       or webhook_destination_exists(conn, None, "first_layer_done"))
        _interest = (now + 60, enabled)
    return enabled


def observe(printer_id, current_layer):
    if (type(current_layer) not in (int, float) or not 0 <= current_layer <= 2**53 - 1
            or int(current_layer) != current_layer):
        return
    with _lock:
        crossing = _armed.get(printer_id)
        if current_layer < 2:
            if crossing is None:
                _armed[printer_id] = _Crossing()
            elif crossing.above_first:
                _armed[printer_id] = _Crossing(retry_at=crossing.retry_at)
            return
        # A monitor that first sees an already advanced print cannot infer a crossing.
        if crossing is None:
            return
        crossing.above_first = True
        expires, enabled = _interest
        now = monotonic()
        if (not enabled and now < expires) or now < crossing.retry_at or printer_id in _pending:
            return
        _pending.add(printer_id)
        _worker.submit(_process, printer_id)


def _process(printer_id):
    with _lock:
        crossing = _armed[printer_id]
    finished = False
    try:
        if crossing.above_first and _has_interest():
            finished = _claim_and_dispatch(printer_id, crossing)
    except Exception as exc:
        logging.getLogger(__name__).warning("First-layer check failed for printer %s (%s)",
                                            printer_id, type(exc).__name__)
    finally:
        with _lock:
            _pending.discard(printer_id)
            current = _armed[printer_id]
            if finished and current is crossing:
                del _armed[printer_id]
            elif finished and current.above_first:
                # Another low-to-high crossing arrived while delivery was busy.
                _pending.add(printer_id)
                _worker.submit(_process, printer_id)
            elif not finished and crossing.above_first:
                current.retry_at = monotonic() + 10


def _claim_and_dispatch(printer_id, crossing):
    with live_engine.begin() as conn:
        attempt = conn.execute(text(
            "SELECT pj.id, j.id AS scheduled_job_id, j.item_name, pj.job_name, pj.filename, "
            "COALESCE(NULLIF(p.nickname, ''), p.name) AS printer_name "
            "FROM print_jobs pj JOIN printers p ON p.id=pj.printer_id "
            "LEFT JOIN jobs j ON j.id=pj.scheduled_job_id "
            "WHERE pj.printer_id=:pid AND pj.status='running' ORDER BY pj.id DESC LIMIT 1"
        ), {"pid": printer_id}).first()
        with _lock:
            # A reset during the database read can make this a different print.
            if _armed[printer_id] is not crossing:
                return True
        if attempt is None:
            return False
        claimed = conn.execute(text(
            "INSERT INTO system_config (key, value) VALUES (:key, :attempt) "
            "ON CONFLICT (key) DO UPDATE SET value=excluded.value "
            "WHERE CAST(CAST(system_config.value AS TEXT) AS BIGINT) < :id"
        ).bindparams(bindparam("attempt", type_=JSON)), {
            "key": f"printer.first_layer_fired.{printer_id}", "attempt": attempt.id, "id": attempt.id,
        }).rowcount
    if claimed:
        name = human_name(attempt.item_name, attempt.job_name, attempt.filename)
        if name == "print":
            name = "The print"
        dispatch_alert(
            AlertType.FIRST_LAYER_DONE, AlertSeverity.INFO, f"First layer done: {attempt.printer_name}",
            f"{name} has started its second layer.",
            printer_id=printer_id, job_id=attempt.scheduled_job_id,
        )
    return True
