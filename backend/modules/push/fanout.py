"""
modules/push/fanout.py — After-commit native push delivery to registered devices.
Respects per-device quiet hours and per-category opt-out preferences.
"""

import json
from collections.abc import Iterable
from contextlib import closing
import logging
from datetime import datetime, time as dtime
from typing import Optional

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from modules.push.apns import get_provider, token_fingerprint
from modules.push.models import PushDevice

from core.alert_preferences import preferences_for
from core.education_mode import read_raw_switch
from modules.push.policy import CATEGORIES, education_scope, safe_copy

log = logging.getLogger("push.fanout")


def _get_devices_for_users(db: Session, user_ids: list[int]) -> list[PushDevice]:
    """Return all registered push devices for the given user IDs."""
    if not user_ids:
        return []
    return db.query(PushDevice).filter(PushDevice.user_id.in_(user_ids)).all()


def _is_in_quiet_hours(prefs: Optional[dict]) -> bool:
    """Return True if current local time falls within the device's quiet hours window."""
    if not prefs:
        return False
    if not prefs.get("quiet_hours_enabled"):
        return False
    try:
        now = datetime.now().time()
        start = dtime(*map(int, prefs["quiet_hours_start"].split(":")))
        end = dtime(*map(int, prefs["quiet_hours_end"].split(":")))
        if start <= end:
            return start <= now <= end
        # Overnight window (e.g., 22:00 – 08:00)
        return now >= start or now <= end
    except Exception:
        return False


def _category_enabled(prefs: Optional[dict], category: str) -> bool:
    if not prefs:
        return True
    cats = prefs.get("categories", {})
    return isinstance(cats, dict) and cats.get(category, True)


def _skip_reason(raw_preferences, category, ignore_quiet_hours):
    try:
        prefs = json.loads(raw_preferences) if raw_preferences else None
    except (TypeError, ValueError):
        prefs = None
    if prefs and not isinstance(prefs, dict):
        return "category_off"
    if not ignore_quiet_hours and _is_in_quiet_hours(prefs):
        return "quiet_hours"
    if not _category_enabled(prefs, category):
        return "category_off"
    return None


def _education_suppressed(db, plan, *, staging=False):
    # Database integrity alerts can report the page used to configure Education itself.
    if getattr(plan, "admin_database_alert", False):
        return False
    def protected():
        return any(education_scope(db, org_id=plan.org_id, job_id=plan.job_id, printer_id=pid)
                   for pid in getattr(plan, "printer_ids", ()) or (plan.printer_id,))

    try:
        if staging:
            engine = (db.get_bind() if isinstance(db, Session) else db).engine
            if engine.dialect.name == "postgresql":
                with db.begin_nested():
                    return protected()
            if (engine.dialect.name == "sqlite" and engine.url.database not in (None, "", ":memory:", "file::memory:")
                    and engine.url.query.get("mode") != "memory"):
                # A corrupt setting poisons a SQLite writer even through a
                # savepoint. Probe on a separate handle, then decide against
                # the caller's transaction so its pending changes still apply.
                args, options = engine.dialect.create_connect_args(engine.url)
                with closing(engine.dialect.connect(*args, **options)) as reader:
                    read_raw_switch(reader)
        return protected()
    except Exception:
        return True


def alert_copies(db, plan):
    """Snapshot the users with an eligible native channel, without reading device tokens."""
    users = set(plan.in_app_users)
    if not users:
        return
    query = text("SELECT user_id, preferences_json FROM push_devices WHERE user_id IN :users")
    devices = db.execute(query.bindparams(bindparam("users", expanding=True)), {"users": sorted(users)}).all()
    if not devices or _education_suppressed(db, plan, staging=True):
        return
    category = CATEGORIES.get(plan.alert_type.value, "")
    enabled = {p.user_id for p in preferences_for(db, plan.alert_type) if p.in_app}
    # One handoff per user. A quiet device holds the copy only when no other
    # eligible device for that user can accept it now.
    ready = {}
    for uid, prefs in devices:
        if uid in enabled:
            reason = _skip_reason(prefs, category, plan.admin_database_alert)
            if reason is None:
                ready[uid] = True
            elif reason == "quiet_hours" and _skip_reason(prefs, category, True) is None:
                ready.setdefault(uid, False)
    copy = (safe_copy(plan.title), safe_copy(plan.message or "")[:180])
    for uid, available in ready.items():
        yield uid, available, copy


def _deliver_to_devices(devices: Iterable[PushDevice], mapping: dict, data: dict, *, ignore_quiet_hours: bool = False):
    """Fan out a notification to all eligible devices."""
    title = mapping["title"]
    category = mapping["category"]

    body = mapping["body"]

    for device in devices:
        reason = _skip_reason(device.preferences_json, category, ignore_quiet_hours)
        if reason:
            log.info("Push skip reason=%s category=%s alert_type=%s device_ref=%s", reason, category,
                     data.get("alert_type"), token_fingerprint(device.token))
            continue

        sandbox = device.platform == "apns-sandbox"
        provider = get_provider(sandbox=sandbox)
        result = provider.send_push_result(
            device_token=device.token,
            title=title,
            body=body,
            category=category,
            data={"odin_event": category, **{k: str(v) for k, v in data.items()
                  if k in {"printer_id", "job_id", "spool_id", "alert_type", "severity"} and v is not None}},
        )
        if result.status == "not_configured":
            log.info("Push skip reason=not_configured category=%s alert_type=%s device_ref=%s", category, data.get("alert_type"), token_fingerprint(device.token))


def deliver_alert(db, plan):
    """Called for committed alerts; scope and preferences are rechecked at delivery."""
    from core.recipient_policy import resolve_plan_scope
    atype = plan.alert_type.value
    category = CATEGORIES.get(atype, "")
    if plan.suppress_external:
        log.info("Push skip reason=quiet_hours_or_deduplicated category=%s alert_type=%s", category, atype)
        return
    from core.dispatch_connection import dispatch_transaction
    with dispatch_transaction(db.get_bind().engine) as connection, Session(bind=connection) as reader:
        eligible, org_id = resolve_plan_scope(reader, plan)
        if org_id != plan.org_id:
            log.info("Push skip reason=org_mismatch category=%s alert_type=%s", category, atype)
            return
        admin_database_alert = getattr(plan, "admin_database_alert", False)
        if _education_suppressed(reader, plan):
            log.info("Push skip reason=education_scope category=%s alert_type=%s", category, atype)
            return
        # Use the in-app recipients selected by stage_alert, then recheck preferences.
        # Education is checked explicitly because operational alerts can have no job.
        users = {p.user_id for p in preferences_for(reader, atype) if p.in_app}
        recipients = eligible & users & set(plan.in_app_users)
        if (set(plan.in_app_users) & eligible) - users or not plan.in_app_users:
            log.info("Push skip reason=preference_off category=%s alert_type=%s", category, atype)
        if set(plan.in_app_users) - eligible:
            log.info("Push skip reason=org_mismatch_or_inactive category=%s alert_type=%s", category, atype)
        devices = _get_devices_for_users(reader, sorted(recipients))
        if not devices:
            log.info("Push skip reason=no_devices category=%s alert_type=%s", category, atype)
    mapping = {"title": safe_copy(getattr(plan, "title", "ODIN notification")),
               "category": CATEGORIES.get(atype, ""),
               "body": safe_copy(getattr(plan, "message", "Open ODIN to view this alert"))[:180]}
    handoffs = getattr(plan, "handoffs", None)
    if handoffs and handoffs.rows:
        engine = db.get_bind().engine
        devices = (device for device in devices if handoffs.can_send(engine, "native", device.user_id))
    _deliver_to_devices(devices, mapping, {
        "alert_type": atype, "severity": plan.severity.value,
        "job_id": plan.job_id, "printer_id": plan.printer_id, "spool_id": plan.spool_id},
        ignore_quiet_hours=admin_database_alert)


def register_subscribers(drain):
    """Register on the shared after-commit delivery registry, never the event bus."""
    drain.register_delivery(deliver_alert)
