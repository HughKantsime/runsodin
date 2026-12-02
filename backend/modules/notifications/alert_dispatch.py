"""
Alert dispatch and low-spool / bed-cooled monitoring.

Provides dispatch_alert(), check_low_spool(), _start_bed_cooled_monitor().
Central alert creation for all notification channels.
"""

from core.base import AlertType, AlertSeverity

import json
import logging
import math
import threading
from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.orm import Session
from core.alert_preferences import preferences_for
from modules.notifications.alert_policy import active_resource_duplicate, uses_external_send_claim
from modules.notifications.send_claims import claim_recipients
from modules.notifications.models import AlertPreference, stored_classification_matches

# Resolved at use time: never a stale engine bound at import.
from core.db import live_engine as engine
from core.db_compat import sql
from core.event_bus import get_event_bus
from core.interfaces.event_bus import Event

log = logging.getLogger("printer_events")

# Per-printer bed-cooled monitor cancel flags
_bed_cooled_monitors = {}  # printer_id -> threading.Event (cancel flag)


def _claim_spool_crossing(conn, key):
    result = conn.execute(text("INSERT INTO system_config(key,value) VALUES(:key,'true') "
                               "ON CONFLICT(key) DO NOTHING"), {"key": key})
    return result.rowcount == 1


def dispatch_alert(
    alert_type: str,
    severity: str,
    title: str,
    message: str = "",
    printer_id: int = None,
    job_id: int = None,
    spool_id: int = None,
    metadata: dict = None,
    *, target_users: Optional[set[int]] = None, webhook: bool = True, crossing_key: Optional[str] = None,
):
    """
    Create alert records and deliver to all notification channels.

    Uses short SQL transactions and shared policies in monitor daemons.
    Handles deduplication, in-app alerts, webhooks, push, and email.
    Respects quiet hours for external channels.
    """
    alert_type = AlertType(alert_type).value
    severity = AlertSeverity({"success": "info", "error": "critical"}.get(severity, severity)).value

    # Track per-user channel preferences for external delivery after commit
    _push_users = []  # user_ids with browser_push enabled
    _email_users = []  # user_ids with email enabled

    pending_claims = {}
    try:
        with engine.begin() as conn:
            from modules.notifications.recipient_policy import resolve_alert_scope
            eligible_users, resource_org_id = resolve_alert_scope(
                conn, printer_id=printer_id, job_id=job_id, spool_id=spool_id)
            from core.alert_preferences import seed_attention_preferences
            from modules.notifications.alert_copy import humanize
            seed_attention_preferences(conn)
            title, message, metadata = humanize(conn, alert_type, title, message, printer_id, job_id, metadata)
            from modules.notifications.quiet_hours import should_suppress_notification, critical_bypasses_quiet_hours
            try:
                # A PostgreSQL setting read can abort its transaction. Roll back only that read.
                with conn.begin_nested():
                    suppress = should_suppress_notification(org_id=resource_org_id, db=conn, raise_on_error=True)
                    if suppress and critical_bypasses_quiet_hours(severity, resource_org_id, conn):
                        suppress = False
                        metadata = {**(metadata or {}), "quiet_hours_bypassed": True}
            except Exception as exc:
                log.warning("Quiet hours lookup failed (%s); delivering alert", type(exc).__name__)
                suppress = False
            if target_users is not None:
                eligible_users &= target_users
                if not eligible_users:
                    return
                # Serialize competing post-commit checks for the same spool.
                locked = conn.execute(text("UPDATE spools SET id=id WHERE id=:id "
                                           "AND (status IS NULL OR status <> 'archived') RETURNING economic_birth_nonce"),
                                      {"id": spool_id}).first()
                if not locked:
                    return
                if crossing_key:
                    if not crossing_key.startswith(f"spool-low:{spool_id}:{locked[0] or 'legacy'}:"):
                        return
                    webhook = webhook and _claim_spool_crossing(conn, crossing_key + ":shared")
                    if not _claim_spool_crossing(conn, crossing_key):
                        if not webhook:
                            return
                        eligible_users = set()  # Only the shared destination crossed this time.
            # Get all users with preferences for this alert type
            pref_rows = preferences_for(conn, alert_type)
            default_in_app = not pref_rows or target_users is not None
            pref_rows = [r for r in pref_rows if r.user_id in eligible_users]
            # Deduplicate per user before selecting ANY external recipients.
            configured = {r.user_id for r in pref_rows}
            candidates = eligible_users if default_in_app else configured
            deduped = {uid for uid in candidates if active_resource_duplicate(
                conn, uid, alert_type, printer_id, spool_id, message)}
            if candidates and deduped == candidates and not (crossing_key and webhook):
                return
            pref_rows = [r for r in pref_rows if r.user_id not in deduped]
            in_app_users = [r.user_id for r in pref_rows if r.in_app]
            _push_users = [r.user_id for r in pref_rows if r.browser_push]
            _email_users = [r.user_id for r in pref_rows if r.email]

            if default_in_app:
                in_app_users.extend(sorted(candidates - configured - deduped))

            # Check for duplicate (same type, resources, title and message in last 5 minutes)
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
            dup = conn.execute(text(f"""
                SELECT id FROM alerts
                WHERE LOWER(CAST(alert_type AS TEXT)) = :atype
                  AND (printer_id = :pid OR (printer_id IS NULL AND :pid IS NULL))
                  AND (job_id = :jid OR (job_id IS NULL AND :jid IS NULL))
                  AND (spool_id = :sid OR (spool_id IS NULL AND :sid IS NULL))
                  AND title = :title AND (message = :message OR (message IS NULL AND :message IS NULL))
                  AND created_at > {sql.now_offset('-5 minutes')}
                LIMIT 1
            """), {"atype": alert_type.lower(), "pid": printer_id, "jid": job_id, "sid": spool_id, "title": title, "message": message}).fetchone()

            # Resource-keyed types use active_resource_duplicate above instead.
            keyed = (alert_type == "spool_low" and spool_id is not None) or (
                alert_type == "printer_error" and printer_id is not None)
            shared_duplicate = bool(dup) and not keyed
            use_claims = not suppress and uses_external_send_claim(alert_type, crossing_key)
            if shared_duplicate:
                # The global in-app lookup also gates shared channels. Another user's
                # row cannot tell us whether an external-only recipient got this channel.
                if not use_claims:
                    return
                _email_users = [uid for uid in _email_users if uid not in in_app_users]
                _push_users = [uid for uid in _push_users if uid not in in_app_users]
                if not (_email_users or _push_users):
                    return
                in_app_users = []
                webhook = False
            claims = {}
            if use_claims:
                claims = claim_recipients(conn, in_app_users, _email_users, _push_users,
                                          alert_type=alert_type, org_id=resource_org_id, printer_id=printer_id,
                                          job_id=job_id, spool_id=spool_id, title=title, message=message)
            if shared_duplicate and not (_email_users or _push_users):
                return

            # Create in-app alert for each user
            metadata_json = json.dumps(metadata) if metadata else None

            for user_id in in_app_users:
                # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
                conn.execute(text(f"""
                    INSERT INTO alerts (user_id, alert_type, severity, title, message,
                                        printer_id, job_id, spool_id, metadata_json,
                                        is_read, is_dismissed, created_at)
                    VALUES (:uid, :atype, :sev, :title, :msg, :pid, :jid, :sid, :meta, FALSE, FALSE, {sql.now()})
                """), {"uid": user_id, "atype": alert_type.lower(), "sev": severity.lower(),
                       "title": title, "msg": message, "pid": printer_id, "jid": job_id,
                       "sid": spool_id, "meta": metadata_json})

        pending_claims = claims
        log.debug(f"Dispatched alert '{title}' to {len(in_app_users)} users")

        # Publish alert event so WebSocket hub and mqtt_republish subscribers can react
        if not shared_duplicate:
            get_event_bus().publish(Event(
                event_type="notifications.alert_dispatched",
                source_module="notifications",
                data={
                    "alert_type": alert_type,
                    "severity": severity,
                    "title": title,
                    "message": message,
                    "printer_id": printer_id,
                    "job_id": job_id,
                    "spool_id": spool_id,
                    "count": len(in_app_users),
                    "_ws_user_ids": in_app_users,
                    **({"_skip_mqtt": True} if crossing_key and not webhook else {}),
                },
            ))

        # --- External channel delivery (webhooks, push, email) ---
        if suppress:
            log.info("Push skip reason=quiet_hours alert_type=%s", alert_type)
            # Quiet hours: record what was suppressed so the digest of the scope
            # that caused it delivers it once: external channels of recipients
            # without an in-app row, and one webhook row per alert.
            deferred = {}
            for uid in _email_users:
                if uid not in in_app_users:
                    deferred.setdefault(uid, set()).add("email")
            for uid in _push_users:
                if uid not in in_app_users:
                    deferred.setdefault(uid, set()).add("push")
            try:
                from modules.notifications.deferred_deliveries import record_suppressed, webhook_destination_exists
                from modules.notifications.quiet_hours import governing_scope
                with engine.begin() as conn:
                    record_suppressed(conn, org_id=resource_org_id, scope=governing_scope(resource_org_id, conn),
                                      recipients=deferred,
                                      webhook=webhook and webhook_destination_exists(conn, resource_org_id, alert_type),
                                      alert_type=alert_type, severity=severity, title=title, message=message,
                                      printer_id=printer_id, job_id=job_id, spool_id=spool_id)
            except Exception as e:
                log.error(f"Failed to defer quiet-hours deliveries: {type(e).__name__}")

        if not suppress:
            # Native push shares the committed plan and recipient policy with API alerts.
            from modules.notifications.alert_dispatcher import StagedAlert
            from modules.notifications.alert_outbox import deliver_mobile
            plan = StagedAlert(len(in_app_users), False, AlertType(alert_type), AlertSeverity(severity),
                               title, message, printer_id, job_id, spool_id, resource_org_id,
                               False, tuple(_push_users), tuple(_email_users), tuple(in_app_users))
            # Session keys its connections by the concrete Engine. The live
            # proxy misses that key on every query, opening another connection
            # while the recipient cursor still holds a SQLite read lock.
            from core.db import concrete_engine
            with Session(bind=concrete_engine(engine)) as mobile_db:
                deliver_mobile(mobile_db, plan)
            # Webhooks (system-wide, not per-user)
            try:
                from modules.notifications.channels import send_webhook
                if webhook and resource_org_id is None:
                    send_webhook(alert_type, title, message, severity,
                                 printer_id=printer_id, job_id=job_id)
                elif webhook:
                    from core.registry import registry
                    from modules.notifications.alert_dispatcher import _send_org_webhook
                    provider = registry.get_provider("OrgSettingsProvider")
                    if provider:
                        with engine.connect() as connection:
                            org_settings = provider.get_org_settings(connection, resource_org_id)
                        if org_settings.get("webhook_url"):
                            from core.controlled_events import external_copy
                            external_title, external_message = external_copy(title, message, printer_id=printer_id, job_id=job_id)
                            _send_org_webhook(org_settings["webhook_url"],
                                org_settings.get("webhook_type", "generic"),
                                alert_type, external_title, external_message, severity)
            except Exception as e:
                log.debug(f"Webhook delivery failed: {e}")

            from modules.notifications.channels import send_email, send_push_notification
            for channel, users, send in (('push', _push_users, send_push_notification),
                                         ('email', _email_users, send_email)):
                for uid in users:
                    claim = pending_claims.pop((uid, channel), None)
                    options = {'immediate_claim': True} if claim and channel == 'push' else {}
                    try:
                        delivered = send(uid, alert_type, title, message,
                                         printer_id=printer_id, job_id=job_id, **options)
                    except Exception as exc:
                        log.debug("%s delivery failed for user %s (%s)", channel, uid, type(exc).__name__)
                        delivered = False
                    if delivered is False and claim:
                        claim.release(engine)

    except Exception as e:
        log.error(f"Failed to dispatch alert: {e}")
    finally:
        for claim in pending_claims.values():
            claim.release(engine)


def check_low_spool(spool_id, before, remaining):
    """Deliver each downward crossing to its recipients after the weight commits."""
    from modules.notifications.recipient_policy import resolve_alert_scope
    if remaining is None:
        return
    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT s.economic_birth_nonce, p.id, COALESCE(p.nickname,p.name), fs.slot_number, fl.brand, fl.name
            FROM spools s LEFT JOIN filament_slots fs ON fs.assigned_spool_id=s.id
            LEFT JOIN printers p ON p.id=COALESCE(fs.printer_id,s.location_printer_id)
            LEFT JOIN filament_library fl ON fl.id=s.filament_id
            WHERE s.id=:id ORDER BY p.id, fs.slot_number LIMIT 1
        """), {"id": spool_id}).first()
        if not row:
            return
        birth, printer, name, slot, brand, filament = row
        prefix = f"spool-low:{spool_id}:{birth or 'legacy'}:"
        # Any observed recovered balance rearms this spool, including the
        # first reading after replacement or an unknown balance on the shelf.
        keys = conn.execute(text("SELECT key FROM system_config WHERE key LIKE :pattern"),
                            {"pattern": prefix + "%"}).scalars()
        for key in keys.all():
            threshold = float(key[len(prefix):].removesuffix(":shared"))
            if remaining >= threshold + max(5, threshold * 0.05):
                conn.execute(text("DELETE FROM system_config WHERE key=:key"), {"key": key})
        if printer is None or (before is not None and remaining >= before):
            return
        eligible, _ = resolve_alert_scope(conn, printer_id=printer, spool_id=spool_id)
        thresholds = {uid: 100 for uid in eligible}
        for pref in preferences_for(conn, AlertType.SPOOL_LOW):
            if pref.user_id in eligible and pref.threshold_value is not None:
                thresholds[pref.user_id] = pref.threshold_value

    label = f"{brand} {filament}" if brand and filament else f"Spool #{spool_id}"
    location = f"{name} slot {slot}" if slot is not None else name
    groups = {}
    for uid, threshold in thresholds.items():
        if remaining < threshold and (before is None or before >= threshold):
            groups.setdefault(threshold, set()).add(uid)
    for threshold, users in groups.items():
        threshold_label = str(threshold).removesuffix(".0")
        dispatch_alert(AlertType.SPOOL_LOW, AlertSeverity.WARNING,
            f"Low Spool: {label} ({location})",
            f"{math.floor(remaining)} g remaining (threshold: {threshold_label} g)",
            printer_id=printer, spool_id=spool_id, target_users=users,
            webhook=threshold == min(thresholds.values()), crossing_key=prefix + str(float(threshold)),
            metadata={"remaining_g": remaining, "threshold_g": threshold, "slot": slot})


def _start_bed_cooled_monitor(printer_id: int, printer_name: str):
    """Start background thread to monitor bed temp after print completion.

    Checks every 30 seconds until bed temp drops below the configured
    threshold (default 40°C), then dispatches a bed_cooled alert.
    Times out after 2 hours.
    """
    # Cancel any existing monitor for this printer
    cancel = _bed_cooled_monitors.pop(printer_id, None)
    if cancel:
        cancel.set()

    stop_event = threading.Event()
    _bed_cooled_monitors[printer_id] = stop_event

    def _monitor():
        import time
        threshold = 40
        max_checks = 240  # 2 hours at 30s intervals

        # Read threshold from alert preferences if available
        try:
            with engine.connect() as conn:
                prefs = AlertPreference.__table__.c
                saved = conn.execute(select(prefs.threshold_value).where(
                    stored_classification_matches(prefs.alert_type, AlertType.BED_COOLED),
                    prefs.threshold_value.is_not(None),
                ).limit(1)).scalar_one_or_none()
                if saved:
                    threshold = float(saved)
        except Exception as e:
            log.debug(f"Failed to read bed_cooled threshold: {e}")

        for _ in range(max_checks):
            if stop_event.is_set():
                return
            time.sleep(30)
            if stop_event.is_set():
                return

            try:
                with engine.connect() as conn:
                    row = conn.execute(
                        text("SELECT bed_temp FROM printers WHERE id = :pid"), {"pid": printer_id}
                    ).mappings().fetchone()
                    if row and row['bed_temp'] is not None:
                        bed_temp = float(row['bed_temp'])
                        if bed_temp < threshold:
                            dispatch_alert(
                                alert_type=AlertType.BED_COOLED,
                                severity=AlertSeverity.INFO,
                                title=f"Bed Cooled: {printer_name}",
                                message=f"Bed temperature dropped to {bed_temp:.0f}°C — safe to remove print",
                                printer_id=printer_id,
                            )
                            _bed_cooled_monitors.pop(printer_id, None)
                            return
            except Exception as e:
                log.debug(f"Bed cooled check failed for printer {printer_id}: {e}")

        # Timeout - clean up
        _bed_cooled_monitors.pop(printer_id, None)
        log.debug(f"Bed cooled monitor timed out for printer {printer_id}")

    t = threading.Thread(target=_monitor, daemon=True, name=f"bed-cool-{printer_id}")
    t.start()
