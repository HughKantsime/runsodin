"""Admission and audit shared by the slicer receiver and its two job writers."""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import text

from core.api_token_policy import SLICER_SCOPE
from core.audit import log_audit
from core.rbac import _is_platform_superadmin
from core.rbac_policy import action_roles


class SlicerRefusal(HTTPException):
    """A sentence suitable for a slicer's error dialog."""


class DuplicateSlicerJob(SlicerRefusal):
    """A recent job receipt already owns this upload."""


def check_action(db, actor, action):
    if not _is_platform_superadmin(actor) and actor["role"] not in action_roles(db, action):
        detail = ("Ask an administrator for permission to upload files." if action == "upload.upload"
                  else "Ask an administrator for permission to submit jobs.")
        raise SlicerRefusal(403, detail)


def audit(db, actor, action, file_id=None, *, reason=None):
    settings = actor.get("_slicer") or {}
    details = {
        "user_id": actor["id"], "prefix": actor["_token_prefix"], "arrival": settings.get("arrival"),
    }
    if actor.get("_slicer_folder"):
        details["folder"] = actor["_slicer_folder"]
    if actor.get("_drop_folder"):
        details.update(source="drop_folder", folder=actor["_drop_folder"], claim=actor["_drop_claim"])
    if reason is not None:
        details["reason"] = reason
    log_audit(db, "slicer." + action, "print_file", file_id, details)


def admit_job(db, actor, file_id, digest):
    """Serialize both job writers per owner and commit the receipt alongside the job."""
    uid = actor["id"]
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT id FROM users WHERE id=:uid FOR UPDATE"), {"uid": uid})
    else:
        db.execute(text("UPDATE users SET id=id WHERE id=:uid"), {"uid": uid})
    row = db.execute(text(
        "SELECT u.role,u.group_id,u.is_active,t.user_id,t.scopes,t.expires_at,t.arrival,"
        "t.printer_id,t.cost_center_id FROM users u JOIN api_tokens t ON t.user_id=u.id "
        "WHERE u.id=:uid AND t.id=:tid"), {"uid": uid, "tid": actor["_token_id"]}).first()
    from core.api_token_policy import parse_token_scopes
    from core.db_compat import as_utc_datetime
    settings = actor["_slicer"]
    if (not row or not row.is_active or row.role != actor["role"] or row.group_id != actor["group_id"]
            or parse_token_scopes(row.scopes) != [SLICER_SCOPE]
            or any(row._mapping[key] != value for key, value in settings.items())
            or row.expires_at and as_utc_datetime(row.expires_at) <= datetime.now(timezone.utc)):
        raise SlicerRefusal(403, "Check your account and create a new slicer key.")
    check_action(db, actor, "upload.upload")
    if settings["arrival"] == "queue":
        check_action(db, actor, "jobs.submit")
    now = datetime.now(timezone.utc)
    # A newline cannot occur in an HTTP Idempotency-Key field value. Keep these
    # server receipts apart from client keys while sharing their normal TTL cleanup.
    params = {"key": "slicer\n" + digest, "uid": uid, "digest": digest,
              "now": now.isoformat(timespec="microseconds"),
              "cutoff": (now - timedelta(minutes=5)).isoformat(timespec="microseconds")}
    receipt = db.execute(text(
        "INSERT INTO idempotency_keys (key,user_id,method,path,request_hash,state,response_status,created_at,updated_at) "
        "VALUES (:key,:uid,'POST','/slicer/api/files/local',:digest,'complete',201,:now,:now) "
        "ON CONFLICT (key,user_id) DO UPDATE SET created_at=excluded.created_at, updated_at=excluded.updated_at "
        "WHERE idempotency_keys.created_at < :cutoff RETURNING user_id"
    ), params).first()
    if receipt is None:
        raise DuplicateSlicerJob(409, "Check the existing job before sending this file again.")
    audit(db, actor, "queued" if settings["arrival"] == "queue" else "submitted", file_id)
