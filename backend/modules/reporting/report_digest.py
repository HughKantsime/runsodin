"""Quiet-hours digest implementation moved from report_runner for its line budget."""
import json
import logging
from sqlalchemy import text
from modules.notifications.services import digest_queue

log = logging.getLogger('odin.report_runner')


def get_smtp_config(session):
    from modules.reporting import report_runner
    return report_runner.get_smtp_config(session)


def send_report_email(*args, **kwargs):
    from modules.reporting import report_runner
    return report_runner.send_report_email(*args, **kwargs)


def email_is_licensed():
    from modules.reporting import report_runner
    return report_runner.email_is_licensed()


def _digest_scope_key(org_id):
    return "system" if org_id is None else f"org:{int(org_id)}"


def _write_status(session, statement, params):
    # This is the Alerts page's history. A status-log failure must not gate delivery.
    try:
        session.execute(statement, params)
        session.commit()
    except Exception as exc:
        session.rollback()
        log.error("Could not record quiet-hours digest status (%s)", type(exc).__name__)


def _update_digest_status(session, user_id, window_end, status, org_id=None, *, sent_at=None):
    _write_status(session, text(
        "INSERT INTO quiet_hours_digest_sends(user_id,org_id,scope_key,window_ended_at,sent_at,delivery_status) "
        "VALUES(:uid,:org,:scope,:stamp,:sent,:status) ON CONFLICT(user_id,scope_key,window_ended_at) "
        "DO UPDATE SET sent_at=excluded.sent_at,delivery_status=excluded.delivery_status"
    ), {"uid": user_id, "org": org_id, "scope": _digest_scope_key(org_id),
        "sent": (sent_at or digest_queue.utc_now()).isoformat(), "stamp": window_end.isoformat(), "status": status[:120]})


def _update_org_digest_status(session, org_id, window_end, status, scope_key=None, *, sent_at=None):
    _write_status(session, text(
        "INSERT INTO quiet_hours_org_digest_sends(org_id,scope_key,window_ended_at,sent_at,delivery_status) "
        "VALUES(:org,:scope,:stamp,:sent,:status) ON CONFLICT(scope_key,window_ended_at) "
        "DO UPDATE SET sent_at=excluded.sent_at,delivery_status=excluded.delivery_status"
    ), {"org": org_id, "scope": scope_key or _digest_scope_key(org_id),
        "sent": (sent_at or digest_queue.utc_now()).isoformat(), "stamp": window_end.isoformat(), "status": status})


def _deliver_digest_email(session, smtp_config, user_id, alerts, sent_at):
    """Send a digest email to one user via the existing SMTP plumbing."""
    user_row = session.execute(text(
        "SELECT email FROM users WHERE id = :id"
    ), {"id": user_id}).fetchone()
    if not user_row or not user_row[0]:
        return False

    from core.branding_name import email_brand_name
    from modules.notifications.quiet_hours import format_digest_html

    brand_name = email_brand_name(session)
    html = format_digest_html(alerts, app_name=brand_name)
    subject = (
        f"{brand_name} Quiet Hours Digest — {len(alerts)} alert"
        f"{'s' if len(alerts) != 1 else ''} "
        f"(sent {sent_at.strftime('%Y-%m-%d %H:%M UTC')})"
    )
    return send_report_email(smtp_config, user_row[0], subject, html)


def _deliver_digest_push(session, user_id, alerts, sent_at):
    """Fire a single push notification summarizing the digest to a user's
    subscribed devices. Reuses the existing `send_push_notification` path
    so VAPID / subscription bookkeeping stays centralized."""
    try:
        from modules.notifications.channels import send_push_notification
    except Exception as e:
        log.error(f"Cannot import send_push_notification: {e}")
        return False
    try:
        return send_push_notification(
            user_id=user_id,
            alert_type="quiet_hours_digest",
            title=f"{len(alerts)} alert{'s' if len(alerts) != 1 else ''} during quiet hours",
            message=(
                f"Digest sent {sent_at.strftime('%H:%M UTC')} — "
                "tap to review in ODIN."
            ),
        ) is True
    except Exception as e:
        log.error(f"Digest push failed for user {user_id}: {e}")
        return False


def _digest_webhook_text(alerts: list, org_name: str, sent_at):
    count = len(alerts)
    title = f"O.D.I.N. quiet hours digest: {count} alert{'s' if count != 1 else ''}"
    if org_name:
        title += f" ({org_name})"
    lines = [f"Digest sent {sent_at.strftime('%Y-%m-%d %H:%M UTC')}"]
    for alert in alerts[:50]:
        lines.append(f"- [{alert.get('severity') or 'info'}] {alert.get('title') or ''}")
    if count > 50:
        lines.append(f"...and {count - 50} more")
    return title, "\n".join(lines)


def _deliver_digest_webhook(url: str, wtype: str, alerts: list, org_name: str, window_end, *, sent_at=None,
                            installation=False, allow_hook_private=False):
    """POST an aggregated digest in the webhook type's payload shape.

    Returns True only when the receiver accepted it (HTTP 2xx). User-supplied
    URLs go through safe_post (R8 DNS-pin SSRF defense).
    """
    try:
        from modules.notifications.channels import post_typed_webhook
    except Exception as e:
        log.error(f"Cannot import post_typed_webhook: {e}")
        return False

    if (wtype or "").strip().lower() == "gotify" and not installation:
        return False
    sent_at = sent_at or digest_queue.utc_now()
    summary = {
        "event": "quiet_hours_digest",
        "org": org_name,
        "window_ended_at": window_end.isoformat(),
        "sent_at": sent_at.isoformat(),
        "alert_count": len(alerts),
        "alerts": [
            {
                "alert_type": a.get("alert_type"),
                "severity": a.get("severity"),
                "title": a.get("title"),
                "created_at": str(a.get("created_at") or ""),
                **{key: a[key] for key in ("printer_ids", "printer_count") if key in a},
            }
            for a in alerts[:50]  # cap payload size
        ],
        "truncated": len(alerts) > 50,
    }
    severities = {a.get("severity") for a in alerts}
    severity = next((level for level in ("critical", "error", "warning") if level in severities), "info")
    title, message = _digest_webhook_text(alerts, org_name, sent_at)
    return post_typed_webhook(url, wtype, event="quiet_hours_digest", title=title, message=message,
                              severity=severity, generic_body=summary, allow_hook_private=allow_hook_private)


def _org_webhook_settings(session, org_id):
    """(url, type, name) of an org's settings webhook, URL decrypted; None when unset."""
    row = session.execute(text("SELECT name, settings_json FROM groups WHERE id=:id"), {"id": org_id}).fetchone()
    if not row or not row[1]:
        return None
    try:
        settings = json.loads(row[1]) if isinstance(row[1], str) else row[1]
    except ValueError:
        return None
    from modules.notifications.quiet_hours import _decrypt_org_webhook_url
    url = _decrypt_org_webhook_url(settings.get("webhook_url")) if isinstance(settings, dict) else None
    return (url, settings.get("webhook_type", "generic"), row[0]) if url else None


