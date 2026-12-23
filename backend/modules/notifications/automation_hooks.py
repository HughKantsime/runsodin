"""Stage one immutable public event per occurrence, in the alert's own transaction."""
import json
import logging
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import insert, or_, select, text
from sqlalchemy.orm import Session

from core.controlled_events import external_payload
from core.recipient_policy import education_notification_scope
from core.system_config_values import config_bool
import license_manager
from modules.notifications.alert_copy import human_name
from modules.notifications.alert_policy import group_fields
from modules.notifications.models import deliveries, hooks

logger = logging.getLogger(__name__)
PRIVATE_SETTING = "automation_hooks_allow_private"
# Explicit classification: new alert types need a review before external delivery.
EVENTS = {
    "print_complete": "Print completed", "print_failed": "Print failed",
    "print_paused": "Print paused", "print_cancelled": "Print cancelled",
    "printer_error": "Printer error", "spool_low": "Spool Low",
    "maintenance_overdue": "Maintenance overdue", "job_submitted": "Job submitted",
    "job_approved": "Job approved", "job_rejected": "Job rejected",
    "spaghetti_detected": "Loose filament detected", "first_layer_issue": "First layer issue",
    "detachment_detected": "Print detached", "bed_cooled": "Bed cooled",
    "queue_added": "Job added to queue", "queue_skipped": "Queued job skipped",
    "queue_failed_start": "Queued job failed to start", "printer_offline": "Printer offline",
    "first_layer_done": "First layer finished", "print_started": "Print started",
    "system": "System alert",
}


def private_enabled(db):
    return config_bool(db.execute(text("SELECT value FROM system_config WHERE key=:key"),
                                  {"key": PRIVATE_SETTING}).scalar())


def sample(event):
    label = EVENTS.get(event, "Test delivery")
    statuses = {"print_started": "printing", "print_failed": "failed", "print_complete": "completed", "print_paused": "paused",
                "print_cancelled": "cancelled", "first_layer_done": "printing", "first_layer_issue": "printing",
                "spaghetti_detected": "printing", "detachment_detected": "printing", "queue_added": "scheduled",
                "queue_skipped": "scheduled", "queue_failed_start": "scheduled", "job_approved": "scheduled",
                "job_rejected": "rejected", "job_submitted": "submitted"}
    job = {"id": 1, "name": "Sample print", "status": statuses[event]} if event in statuses else None
    return dict(id="00000000-0000-4000-8000-000000000001", event=event,
                occurred_at="2026-01-01T12:00:00+00:00", org_id=None, title=label,
                message=label + ".", severity="info", printer={"id": 1, "name": "Printer 1"},
                job=job)


def occurrence(event, org_id, severity):
    # Free-form alert text can include submitter names, filenames or order details.
    # Build the external text from the event's public label.
    title = EVENTS.get(event, "Test delivery")
    return {"id": str(uuid4()), "occurred_at": datetime.now(timezone.utc).isoformat(), "event": event,
            "title": title, "message": title + ".", "severity": severity, "org_id": org_id, "printer": None, "job": None}


def public_name(value, fallback, protected):
    name = human_name(value)
    return fallback if protected or "@" in name else name


def enqueue(db, hook_id, payload):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # The sender compares next_attempt_at with this process's clock, so set it from the same clock
    # (a database default a moment ahead would hide a new row from the first sweep).
    return db.execute(insert(deliveries).values(hook_id=hook_id, event_id=payload["id"],
                      event=payload["event"], payload=body, next_attempt_at=datetime.now(timezone.utc)
                      ).returning(deliveries.c.id)).scalar_one()


def stage_occurrence(db, event, severity, org_id, printer_id, job_id, *, printer_ids=()):
    if event not in EVENTS:
        return False
    try:
        # SQLite's legacy driver otherwise commits a first SAVEPOINT on release.
        conn = db.connection() if isinstance(db, Session) else db
        if conn.dialect.name == "sqlite" and not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql("BEGIN")
        with conn.begin_nested():
            rows = conn.execute(select(hooks.c.id, hooks.c.events).where(hooks.c.is_enabled,
                                or_(hooks.c.org_id.is_(None), hooks.c.org_id == org_id)))
            recipients = [row.id for row in rows if event in row.events]
            if not recipients or not license_manager.get_license().has_feature("webhooks"):
                return False
            payload = occurrence(event, org_id, severity)
            payload.update(group_fields(printer_ids))
            protected = any(education_notification_scope(conn, org_id=org_id, printer_id=pid, job_id=job_id)
                            for pid in printer_ids or (printer_id,))
            copy = external_payload(conn, {"printer_id": printer_id, "job_id": job_id, "title": payload["title"],
                                          "message": payload["message"]})
            if copy["title"] != payload["title"]:
                protected = True
                payload.update(title=copy["title"], message=copy["message"])
            if printer_id is not None:
                printer = conn.execute(text("SELECT COALESCE(NULLIF(nickname,''),name) FROM printers WHERE id=:id"),
                                       {"id": printer_id}).scalar()
                if printer is not None:
                    payload["printer"] = {"id": printer_id, "name": public_name(printer, "Printer", protected)}
            if job_id is not None:
                job = conn.execute(text("SELECT item_name,status FROM jobs WHERE id=:id"), {"id": job_id}).first()
                if job:
                    payload["job"] = {"id": job_id, "name": public_name(job.item_name, "Print", protected),
                                      "status": job.status}
            if not protected:
                # Referenced display fields provide context without exporting the alert's free text.
                names = [item["name"] for item in (payload["printer"], payload["job"]) if item]
                if names:
                    payload["message"] = " · ".join([payload["title"], *names])
            for hook_id in recipients:
                enqueue(conn, hook_id, payload)
        return True
    except Exception as exc:
        logger.warning("Could not queue automation hooks (%s)", type(exc).__name__)
        return False
