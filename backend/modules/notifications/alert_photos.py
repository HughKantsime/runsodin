"""Camera stills for immediate installation alerts. A failed check leaves the alert text-only."""
import json
import logging
import threading
from concurrent.futures import Future
from time import monotonic

from sqlalchemy import text
from sqlalchemy.orm import Session

from core.controlled_events import external_requires_redaction
from core.controlled_history import timestamp_seconds
from core.controlled_parts import CAMERA_JOB_IDS_SQL, CAMERA_PRINT_ACTIVE_SQL, any_controlled_data, historical_camera_allowed
from core.interfaces.camera_source import camera_source
from core.itar import is_itar_mode
from core.recipient_policy import education_notification_scope
from core.system_config_values import config_text
from modules.vision.services import alert_jpeg

log = logging.getLogger("odin.notifications")
SETTING = "alert_photos_enabled"
DETECTIONS = {"spaghetti_detected", "first_layer_issue", "detachment_detected"}
EVENTS = DETECTIONS | {"print_failed", "printer_error", "print_paused", "first_layer_done", "print_complete"}
PHOTO_SECONDS = 3.0
CAPTION_LIMIT = 1024


def _discord(post, url, request, title, image):
    body = request["json"]
    embed, = body["embeds"]
    filename = "alert.jpg"
    payload = {**body, "embeds": [{**embed, "image": {"url": f"attachment://{filename}"}}],
               "attachments": [{"id": 0, "filename": filename}]}
    return post(url, data={"payload_json": json.dumps(payload)}, files={"files[0]": (filename, image, "image/jpeg")},
                timeout=request["timeout"])


def _telegram(post, url, request, title, image):
    fields = request["json"].copy()
    text = fields.pop("text")
    fields["caption"] = text if len(text) <= CAPTION_LIMIT else title[:CAPTION_LIMIT]
    return post(url.removesuffix("/sendMessage") + "/sendPhoto", data=fields,
                files={"photo": ("alert.jpg", image, "image/jpeg")}, timeout=request["timeout"])


def _ntfy(post, url, request, title, image):
    message = request["content"]
    if len(message) > 2000 or any(c < " " or c > "~" for value in (title, message) for c in value):
        return None
    headers = {**request["headers"], "Filename": "alert.jpg", "Message": message}
    return post(url, method="PUT", content=image, headers=headers, timeout=request["timeout"],
                allow_hook_private=request["allow_hook_private"])


def _pushover(post, url, request, title, image):
    return post(url, **request, files={"attachment": ("alert.jpg", image, "image/jpeg")})


PROVIDER_SENDERS = {"discord": _discord, "telegram": _telegram, "ntfy": _ntfy, "pushover": _pushover}


def enabled(db):
    value = db.execute(text("SELECT value FROM system_config WHERE key=:key"), {"key": SETTING}).scalar()
    return config_text(value) == "true"


def allowed(db, printer_id, job_id, detection_id=None):
    if is_itar_mode() or not enabled(db):
        return False
    printer = db.execute(text("SELECT * FROM printers WHERE id=:id"), {"id": printer_id}).mappings().first()
    if not printer or printer["org_id"] is not None or not printer["is_active"] or not printer["camera_enabled"]:
        return False
    if not camera_source(printer) or education_notification_scope(db, printer_id=printer_id, job_id=job_id):
        return False
    if job_id is not None and not db.execute(text("SELECT 1 FROM jobs WHERE id=:id AND printer_id=:pid "
                                                  "AND charged_to_org_id IS NULL"),
                                              {"id": job_id, "pid": printer_id}).first():
        return False
    # Compare telemetry and scheduler clocks even on SQLite, which stores mixed ISO formats.
    pg = db.get_bind().dialect.name == "postgresql"
    work = db.execute(text(f"""
        WITH prints(physical_id, job_id, started, ended, active) AS (
            SELECT id, scheduled_job_id, started_at, ended_at, {CAMERA_PRINT_ACTIVE_SQL}
            FROM print_jobs WHERE printer_id=:id
            UNION ALL
            SELECT NULL, j.id, COALESCE(j.actual_start, c.updated_at), j.actual_end,
                   CAST(j.status AS TEXT) IN ('running','printing','paused')
            FROM jobs j LEFT JOIN printer_dispatch_claims c
              ON c.job_id=j.id AND c.printer_id=j.printer_id AND c.state='accepted'
              AND j.status IN ('printing','paused','completed','failed','cancelled')
            WHERE j.printer_id=:id AND (j.actual_start IS NOT NULL OR c.job_id IS NOT NULL)
        ), periods AS (
            SELECT physical_id, job_id, {timestamp_seconds('started', pg)} AS start_time,
                   {timestamp_seconds('ended', pg)} AS end_time, active FROM prints
        ), latest AS (
            SELECT job_id FROM periods WHERE start_time=(SELECT MAX(start_time) FROM periods)
            UNION SELECT NULL FROM periods WHERE start_time IS NULL
        ), detection AS (
            SELECT print_job_id, {timestamp_seconds('created_at', pg)} AS captured
            FROM vision_detections WHERE id=:detection AND printer_id=:id AND status <> 'training'
        ), detection_work AS (
            SELECT p.job_id, (d.print_job_id IS NOT NULL OR p.end_time>=d.captured
                              OR (p.end_time IS NULL AND p.active)) AS covers_frame,
                   RANK() OVER (ORDER BY p.start_time DESC) AS recency
            FROM detection d JOIN periods p ON p.physical_id=d.print_job_id
                OR (d.print_job_id IS NULL AND p.start_time<=d.captured)
        ), detection_owner AS (
            -- The last start and every overlapping interval must identify the same running print.
            SELECT CASE WHEN COUNT(*)=COUNT(CASE WHEN covers_frame THEN job_id END)
                             AND COUNT(DISTINCT job_id)=1 THEN MIN(job_id) END AS job_id
            FROM detection_work WHERE covers_frame OR recency=1
        ), required_work AS (
            {CAMERA_JOB_IDS_SQL}
            UNION SELECT id FROM jobs WHERE printer_id=:id AND CAST(status AS TEXT)='running'
            UNION SELECT scheduled_job_id FROM print_jobs WHERE printer_id=:id AND {CAMERA_PRINT_ACTIVE_SQL}
            UNION SELECT job_id FROM latest
            UNION SELECT job_id FROM detection_owner WHERE CAST(:detection AS INTEGER) IS NOT NULL
        )
        SELECT w.job_id, (j.id IS NULL OR j.charged_to_org_id IS NOT NULL OR s.id IS NOT NULL) AS private,
               EXISTS(SELECT 1 FROM latest) AS has_start
        FROM required_work w LEFT JOIN jobs j ON j.id=w.job_id
        LEFT JOIN education_submissions s ON s.job_id=w.job_id
    """), {"id": printer_id, "detection": detection_id}).all()
    if any(row.private for row in work):
        return False
    if any_controlled_data(db):
        if external_requires_redaction(db, {"printer_id": printer_id, "job_id": job_id}):
            return False
        if not any(row.has_start for row in work):
            # No dated start supersedes legacy controlled history.
            return historical_camera_allowed(db, printer_id, None)
        return all(not external_requires_redaction(db, {"job_id": row.job_id}) for row in work)
    return True


class AlertPhoto:
    """Share one capture deadline and record each accepted upload."""

    def __init__(self, bind, alert_type, printer_id, job_id, detection_id):
        self.bind = bind
        self.alert_type = alert_type
        self.printer_id = printer_id
        self.job_id = job_id
        self.detection_id = detection_id
        self.accepted = set()
        self.lock = threading.Lock()
        self.result = Future()
        self.deadline = None

    def _capture(self):
        data = None
        try:
            path = None
            detection_id = self.detection_id if self.alert_type in DETECTIONS else None
            with Session(self.bind) as db:
                if not allowed(db, self.printer_id, self.job_id, detection_id):
                    return
                if detection_id is not None:
                    row = db.execute(text("SELECT frame_path FROM vision_detections "
                                          "WHERE id=:id AND printer_id=:pid AND status <> 'training'"),
                                     {"id": self.detection_id, "pid": self.printer_id}).first()
                    if row is None:
                        return
                    path = row[0]
            if monotonic() < self.deadline:
                candidate = alert_jpeg(self.printer_id, path)
                if candidate and monotonic() < self.deadline:
                    # An administrator or a printer may have changed state during capture.
                    with Session(self.bind) as db:
                        if allowed(db, self.printer_id, self.job_id, detection_id):
                            data = candidate
        except Exception as exc:
            log.debug("Alert photo unavailable (%s)", type(exc).__name__)
        finally:
            if data is None:
                log.debug("Sending printer alert without a photo")
            self.result.set_result(data if monotonic() <= self.deadline else None)

    def image(self):
        with self.lock:
            if self.deadline is None:
                self.deadline = monotonic() + PHOTO_SECONDS
                try:
                    threading.Thread(target=self._capture, daemon=True).start()
                except Exception as exc:
                    log.debug("Could not start alert capture (%s)", type(exc).__name__)
                    self.result.set_result(None)
        remaining = self.deadline - monotonic()
        if remaining <= 0 or is_itar_mode():
            return None
        return self.result.result(timeout=remaining)

    def record_acceptance(self, webhook_id):
        try:
            with self.lock:
                if webhook_id in self.accepted:
                    return
                self.accepted.add(webhook_id)
            from core.audit import log_audit
            with Session(self.bind) as db:
                log_audit(db, "camera.sent_external", "printer", self.printer_id,
                          details={"alert_type": self.alert_type, "webhook_id": webhook_id})
                db.commit()
        except Exception as exc:
            log.error("Could not audit external alert photo (%s)", type(exc).__name__)
