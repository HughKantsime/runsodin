"""Organisation-scoped automation subscriptions and delivery history."""
import json
import secrets
from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PositiveInt
from sqlalchemy import JSON, case, cast, func, select, type_coerce
from sqlalchemy.orm import Session

from core import crypto
from core.db import get_db
from core.dependencies import log_audit
from core.rbac import _is_platform_superadmin, require_role, require_superadmin
from core.system_config_values import write_config_text
from core.traceability import lock_policy_scope
from core.webhook_utils import _validate_webhook_url
from license_manager import feature_gate
from modules.notifications.automation_hooks import EVENTS, PRIVATE_SETTING, enqueue, occurrence, private_enabled, sample
from modules.notifications.automation_sender import delete_hook, fail_pending
from modules.notifications.models import AutomationHook, deliveries

router = APIRouter(prefix="/automation", tags=["Automation hooks"], dependencies=[Depends(feature_gate("webhooks"))])
admin = Depends(require_role("admin"))
platform = Depends(require_superadmin())


def validate_events(value):
    if not value or any(event not in EVENTS for event in value):
        raise ValueError("Select one or more events from the list.")
    return list(dict.fromkeys(value))


EventSelection = Annotated[list[str], AfterValidator(validate_events)]


class Changes(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(None, min_length=1, max_length=100)
    events: EventSelection | None = None
    is_enabled: bool | None = None


class Subscription(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field("Automation hook", min_length=1, max_length=100)
    events: EventSelection
    target_url: str = Field(min_length=1, max_length=4096)


class NetworkSetting(BaseModel):
    allow_private: bool


def scope(user, org_id):
    if not _is_platform_superadmin(user):
        if org_id is not None and user["group_id"] != org_id:
            raise HTTPException(404, "Organization not found.")
        return user["group_id"]
    return org_id


def find_hook(db, user, hook_id):
    query = select(AutomationHook).where(AutomationHook.id == hook_id)
    if not _is_platform_superadmin(user):
        query = query.where(AutomationHook.org_id == user["group_id"])
    hook = db.scalar(query)
    if hook is None:
        raise HTTPException(404, "Automation hook not found.")
    return hook


def address(url):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if (not host or parsed.username is not None or parsed.password is not None or
                parsed.port == 0 or "\\" in url or any(c.isspace() or ord(c) < 32 for c in url)):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "Enter a valid web address without a username or password.")
    return f"{parsed.scheme}://{('[' + host + ']') if ':' in host else host}"


def details(hook):
    return {"id": hook.id, "org_id": hook.org_id, "name": hook.name, "events": hook.events,
            "target_url": address(crypto.decrypt(hook.target_url)), "is_enabled": hook.is_enabled,
            "disabled_reason": hook.disabled_reason, "last_delivery_at": hook.last_delivery_at}


@router.get("/events")
def events(user=admin):
    return [{"event": event, "label": label, "sample": sample(event)} for event, label in EVENTS.items()]


@router.get("/hooks")
def list_hooks(org_id: PositiveInt | None = None, user=admin, db: Session = Depends(get_db)):
    owner = scope(user, org_id)
    return [details(hook) for hook in db.scalars(select(AutomationHook).where(
        AutomationHook.org_id == owner).order_by(AutomationHook.id))]


@router.post("/hooks", status_code=201)
def create_hook(body: Subscription, response: Response, org_id: PositiveInt | None = None,
                user=admin, db: Session = Depends(get_db)):
    owner = scope(user, org_id)
    address(body.target_url)
    _validate_webhook_url(body.target_url, allow_hook_private=private_enabled(db))
    if not lock_policy_scope(db, owner):
        raise HTTPException(404, "Organization not found.")
    if db.scalar(select(func.count()).select_from(AutomationHook).where(AutomationHook.org_id == owner)) >= 20:
        raise HTTPException(409, "You already have 20 automation hooks here. Delete one to add another.")
    secret = secrets.token_urlsafe(32)
    hook = AutomationHook(name=body.name, org_id=owner, created_by=user.get("id") or None,
                          target_url=crypto.encrypt(body.target_url), secret=crypto.encrypt(secret),
                          events=body.events)
    db.add(hook)
    db.flush()
    result = dict(id=hook.id, name=hook.name, events=body.events, is_enabled=True, secret=secret)
    log_audit(db, "automation_hook.created", "automation_hook", hook.id)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/hooks/{hook_id}")
def get_hook(hook_id: int, user=admin, db: Session = Depends(get_db)):
    return details(find_hook(db, user, hook_id))


@router.patch("/hooks/{hook_id}")
def change_hook(hook_id: int, body: Changes, user=admin, db: Session = Depends(get_db)):
    hook = find_hook(db, user, hook_id)
    was_enabled = hook.is_enabled
    for key in body.model_fields_set:
        value = getattr(body, key)
        if value is None:
            raise HTTPException(422, "Enter a value for each setting you change.")
        setattr(hook, key, value)
    if body.is_enabled:
        hook.consecutive_failures = 0
        hook.disabled_reason = None
    elif body.is_enabled is False and not hook.disabled_reason:
        hook.disabled_reason = "An administrator disabled this hook."
    hook.updated_at = datetime.now(timezone.utc)
    # Flush the hook update before retiring deliveries, as in the sender.
    if body.is_enabled is not None and (not was_enabled or not body.is_enabled):
        db.flush()
        fail_pending(db, hook_id)
    log_audit(db, "automation_hook.changed", "automation_hook", hook_id)
    db.commit()
    return details(hook)


@router.delete("/hooks/{hook_id}", status_code=204)
def remove_hook(hook_id: int, user=admin, db: Session = Depends(get_db)):
    find_hook(db, user, hook_id)
    delete_hook(db, hook_id)
    log_audit(db, "automation_hook.deleted", "automation_hook", hook_id)
    db.commit()
    return Response(status_code=204)


@router.post("/hooks/{hook_id}/test")
def send_test(hook_id: int, user=admin, db: Session = Depends(get_db)):
    hook = find_hook(db, user, hook_id)
    if not hook.is_enabled:
        raise HTTPException(409, "Enable this hook before sending a test.")
    delivery_id = enqueue(db, hook_id, occurrence("test", hook.org_id, "info"))
    db.commit()
    return {"id": delivery_id}


@router.get("/hooks/{hook_id}/deliveries")
def history(hook_id: int, user=admin, db: Session = Depends(get_db)):
    find_hook(db, user, hook_id)
    columns = deliveries.c
    next_attempt = case((columns.status == "pending", columns.next_attempt_at)).label("next_attempt_at")
    return db.execute(select(columns.id, columns.event, columns.status, columns.attempts, columns.last_status_code,
        columns.last_error, columns.created_at, next_attempt, columns.delivered_at).where(
        columns.hook_id == hook_id).order_by(columns.id.desc()).limit(50)).mappings().all()


@router.get("/samples/{event}")
def samples(event: str, org_id: PositiveInt | None = None, user=admin, db: Session = Depends(get_db)):
    owner = scope(user, org_id)
    if event not in EVENTS:
        raise HTTPException(404, "Event not found.")
    query = select(deliveries.c.payload).where(deliveries.c.event == event)
    if owner is not None:
        # An installation-wide hook may be the only record of this tenant's occurrence.
        # SQLite JSON functions operate on text directly; PostgreSQL requires a JSON cast.
        body = (cast(deliveries.c.payload, JSON) if db.get_bind().dialect.name == "postgresql"
                else type_coerce(deliveries.c.payload, JSON))
        query = query.where(body["org_id"].as_integer() == owner)
    rows = db.scalars(query.group_by(deliveries.c.event_id, deliveries.c.payload)
                      .order_by(func.max(deliveries.c.id).desc()).limit(3))
    return [json.loads(row) for row in rows] or [sample(event)]


@router.get("/settings")
def network_setting(user=platform, db: Session = Depends(get_db)):
    return {"allow_private": private_enabled(db)}


@router.put("/settings")
def change_network_setting(body: NetworkSetting, user=platform, db: Session = Depends(get_db)):
    lock_policy_scope(db, None)
    if private_enabled(db) != body.allow_private:
        write_config_text(db, PRIVATE_SETTING, "true" if body.allow_private else "false")
        log_audit(db, "automation_hooks.private_network_changed", "settings", details=body.model_dump())
    db.commit()
    return body
