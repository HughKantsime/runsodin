"""Detect a first-layer crossing in monitor telemetry, once per running attempt."""
from threading import Lock, Thread

from sqlalchemy import JSON, bindparam, text

from core.db import live_engine
from modules.notifications.alert_copy import human_name
from modules.notifications.alert_dispatch import dispatch_alert


_last_layer = {}
_lock = Lock()


def observe(printer_id, current_layer):
    if (type(current_layer) not in (int, float) or not 0 <= current_layer <= 2**53 - 1
            or int(current_layer) != current_layer):
        return
    with _lock:
        previous = _last_layer.get(printer_id)
        _last_layer[printer_id] = current_layer
    if previous not in (0, 1) or current_layer < 2:
        return

    with live_engine.begin() as conn:
        attempt = conn.execute(text(
            "SELECT pj.id, j.id AS scheduled_job_id, j.item_name, pj.job_name, pj.filename, "
            "COALESCE(NULLIF(p.nickname, ''), p.name) AS printer_name "
            "FROM print_jobs pj JOIN printers p ON p.id=pj.printer_id "
            "LEFT JOIN jobs j ON j.id=pj.scheduled_job_id "
            "WHERE pj.printer_id=:pid AND pj.status='running' ORDER BY pj.id DESC LIMIT 1"
        ), {"pid": printer_id}).first()
        if attempt is None:
            return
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
        # External delivery must not hold the printer telemetry publisher.
        Thread(target=dispatch_alert, args=(
            "first_layer_done", "info", f"First layer done: {attempt.printer_name}",
            f"{name} has started its second layer.",
        ), kwargs={"printer_id": printer_id, "job_id": attempt.scheduled_job_id}, daemon=True).start()
