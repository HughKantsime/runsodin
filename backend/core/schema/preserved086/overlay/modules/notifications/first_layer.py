"""Detect a first-layer crossing in monitor telemetry, once per running attempt."""
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from threading import Lock
from time import monotonic

from sqlalchemy import JSON, bindparam, text

from core.alert_preferences import preferences_for
from core.base import AlertSeverity, AlertType
from core.db import concrete_engine, live_engine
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


_CLAIM_PREFIX = "printer.first_layer_fired."


def _claim_and_dispatch(printer_id, crossing):
    engine = concrete_engine(live_engine)
    with engine.begin() as conn:
        attempt = conn.execute(text(
            "SELECT id, printer_id, CAST(started_at AS TEXT) AS started, economic_birth_nonce FROM print_jobs "
            "WHERE printer_id=:pid AND status='running' AND ended_at IS NULL ORDER BY id DESC LIMIT 1"
        ), {"pid": printer_id}).first()
        with _lock:
            if _armed[printer_id] is not crossing:
                return True
        if attempt is None:
            return False
        key = f"{_CLAIM_PREFIX}{attempt.printer_id}"
        # Lock the printer's claim on either database before comparing or adding attempts.
        raw = conn.execute(text(
            "INSERT INTO system_config (key, value) VALUES (:key, '0') "
            "ON CONFLICT (key) DO UPDATE SET value=system_config.value RETURNING CAST(value AS TEXT)"
        ), {"key": key}).scalar_one()
        state = json.loads(raw)
        # More than one crossing can be awaiting hand-off on the same printer.
        # Keep other pending IDs, replacing a reused ID only for a different print.
        if isinstance(state, int):
            state = {"delivered": state, "pending": {}}
        attempt_key = str(attempt.id)
        identity = [attempt.started, attempt.economic_birth_nonce]
        pending = state["pending"].get(attempt_key)
        if pending == identity or (pending is None and attempt.id <= state["delivered"]):
            return True
        state["pending"][attempt_key] = identity
        _save_claim(conn, key, state)
    dispatch_pending(engine, key, attempt.id)
    return True


def _save_claim(db, key, state):
    # Keep legacy integer claims when nothing is pending. A stale first attempt
    # has neither pending work nor a delivered watermark to retain.
    value = state if state["pending"] else state["delivered"]
    if value:
        db.execute(text("UPDATE system_config SET value=:value, updated_at=CURRENT_TIMESTAMP WHERE key=:key")
                   .bindparams(bindparam("value", type_=JSON)), {"key": key, "value": value})
    else:
        db.execute(text("DELETE FROM system_config WHERE key=:key"), {"key": key})


def dispatch_pending(engine, key, attempt_id):
    """Consume the pending attempt in the same transaction as its alert fan-out."""
    try:
        printer_id = int(key.removeprefix(_CLAIM_PREFIX))
        return bool(dispatch_alert(
            AlertType.FIRST_LAYER_DONE, AlertSeverity.INFO, "", printer_id=printer_id,
            pending_claim=partial(_take_pending, key=key, printer_id=printer_id, attempt_id=attempt_id),
            dispatch_engine=engine,
        ))
    except Exception as exc:
        logging.getLogger(__name__).warning("First-layer delivery failed for attempt %s (%s)",
                                            attempt_id, type(exc).__name__)
        return False


def _take_pending(db, *, key, printer_id, attempt_id):
    raw = db.execute(text(
        "UPDATE system_config SET value=value WHERE key=:key RETURNING CAST(value AS TEXT)"
    ), {"key": key}).scalar_one_or_none()
    state = json.loads(raw) if raw is not None else None
    if not isinstance(state, dict) or str(attempt_id) not in state["pending"]:
        return None
    started, birth = state["pending"].pop(str(attempt_id))
    attempt = db.execute(text(
        "SELECT j.id AS scheduled_job_id, j.item_name, pj.job_name, pj.filename, "
        "COALESCE(NULLIF(p.nickname, ''), p.name) AS printer_name "
        "FROM print_jobs pj JOIN printers p ON p.id=pj.printer_id "
        "LEFT JOIN jobs j ON j.id=pj.scheduled_job_id "
        "WHERE pj.id=:id AND pj.printer_id=:pid AND pj.status='running' AND pj.ended_at IS NULL "
        "AND CAST(pj.started_at AS TEXT) IS NOT DISTINCT FROM :started "
        "AND pj.economic_birth_nonce IS NOT DISTINCT FROM :birth"
    ), {"id": attempt_id, "pid": printer_id, "started": started, "birth": birth}).first()
    if attempt is None:
        _save_claim(db, key, state)
        return None
    state["delivered"] = max(state["delivered"], attempt_id)
    _save_claim(db, key, state)
    name = human_name(attempt.item_name, attempt.job_name, attempt.filename)
    return (f"First layer done: {attempt.printer_name}",
            f"{'The print' if name == 'print' else name} has started its second layer.", attempt.scheduled_job_id)
