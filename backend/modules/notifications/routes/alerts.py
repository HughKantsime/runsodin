"""O.D.I.N. — Alerts, Alert Preferences, and SMTP Configuration."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from license_manager import feature_gate
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import String, cast, func, or_, text
from pydantic import ValidationError
from typing import List, Optional
import logging

from core.mail_transport import MailError, deliver_test, prepare_config, smtp_encryption, smtp_uses_tls, verify_mail_certificate
from core.db import get_db
from core.enum_filters import enum_filter
from core.dependencies import get_current_user, log_audit
from core.errors import ErrorCode, OdinError
from core.middleware.dry_run import dry_run_preview, is_dry_run
from core.rbac import AGENT_READ_SCOPE, AGENT_WRITE_SCOPE, require_any_scope, require_role, require_superadmin, require_interactive_session, require_action
from core.responses import build_next_actions, next_action
from core.base import AlertType, AlertSeverity
from core.models import SystemConfig
from modules.notifications.alert_conditions import DASHBOARD_TYPES, conditions, current_dashboard_alerts, dashboard_query
from modules.notifications.alert_copy import alert_job_names
from modules.notifications.models import Alert, AlertPreference, stored_classification_matches
from modules.inventory.models import Spool
from modules.notifications.schemas import (
    AlertResponse, AlertSummary,
    AlertPreferenceResponse, AlertPreferencesUpdate,
    SmtpConfigBase, SmtpConfigResponse,
)

log = logging.getLogger("odin.api")

router = APIRouter(tags=["Alerts"])


# ============== Alerts ==============

@router.get("/alerts/digest-status", tags=["Alerts"])
def get_digest_status(
    current_user: dict = Depends(require_role("viewer")),
    db: Session = Depends(get_db),
):
    """Return the most recent quiet-hours digest delivery outcome for the
    current user (per-user) and their org (org-level webhook).

    v1.8.8: surfaces the `delivery_status` column added in migration 004
    so operators can see at a glance whether last night's digest actually
    landed instead of having to scrape report_runner logs.

    Response shape:
      {
        "user_digest": {
          "window_ended_at": "2026-04-14T07:00:00",
          "status": "sent" | "failed:email:SMTPError,..." | "pending" | null,
          "claimed": true | false
        } | null,
        "org_digest": { same shape, keyed on the user's org } | null
      }
    """
    user_id = current_user.get("id")
    org_id = current_user.get("group_id")

    # Most recent per-user row (might be None if no digest in recent history).
    user_row = None
    try:
        user_row = db.execute(text(
            "SELECT window_ended_at, delivery_status, sent_at "
            "FROM quiet_hours_digest_sends "
            "WHERE user_id = :uid "
            "ORDER BY window_ended_at DESC LIMIT 1"
        ), {"uid": user_id}).fetchone()
    except Exception as e:
        # Table doesn't exist yet (migration 002/004 hasn't applied).
        # Treat as "no digest data yet" rather than 500.
        log.debug(f"digest-status user query failed: {e}")

    user_digest = None
    if user_row:
        user_digest = {
            "window_ended_at": user_row[0],
            "status": user_row[1] or "pending",
            "sent_at": user_row[2],
            "claimed": True,
        }

    # Most recent org-level row.
    org_digest = None
    if org_id is not None:
        try:
            org_row = db.execute(text(
                "SELECT window_ended_at, delivery_status, sent_at "
                "FROM quiet_hours_org_digest_sends "
                "WHERE org_id = :oid "
                "ORDER BY window_ended_at DESC LIMIT 1"
            ), {"oid": org_id}).fetchone()
            if org_row:
                org_digest = {
                    "window_ended_at": org_row[0],
                    "status": org_row[1] or "pending",
                    "sent_at": org_row[2],
                    "claimed": True,
                }
        except Exception as e:
            log.debug(f"digest-status org query failed: {e}")

    return {"user_digest": user_digest, "org_digest": org_digest}


@router.get("/alerts", response_model=List[AlertResponse])
async def list_alerts(
    severity: Optional[str] = None,
    alert_type: Optional[str] = None,
    is_read: Optional[bool] = None,
    is_dismissed: Optional[bool] = None,
    include_dismissed: bool = False,
    limit: int = 25,
    offset: int = 0,
    before_created_at: Optional[datetime] = None,
    before_id: Optional[int] = None,
    needs_you: bool = False,
    dashboard: bool = False,
    current_only: bool = False,
    # Stacked auth (Phase 2 canonical read shape). Replaces the ad-hoc
    # `get_current_user + if not current_user` pattern — require_role
    # raises the auth error structurally.
    current_user: dict = Depends(require_role("viewer")),
    _agent_scope: dict = Depends(
        require_any_scope("admin", AGENT_WRITE_SCOPE, AGENT_READ_SCOPE)
    ),
    db: Session = Depends(get_db),
):
    """List alerts for the current user."""

    query = db.query(Alert).options(
        joinedload(Alert.printer),
        joinedload(Alert.job),
        joinedload(Alert.spool).joinedload(Spool.filament),
    ).filter(Alert.user_id == current_user["id"])

    if before_created_at is not None or before_id is not None:
        if before_created_at is None or before_id is None or offset or dashboard or current_only or needs_you:
            raise HTTPException(status_code=422, detail="Use both alert cursor fields without an offset or a dashboard filter.")
        if before_created_at.tzinfo is not None:
            before_created_at = before_created_at.astimezone(timezone.utc).replace(tzinfo=None)
        earlier = Alert.created_at < before_created_at
        same = Alert.created_at == before_created_at
        if db.get_bind().dialect.name == "sqlite" and not before_created_at.microsecond:
            # SQLite sorts CURRENT_TIMESTAMP and the ORM's .000000 differently
            # even though they serialize identically. Use the stored spelling in
            # this SELECT. With a deleted cursor, assume .000000 so a bare
            # second can repeat but is never skipped, even with a higher id.
            second = before_created_at.isoformat(" ", timespec="seconds")
            same = or_(same, Alert.created_at == second)
            stored = db.query(Alert.created_at).filter(
                Alert.user_id == current_user["id"], Alert.id == before_id, same,
            ).correlate(None).scalar_subquery()
            boundary = func.coalesce(stored, before_created_at)
            earlier = Alert.created_at < boundary
            same = Alert.created_at == boundary
        query = query.filter(or_(earlier, same & (Alert.id < before_id)))

    if severity:
        query = query.filter(
            stored_classification_matches(Alert.severity, enum_filter(severity, AlertSeverity, "severity"))
        )
    if alert_type:
        if current_only and alert_type == AlertType.PRINT_PAUSED.name:
            alert_type = AlertType.PRINT_PAUSED.value
        query = query.filter(
            stored_classification_matches(Alert.alert_type, enum_filter(alert_type, AlertType, "alert_type"))
        )
    if is_read is not None:
        query = query.filter(Alert.is_read == is_read)
    # Dismissed alerts are hidden by default (filtered before paging, so a page
    # is always `limit` visible alerts); include_dismissed=true keeps them.
    if is_dismissed is not None:
        query = query.filter(Alert.is_dismissed.is_(True) if is_dismissed else Alert.is_dismissed.is_not(True))
    elif not include_dismissed:
        query = query.filter(Alert.is_dismissed.is_not(True))

    if dashboard or current_only:
        query = dashboard_query(query, include_pauses=current_only)
    if needs_you:
        # One current cause per printer, regardless of how much history a noisy
        # printer has. No global limit that can hide another printer's pause.
        from modules.printers.models import Printer
        ranked = db.query(
            Alert.id,
            func.row_number().over(
                partition_by=(Alert.printer_id, func.lower(cast(Alert.alert_type, String))),
                order_by=(Alert.created_at.desc(), Alert.id.desc()),
            ).label("position"),
        ).join(Printer, Printer.id == Alert.printer_id).filter(
            Alert.user_id == current_user["id"],
            Alert.is_dismissed.is_not(True),
            stored_classification_matches(Alert.alert_type, "print_paused", "printer_error"),
            Printer.is_active.is_(True),
        ).subquery()
        query = query.join(ranked, ranked.c.id == Alert.id).filter(ranked.c.position == 1)
        alerts = query.order_by(Alert.created_at.desc(), Alert.id.desc()).all()
    elif current_only:
        # Exclusions must precede pagination or the dashboard links skip rows.
        alerts = query.order_by(Alert.created_at.desc(), Alert.id.desc()).all()
    else:
        alerts = query.order_by(Alert.created_at.desc(), Alert.id.desc()).offset(offset).limit(limit).all()

    active = conditions(db, alerts, current_user)
    if needs_you:
        # Newest first. A cleared fault must not displace a continuing pause.
        causes = {}
        for alert in alerts:
            if active.get(alert.id) is not False:
                causes.setdefault(alert.printer_id, alert)
        alerts = list(causes.values())
    if current_only:
        alerts = list(current_dashboard_alerts(alerts, active))
        start = max(offset, 0)
        alerts = alerts[start:start + limit if limit >= 0 else None]

    names = alert_job_names(db, {a.job_id for a in alerts if a.job_id})
    payloads = []
    for alert in alerts:
        try:
            data = AlertResponse.model_validate(alert)
        except ValidationError:
            log.warning("Skipping unrepresentable alert id=%s", alert.id)
            continue
        if alert.printer:
            data.printer_name = alert.printer.nickname or alert.printer.name
        data.condition_active = active.get(alert.id)
        data.job_name = names.get(alert.job_id)
        if alert.spool and alert.spool.filament:
            data.spool_name = f"{alert.spool.filament.brand} {alert.spool.filament.name}"
        payloads.append(data.model_dump())

    from core.controlled_redaction import redact_export
    results = []
    for redacted in redact_export(db, current_user, payloads, resource_kind='alert'):
        try:
            data = AlertResponse.model_validate(redacted)
        except ValidationError:
            log.warning("Skipping unrepresentable alert id=%s", redacted["id"])
            continue
        results.append(data)

    return results


@router.get("/alerts/unread-count")
async def get_unread_count(
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get unread alert count for bell badge."""
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    count = db.query(Alert).filter(
        Alert.user_id == current_user["id"],
        Alert.is_read == False,
        Alert.is_dismissed.is_not(True),
    ).count()
    return {"unread_count": count}


@router.get("/alerts/summary", response_model=AlertSummary)
async def get_alert_summary(
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
    current_only: bool = False,
):
    """Get aggregated alert counts for dashboard widget."""
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")

    owned = db.query(Alert).filter(Alert.user_id == current_user["id"])
    base = dashboard_query(owned, include_pauses=current_only)
    paused = 0
    if current_only:
        rows = base.options(joinedload(Alert.printer), joinedload(Alert.spool), joinedload(Alert.job)).all()
        active = conditions(db, rows, current_user)
        kinds = [row.alert_type.lower() for row in current_dashboard_alerts(rows, active)]
        paused = kinds.count("print_paused")
        failed, spool, maint = (kinds.count(kind) for kind in DASHBOARD_TYPES)
    else:
        kind = func.lower(cast(Alert.alert_type, String))
        totals = dict(base.with_entities(kind, func.count()).group_by(kind).all())
        failed, spool, maint = (totals.get(key, 0) for key in DASHBOARD_TYPES)

    return AlertSummary(
        print_failed=failed,
        spool_low=spool,
        maintenance_overdue=maint,
        print_paused=paused,
        total=paused + failed + spool + maint,
    )


@router.patch("/alerts/{alert_id}/read")
async def mark_alert_read(
    alert_id: int,
    request: Request,
    # Stacked auth (Phase 2 canonical) — viewer floor for JWT, agent:write
    # for scoped tokens. See routes_controls.py::pause_printer for rationale.
    current_user: dict = Depends(require_action("alerts.read")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE)),
    db: Session = Depends(get_db),
):
    """Mark a single alert as read.

    Agent-surface (v1.9.0 Phase 2): honors X-Dry-Run, emits next_actions.
    """
    alert = db.query(Alert).filter(
        Alert.id == alert_id,
        Alert.user_id == current_user["id"],
    ).first()
    if not alert:
        raise OdinError(
            ErrorCode.alert_not_found,
            f"Alert {alert_id} not found",
            status=404,
        )

    if is_dry_run(request):
        return dry_run_preview(
            would_execute={
                "action": "mark_alert_read",
                "alert_id": alert_id,
                "from_is_read": alert.is_read,
                "to_is_read": True,
            },
            next_actions=[
                next_action(
                    "list_alerts",
                    {"unread_only": True},
                    "verify unread count decreased",
                ),
            ],
            notes="Would update alerts.is_read; no other side effects.",
        )

    alert.is_read = True
    db.commit()
    return {
        "status": "ok",
        "alert_id": alert_id,
        "is_read": True,
        "next_actions": build_next_actions(
            next_action(
                "list_alerts",
                {"unread_only": True},
                "confirm unread count",
            ),
        ),
    }


@router.post("/alerts/mark-all-read")
async def mark_all_read(
    current_user: dict = Depends(require_action("alerts.read")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE)),
    db: Session = Depends(get_db)
):
    """Mark all alerts as read for the current user."""
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")
    db.query(Alert).filter(
        Alert.user_id == current_user["id"],
        Alert.is_read == False
    ).update({"is_read": True})
    db.commit()
    return {"status": "ok"}


@router.patch("/alerts/{alert_id}/dismiss")
async def dismiss_alert(
    alert_id: int,
    request: Request,
    # Stacked auth (Phase 2 canonical).
    current_user: dict = Depends(require_action("alerts.read")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE)),
    db: Session = Depends(get_db),
):
    """Dismiss an alert (hide from dashboard widget).

    Also marks read — dismissing implies reading. Agent-surface v1.9.0.
    """
    alert = db.query(Alert).filter(
        Alert.id == alert_id,
        Alert.user_id == current_user["id"],
    ).first()
    if not alert:
        raise OdinError(
            ErrorCode.alert_not_found,
            f"Alert {alert_id} not found",
            status=404,
        )

    if is_dry_run(request):
        return dry_run_preview(
            would_execute={
                "action": "dismiss_alert",
                "alert_id": alert_id,
                "from_is_dismissed": alert.is_dismissed,
                "to_is_dismissed": True,
                "also_marks_read": True,
            },
            next_actions=[
                next_action(
                    "list_alerts",
                    {},
                    "verify alert no longer surfaces",
                ),
            ],
            notes="Would update alerts.is_dismissed+is_read; no other side effects.",
        )

    alert.is_dismissed = True
    alert.is_read = True
    db.commit()
    return {
        "status": "ok",
        "alert_id": alert_id,
        "is_dismissed": True,
        "is_read": True,
        "next_actions": build_next_actions(
            next_action(
                "list_alerts",
                {},
                "confirm alert dismissed",
            ),
        ),
    }


@router.delete("/alerts/{alert_id}")
async def delete_alert(
    alert_id: int,
    current_user: dict = Depends(require_role("operator")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE)),
    db: Session = Depends(get_db),
):
    """Delete only an alert owned by the current operator or administrator."""
    deleted = db.query(Alert).filter(
        Alert.id == alert_id,
        Alert.user_id == current_user["id"],
    ).delete(synchronize_session=False)
    if not deleted:
        raise OdinError(ErrorCode.alert_not_found, f"Alert {alert_id} not found", status=404)
    db.commit()
    return {"status": "ok", "alert_id": alert_id}


# ============== Alert Preferences ==============

def _saved_preferences(db, uid):
    # Read the stored spelling as text so legacy rows can be displayed and updated
    # by id. Match the dispatcher's choice when both spellings already exist.
    stored = cast(AlertPreference.alert_type, String)
    rows = db.query(AlertPreference.id, AlertPreference.user_id, func.lower(stored).label("alert_type"),
                    AlertPreference.in_app, AlertPreference.browser_push, AlertPreference.email,
                    AlertPreference.threshold_value).filter(AlertPreference.user_id == uid).order_by(
                        (stored == func.lower(stored)).desc(), AlertPreference.id.desc())
    by_type = {}
    for row in rows:
        by_type.setdefault(row.alert_type, row)
    return by_type


@router.get("/alert-preferences", response_model=List[AlertPreferenceResponse])
async def get_alert_preferences(
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Get current user's alert preferences."""
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")

    uid = current_user["id"]
    saved = _saved_preferences(db, uid)
    if not saved:
        from modules.notifications.alert_dispatcher import seed_alert_preferences
        seed_alert_preferences(db, uid)
        saved = _saved_preferences(db, uid)

    prefs = sorted(saved.values(), key=lambda row: row.id)
    for default_id, alert_type in ((-1, AlertType.PRINT_PAUSED), (-2, AlertType.PRINT_CANCELLED),
                                  (-3, AlertType.PRINTER_ERROR), (-4, AlertType.PRINTER_OFFLINE),
                                  (-5, AlertType.SYSTEM)):
        if alert_type not in saved:
            # Negative IDs identify response-only defaults; PUT upserts by alert type.
            prefs.append(AlertPreferenceResponse(
                id=default_id, user_id=current_user["id"], alert_type=alert_type,
                in_app=True, browser_push=alert_type != AlertType.SYSTEM, email=False, threshold_value=None,
            ))
    return prefs


@router.get("/alert-preferences/first-layer-support")
def get_first_layer_support(
    current_user: dict = Depends(require_role("viewer")),
    _scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE, AGENT_READ_SCOPE, "read:printers")),
    db: Session = Depends(get_db),
):
    from modules.printers.services import first_layer_support
    return first_layer_support(db, current_user)


@router.put("/alert-preferences")
async def update_alert_preferences(
    data: AlertPreferencesUpdate,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Bulk update alert preferences for the current user."""
    if not current_user:
        raise HTTPException(status_code=401, detail="Not authenticated")

    uid = current_user["id"]
    saved = _saved_preferences(db, uid)
    for pref_data in data.preferences:
        kind = pref_data.alert_type
        values = pref_data.model_dump(exclude={"alert_type"})
        if kind in saved:
            db.query(AlertPreference).filter(AlertPreference.id == saved[kind].id).update(values)
        else:
            pref = AlertPreference(user_id=uid, alert_type=kind, **values)
            db.add(pref)
            db.flush()
            saved[kind] = pref

    db.commit()
    return {"status": "ok", "message": "Preferences updated"}


# ============== SMTP Config (Superadmin Only) ==============
# One mail transport and one reset-link URL serve every organization, so only
# the install's superadmin may read or change them (an org-scoped admin could
# otherwise redirect every tenant's password-reset mail).

@router.get("/smtp-config", response_model_exclude_unset=True)
async def get_smtp_config(
    current_user: dict = Depends(require_superadmin()),
    db: Session = Depends(get_db)
) -> SmtpConfigResponse:
    """Get SMTP configuration (superadmin only, password masked)."""
    from core.application_url import configured_base_url
    config = db.query(SystemConfig).filter(SystemConfig.key == "smtp_config").first()
    base_url = configured_base_url(db)
    smtp = config.value if config else {}
    microsoft = smtp.get("auth") == "microsoft365"
    response = SmtpConfigResponse(
        enabled=smtp.get("enabled", False),
        host=smtp.get("host", ""),
        port=smtp.get("port", 587),
        username=smtp.get("username", ""),
        auth=smtp.get("auth", "password"),
        tenant_id=smtp.get("tenant_id", ""),
        client_id=smtp.get("client_id", ""),
        client_secret_set=bool(smtp.get("client_secret")),
        password_set=bool(smtp.get("password")),
        from_address=smtp.get("from_address", ""),
        use_tls=smtp_uses_tls(smtp),
        encryption=smtp_encryption(smtp),
        verify_certificate=verify_mail_certificate(smtp) if config else True,
        ca_certificate="" if microsoft else smtp.get("ca_certificate", ""),
        base_url=base_url,
    )
    # Send effective values to older clients and flag choices the form can infer.
    if "encryption" in smtp:
        response.encryption_stored = True
    if response.encryption == "implicit" and response.verify_certificate and "verify_certificate" not in smtp:
        response.verify_certificate_inferred = True
    return response


# Email notifications are a Pro feature (license_manager.TIERS "email_notifications"):
# saving SMTP settings and sending a test needs Pro; reading them stays available.
@router.put("/smtp-config", dependencies=[Depends(require_interactive_session()), Depends(feature_gate("email_notifications"))])
async def update_smtp_config(
    data: SmtpConfigBase,
    current_user: dict = Depends(require_superadmin()),
    db: Session = Depends(get_db)
):
    """Update SMTP configuration (superadmin only, interactive session only)."""
    from core.application_url import validate_base_url
    config = db.query(SystemConfig).filter(SystemConfig.key == "smtp_config").first()
    if (config and config.value.get("auth", "password") != "password" and "auth" not in data.model_fields_set):
        # A client that does not know the method must not silently replace it.
        raise HTTPException(400, "Choose how ODIN signs in to the mail server.")
    previous = config.value if config else {}
    settings = data.model_dump()
    if config and previous.get("auth", "password") == data.auth == "password":
        # An older client must preserve even the absence of a setting.
        for field in ("encryption", "verify_certificate", "ca_certificate"):
            if field not in data.model_fields_set:
                if field in previous:
                    settings[field] = previous[field]
                else:
                    settings.pop(field)
    elif "encryption" not in data.model_fields_set:
        settings.pop("encryption")  # Infer from the port for clients without a selector.
    settings["use_tls"] = smtp_uses_tls(settings)
    try:
        smtp_data = prepare_config(settings, previous)
    except MailError as exc:
        raise HTTPException(400, str(exc)) from None
    base_url = smtp_data.pop("base_url", None)
    if base_url is not None:
        base_url = base_url.strip()
        if base_url:
            try:
                base_url = validate_base_url(base_url)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="Application URL must be an https URL such as https://odin.example.com "
                           "(http only for localhost or a private-network address; no credentials, "
                           "query or fragment).",
                ) from None
        stored = db.query(SystemConfig).filter(SystemConfig.key == "base_url").first()
        if stored:
            stored.value = base_url
        else:
            db.add(SystemConfig(key="base_url", value=base_url))

    if config:
        config.value = smtp_data
    else:
        db.add(SystemConfig(key="smtp_config", value=smtp_data))

    log_audit(db, "smtp_config_updated", "system", details={
        "auth": smtp_data["auth"], "enabled": smtp_data["enabled"], "host": smtp_data["host"],
        "verify_certificate": verify_mail_certificate(smtp_data),
        "ca_certificate_set": bool(smtp_data.get("ca_certificate")),
        "base_url_changed": base_url is not None,
    })
    db.commit()
    return {"status": "ok", "message": "SMTP configuration updated"}


@router.post("/alerts/test-email", dependencies=[Depends(feature_gate("email_notifications"))])
async def send_test_email(
    current_user: dict = Depends(require_role("admin")),
    db: Session = Depends(get_db)
):
    """Send a test email to the current user (admin only)."""
    from email.mime.text import MIMEText
    from starlette.concurrency import run_in_threadpool
    from modules.notifications.alert_dispatcher import _get_smtp_config

    smtp = _get_smtp_config(db)
    if not smtp:
        raise HTTPException(status_code=400, detail="SMTP not configured or not enabled")
    if not current_user.get("email"):
        raise HTTPException(status_code=400, detail="Your account has no email address")

    from core.branding_name import email_brand_name
    brand_name = email_brand_name(db)
    message = MIMEText("This is a test notification. If you received this, SMTP is configured correctly.")
    message["Subject"] = f"Test Alert — {brand_name}"
    message["From"] = smtp.get("from_address") or smtp.get("username")
    message["To"] = current_user["email"]
    db.close()  # Do not hold a connection while the mail server answers.
    try:
        await run_in_threadpool(deliver_test, smtp, message)
    except MailError as exc:
        raise HTTPException(502, str(exc)) from None
    except Exception:
        raise HTTPException(502, "The mail server did not confirm the test email.") from None
    return {"status": "ok", "message": f"The mail server accepted the test email for {current_user['email']}."}
