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
import time
from dataclasses import replace
from datetime import datetime, timezone
from functools import partial
from typing import Optional

from sqlalchemy import JSON, bindparam, select, text
from sqlalchemy.orm import Session
from core.alert_preferences import preferences_for
from modules.notifications.deferred_deliveries import org_webhook_key
from modules.notifications import alert_policy
from modules.notifications.send_claims import claim_recipients, claim_webhooks, handoff_webhook, release_unhanded
from modules.notifications.models import AlertPreference, stored_classification_matches

# Resolved at use time: never a stale engine bound at import.
from core.db import concrete_engine, live_engine as engine
from core.db_compat import sql
from core import event_bus
from core.monitor_observations import cache_key
from core.printer_presence import ONLINE_SECONDS, bed_reading_key, heartbeat_time, is_online
from core.spool_weight_changes import spool_threshold
from core.system_config_values import read_config_mapping
from core.interfaces.event_bus import Event

log = logging.getLogger("printer_events")

# Per-printer bed-cooled monitor cancel flags
_bed_cooled_lock = threading.Lock()
_bed_cooled_monitors = {}  # printer_id -> threading.Event (cancel flag)


_ALERT_DISPATCHED = "notifications.alert_dispatched"


def get_event_bus():
    """The process bus with the two alert forwarders attached (B287).

    Monitors and the camera watcher have their own bus and no API startup, so the live-page and
    MQTT forwarders are attached here, at the only place this module publishes. subscribe() ignores
    a handler that is already present, so this is safe to repeat and adds nothing in the API process.
    It keeps the core getter's name because tests replace alert_dispatch.get_event_bus with
    publish-only recorders. Publish the alert event only through publish_alert_dispatched().
    """
    from core.ws_hub import _handle_alert_dispatched
    from modules.notifications.mqtt_republish import _on_alert_dispatched

    bus = event_bus.get_event_bus()
    bus.subscribe(_ALERT_DISPATCHED, _handle_alert_dispatched)
    bus.subscribe(_ALERT_DISPATCHED, _on_alert_dispatched)
    return bus


def publish_alert_dispatched(data: dict) -> None:
    get_event_bus().publish(Event(_ALERT_DISPATCHED, "notifications", data))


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
    pending_claim=None, dispatch_engine=None, personal_claims: Optional[dict[int, str]] = None,
):
    """
    Create alert records and deliver to all notification channels.

    Uses short SQL transactions and shared policies in monitor daemons.
    Handles deduplication, in-app alerts, webhooks, push, and email.
    Respects quiet hours for external channels. A pending_claim callback takes the
    transaction connection and returns (title, message, job_id), or None if stale.
    Its writes commit with the alert. A staging failure leaves its work replayable.
    """
    alert_type = AlertType(alert_type).value
    severity = AlertSeverity({"success": "info", "error": "critical"}.get(severity, severity)).value

    # Track per-user channel preferences for external delivery after commit
    _push_users = []  # user_ids with browser_push enabled
    _email_users = []  # user_ids with email enabled

    handoffs = None
    pending_claims = {}
    pending_hooks = None
    try:
        dispatch_engine = concrete_engine(engine) if dispatch_engine is None else dispatch_engine
        with dispatch_engine.begin() as conn:
            # A durable producer can consume its claim and resolve the current
            # print here. Failure staging the alert rolls the claim back too.
            if pending_claim is not None:
                payload = pending_claim(conn)
                if payload is None:
                    return False
                title, message, job_id = payload
            from modules.notifications.recipient_policy import resolve_alert_scope
            eligible_users, resource_org_id = resolve_alert_scope(
                conn, printer_id=printer_id, job_id=job_id, spool_id=spool_id)
            printer_ids = alert_policy.stage_outage_ids(conn, alert_type, metadata, printer_id, resource_org_id)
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
                    prefix = f"spool-low:{spool_id}:{locked[0] or 'legacy'}:"
                    if not crossing_key.startswith(prefix):
                        return
                    if personal_claims is not None:
                        # Check under the spool lock, including personal claims from this same drop.
                        latched = set(conn.execute(text("SELECT key FROM system_config WHERE key LIKE :pattern"),
                                                   {"pattern": prefix + "%"}).scalars())
                        eligible_users = {uid for uid in eligible_users if personal_claims[uid] not in latched}
                        if not eligible_users:
                            return
                    webhook = webhook and _claim_spool_crossing(conn, crossing_key + ":shared")
                    if not _claim_spool_crossing(conn, crossing_key):
                        if not webhook:
                            return
                        eligible_users = set()  # Only the shared destination crossed this time.
            # Get all users with preferences for this alert type
            pref_rows = preferences_for(conn, alert_type)
            default_in_app = alert_type not in alert_policy.OPT_IN_TYPES and (not pref_rows or target_users is not None)
            pref_rows = [r for r in pref_rows if r.user_id in eligible_users]
            configured = {r.user_id for r in pref_rows}
            candidates = eligible_users if default_in_app else configured
            in_app_users = [r.user_id for r in pref_rows if r.in_app]
            if default_in_app:
                in_app_users.extend(sorted(candidates - configured))
            resource_duplicates = {uid for uid in candidates if alert_policy.active_resource_duplicate(
                conn, uid, alert_type, printer_id, spool_id, message)}
            # Shared destinations use every candidate's history. Personal email and
            # push follow that history only for recipients with in-app alerts enabled.
            shared_duplicate = bool(candidates) and resource_duplicates == candidates and not (crossing_key and webhook)
            deduped = resource_duplicates.intersection(in_app_users)
            pref_rows = [r for r in pref_rows if r.user_id not in deduped]
            in_app_users = [uid for uid in in_app_users if uid not in deduped]
            _push_users = [r.user_id for r in pref_rows if r.browser_push]
            _email_users = [r.user_id for r in pref_rows if r.email]

            daily_claim = alert_policy.uses_daily_destination_claim(
                alert_type, printer_id=printer_id, job_id=job_id, metadata=metadata)
            use_claims = not suppress and alert_policy.uses_external_send_claim(alert_type, crossing_key)
            # The subscriber already claimed this print row. Two short prints
            # of the same file can have identical copy within five minutes.
            claimed_start = alert_type == AlertType.PRINT_STARTED and pending_claim is not None
            if not claimed_start and alert_policy.daemon_window_duplicate(
                    conn, alert_type, printer_id, job_id, spool_id, title, message):
                # The global in-app lookup also gates shared channels. Another user's
                # row cannot tell us whether an external-only recipient got this channel.
                if not use_claims:
                    return
                _email_users = [uid for uid in _email_users if uid not in in_app_users]
                _push_users = [uid for uid in _push_users if uid not in in_app_users]
                if not (_email_users or _push_users):
                    return
                in_app_users = []
                shared_duplicate = True
            if shared_duplicate:
                webhook = False
            claims = {}
            if use_claims:
                claims = claim_recipients(conn, in_app_users, _email_users, _push_users,
                                          alert_type=alert_type, org_id=resource_org_id, printer_id=printer_id,
                                          job_id=job_id, spool_id=spool_id, title=title, message=message,
                                          metadata=metadata)
            if webhook and not shared_duplicate:
                from modules.notifications.automation_hooks import stage_occurrence
                stage_occurrence(conn, alert_type, severity, resource_org_id, printer_id, job_id, printer_ids=printer_ids)
            webhook_claims = None
            if not suppress and webhook and daily_claim:
                webhook_claims = claim_webhooks(
                    conn, alert_type=alert_type, org_id=resource_org_id, printer_id=printer_id,
                    job_id=job_id, spool_id=spool_id, title=title, message=message, metadata=metadata)
                if not webhook_claims:
                    webhook = False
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

            if suppress:
                log.info("Push skip reason=quiet_hours alert_type=%s", alert_type)
                defer_delivery = partial(
                    _defer_quiet_delivery, in_app=in_app_users, email=_email_users, push=_push_users,
                    webhook=webhook, daily_claim=daily_claim, severity=severity, metadata=metadata,
                    alert_type=alert_type, org_id=resource_org_id, printer_id=printer_id,
                    job_id=job_id, spool_id=spool_id, title=title, message=alert_policy.queued_message(message, printer_ids),
                )
                if pending_claim is not None:
                    # A failed deferral must roll back the first-layer claim as before.
                    defer_delivery(conn)
                else:
                    try:
                        with conn.begin_nested():
                            defer_delivery(conn)
                    except Exception as e:
                        log.error(f"Failed to defer quiet-hours deliveries: {type(e).__name__}")
            else:
                from modules.notifications.alert_dispatcher import StagedAlert
                from modules.notifications.external_handoffs import stage
                plan = StagedAlert(len(in_app_users), False, AlertType(alert_type), AlertSeverity(severity),
                                   title, message, printer_id, job_id, spool_id, resource_org_id,
                                   False, tuple(_push_users), tuple(_email_users), tuple(in_app_users),
                                   claims=tuple(claims.values()), suppress_webhook=not webhook,
                                   webhook_claims=webhook_claims, printer_ids=printer_ids, detection_id=(metadata or {}).get("detection_id"))
                handoffs = stage(conn, plan, "daemon")

        pending_claims = claims
        pending_hooks = webhook_claims
        if handoffs:
            pending_claims, pending_hooks = handoffs.owned(claims, webhook_claims)
        log.debug(f"Dispatched alert '{title}' to {len(in_app_users)} users")

        # Publish alert event so WebSocket hub and mqtt_republish subscribers can react
        if not shared_duplicate:
            publish_alert_dispatched({
                "alert_type": alert_type,
                "severity": severity,
                "title": title,
                "message": message,
                "printer_id": printer_id,
                "job_id": job_id,
                "spool_id": spool_id,
                "count": len(in_app_users),
                "_ws_user_ids": in_app_users, **alert_policy.group_fields(printer_ids),
                **({"_skip_mqtt": True} if crossing_key and not webhook else {}),
            })

        if not suppress:
            from modules.notifications.alert_outbox import deliver_mobile
            # Session keys its connections by the concrete Engine. The live
            # proxy misses that key on every query, opening another connection
            # while the recipient cursor still holds a SQLite read lock.
            try:
                with Session(bind=dispatch_engine) as mobile_db:
                    deliver_mobile(mobile_db, replace(plan, handoffs=handoffs))
            except Exception:
                handoffs.finish_channel(dispatch_engine, "native")
                raise
            handoffs.finish_channel(dispatch_engine, "native")
            # Webhooks (system-wide, not per-user)
            try:
                from modules.notifications.channels import send_webhook
                if webhook and resource_org_id is None:
                    with handoffs.webhook_options(dispatch_engine) as options:
                        send_webhook(alert_type, title, message, severity,
                                     printer_id=printer_id, job_id=job_id,
                                     pending_claims=pending_hooks, claim_engine=dispatch_engine,
                                     **options, **({"printer_ids": printer_ids} if printer_ids else {}),
                                     **({"detection_id": metadata["detection_id"]} if metadata and "detection_id" in metadata else {}))
                elif webhook:
                    from core.registry import registry
                    from modules.notifications.alert_dispatcher import _send_org_webhook
                    provider = registry.get_provider("OrgSettingsProvider")
                    if provider:
                        with dispatch_engine.connect() as connection:
                            org_settings = provider.get_org_settings(connection, resource_org_id)
                        if org_settings.get("webhook_url") and handoffs.can_send(
                                dispatch_engine, "org_webhook", org_webhook_key(org_settings["webhook_url"])):
                            from core.controlled_events import external_copy
                            external_title, external_message = external_copy(title, message, printer_id=printer_id, job_id=job_id)
                            handoff_webhook(pending_hooks, org_webhook_key(org_settings["webhook_url"]), dispatch_engine,
                                partial(_send_org_webhook, printer_ids=printer_ids) if printer_ids else _send_org_webhook,
                                org_settings["webhook_url"],
                                org_settings.get("webhook_type", "generic"),
                                alert_type, external_title, external_message, severity)
            except Exception as e:
                log.debug(f"Webhook delivery failed: {e}")

            handoffs.finish_channel(dispatch_engine, "system_webhook")
            handoffs.finish_channel(dispatch_engine, "org_webhook")

            for channel, users in (('push', _push_users), ('email', _email_users)):
                if not users:
                    continue
                try:
                    if channel == 'push':
                        from modules.notifications.channels import send_push_notification as send
                    else:
                        from modules.notifications.channels import send_email as send
                except ImportError:
                    handoffs.finish_channel(dispatch_engine, channel)
                    continue  # The finally block releases this channel's unsent claims.
                for uid in users:
                    if not handoffs.can_send(dispatch_engine, channel, uid):
                        continue
                    claim = pending_claims.pop((uid, channel), None)
                    options = {'immediate_claim': True} if claim and channel == 'push' else {}
                    try:
                        delivered = send(uid, alert_type, title, message,
                                         printer_id=printer_id, job_id=job_id, **options)
                    except Exception as exc:
                        log.debug("%s delivery failed for user %s (%s)", channel, uid, type(exc).__name__)
                        delivered = False
                    handoffs.finish(dispatch_engine, [(channel, uid)])
                    if claim and not delivered and (channel, uid) not in handoffs.rows:
                        claim.release(dispatch_engine)
                handoffs.finish_channel(dispatch_engine, channel)

        if pending_claim is not None:
            return True
    except Exception as e:
        if pending_claim is not None:
            raise
        log.error(f"Failed to dispatch alert: {e}")
    finally:
        release_unhanded(dispatch_engine, pending_claims, pending_hooks, handoffs.rows if handoffs else ())



def _defer_quiet_delivery(conn, *, in_app, email, push, webhook, daily_claim, severity, metadata, **alert):
    from modules.notifications.deferred_deliveries import (
        available, digest_recipients, record_suppressed, webhook_destination_exists,
    )
    from modules.notifications.quiet_hours import governing_scope
    if not available(conn):
        return
    claims = None
    if daily_claim and (set(push) | set(email)) - set(in_app):
        claims = claim_recipients(conn, in_app, email, push, metadata=metadata, **alert)
    if webhook and daily_claim:
        defer_webhook = bool(claim_webhooks(conn, digest=True, metadata=metadata, **alert))
    else:
        defer_webhook = webhook and webhook_destination_exists(conn, alert["org_id"], alert["alert_type"])
    recipients = digest_recipients(in_app, email, push, claims)
    record_suppressed(conn, scope=governing_scope(alert["org_id"], conn), recipients=recipients,
                      webhook=defer_webhook, severity=severity, **alert)


def check_low_spool(spool_id, before, remaining):
    """Ignore a missing reading. A first known low reading counts as a crossing."""
    from modules.notifications.recipient_policy import resolve_alert_scope
    if remaining is None:
        return
    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT s.economic_birth_nonce, p.id, COALESCE(p.nickname,p.name), fs.slot_number,
                   fl.brand, fl.name, s.low_stock_threshold_g
            FROM spools s LEFT JOIN filament_slots fs ON fs.assigned_spool_id=s.id
            LEFT JOIN printers p ON p.id=COALESCE(fs.printer_id,s.location_printer_id)
            LEFT JOIN filament_library fl ON fl.id=s.filament_id
            WHERE s.id=:id ORDER BY p.id, fs.slot_number LIMIT 1
        """), {"id": spool_id}).first()
        if not row:
            return
        birth, printer, name, slot, brand, filament, configured = row
        prefix = f"spool-low:{spool_id}:{birth or 'legacy'}:"
        # Any observed recovered balance rearms this spool, including the
        # first reading after replacement or an unknown balance on the shelf.
        keys = conn.execute(text("SELECT key FROM system_config WHERE key LIKE :pattern"),
                            {"pattern": prefix + "%"}).scalars()
        for key in keys.all():
            threshold = float(key[len(prefix):].removeprefix("level:").removesuffix(":shared"))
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
            f"Spool Low: {label} ({location})",
            f"{math.floor(remaining)} g remaining (threshold: {threshold_label} g)",
            printer_id=printer, spool_id=spool_id, target_users=users,
            webhook=threshold == min(thresholds.values()), crossing_key=prefix + str(float(threshold)),
            metadata={"remaining_g": remaining, "threshold_g": threshold, "slot": slot})

    level = spool_threshold(configured)
    if remaining < level and (before is None or before >= level):
        personal_claims = {uid: prefix + str(float(threshold)) for uid, threshold in thresholds.items()
                           if threshold < level}
        if personal_claims:
            level_label = str(level).removesuffix(".0")
            dispatch_alert(AlertType.SPOOL_LOW, AlertSeverity.WARNING,
                f"Spool Low: {label} ({location})",
                f"{math.floor(remaining)} g remaining (threshold: {level_label} g)",
                printer_id=printer, spool_id=spool_id, target_users=set(personal_claims),
                webhook=False, crossing_key=prefix + "level:" + str(float(level)), personal_claims=personal_claims,
                metadata={"remaining_g": remaining, "threshold_g": level, "slot": slot})


def cancel_bed_cooled_monitor(printer_id):
    with _bed_cooled_lock:
        previous = _bed_cooled_monitors.pop(printer_id, None)
        if previous:
            previous.set()


_ACTIVE_BED_STATES = {'PREPARE', 'PREPARING', 'HEATING', 'LEVELING', 'HOMING', 'BUSY',
                      'RUNNING', 'PRINTING', 'PAUSE', 'PAUSED', 'ATTENTION', 'RESUMING'}


def _bed_check(conn, printer_id, print_job_id, observed_end):
    """Return (still watching this print, usable temperature)."""
    row = conn.execute(text(
        "SELECT p.bed_temp, p.last_seen, p.gcode_state, j.id, j.status, j.ended_at "
        "FROM printers p JOIN print_jobs j ON j.printer_id=p.id "
        "WHERE p.id=:pid ORDER BY j.id DESC LIMIT 1"
    ), {"pid": printer_id}).first()
    if not row or row.id != print_job_id or row.status != 'completed':
        return False, None
    ended = heartbeat_time(row.ended_at)
    if ended is None:
        return False, None
    end = max(ended.timestamp(), observed_end)
    now = time.time()
    # last_seen can be refreshed without a new state. Only a dated observation
    # can prove that the printer became active after this completion.
    observation = read_config_mapping(conn, cache_key(printer_id))
    state, received = observation.get('state'), observation.get('at')
    if (isinstance(state, str) and state.strip().upper() in _ACTIVE_BED_STATES
            and type(received) in (int, float) and end < received <= now):
        return False, None
    if row.bed_temp is None or not is_online(row.gcode_state, row.last_seen, datetime.now(timezone.utc)):
        return True, None
    reading = read_config_mapping(conn, bed_reading_key(printer_id))
    at = reading.get('at')
    if (reading.get('temperature') != row.bed_temp or type(at) not in (int, float)
            or not end < at <= end + 7200 or not 0 <= now - at < ONLINE_SECONDS):
        return True, None
    return True, float(row.bed_temp)


def _claim_bed_cooled(conn, *, printer_id, print_job_id, observed_end, threshold, title, stop_event):
    # Serialize with observed starts before re-reading the latest print. The
    # per-printer high-water mark commits in the same transaction as the alert.
    lock = ("SELECT id FROM printers WHERE id=:pid FOR UPDATE" if conn.dialect.name == "postgresql"
            else "UPDATE printers SET id=id WHERE id=:pid")
    conn.execute(text(lock), {"pid": printer_id})
    watching, temp = _bed_check(conn, printer_id, print_job_id, observed_end)
    if not watching:
        stop_event.set()
    if stop_event.is_set() or temp is None or temp >= threshold:
        return None
    claimed = conn.execute(text(
        "INSERT INTO system_config (key, value) VALUES (:key, :id) "
        "ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP "
        "WHERE CAST(CAST(system_config.value AS TEXT) AS BIGINT) < :attempt RETURNING key"
    ).bindparams(bindparam("id", type_=JSON)), {
        "key": f"printer.bed_cooled_fired.{printer_id}", "id": print_job_id, "attempt": print_job_id,
    }).first()
    if claimed:
        return title, f"Bed temperature dropped to {temp:.0f}°C — safe to remove print", None
    stop_event.set()  # Another worker already claimed this print or a later one.


def _start_bed_cooled_monitor(printer_id: int, printer_name: str, print_job_id: int, observed_end: float = 0):
    """Start background thread to monitor bed temp after print completion.

    Checks every 30 seconds until bed temp drops below the configured
    threshold (default 40°C), then dispatches a bed_cooled alert.
    Times out after 2 hours.
    """
    stop_event = threading.Event()
    with _bed_cooled_lock:
        previous = _bed_cooled_monitors.get(printer_id)
        if previous:
            previous.set()
        _bed_cooled_monitors[printer_id] = stop_event

    def _take_wait():
        # A cancellation or replacement can occur while reading the printer.
        with _bed_cooled_lock:
            if _bed_cooled_monitors.get(printer_id) is not stop_event:
                return False
            del _bed_cooled_monitors[printer_id]
            return True

    def _monitor():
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
            if stop_event.wait(30):
                return
            try:
                with engine.connect() as conn:
                    watching, bed_temp = _bed_check(conn, printer_id, print_job_id, observed_end)
                if not watching:
                    _take_wait()
                    return
                if bed_temp is not None and bed_temp < threshold:
                    if stop_event.is_set():
                        return
                    title = f"Bed Cooled: {printer_name}"
                    sent = dispatch_alert(
                        alert_type=AlertType.BED_COOLED,
                        severity=AlertSeverity.INFO,
                        title=title,
                        printer_id=printer_id,
                        pending_claim=partial(_claim_bed_cooled, printer_id=printer_id,
                                              print_job_id=print_job_id, observed_end=observed_end,
                                              threshold=threshold, title=title, stop_event=stop_event),
                    )
                    # A warmer or missing reading at claim time can still cool later.
                    if sent is False and not stop_event.is_set():
                        continue
                    _take_wait()
                    return
            except Exception as e:
                log.debug(f"Bed cooled check failed for printer {printer_id}: {e}")

        if _take_wait():
            log.debug(f"Bed cooled monitor timed out for printer {printer_id}")

    t = threading.Thread(target=_monitor, daemon=True, name=f"bed-cool-{printer_id}")
    t.start()
