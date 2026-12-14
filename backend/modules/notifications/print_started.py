"""One opt-in notification for each witnessed, committed print start."""
from functools import partial
import logging

from sqlalchemy import JSON, bindparam, select, text

from core.base import AlertSeverity, AlertType
from core.dispatch_payload_selection import SELECTED_PRINT_FILE_JOIN_SQL
from core.interfaces.education_policy import education_sensitive_start
from modules.notifications.alert_copy import print_started_copy
from modules.notifications.alert_dispatch import dispatch_alert
from modules.notifications.models import Alert


def on_job_started(event):
    data = event.data
    if data.get("witnessed") is not True:
        return
    notify_start(data["printer_id"], data["print_job_id"])


def notify_start(printer_id, attempt_id):
    """A second monitor can witness a committed start without replaying JOB_STARTED."""
    try:
        dispatch_alert(
            AlertType.PRINT_STARTED, AlertSeverity.INFO, "", printer_id=printer_id,
            metadata={"print_job_id": attempt_id},
            pending_claim=partial(_claim, printer_id=printer_id, attempt_id=attempt_id),
        )
    except Exception:
        logging.getLogger(__name__).warning("Could not send start alert for print %s", attempt_id)


def _claim(db, *, printer_id, attempt_id):
    # Serialize concurrent publishers and remember sends even for webhook-only
    # installations, where dispatch creates no in-app alert to check on replay.
    key = f"printer.print_started_fired.{printer_id}"
    last = db.execute(text(
        "INSERT INTO system_config (key, value) VALUES (:key, '0') "
        "ON CONFLICT (key) DO UPDATE SET value=system_config.value RETURNING CAST(value AS TEXT)"
    ), {"key": key}).scalar_one()
    if int(last) >= attempt_id:
        return None
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed dispatch join, ids bound.
    attempt = db.execute(text(
        "SELECT pj.scheduled_job_id, pj.job_name, pj.filename, COALESCE(NULLIF(p.nickname, ''), p.name) AS printer_name, "
        "pf.original_filename, j.item_name FROM print_jobs pj JOIN printers p ON p.id=pj.printer_id "
        "LEFT JOIN jobs j ON j.id=pj.scheduled_job_id LEFT JOIN models m ON m.id=j.model_id "
        "LEFT JOIN education_submissions s ON s.job_id=j.id "
        f"LEFT JOIN print_files pf ON {SELECTED_PRINT_FILE_JOIN_SQL} "
        "WHERE pj.id=:id AND pj.printer_id=:pid AND pj.status='running' AND s.id IS NULL"
    ), {"id": attempt_id, "pid": printer_id}).first()
    if not attempt or education_sensitive_start(attempt.job_name, attempt.filename):
        return None
    if db.execute(select(Alert.id).where(
        Alert.alert_type == AlertType.PRINT_STARTED, Alert.printer_id == printer_id,
        Alert.metadata_json["print_job_id"].as_integer() == attempt_id,
    ).limit(1)).first():
        return None
    db.execute(text("UPDATE system_config SET value=:id, updated_at=CURRENT_TIMESTAMP WHERE key=:key")
               .bindparams(bindparam("id", type_=JSON)), {"id": attempt_id, "key": key})
    return (*print_started_copy(attempt), attempt.scheduled_job_id)
