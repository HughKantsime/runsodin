"""Pre-2.11 window selection and unique delivery claims. Remove in 2.13.0."""
import json
import logging

from sqlalchemy import text

from core.db_compat import as_utc_datetime
from modules.notifications.services import digest_queue
from modules.reporting import report_runner as runner
from modules.reporting.report_digest import _digest_scope_key, _org_webhook_settings

log = logging.getLogger("odin.report_runner")


def legacy_quiet(session, org_id):
    config = digest_queue.legacy_config(session, org_id)
    return config is None or digest_queue.is_quiet(config)


def _claim_digest_send(session, user_id: int, org_id, window_ended_at) -> bool:
    """Claim before delivery; historical claims block all scopes conservatively."""
    window = window_ended_at.isoformat()
    try:
        legacy = session.execute(text(
            "SELECT 1 FROM quiet_hours_digest_sends WHERE user_id=:uid "
            "AND window_ended_at=:window AND scope_key='legacy'"
        ), {"uid": user_id, "window": window}).first()
        if legacy:
            return False
        session.execute(text(
            "INSERT INTO quiet_hours_digest_sends "
            "(user_id,org_id,scope_key,window_ended_at,delivery_status) "
            "VALUES (:uid,:org,:scope,:window,'pending')"
        ), {"uid": user_id, "org": org_id, "scope": _digest_scope_key(org_id), "window": window})
        session.commit()
        return True
    except Exception:
        session.rollback()
        return False


def _claim_org_webhook_send(session, org_id, window_ended_at, scope_key=None):
    window = window_ended_at.isoformat()
    scope_key = scope_key or _digest_scope_key(org_id)
    try:
        legacy = session.execute(text(
            "SELECT 1 FROM quiet_hours_org_digest_sends WHERE scope_key LIKE 'legacy:%' "
            "AND window_ended_at=:window AND (org_id=:org OR (org_id IS NULL AND CAST(:org AS INTEGER) IS NULL))"
        ), {"window": window, "org": org_id}).first()
        if legacy:
            return False
        session.execute(text(
            "INSERT INTO quiet_hours_org_digest_sends(org_id,scope_key,window_ended_at,delivery_status) "
            "VALUES (:org,:scope,:window,'pending')"
        ), {"org": org_id, "scope": scope_key, "window": window})
        session.commit()
        return True
    except Exception:
        session.rollback()
        return False


def _deliver_webhook_digests(session, org_id, window_end, entries):
    """Route each suppressed alert to the webhook(s) it would have reached in real
    time: its owning org's settings webhook, or the global webhooks for unscoped
    alerts. One claimed digest per destination per window; rows marked once."""
    from modules.notifications.channels import mark_deferred
    from modules.notifications.services import allows_webhook_scope
    by_owner = {}
    private_rows = []
    for entry in entries:
        if not allows_webhook_scope(entry.get("alert_type"), entry.get("org_id")):
            private_rows.append(entry["id"])
            continue
        by_owner.setdefault(entry.get("org_id"), []).append(entry)
    if private_rows:
        mark_deferred(session, private_rows, "failed", "webhook:private_event")
        session.commit()
    for owner, items in sorted(by_owner.items(), key=lambda kv: (kv[0] is not None, kv[0] or 0)):
        if legacy_quiet(session, org_id):
            return False
        if owner is None:
            outcome = _deliver_global_webhook_digests(session, items, window_end)
            if outcome is None:
                return False
        else:
            destination = _org_webhook_settings(session, owner)
            outcome = None
            if destination and _claim_org_webhook_send(session, owner, window_end):
                sent_at = digest_queue.utc_now()
                ok = runner._deliver_digest_webhook(destination[0], destination[1], runner._external_digest_rows(session, items),
                                                    destination[2], window_end, sent_at=sent_at)
                runner._update_org_digest_status(session, owner, window_end, "sent" if ok else "failed:webhook",
                                                 sent_at=sent_at)
                outcome = {id(item): ok for item in items}
            elif not destination:
                outcome = {id(item): None for item in items}
        if outcome:
            for item in items:
                result = outcome.get(id(item), "claimed_elsewhere")
                if result == "claimed_elsewhere":
                    continue
                if result is True:
                    mark_deferred(session, [item["id"]], "sent")
                else:
                    mark_deferred(session, [item["id"]], "failed",
                                  "webhook:no_destination" if result is None else "webhook:not_delivered")
            session.commit()
    return True


def _deliver_global_webhook_digests(session, alerts: list, window_end):
    """Digest system-scope alerts to the global webhook channels (webhooks table).

    System-wide quiet hours suppress these channels in real time, so each
    enabled webhook receives one digest of the suppressed alerts it selects,
    claimed per (webhook, window) so a poll never re-sends it.

    Returns {id(alert): True | False | None | "claimed_elsewhere"} (None = no
    selecting destination).
    """
    from core.license_manager import get_license
    outcome = {id(a): None for a in alerts}
    if not get_license().has_feature("webhooks"):
        return outcome
    from modules.notifications.services import allow_private_alert_channel
    from modules.notifications.channels import selects_event
    import core.crypto as crypto
    hooks = session.execute(text(
        "SELECT id, url, webhook_type, alert_types FROM webhooks WHERE is_enabled IS TRUE ORDER BY id"
    )).fetchall()
    for hook_id, raw_url, wtype, alert_types in hooks:
        selected = [a for a in alerts if selects_event(alert_types, a.get("alert_type"))]
        if not selected:
            continue
        if legacy_quiet(session, None):
            return None
        scope = f"webhook:{int(hook_id)}"
        if not _claim_org_webhook_send(session, None, window_end, scope_key=scope):
            for a in selected:
                outcome[id(a)] = "claimed_elsewhere"
            continue
        try:
            url = crypto.decrypt(raw_url)
        except Exception:
            url = raw_url
        sent_at = digest_queue.utc_now()
        ok = runner._deliver_digest_webhook(url, wtype, runner._external_digest_rows(session, selected), "system",
                                            window_end, sent_at=sent_at, installation=True,
                                            allow_hook_private=allow_private_alert_channel(session, wtype))
        runner._update_org_digest_status(session, None, window_end, "sent" if ok else "failed:webhook",
                                         scope_key=scope, sent_at=sent_at)
        for a in selected:
            previous = outcome[id(a)]
            if previous == "claimed_elsewhere":
                continue
            outcome[id(a)] = ok if previous is None else (previous and ok)
    return outcome


def process_legacy_window(session, org_id, window_start, window_end, cutover, smtp_config):
    """Base runner selection, limited to the pre-cutover part of this window."""
    from modules.notifications.quiet_hours import get_suppressed_alerts_for_window, group_suppressed_by_user
    from modules.notifications.channels import governed_by, mark_deferred, pending_for_window

    scope = _digest_scope_key(org_id)
    selection_end = min(window_end, cutover)
    inbox_start = window_start
    if org_id is None:
        # The released settings route inserts this key on first save and updates
        # only its value thereafter. Earlier inbox alerts were delivered live.
        saved = session.scalar(text("SELECT updated_at FROM system_config WHERE key='quiet_hours_enabled'"))
        if saved and window_start < as_utc_datetime(saved) <= cutover:
            inbox_start = as_utc_datetime(saved)
    alerts = get_suppressed_alerts_for_window(inbox_start, selection_end, org_id=org_id, conn=session.connection())
    deferred = pending_for_window(session, scope, window_start, selection_end)
    webhook_rows = pending_for_window(session, scope, window_start, selection_end, channels=("webhook",))
    # Per-user fan-out (email + push)
    # Codex pass 4 (2026-04-14): claim BEFORE delivery to prevent duplicate
    # sends. Two workers can both pass a check-then-act guard and both
    # deliver before either records the send. Atomic claim closes that.
    by_user = group_suppressed_by_user(alerts)
    deferred_by_user = {}
    for row in deferred:
        deferred_by_user.setdefault(int(row["user_id"]), []).append(row)
        by_user.setdefault(int(row["user_id"]), [])
    for user_id, user_alerts in by_user.items():
        active = session.execute(text(
            "SELECT g.settings_json FROM users u LEFT JOIN groups g ON g.id=u.group_id "
            "WHERE u.id=:id AND u.is_active IS TRUE"
        ), {"id": user_id}).first()
        org_settings = active[0] if active else None
        if isinstance(org_settings, str):
            try:
                org_settings = json.loads(org_settings)
            except ValueError:
                org_settings = None
        if (isinstance(org_settings, dict) and org_settings.get("quiet_hours_enabled")
                and org_settings.get("quiet_hours_digest_enabled") is False):
            continue
        if legacy_quiet(session, org_id):
            return False
        if not _claim_digest_send(session, user_id, org_id, window_end):
            continue  # another worker won the race; they own delivery

        from core.recipient_policy import resolve_alert_scope, resolve_deferred_scope
        authorized = []
        authorized_deferred = []
        if active:
            for alert in deferred_by_user.get(user_id, []):
                try:
                    eligible, owner = resolve_deferred_scope(session, alert)
                except ValueError:
                    continue
                # The row's owning org was recorded at suppression time.
                if user_id in eligible and owner == alert.get("org_id"):
                    authorized_deferred.append(alert)
            for alert in user_alerts:
                try:
                    eligible, owner = resolve_alert_scope(session, printer_id=alert.get("printer_id"),
                        job_id=alert.get("job_id"), spool_id=alert.get("spool_id"))
                except ValueError:
                    continue
                # Governed by this digest's quiet hours: the owning org's own, or
                # the system's for unscoped alerts and orgs without their own.
                if user_id in eligible and governed_by(owner, org_id, session):
                    authorized.append(alert)
        preferences = session.execute(text(
            "SELECT alert_type,email,browser_push FROM alert_preferences WHERE user_id=:id"
        ), {"id": user_id}).mappings().all()
        prefs = {row["alert_type"]: row for row in preferences}
        email_alerts = [a for a in authorized if prefs.get(a.get("alert_type"),{}).get("email")]
        push_alerts = [a for a in authorized if prefs.get(a.get("alert_type"),{}).get("browser_push")]
        # Deferred rows already name their channel (the preference at suppression time).
        email_alerts += [a for a in authorized_deferred if a["channel"] == "email"]
        push_alerts += [a for a in authorized_deferred if a["channel"] == "push"]
        email_on,push_on = bool(email_alerts),bool(push_alerts)
        sent_at = digest_queue.utc_now()
        email_ok = push_ok = None
        email_unlicensed = email_on and not runner.email_is_licensed()
        if email_unlicensed:
            email_on = False  # digest email needs email_notifications (Pro), like alert email

        # Delivery is best-effort post-claim. A failure here logs ERROR
        # but does NOT undo the claim — undoing would re-open the
        # duplicate-send window on the next poll. Operators see the
        # error in logs and can re-trigger manually if needed.
        # v1.8.8: also record per-delivery status in the row so the
        # Alerts page can surface "delivered / failed" without
        # scraping logs.
        delivery_ok = bool(email_on or push_on) and not email_unlicensed
        failure_reasons: list[str] = ["email:unlicensed"] if email_unlicensed else ([] if delivery_ok else ["no_enabled_channel"])
        if email_on and not smtp_config:
            delivery_ok = False
            failure_reasons.append("email:unconfigured")
        if email_on and smtp_config:
            try:
                email_ok = runner._deliver_digest_email(session, smtp_config, user_id, email_alerts, sent_at) is True
                if not email_ok:
                    delivery_ok = False
                    failure_reasons.append("email:rejected")
            except Exception as e:
                log.error(f"Digest email failed for user {user_id}: {e}")
                delivery_ok = False
                failure_reasons.append(f"email:{type(e).__name__}")
        if push_on:
            try:
                push_ok = runner._deliver_digest_push(session, user_id, push_alerts, sent_at) is True
                if not push_ok:
                    delivery_ok = False
                    failure_reasons.append("push:rejected")
            except Exception as e:
                log.error(f"Digest push failed for user {user_id}: {e}")
                delivery_ok = False
                failure_reasons.append(f"push:{type(e).__name__}")
        status = "sent" if delivery_ok else f"failed:{','.join(failure_reasons)}"
        runner._update_digest_status(session, user_id, window_end, status, org_id=org_id, sent_at=sent_at)
        # Record each deferred row's outcome; this claim owns them, so a later
        # poll never re-sends them.
        try:
            outcome = {"email": email_ok, "push": push_ok}
            authorized_ids = {a["id"] for a in authorized_deferred}
            for row in deferred_by_user.get(user_id, []):
                if row["id"] not in authorized_ids:
                    mark_deferred(session, [row["id"]], "failed", "recipient_not_authorized")
                elif outcome[row["channel"]] is True:
                    mark_deferred(session, [row["id"]], "sent")
                else:
                    mark_deferred(session, [row["id"]], "failed", f"{row['channel']}:not_delivered")
            session.commit()
        except Exception as e:
            session.rollback()
            log.error(f"Deferred delivery outcome update failed for user {user_id}: {type(e).__name__}")

    # Webhook digests: one entry per suppressed alert. With 032 present the
    # per-alert webhook rows are authoritative (they also cover alerts that
    # had no in-app recipient); otherwise in-app rows are deduplicated.
    try:
        if webhook_rows and not _deliver_webhook_digests(session, org_id, window_end, webhook_rows):
            return False
    except Exception as e:
        session.rollback()
        log.error(f"Webhook digest failed: {type(e).__name__}")

    return True
