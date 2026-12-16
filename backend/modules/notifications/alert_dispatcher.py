"""
O.D.I.N. — Alert Dispatcher

Central fan-out module that receives events and delivers alerts
to users via their configured channels (in-app, browser push, email).

Usage:
    from alert_dispatcher import dispatch_alert
    
    dispatch_alert(
        db=db,
        alert_type=AlertType.PRINT_FAILED,
        severity=AlertSeverity.CRITICAL,
        title="Print Failed: Baby Yoda (X1C)",
        message="Job #142 failed on X1C at 67% progress.",
        printer_id=1,
        job_id=142
    )
"""

import json
import logging
from contextlib import nullcontext
from dataclasses import dataclass, replace
from functools import partial

try:
    from modules.notifications.quiet_hours import should_suppress_notification
except ImportError:
    def should_suppress_notification(org_id=None, db=None): return False
import smtplib
import threading
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Optional, List, TYPE_CHECKING

if TYPE_CHECKING:
    from modules.notifications.external_handoffs import Pending

from core.dispatch_connection import dispatch_transaction
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.base import AlertType, AlertSeverity
from core.models import SystemConfig
from core.rbac import check_org_access
from core.recipient_policy import RESOURCE_SCOPE, get_operator_admin_ids, resolve_plan_scope
from core.webhook_utils import safe_post, trusted_post, WebhookSSRFError
from modules.notifications.models import Alert, AlertPreference, PushSubscription, stored_classification_matches

from core.alert_preferences import preferences_for
from modules.notifications.deferred_deliveries import org_webhook_key
from modules.notifications.webhook_payloads import webhook_accepted
from modules.notifications import alert_policy
from modules.notifications.send_claims import SendClaim, WebhookClaim, claim_recipients, claim_webhooks, handoff_webhook, release_unhanded

logger = logging.getLogger("alert_dispatcher")


# ============================================================
# Default preferences for new users
# ============================================================

DEFAULT_PREFERENCES = [
    {"alert_type": AlertType.PRINT_COMPLETE, "in_app": True, "browser_push": False, "email": False, "threshold_value": None},
    {"alert_type": AlertType.PRINT_PAUSED, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.PRINT_CANCELLED, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.PRINT_FAILED, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.PRINTER_ERROR, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.SPOOL_LOW, "in_app": True, "browser_push": False, "email": False, "threshold_value": 100.0},
    {"alert_type": AlertType.MAINTENANCE_OVERDUE, "in_app": True, "browser_push": False, "email": False, "threshold_value": None},
    {"alert_type": AlertType.JOB_SUBMITTED, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.JOB_APPROVED, "in_app": True, "browser_push": False, "email": False, "threshold_value": None},
    {"alert_type": AlertType.JOB_REJECTED, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.SPAGHETTI_DETECTED, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.FIRST_LAYER_ISSUE, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.DETACHMENT_DETECTED, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.BED_COOLED, "in_app": True, "browser_push": False, "email": False, "threshold_value": 40.0},
    {"alert_type": AlertType.QUEUE_ADDED, "in_app": False, "browser_push": False, "email": False, "threshold_value": None},
    {"alert_type": AlertType.QUEUE_SKIPPED, "in_app": True, "browser_push": False, "email": False, "threshold_value": None},
    {"alert_type": AlertType.QUEUE_FAILED_START, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.PRINTER_OFFLINE, "in_app": True, "browser_push": True, "email": False, "threshold_value": None},
    {"alert_type": AlertType.FIRST_LAYER_DONE, "in_app": False, "browser_push": False, "email": False, "threshold_value": None},
    {"alert_type": AlertType.PRINT_STARTED, "in_app": False, "browser_push": False, "email": False, "threshold_value": None},
]


def seed_alert_preferences(db: Session, user_id: int, *, commit: bool = True):
    """Create default alert preferences for a new user."""
    for pref in DEFAULT_PREFERENCES:
        existing = db.query(AlertPreference.id).filter(
            AlertPreference.user_id == user_id,
            stored_classification_matches(AlertPreference.alert_type, pref["alert_type"]),
        ).first()
        if not existing:
            db.add(AlertPreference(user_id=user_id, **pref))
    if commit:
        db.commit()


# ============================================================
# Deduplication
# ============================================================

def lock_queue_alert(db: Session, job_id: int, alert_type: AlertType, *, skip_locked=False) -> bool:
    """Serialize queue outcome dedup within the caller-owned transaction."""
    if db.get_bind().dialect.name == "postgresql":
        if skip_locked:
            # Only a still-pending job with an alert recipient needs the
            # scheduler's final deduplication lock.
            return db.execute(text("SELECT id FROM jobs WHERE id=:id AND status='pending' AND hold IS FALSE "
                                   "AND (charged_to_user_id IS NOT NULL OR submitted_by IS NOT NULL) "
                                   "FOR UPDATE SKIP LOCKED"), {"id": job_id}).first() is not None
        return db.execute(text("SELECT id FROM jobs WHERE id=:id FOR UPDATE"), {"id": job_id}).first() is not None
    # Even a zero-row update obtains SQLite's writer boundary. Busy must propagate.
    db.execute(text("UPDATE alerts SET is_read=is_read WHERE job_id=:id AND alert_type=:type"),
               {"id": job_id, "type": alert_type.value})
    return db.execute(text("SELECT id FROM jobs WHERE id=:id"), {"id": job_id}).first() is not None


def _should_deduplicate(db, user_id, alert_type, printer_id, spool_id, job_id, metadata=None, message="", *, in_app=True):
    """
    Check if we should skip creating this alert.
    
    - spool_low: Skip if unread alert exists for same spool
    - printer_error: Same unread error identity on a printer within 6h
    - maintenance_overdue: Skip if unread alert exists for same printer within 24h
    - print events: Never deduplicate
    """
    if alert_policy.is_print_event(alert_type) or alert_policy.has_own_identity(alert_type):
        return False
    if not in_app:
        return False
    if alert_type in (AlertType.QUEUE_SKIPPED, AlertType.QUEUE_FAILED_START) and job_id:
        reason = (metadata or {}).get("reason")
        existing = db.query(Alert.metadata_json).filter(Alert.user_id == user_id,
            stored_classification_matches(Alert.alert_type, alert_type), Alert.job_id == job_id,
            Alert.is_read.is_(False), Alert.is_dismissed.is_(False)).all()
        for alert in existing:
            stored = alert.metadata_json or {}
            if isinstance(stored, str):
                try:
                    stored = json.loads(stored)
                except ValueError:
                    continue
            if isinstance(stored, dict) and stored.get("reason") == reason:
                return True
    if alert_type == AlertType.PRINTER_ERROR and (metadata or {}).get("kind") == "control_timeout":
        return False  # The pending command is consumed in this same transaction.
    if alert_policy.active_resource_duplicate(db, user_id, alert_type, printer_id, spool_id, message):
        return True

    # Maintenance task alerts (kind=maintenance_task) are de-duplicated by their stage state in
    # modules/system/maintenance_alerts.py; the per-printer rule would hide a second task or the
    # overdue stage after a due-soon notice.
    if alert_type == AlertType.MAINTENANCE_OVERDUE and printer_id and (metadata or {}).get("kind") != "maintenance_task":
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        existing = db.query(Alert.id).filter(
            Alert.user_id == user_id,
            stored_classification_matches(Alert.alert_type, AlertType.MAINTENANCE_OVERDUE),
            Alert.printer_id == printer_id,
            Alert.is_read == False,
            Alert.created_at > cutoff
        ).first()
        return existing is not None
    
    return False


# ============================================================
# Delivery: In-App
# ============================================================

def _deliver_in_app(db, user_id, alert_type, severity, title, message,
                    printer_id, job_id, spool_id, metadata):
    """Create an alert record in the database."""
    alert = Alert(
        user_id=user_id,
        alert_type=alert_type,
        severity=severity,
        title=title,
        message=message,
        printer_id=printer_id,
        job_id=job_id,
        spool_id=spool_id,
        metadata_json=metadata
    )
    db.add(alert)
    return alert


# ============================================================
# Delivery: Browser Push
# ============================================================

def _deliver_browser_push(db, user_id, title, message, severity):
    """Send browser push notification to all of a user's subscriptions.

    One accepting device keeps the immediate claim even if another device fails.
    """
    # v1.8.9 (codex pass 19): ITAR mode hard-disables web push here
    # too. The `channels.py` send_push_notification path is gated by
    # Fix 44; this legacy dispatcher path was missed in that pass.
    # Browser push endpoints live on vendor infrastructure
    # (fcm.googleapis.com, etc.) and pywebpush's transport cannot be
    # DNS-pinned through — fail closed.
    from core.itar import is_itar_mode
    if is_itar_mode():
        logger.info(
            "Browser push skipped entirely under ITAR (user %s)", user_id,
        )
        return False

    import os
    # Sign with the effective pair whose public half /push/vapid-key serves:
    # the VAPID_PRIVATE_KEY environment override when set, else the stored pair.
    from modules.notifications.vapid import read_vapid_keys
    engine = db.get_bind().engine
    with dispatch_transaction(engine) as connection, Session(bind=connection) as reader:
        effective = read_vapid_keys(reader)
        vapid_private_key = effective["private_key"] if effective else None
        vapid_email = os.environ.get("VAPID_EMAIL", "mailto:admin@example.com")

        # Avoid serializing a cold burst of job notifications behind pywebpush's
        # import lock when push is intentionally unconfigured (the common local
        # and self-hosted EDU case). Configuration is authoritative here.
        if not vapid_private_key:
            logger.debug("No VAPID key pair stored or configured — skipping browser push")
            return False

        try:
            from pywebpush import webpush
        except ImportError:
            logger.warning("pywebpush not installed — skipping browser push")
            return False

        subscriptions = reader.query(PushSubscription).filter(
            PushSubscription.user_id == user_id
        ).all()

    payload = json.dumps({
        "title": title,
        "body": message or "",
        "severity": severity,
        "url": "/alerts"
    })
    
    from modules.notifications.channels import push_subscription_expired
    accepted = False
    expired = []
    for sub in subscriptions:
        try:
            webpush(
                subscription_info={
                    "endpoint": sub.endpoint,
                    "keys": {"p256dh": sub.p256dh_key, "auth": sub.auth_key}
                },
                data=payload,
                vapid_private_key=vapid_private_key,
                vapid_claims={"sub": vapid_email},
                timeout=10,
            )
            accepted = True
        except Exception as e:
            logger.error(f"Push failed for subscription {sub.id}: {e}")
            if push_subscription_expired(e):
                expired.append(sub)
    if expired:
        try:
            with dispatch_transaction(engine) as connection, Session(bind=connection) as cleanup:
                for sub in expired:
                    try:
                        if connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
                            # sqlite3 can release the first savepoint as a commit unless BEGIN precedes it.
                            connection.exec_driver_sql("BEGIN")
                        with cleanup.begin_nested():
                            cleanup.delete(sub)
                            cleanup.flush()
                    except Exception as exc:
                        logger.warning("Expired push subscription cleanup failed for user %s (%s)", user_id, type(exc).__name__)
        except Exception:
            # A refused cleanup commit cannot undo an already accepted delivery.
            logger.warning("Postcommit push delivery or cleanup failed")
    return accepted


# ============================================================
# Delivery: SMTP Email
# ============================================================

def _get_smtp_config(db):
    """Get SMTP configuration from system_config."""
    config = db.query(SystemConfig).filter(SystemConfig.key == "smtp_config").first()
    if not config or not config.value:
        return None
    smtp = config.value
    if not smtp.get("enabled") or not smtp.get("host"):
        return None
    # Decrypt password — migration-safe: crypto.decrypt() falls back to raw on failure
    if smtp.get("password"):
        try:
            import core.crypto as crypto
            smtp = dict(smtp)  # copy to avoid mutating the cached ORM value
            smtp["password"] = crypto.decrypt(smtp["password"])
        except Exception as e:
            logger.debug(f"Failed to decrypt SMTP password (using raw): {e}")
    return smtp


def _deliver_email(db, user_id, title, message, severity, on_failure=None):
    """Send email notification in a background thread (Pro: email_notifications)."""
    from core.license_manager import get_license
    if not get_license().has_feature("email_notifications"):
        return False
    from core.branding_name import email_brand_name
    with dispatch_transaction(db.get_bind().engine) as connection, Session(bind=connection) as reader:
        smtp_config = _get_smtp_config(reader)
        if not smtp_config:
            return False
    
        user = reader.execute(
            text("SELECT email FROM users WHERE id = :id"),
            {"id": user_id}
        ).fetchone()
    
        if not user or not user.email:
            return False
        brand_name = email_brand_name(reader)

    emoji_map = {"critical": "\U0001f534", "warning": "\U0001f7e1", "info": "\U0001f7e2"}
    emoji = emoji_map.get(severity, "")

    subject = f"[{brand_name}] {emoji} {title}"
    body = f"""{title}

{message or ''}

---
You're receiving this because you enabled email alerts.
Manage preferences in Settings > Notifications.
"""
    
    user_email = user.email
    
    def send():
        accepted = False
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = smtp_config["from_address"]
            msg["To"] = user_email
            msg.attach(MIMEText(body, "plain"))

            # ITAR mode: smtp_connection looks the host up once, refuses a public answer
            # and connects to the address it checked (never to the name again).
            from core.itar_connect import smtp_connection

            if smtp_config.get("use_tls", True):
                server = smtp_connection(smtp_config["host"], smtp_config.get("port", 587), timeout=10)
                server.starttls()
            else:
                server = smtp_connection(smtp_config["host"], smtp_config.get("port", 25), timeout=10)
            
            if smtp_config.get("username") and smtp_config.get("password"):
                server.login(smtp_config["username"], smtp_config["password"])
            
            server.send_message(msg)
            accepted = True
            server.quit()
            logger.info(f"Email sent to {user_email}: {title}")
        except Exception as e:
            logger.error("Email delivery failed for user %s (%s)", user_id, type(e).__name__)
            if on_failure and not accepted:
                on_failure()
    
    thread = threading.Thread(target=send, daemon=True)
    thread.start()


# ============================================================
# Group / Role helpers for targeted dispatch
# ============================================================

def get_group_owner_id(db: Session, user_id: int) -> Optional[int]:
    """Get the group owner for a user. Returns None if user has no group or group has no owner."""
    row = db.execute(
        text("""
            SELECT g.owner_id FROM groups g
            JOIN users u ON u.group_id = g.id
            WHERE u.id = :user_id AND g.owner_id IS NOT NULL
        """),
        {"user_id": user_id}
    ).fetchone()
    return row[0] if row else None


def get_job_approval_reviewer_ids(db: Session, submitter: dict) -> List[int]:
    """Who is told that a submitter's job awaits approval.

    The submitter's group owner when the owner can open the group's jobs
    (a member of the group, or a superadmin). Otherwise — no owner, or an
    owner outside the group who could neither see nor approve the job — the
    fallback reviewers: admins and operators of the submitter's group.
    """
    group_id = submitter.get("group_id")
    owner_id = get_group_owner_id(db, submitter["id"])
    if owner_id:
        owner = db.execute(
            text("SELECT id, role, group_id FROM users WHERE id = :id AND is_active IS TRUE"),
            {"id": owner_id},
        ).mappings().first()
        if owner and check_org_access(dict(owner), group_id):
            return [owner_id]
        logger.warning(
            "Group owner %s cannot access group %s; approval alert falls back to group reviewers",
            owner_id, group_id,
        )
    return get_operator_admin_ids(db, group_id)


# ============================================================
# Main Dispatcher
# ============================================================

def stage_alert(
    db: Session,
    alert_type: AlertType,
    severity: AlertSeverity,
    title: str,
    message: str = "",
    printer_id: int = None,
    job_id: int = None,
    spool_id: int = None,
    metadata: dict = None,
    target_user_ids: List[int] = None,
    admin_database_alert: bool = False,
    *, operator_group=RESOURCE_SCOPE, handoff_source="direct", automatic_skip=False, superseded=False,
):
    """Stage tenant-scoped in-app alerts and immutable delivery intent without committing.

    admin_database_alert is for platform admins, about the database itself: damage, or no backups. It
    can't wait for morning, so quiet hours don't hold it. It names no printer, job or spool and its
    text is fixed, so it holds no student data and Education's phone boundary doesn't apply to it.
    """
    if admin_database_alert and not (printer_id is None and job_id is None and spool_id is None):
        raise ValueError("An admin database alert names no printer, job or spool")
    # Monitor daemons import only what they use; Alert's relationships need every mapped class.
    from core.schema.bootstrap import import_all_models
    import_all_models()
    from modules.notifications.recipient_policy import resolve_alert_scope
    if alert_type in (AlertType.QUEUE_SKIPPED, AlertType.QUEUE_FAILED_START) and job_id:
        if not lock_queue_alert(db, job_id, alert_type):
            return None
        db.flush()
        # `superseded`: a newer reason went out without an in-app record, so this history is stale.
        if automatic_skip and not superseded and alert_type == AlertType.QUEUE_SKIPPED:
            # Only the latest obstacle matters, even if read or dismissed. An
            # older unread A must not hide a new A after B or a booking.
            previous = db.query(Alert.metadata_json).filter(
                Alert.job_id == job_id, Alert.user_id.in_(target_user_ids),
                stored_classification_matches(Alert.alert_type, alert_type)
            ).order_by(Alert.id.desc()).limit(1).scalar()
            if (isinstance(previous, dict) and not previous.get("planned")
                    and previous.get("reason") == (metadata or {}).get("reason")):
                return None
    try:
        eligible_users, _printer_org_id = resolve_alert_scope(
            db, printer_id=printer_id, job_id=job_id, spool_id=spool_id, operator_group=operator_group)
    except Exception:
        logger.warning("Alert resource scope could not be resolved; staging refused")
        raise

    from modules.notifications.alert_copy import humanize
    title, message, metadata = humanize(db, alert_type, title, message, printer_id, job_id, metadata)

    # Quiet hours: save alert to DB but suppress external notifications
    quiet_now = should_suppress_notification(org_id=_printer_org_id, db=db)
    _suppress_external = quiet_now and not admin_database_alert

    if severity == AlertSeverity.CRITICAL and quiet_now:
        from modules.notifications.quiet_hours import critical_bypasses_quiet_hours
        if critical_bypasses_quiet_hours(severity, _printer_org_id, db):
            _suppress_external = False
            metadata = {**(metadata or {}), "quiet_hours_bypassed": True}

    db.flush()  # Pending alerts must participate even with SessionLocal(autoflush=False).
    from core.alert_preferences import seed_attention_preferences
    seeded_preferences = seed_attention_preferences(db)
    preferences = preferences_for(db, alert_type)

    # Auto-seed preferences without committing the caller transaction.
    if not preferences and alert_type not in alert_policy.OPT_IN_TYPES:
        users = db.execute(text("SELECT id FROM users WHERE is_active IS TRUE")).fetchall()
        for user_row in users:
            seed_alert_preferences(db, user_row.id, commit=False)
        db.flush()
        seeded_preferences = True
        preferences = preferences_for(db, alert_type)

    preferences = [p for p in preferences if p.user_id in eligible_users]
    # Filter to targeted users if specified
    if target_user_ids is not None:
        target_set = set(target_user_ids)
        preferences = [p for p in preferences if p.user_id in target_set]
    
    alerts_created = 0
    deduplicated = 0
    history_duplicates = 0
    in_app_users = []
    push_users = []
    email_users = []
    for pref in preferences:
        # Shared destinations use every candidate's unread history. Personal email and
        # push follow that history only for recipients with in-app alerts enabled.
        has_unread = not automatic_skip and _should_deduplicate(db, pref.user_id, alert_type, printer_id, spool_id, job_id,
                                         metadata, message, in_app=True)
        if has_unread:
            history_duplicates += 1
            if pref.in_app:
                deduplicated += 1
                continue
        if pref.in_app:
            _deliver_in_app(db, pref.user_id, alert_type, severity, title, message,
                            printer_id, job_id, spool_id, metadata)
            alerts_created += 1
            in_app_users.append(pref.user_id)
        if pref.browser_push:
            push_users.append(pref.user_id)
        if pref.email:
            email_users.append(pref.user_id)
    shared_duplicate = bool(preferences) and history_duplicates == len(preferences)
    daily_claim = alert_policy.uses_daily_destination_claim(
        alert_type, printer_id=printer_id, job_id=job_id, metadata=metadata)
    claims = {}
    attempted_claim = (not _suppress_external and alert_policy.uses_external_send_claim(alert_type)
                       and bool((set(push_users) | set(email_users)) - set(in_app_users)))
    if attempted_claim:
        claims = claim_recipients(db, in_app_users, email_users, push_users, alert_type=alert_type,
                                  org_id=_printer_org_id, printer_id=printer_id, job_id=job_id,
                                  spool_id=spool_id, title=title, message=message, metadata=metadata)
    webhook_claims = None
    suppress_webhook = shared_duplicate
    attempted_webhook_claim = not _suppress_external and not shared_duplicate and daily_claim
    if attempted_webhook_claim:
        webhook_claims = claim_webhooks(
            db, alert_type=alert_type, org_id=_printer_org_id, printer_id=printer_id,
            job_id=job_id, spool_id=spool_id, title=title, message=message, metadata=metadata)
        if not webhook_claims:
            suppress_webhook = True
    deferred_recorded = 0
    if _suppress_external and not (bool(preferences) and deduplicated == len(preferences)):
        # Quiet hours: record what was suppressed so the digest of the scope that
        # caused it delivers it once (same transaction): external channels of
        # all recipients, and one webhook row per alert.
        from modules.notifications.deferred_deliveries import (
            available as deferred_available, digest_recipients, record_suppressed, webhook_destination_exists,
        )
        from modules.notifications.quiet_hours import governing_scope
        if deferred_available(db):
            digest_claims = None
            if daily_claim and bool((set(push_users) | set(email_users)) - set(in_app_users)):
                attempted_claim = True
                digest_claims = claim_recipients(
                    db, in_app_users, email_users, push_users, alert_type=alert_type,
                    org_id=_printer_org_id, printer_id=printer_id, job_id=job_id,
                    spool_id=spool_id, title=title, message=message, metadata=metadata)
            deferred = digest_recipients(in_app_users, email_users, push_users, digest_claims)
            atype = alert_type.value if hasattr(alert_type, "value") else alert_type
            if not shared_duplicate and daily_claim:
                attempted_webhook_claim = True
                defer_webhook = bool(claim_webhooks(
                    db, digest=True, alert_type=alert_type, org_id=_printer_org_id, printer_id=printer_id,
                    job_id=job_id, spool_id=spool_id, title=title, message=message,
                    metadata=metadata))
            else:
                defer_webhook = not shared_duplicate and webhook_destination_exists(db, _printer_org_id, atype)
            deferred_recorded = record_suppressed(
                db, org_id=_printer_org_id, scope=governing_scope(_printer_org_id, db), recipients=deferred,
                webhook=defer_webhook,
                alert_type=atype, severity=severity.value if hasattr(severity, "value") else severity,
                title=title, message=message, printer_id=printer_id, job_id=job_id, spool_id=spool_id)
    from modules.notifications.automation_hooks import stage_occurrence
    queued = not shared_duplicate and stage_occurrence(
        db, alert_type, severity, _printer_org_id, printer_id, job_id)
    plan = StagedAlert(alerts_created, queued or attempted_claim or attempted_webhook_claim or seeded_preferences or alerts_created > 0 or deferred_recorded > 0 or
                       (job_id is not None and alert_type in (AlertType.QUEUE_SKIPPED, AlertType.QUEUE_FAILED_START)), alert_type, severity, title, message,
                       printer_id, job_id, spool_id, _printer_org_id,
                       _suppress_external or (shared_duplicate and not (push_users or email_users)), tuple(push_users), tuple(email_users), tuple(in_app_users), admin_database_alert, tuple(claims.values()), suppress_webhook, webhook_claims, operator_group is not RESOURCE_SCOPE,
                       detection_id=(metadata or {}).get("detection_id"))

    from modules.notifications.external_handoffs import stage
    handoffs = stage(db, plan, handoff_source)
    return replace(plan, handoffs=handoffs, commit_required=plan.commit_required or bool(handoffs.rows))


@dataclass(frozen=True, repr=False)
class StagedAlert:
    alerts_created: int
    commit_required: bool
    alert_type: AlertType
    severity: AlertSeverity
    title: str
    message: str
    printer_id: Optional[int]
    job_id: Optional[int]
    spool_id: Optional[int]
    org_id: Optional[int]
    suppress_external: bool
    push_users: tuple[int, ...]
    email_users: tuple[int, ...]
    in_app_users: tuple[int, ...]
    admin_database_alert: bool = False
    claims: tuple[SendClaim, ...] = ()
    suppress_webhook: bool = False
    webhook_claims: Optional[dict[str, WebhookClaim]] = None
    operator_scoped: bool = False
    detection_id: Optional[int] = None
    handoffs: Optional["Pending"] = None


def deliver_staged_alert(db: Session, plan: Optional[StagedAlert]):
    """Best-effort external delivery. Caller must have confirmed its commit first."""
    if plan is None:
        return
    from core.dispatch_connection import dispatch_scope
    # One connection for this dispatch's after-commit work (core.dispatch_connection).
    with dispatch_scope(db.get_bind()):
        _deliver_staged_alert(db, plan)


def _deliver_staged_alert(db: Session, plan: StagedAlert):
    from core.controlled_cache import delivery_cache
    handoffs = plan.handoffs
    attempted = ()
    engine = db.get_bind().engine
    pending_claims = {(claim.user_id, claim.channel): claim for claim in plan.claims}
    pending_hooks = plan.webhook_claims.copy() if plan.webhook_claims is not None else None
    if handoffs:
        pending_claims, pending_hooks = handoffs.owned(pending_claims, pending_hooks)
    try:
        with dispatch_transaction(db.get_bind()) as scope_connection, delivery_cache(scope_connection):
            eligible, org_id = resolve_plan_scope(scope_connection, plan)
            from core.controlled_events import external_copy
            external_title, external_message = external_copy(plan.title, plan.message, printer_id=plan.printer_id, job_id=plan.job_id, db=scope_connection)
        if org_id != plan.org_id:
            if handoffs:
                handoffs.finish(engine, list(handoffs.rows))
            logger.info("Push skip reason=org_mismatch alert_type=%s", plan.alert_type.value)
            return
        if handoffs:
            handoffs.finish(engine, [key for key in handoffs.rows
                                     if key[0] in ("email", "push", "native") and key[1] not in eligible])
        recipients = sorted(set(plan.in_app_users) & eligible)
        if recipients:
            from core.event_bus import get_event_bus
            from core.interfaces.event_bus import Event
            try:
                get_event_bus().publish(Event("notifications.alert_dispatched", "notifications", {
                    "alert_type": plan.alert_type.value, "severity": plan.severity.value,
                    "title": plan.title, "message": plan.message,
                    "printer_id": plan.printer_id, "job_id": plan.job_id, "spool_id": plan.spool_id,
                    "count": len(recipients), "_ws_user_ids": recipients,
                }))
            except Exception:
                logger.warning("Committed alert event publication failed")
        if plan.suppress_external:
            logger.info("Push skip reason=quiet_hours_or_deduplicated alert_type=%s", plan.alert_type.value)
            return
        # All committed alerts use the same mobile hook, including outbox alerts.
        from modules.notifications.alert_outbox import deliver_mobile
        with Session(engine) as mobile_db:
            if handoffs:
                attempted = handoffs.channel_keys("native")
            deliver_mobile(mobile_db, plan)
        if handoffs:
            handoffs.finish_channel(engine, "native")
        for uid in plan.push_users:
            if uid in eligible and (not handoffs or handoffs.can_send(engine, "push", uid)):
                # Push may remove expired subscriptions. Keep that cleanup in
                # its own transaction, separate from the committed job session.
                delivered = False
                try:
                    delivered = _deliver_browser_push(db, uid, plan.title, plan.message, plan.severity.value)
                except Exception:
                    logger.warning("Postcommit push delivery or cleanup failed")
                if handoffs:
                    handoffs.finish(engine, [("push", uid)])
                claim = pending_claims.pop((uid, 'push'), None)
                if claim and not delivered and (not handoffs or ('push', uid) not in handoffs.rows):
                    claim.release(engine)
        for uid in plan.email_users:
            if uid in eligible and (not handoffs or handoffs.can_send(engine, "email", uid)):
                args = (db, uid, plan.title, plan.message, plan.severity.value)
                claim = pending_claims.pop((uid, 'email'), None)
                attempted = [('email', uid)]
                if claim is None:
                    _deliver_email(*args)
                else:
                    try:
                        delivered = _deliver_email(*args, partial(claim.release, engine)) is not False
                    except Exception:
                        delivered = False
                        logger.warning("Postcommit email handoff failed for user %s", uid)
                if handoffs:
                    handoffs.finish(engine, attempted)
                if claim and not delivered and (not handoffs or ('email', uid) not in handoffs.rows):
                    claim.release(engine)
        attempted = ()
        if not plan.suppress_webhook:
            if org_id is None:
                from modules.notifications.channels import send_webhook
                if handoffs:
                    attempted = handoffs.channel_keys("system_webhook")
                with (handoffs.webhook_options(engine) if handoffs else nullcontext({})) as options:
                    send_webhook(plan.alert_type.value, plan.title, plan.message, plan.severity.value,
                                 printer_id=plan.printer_id, job_id=plan.job_id,
                                 pending_claims=pending_hooks, claim_engine=engine,
                                 **options,
                                 **({"detection_id": plan.detection_id} if plan.detection_id is not None else {}))
            else:
                from core.registry import registry
                provider = registry.get_provider("OrgSettingsProvider")
                with dispatch_transaction(db.get_bind()) as settings_connection:
                    settings = provider.get_org_settings(settings_connection, org_id) if provider else {}
                if settings.get("webhook_url") and (not handoffs or handoffs.can_send(
                        engine, "org_webhook", org_webhook_key(settings["webhook_url"]))):
                    if handoffs:
                        attempted = handoffs.channel_keys("org_webhook")
                    handoff_webhook(pending_hooks, org_webhook_key(settings["webhook_url"]), engine,
                        _send_org_webhook, settings["webhook_url"], settings.get("webhook_type", "generic"),
                        plan.alert_type.value, external_title, external_message, plan.severity.value)
    except Exception:
        logger.warning("External alert delivery failed after confirmed commit")
        if handoffs:
            handoffs.finish(engine, attempted)
    else:
        if handoffs:
            handoffs.finish(engine, list(handoffs.rows))
    finally:
        release_unhanded(engine, pending_claims, pending_hooks, handoffs.rows if handoffs else ())


def dispatch_alert(db: Session, alert_type: AlertType, severity: AlertSeverity,
                   title: str, message: str = "", printer_id: int = None,
                   job_id: int = None, spool_id: int = None, metadata: dict = None,
                   target_user_ids: List[int] = None):
    try:
        plan = stage_alert(db, alert_type, severity, title, message, printer_id,
                           job_id, spool_id, metadata, target_user_ids)
    except ValueError:
        # Legacy callers refuse invalid resource references without delivery.
        return 0
    if plan is None:
        return 0
    if plan.commit_required or db.new or db.dirty or db.deleted:
        db.commit()
    deliver_staged_alert(db, plan)
    return plan.alerts_created


def _send_org_webhook(url: str, wtype: str, alert_type_value: str,
                      title: str, message: str, severity: str, *, on_failure=None):
    """Send alert to an org's configured webhook URL in a background thread.

    R8 (2026-04-12): routes through safe_post() so DNS resolution and
    private-address checks happen at dispatch time, defeating DNS rebinding
    and split-horizon DNS on user-configured org webhooks.
    """
    from modules.notifications.event_selection import selects_event
    if not selects_event(None, alert_type_value):
        return False
    severity_colors = {"critical": 0xef4444, "warning": 0xf59e0b, "info": 0x3b82f6}
    severity_emoji = {"critical": "\U0001f534", "warning": "\U0001f7e1", "info": "\U0001f535"}
    emoji = severity_emoji.get(severity, "\U0001f535")
    color = severity_colors.get(severity, 0x3b82f6)

    def _send():
        response = None
        try:
            if wtype == "discord":
                response = safe_post(url, json={
                    "embeds": [{"title": f"{emoji} {title}", "description": message or "",
                                "color": color, "footer": {"text": "O.D.I.N."}}]
                }, timeout=10)
            elif wtype == "slack":
                response = safe_post(url, json={
                    "blocks": [
                        {"type": "header", "text": {"type": "plain_text", "text": f"{emoji} {title}"}},
                        {"type": "section", "text": {"type": "mrkdwn", "text": message or ""}}
                    ]
                }, timeout=10)
            elif wtype == "ntfy":
                priority_map = {"critical": "urgent", "warning": "high", "info": "default"}
                response = safe_post(url, content=message or title, headers={
                    "Title": title, "Priority": priority_map.get(severity, "default"), "Tags": "printer",
                }, timeout=10)
            elif wtype == "telegram":
                # Hardcoded Telegram bot API — trusted_post for HTTP_PROXY.
                if "|" in url:
                    bot_token, chat_id = url.split("|", 1)
                    api_url = f"https://api.telegram.org/bot{bot_token.strip()}/sendMessage"
                else:
                    api_url = f"https://api.telegram.org/bot{url.strip()}/sendMessage"
                    chat_id = ""
                if chat_id:
                    response = trusted_post(api_url, json={
                        "chat_id": chat_id.strip(), "text": f"{emoji} *{title}*\n{message or ''}",
                        "parse_mode": "Markdown"
                    }, timeout=10)
            else:
                response = safe_post(url, json={
                    "event": alert_type_value, "title": title,
                    "message": message or "", "severity": severity
                }, timeout=10)
        except WebhookSSRFError as e:
            from core.redaction import redact_urls
            logger.warning(f"Org webhook SSRF-blocked ({wtype}): {redact_urls(e)}")
        except Exception as e:
            from core.redaction import redact_urls
            logger.error(f"Org webhook dispatch failed ({wtype}): {redact_urls(e)}")
        finally:
            if on_failure and not webhook_accepted(response):
                on_failure()

    thread = threading.Thread(target=_send, daemon=True)
    thread.start()
    return True
