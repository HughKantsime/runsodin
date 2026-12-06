"""O.D.I.N. — Organization Routes"""

# Domain: organizations
# Depends on: core
# Owns tables: groups, oidc_config, oidc_pending_states, oidc_auth_codes, quota_usage

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel as PydanticBaseModel
from sqlalchemy.orm import Session
from sqlalchemy import text
from typing import Optional
from datetime import datetime
import json
import logging

import license_manager
from core.budgets import BUDGET_KEYS, budget_state, lock_budget, validate_budget
import core.crypto as crypto
from core.db import get_db
from core.db_compat import execute_insert_returning_id, sql
from core.rbac import require_role, require_superadmin, get_org_scope
from core.dependencies import log_audit
from core.webhook_destination import (
    CREDENTIAL_FORMATS,
    UNREADABLE_DESTINATION,
    decrypt_webhook_url,
    display_webhook_destination,
    validate_webhook_destination,
)
from license_manager import require_feature
from modules.organizations.education_policy import (
    USER_HAS_EDUCATION_HISTORY,
    assert_org_hard_delete_allowed,
    assert_printer_tenant_change_or_delete_allowed,
    assert_user_tenant_change_allowed,
)

log = logging.getLogger("odin.api")
router = APIRouter()

# Org-level settings defaults and allowed keys
DEFAULT_ORG_SETTINGS = {
    "budget_amount": None,
    "budget_mode": "warn",
    "program_reports_perkins_enabled": False,
    "timezone": "UTC",
    "default_filament_type": None,
    "default_filament_color": None,
    "quiet_hours_enabled": False,
    "quiet_hours_critical_override": False,
    "quiet_hours_digest_enabled": True,
    "quiet_hours_start": "22:00",
    "quiet_hours_end": "07:00",
    "webhook_url": None,
    "webhook_type": "generic",
    "branding_app_name": None,
    "branding_logo_url": None,
}

ALLOWED_SETTINGS_KEYS = set(DEFAULT_ORG_SETTINGS) | {"quiet_hours_timezone_confirmed"}
# Org-level white-labelling is the Pro "branding" entitlement; clearing stays free.
BRANDING_SETTINGS_KEYS = {key for key in ALLOWED_SETTINGS_KEYS if key.startswith("branding_")}


def _get_org_settings(db, org_id: int, *, include_alert_zone=False) -> dict:
    """Load org settings from groups.settings_json, merged with defaults."""
    row = db.execute(text("SELECT settings_json FROM groups WHERE id = :id"), {"id": org_id}).fetchone()
    stored = {}
    if row and row.settings_json:
        stored = json.loads(row.settings_json)
        # Decrypt webhook_url if it was stored encrypted (migration-safe fallback)
        if stored.get("webhook_url"):
            try:
                stored["webhook_url"] = crypto.decrypt(stored["webhook_url"])
            except Exception as e:
                log.debug(f"Failed to decrypt webhook_url (using raw): {e}")
    if include_alert_zone:
        from core.farm_time import alert_local_timezone
        stored["quiet_hours_local_timezone"] = alert_local_timezone(db, stored)
    return {**DEFAULT_ORG_SETTINGS, **stored}


def _public_org_settings(settings: dict) -> dict:
    """Return the API-facing org settings view without disclosing webhook_url."""
    public = dict(settings)
    if not license_manager.get_license().has_feature("print_quotas"):
        for key in BUDGET_KEYS:
            public.pop(key, None)
    raw = public.get("webhook_url")
    public["webhook_url"] = None
    if raw:
        kind = public.get("webhook_type")
        destination = display_webhook_destination(kind if isinstance(kind, str) else "", raw)
        public["webhook_url_set"] = True
        public["webhook_destination"] = destination or UNREADABLE_DESTINATION
    else:
        public["webhook_url_set"] = False
        public["webhook_destination"] = None
    return public


# =============================================================================
# Organizations CRUD
# =============================================================================

@router.get("/orgs", tags=["Organizations"])
async def list_orgs(current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    """List all organizations. Org-scoped admins see only their own org."""
    require_feature("user_groups")
    user_group = current_user.get("group_id")
    if user_group:
        rows = db.execute(text(
            "SELECT g.id, g.name, g.description, g.settings_json, g.created_at, u.id AS owner_id, "
            "(SELECT COUNT(*) FROM users WHERE group_id = g.id) as member_count "
            "FROM groups g LEFT JOIN users u ON u.id = g.owner_id AND u.group_id = g.id "
            "WHERE g.is_org IS TRUE AND g.id = :gid ORDER BY g.name"),
            {"gid": user_group}).fetchall()
        return [{
            "id": r.id, "name": r.name, "description": r.description,
            "owner_id": r.owner_id, "member_count": r.member_count,
            "created_at": r.created_at, "has_settings": bool(r.settings_json),
        } for r in rows]
    rows = db.execute(text(
        "SELECT g.*, g.settings_json, "
        "(SELECT COUNT(*) FROM users WHERE group_id = g.id) as member_count "
        "FROM groups g WHERE g.is_org IS TRUE ORDER BY g.name")).fetchall()
    return [{
        "id": r.id, "name": r.name, "description": r.description,
        "owner_id": r.owner_id, "member_count": r.member_count,
        "created_at": r.created_at,
        "has_settings": bool(r.settings_json),
    } for r in rows]


@router.post("/orgs", tags=["Organizations"])
async def create_org(body: dict, current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    """Create a new organization. Superadmin only."""
    require_feature("user_groups")
    name = body.get("name", "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Organization name is required")

    existing = db.execute(text("SELECT 1 FROM groups WHERE name = :name"), {"name": name}).fetchone()
    if existing:
        raise HTTPException(status_code=409, detail="Organization name already exists")

    insert_sql = """INSERT INTO groups (name, description, owner_id, is_org)
                       VALUES (:name, :desc, :owner, :is_org)"""
    params = {
        "name": name,
        "desc": body.get("description", ""),
        "owner": current_user["id"],
        "is_org": True,
    }
    org_id = execute_insert_returning_id(db, insert_sql, params)
    db.flush()

    log_audit(db, "org_created", "org", org_id, f"Organization '{name}' created")
    db.commit()
    return {"id": org_id, "name": name, "status": "ok"}


@router.patch("/orgs/{org_id}", tags=["Organizations"])
async def update_org(org_id: int, body: dict, current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    """Update an organization. Org-scoped admins can only update their own org."""
    require_feature("user_groups")
    if current_user.get("group_id") and current_user["group_id"] != org_id:
        raise HTTPException(status_code=404, detail="Organization not found")
    org = db.execute(text("SELECT * FROM groups WHERE id = :id AND is_org IS TRUE"), {"id": org_id}).fetchone()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")
    updates = {key: body[key] for key in ("name", "description", "owner_id") if key in body}
    if updates:
        from modules.organizations.routes_users import write_group_fields
        write_group_fields(db, org_id, updates, current_user)
        db.commit()

    return {"status": "ok"}


@router.delete("/orgs/{org_id}", tags=["Organizations"])
async def delete_org(org_id: int, current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    """Delete an organization. Superadmin only."""
    require_feature("user_groups")
    org = db.execute(text("SELECT * FROM groups WHERE id = :id AND is_org IS TRUE"), {"id": org_id}).fetchone()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")
    from modules.orders.services import lock_tenant_for_deletion, forget_tenant
    from core.controlled_parts import assert_group_deletable
    assert_group_deletable(db, org_id)
    lock_tenant_for_deletion(db, org_id)
    assert_org_hard_delete_allowed(db, org_id)
    # A spool's owning organization is part of its immutable cost history
    # (schema migration 022): it cannot be unlinked, so an organization that
    # owns such spools cannot be hard deleted.
    bound_spools = db.execute(
        text("SELECT COUNT(*) FROM spools WHERE org_id = :id AND economic_uid IS NOT NULL"), {"id": org_id}
    ).scalar() or 0
    if bound_spools:
        raise HTTPException(
            status_code=409,
            detail=(f"Organization owns {bound_spools} spool(s) with recorded cost history and cannot be "
                    "deleted. Spool ownership is kept for cost reporting; remove the organization's members "
                    "and printers instead."),
        )

    # Unlink members; an admin left without an organization would become a platform superadmin.
    from modules.organizations.routes_users import assert_no_admins_left_without_org
    assert_no_admins_left_without_org(db, org_id)
    db.execute(text("UPDATE users SET group_id = NULL WHERE group_id = :id"), {"id": org_id})
    from modules.inventory.services import clear_org_on_spool_tags, delete_org_label_designs, remove_org_custom_fields
    for removed_id, removed_details in remove_org_custom_fields(db, org_id):
        log_audit(db, "custom_field.deleted", "custom_field_definition", removed_id, removed_details)
    delete_org_label_designs(db, org_id)
    clear_org_on_spool_tags(db, org_id)
    # Unlink resources (table names from constant allowlist, not user input)
    _ORG_RESOURCE_TABLES = ("printers", "models", "spools")
    for tbl in _ORG_RESOURCE_TABLES:
        db.execute(text(f"UPDATE {tbl} SET org_id = NULL WHERE org_id = :id"), {"id": org_id})  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
    from modules.organizations.routes_users import delete_deferred_deliveries
    delete_deferred_deliveries(db, org_id=org_id)
    db.execute(text("DELETE FROM stock_snapshots WHERE owner_scope='org' AND owner_key=:org"), {"org": org_id})
    forget_tenant(db, org_id)
    from modules.jobs.services import delete_org_jobs, JobLinkConflict, rollback_on_integrity_error
    try:
        delete_org_jobs(db, org_id)
    except JobLinkConflict as exc:
        return exc.response(db, "orgs")
    db.execute(text("DELETE FROM groups WHERE id = :id"), {"id": org_id})
    log_audit(db, "org_deleted", "org", org_id, f"Organization '{org.name}' deleted")
    with rollback_on_integrity_error(db):
        db.commit()
    return {"status": "ok"}


def _check_member_destination(current_user: dict, org_id: int) -> bool:
    """Require access to this destination and return whether the caller can move other orgs' users."""
    caller_org = current_user.get("group_id")
    is_superadmin = current_user.get("role") == "admin" and caller_org is None
    if not is_superadmin and caller_org != org_id:
        raise HTTPException(status_code=403, detail="Cannot manage other organizations")
    return is_superadmin


@router.get("/orgs/{org_id}/member-candidates", tags=["Organizations"])
async def list_member_candidates(org_id: int, current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    require_feature("user_groups")
    is_superadmin = _check_member_destination(current_user, org_id)
    org = db.execute(text("SELECT 1 FROM groups WHERE id = :id AND is_org IS TRUE"), {"id": org_id}).first()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    rows = db.execute(text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- only the fixed Education history predicate is composed; platform and org_id are bound
        "SELECT id, username FROM users WHERE is_active IS TRUE "
        "AND ((group_id IS NULL AND role != 'admin') OR (:platform AND group_id != :org_id)) "
        "AND NOT " + USER_HAS_EDUCATION_HISTORY + " ORDER BY username, id"
    ), {"platform": is_superadmin, "org_id": org_id})
    return [dict(row) for row in rows.mappings()]


@router.post("/orgs/{org_id}/members", tags=["Organizations"])
async def add_org_member(org_id: int, body: dict, current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    """Add a user to an organization.

    Authorization rules (R2 from 2026-04-12 adversarial review):
      * Superadmin (admin, group_id IS NULL) can assign any user to any org.
      * Org-scoped admins can only assign users to their OWN org, AND can
        only assign users who are currently unassigned (group_id IS NULL
        AND role != 'admin') OR already in their own org.
      * Superadmin accounts (admin with group_id IS NULL) can NEVER be
        reassigned by an org-scoped admin — that would let them demote
        the platform owner into their tenant and seize system-wide
        privileges.

    The old version only checked that caller.group_id == org_id, which
    let a malicious org admin pull users from other orgs into theirs
    and strip superadmin of system-wide privilege.
    """
    require_feature("user_groups")
    is_superadmin = _check_member_destination(current_user, org_id)
    user_id = body.get("user_id")
    if not user_id:
        raise HTTPException(status_code=400, detail="user_id is required")

    org = db.execute(text("SELECT 1 FROM groups WHERE id = :id AND is_org IS TRUE"), {"id": org_id}).fetchone()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    # Load the target user to gate reassignment BEFORE mutating.
    target = db.execute(
        text("SELECT id, role, group_id FROM users WHERE id = :uid"),
        {"uid": user_id},
    ).fetchone()
    if target is None or (not is_superadmin and (
        (target.role == "admin" and target.group_id is None)
        or (target.group_id is not None and target.group_id != org_id)
    )):
        raise HTTPException(status_code=404, detail="User not found")
    if target.group_id != org_id:
        assert_user_tenant_change_allowed(db, user_id)

    db.execute(text("UPDATE users SET group_id = :org_id WHERE id = :uid"), {"org_id": org_id, "uid": user_id})
    log_audit(db, "org_member_added", "user", user_id,
              {"org_id": org_id, "previous_org_id": target.group_id, "actor_id": current_user.get("id")})
    db.commit()
    return {"status": "ok"}


class AssignPrinterRequest(PydanticBaseModel):
    printer_id: int


@router.post("/orgs/{org_id}/printers", tags=["Organizations"])
async def assign_printer_to_org(org_id: int, body: AssignPrinterRequest, current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    """Assign a printer to an organization. Superadmin only."""
    require_feature("user_groups")
    printer_id = body.printer_id
    assert_printer_tenant_change_or_delete_allowed(db, printer_id)
    db.execute(text("UPDATE printers SET id=id WHERE id=:pid"), {"pid": printer_id})
    old = db.execute(text("SELECT org_id FROM printers WHERE id=:pid"), {"pid": printer_id}).first()
    if old is not None and old[0] != org_id:
        db.execute(text("UPDATE printers SET org_id = :oid WHERE id = :pid"),
                   {"oid": org_id, "pid": printer_id})
        log_audit(db, "printer.org_assigned", "printer", printer_id,
                  {"field": "org_id", "old": old[0], "new": org_id})
    db.commit()
    return {"status": "ok"}


# =============================================================================
# Organization Settings
# =============================================================================

@router.get("/orgs/{org_id}/settings", tags=["Organizations"])
async def get_org_settings(org_id: int, current_user: dict = Depends(require_role("admin")),
                           db: Session = Depends(get_db), include_budget_usage: bool = False):
    """Get org-level settings. Org-scoped admins can only view their own org."""
    require_feature("user_groups")
    if current_user.get("group_id") and current_user["group_id"] != org_id:
        raise HTTPException(status_code=404, detail="Organization not found")
    org = db.execute(text("SELECT 1 FROM groups WHERE id = :id AND is_org IS TRUE"), {"id": org_id}).fetchone()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")
    if include_budget_usage:
        require_feature("print_quotas")
    settings = _public_org_settings(_get_org_settings(db, org_id, include_alert_zone=True))
    if include_budget_usage:
        settings["budget_usage"] = budget_state(db, org_id)
    return settings


@router.put("/orgs/{org_id}/settings", tags=["Organizations"])
async def update_org_settings(org_id: int, body: dict, current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    """Update org-level settings. Org-scoped admins can only update their own org."""
    require_feature("user_groups")
    if current_user.get("group_id") and current_user["group_id"] != org_id:
        raise HTTPException(status_code=404, detail="Organization not found")
    if BUDGET_KEYS.intersection(body):
        require_feature("print_quotas")
        validate_budget(body)
    lock_budget(db, org_id)
    org = db.execute(text("SELECT name, settings_json FROM groups WHERE id = :id AND is_org IS TRUE"), {"id": org_id}).fetchone()
    if not org:
        raise HTTPException(status_code=404, detail="Organization not found")

    if any(body.get(key) not in (None, "") for key in BRANDING_SETTINGS_KEYS if key in body):
        require_feature("branding")

    from modules.organizations.education_program_policy import validate_settings
    validate_settings(body)
    if "quiet_hours_timezone_confirmed" in body and not isinstance(body["quiet_hours_timezone_confirmed"], bool):
        raise HTTPException(422, "Choose whether to use local time for alert quiet hours.")

    for key in ("quiet_hours_critical_override", "quiet_hours_digest_enabled"):
        if key in body and not isinstance(body[key], bool):
            raise HTTPException(422, "Choose on or off for each quiet hours setting.")

    if "webhook_type" in body and body["webhook_type"] is not None and not isinstance(body["webhook_type"], str):
        raise HTTPException(422, "Choose a webhook type from the list.")
    if str(body.get("webhook_type", "")).strip().lower() == "gotify":
        raise HTTPException(400, "A platform administrator can set up Gotify under Webhooks.")

    current = json.loads(org.settings_json) if org.settings_json else {}
    previous_type = str(current.get("webhook_type") or DEFAULT_ORG_SETTINGS["webhook_type"]).strip().lower()
    if "webhook_type" in body:
        target_type = str(body["webhook_type"] or DEFAULT_ORG_SETTINGS["webhook_type"]).strip().lower()
    else:
        target_type = previous_type

    # Webhook URL update semantics:
    # - absent or null: keep the stored address;
    # - empty string "": clear it;
    # - non-empty: validate for the target kind and encrypt.
    updates = dict(body)
    replacing_url = False
    clearing_url = False
    if "webhook_url" in updates:
        raw_url = updates["webhook_url"]
        if raw_url is None:
            updates.pop("webhook_url")
        elif raw_url == "":
            updates["webhook_url"] = None
            clearing_url = True
        else:
            validate_webhook_destination(raw_url, target_type)
            to_store = raw_url.strip() if target_type in CREDENTIAL_FORMATS else raw_url
            updates["webhook_url"] = crypto.encrypt(to_store)
            replacing_url = True

    if (not replacing_url and not clearing_url and "webhook_type" in updates
            and target_type != previous_type and current.get("webhook_url")):
        validate_webhook_destination(decrypt_webhook_url(current["webhook_url"]), target_type)

    if (current.get("timezone") == "UTC" and current.get("quiet_hours_timezone_confirmed") is not True
            and updates.get("quiet_hours_timezone_confirmed") is True):
        # Older clients saved the displayed school default. Missing still means UTC
        # for school reports. An explicit zone in this request takes precedence below.
        current.pop("timezone")
    for key in ALLOWED_SETTINGS_KEYS:
        if key in updates:
            current[key] = updates[key]

    db.execute(text("UPDATE groups SET settings_json = :s, updated_at = CURRENT_TIMESTAMP WHERE id = :id"),
               {"s": json.dumps(current), "id": org_id})

    if BUDGET_KEYS.intersection(body):
        log_audit(db, "budget_updated", "org", org_id, {key: current[key] for key in BUDGET_KEYS if key in current})
    log_audit(db, "org_settings_updated", "org", org_id, f"Settings updated for org '{org.name}'")
    db.commit()
    return _public_org_settings({**DEFAULT_ORG_SETTINGS, **current})
