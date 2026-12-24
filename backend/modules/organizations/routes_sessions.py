"""Organizations sessions routes — session management, API tokens, quotas, and GDPR."""

from core.rbac import require_scope, handler_enforces_token_scope, require_interactive_session

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from typing import Annotated
from modules.organizations.drop_folders import DropSettings, add_settings, clear_health, configure
from modules.organizations.session_schemas import QuotaUpdateRequest
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.db import get_db
from core.db_compat import execute_insert_returning_id, sql
from core.dependencies import get_current_user, log_audit
from core.errors import ErrorCode, OdinError
from core.rbac import require_superadmin, require_role
from core.auth import hash_password
from modules.organizations.square_setup_grants import check_grant_expiry, lock_accounts, set_scopes
from modules.organizations.password_reset import current_session_jti
from core.budgets import BUDGET_KEYS, UNSCOPED_KEY, budget_scope, budget_settings, budget_state, validate_budget
from core.quota import _get_quota_usage
from core.rate_limit import limiter
from license_manager import require_feature

from modules.organizations.routes_users import _is_superadmin, _check_org_admin_access

router = APIRouter()


# ============== Session Management ==============

@router.get("/sessions", tags=["Sessions"])
async def list_sessions(request: Request, current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    """List active sessions for the current user."""
    rows = db.execute(text(
        "SELECT s.id, s.token_jti, s.ip_address, s.user_agent, s.created_at, s.last_seen_at "
        "FROM active_sessions s WHERE s.user_id = :uid ORDER BY s.last_seen_at DESC"),
        {"uid": current_user["id"]}).fetchall()

    current_jti = current_session_jti(request)

    return [{
        "id": r.id,
        "ip_address": r.ip_address,
        "user_agent": r.user_agent,
        "created_at": r.created_at,
        "last_seen_at": r.last_seen_at,
        "is_current": r.token_jti == current_jti,
    } for r in rows]


@router.delete("/sessions/{session_id}", tags=["Sessions"], dependencies=[Depends(require_interactive_session())])
async def revoke_session(session_id: int, current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    """Revoke a specific session."""
    row = db.execute(text("SELECT * FROM active_sessions WHERE id = :id AND user_id = :uid"),
                     {"id": session_id, "uid": current_user["id"]}).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Session not found")

    parse_dt = lambda s: datetime.fromisoformat(s) if isinstance(s, str) else s
    try:
        created = parse_dt(row.created_at) if isinstance(row.created_at, str) else row.created_at
        expires_at = created + timedelta(hours=24)
    except Exception:
        expires_at = datetime.now(timezone.utc) + timedelta(hours=24)

    db.execute(text(f"{sql.insert_or_ignore_prefix()} token_blacklist (jti, expires_at) VALUES (:jti, :exp){sql.on_conflict_ignore('jti')}"),  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
               {"jti": row.token_jti, "exp": expires_at})
    db.execute(text("DELETE FROM active_sessions WHERE id = :id"), {"id": session_id})
    db.commit()
    return {"status": "ok"}


@router.delete("/sessions", tags=["Sessions"], dependencies=[Depends(require_interactive_session())])
async def revoke_all_sessions(request: Request, current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    """Revoke all sessions except the current one."""
    from core.mfa_login import cancel_pending_enrollments
    cancel_pending_enrollments(db, current_user["id"])
    current_jti = current_session_jti(request)

    rows = db.execute(text("SELECT token_jti, created_at FROM active_sessions WHERE user_id = :uid"),
                      {"uid": current_user["id"]}).fetchall()
    count = 0
    for r in rows:
        if r.token_jti == current_jti:
            continue
        try:
            parse_dt = lambda s: datetime.fromisoformat(s) if isinstance(s, str) else s
            created = parse_dt(r.created_at) if isinstance(r.created_at, str) else r.created_at
            expires_at = created + timedelta(hours=24)
        except Exception:
            expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
        db.execute(text(f"{sql.insert_or_ignore_prefix()} token_blacklist (jti, expires_at) VALUES (:jti, :exp){sql.on_conflict_ignore('jti')}"),  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
                   {"jti": r.token_jti, "exp": expires_at})
        count += 1

    db.execute(text("DELETE FROM active_sessions WHERE user_id = :uid AND token_jti != :jti"),
               {"uid": current_user["id"], "jti": current_jti or ""})
    db.commit()
    return {"status": "ok", "revoked": count}


@router.get("/admin/sessions", tags=["Sessions"])
async def admin_list_sessions(current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    """Admin: list all active sessions across all users."""
    if _is_superadmin(current_user):
        rows = db.execute(text(
            "SELECT s.id, s.user_id, u.username, s.ip_address, s.user_agent, s.created_at, s.last_seen_at "
            "FROM active_sessions s JOIN users u ON s.user_id = u.id "
            "ORDER BY s.last_seen_at DESC LIMIT 200")).fetchall()
    else:
        rows = db.execute(text(
            "SELECT s.id, s.user_id, u.username, s.ip_address, s.user_agent, s.created_at, s.last_seen_at "
            "FROM active_sessions s JOIN users u ON s.user_id = u.id "
            "WHERE u.group_id = :gid "
            "ORDER BY s.last_seen_at DESC LIMIT 200"),
            {"gid": current_user["group_id"]}).fetchall()
    return [{
        "id": r.id, "user_id": r.user_id, "username": r.username,
        "ip_address": r.ip_address, "user_agent": r.user_agent,
        "created_at": r.created_at, "last_seen_at": r.last_seen_at,
    } for r in rows]


@router.delete("/admin/sessions/{session_id}", tags=["Sessions"], dependencies=[Depends(require_interactive_session())])
async def admin_revoke_session(session_id: int, current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    """Admin: force-revoke any session."""
    row = db.execute(text("SELECT * FROM active_sessions WHERE id = :id"), {"id": session_id}).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Session not found")

    # Org-scoped admin: verify session belongs to a user in their group
    if not _is_superadmin(current_user):
        session_user = db.execute(text("SELECT group_id FROM users WHERE id = :id"), {"id": row.user_id}).fetchone()
        if not session_user or not _check_org_admin_access(current_user, session_user.group_id):
            raise HTTPException(status_code=403, detail="Cannot revoke sessions for users outside your group")

    try:
        parse_dt = lambda s: datetime.fromisoformat(s) if isinstance(s, str) else s
        created = parse_dt(row.created_at) if isinstance(row.created_at, str) else row.created_at
        expires_at = created + timedelta(hours=24)
    except Exception:
        expires_at = datetime.now(timezone.utc) + timedelta(hours=24)

    db.execute(text(f"{sql.insert_or_ignore_prefix()} token_blacklist (jti, expires_at) VALUES (:jti, :exp){sql.on_conflict_ignore('jti')}"),  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
               {"jti": row.token_jti, "exp": expires_at})
    db.execute(text("DELETE FROM active_sessions WHERE id = :id"), {"id": session_id})
    log_audit(db, "session_revoked_admin", "session", session_id, f"Admin revoked session for user_id={row.user_id}")
    db.commit()
    return {"status": "ok"}


# ============== Scoped API Tokens ==============

from core.api_token_policy import DISPLAY_SCOPES, is_display, VALID_SCOPES, can_manage_square, parse_token_scopes, SQUARE_SETUP_SCOPE, TAG_SCAN_SCOPE, require_square_setup_available
from pydantic import BaseModel, ConfigDict, StrictBool


@router.post("/tokens", tags=["API Tokens"], dependencies=[Depends(require_interactive_session())])
@limiter.limit("10/minute")
async def create_api_token(request: Request, body: Annotated[dict, Body(json_schema_extra={"properties": {
    "name": {"type": "string"}, "scopes": {"type": "array", "items": {"type": "string", "enum": sorted(VALID_SCOPES)}},
    "expires_days": {"type": "integer", "minimum": 1}, "arrival": {"enum": ["library", "queue", "education"]},
    "printer_id": {"type": "integer", "minimum": 1}, "cost_center_id": {"type": "integer", "minimum": 1},
}})], current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    """Create a personal token. For a slicer, choose only `submit:slicer` in `scopes`.
    Set `arrival` to `library` (default), `queue` with an optional `printer_id`, or
    `education` with a required `cost_center_id`. The full key is shown once.
    """
    import secrets
    raw_name = body.get("name", "")
    if not isinstance(raw_name, str):
        raise HTTPException(status_code=400, detail="Token name must be text")
    name = raw_name.strip()
    scopes = body.get("scopes", [])
    expires_days = body.get("expires_days")

    if not name:
        raise HTTPException(status_code=400, detail="Token name is required")
    if len(name) > 100:
        raise HTTPException(status_code=400, detail="Token name too long")
    if not isinstance(scopes, list) or not scopes or any(not isinstance(scope, str) for scope in scopes):
        raise HTTPException(status_code=400, detail="Select at least one valid token scope")
    invalid = set(scopes) - VALID_SCOPES
    if invalid:
        raise HTTPException(status_code=400, detail=f"Invalid scopes: {', '.join(invalid)}")
    display = bool(DISPLAY_SCOPES.intersection(scopes))
    if display:
        if current_user.get("_auth_kind") not in ("session_jwt", "bearer_jwt") or current_user["role"] not in ("admin", "operator"):
            raise HTTPException(403, "Sign in as an operator or administrator to create a TV display link.")
        if request.headers.get("Idempotency-Key"):
            raise HTTPException(400, "Create a display link without a retry key.")
        if not is_display(scopes):
            raise HTTPException(422, "A TV display link can only show the dashboard and optional camera pictures.")
        if expires_days is None:
            expires_days = 90
        if type(expires_days) is not int or not 1 <= expires_days <= 365:
            raise HTTPException(422, "Choose an expiry of 1 to 365 days.")
    if SQUARE_SETUP_SCOPE in scopes:
        raise HTTPException(403, "Create the token first, then grant Square setup permission from its token list entry")
    if "admin" in scopes and current_user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Only admins can create tokens with admin scope")
    # Phase 2 (v1.9.0): agent-surface mint-time role floor.
    # agent:write grants the 11 advertised write tools without requiring
    # operator role at request time — so the role gate MUST happen here,
    # at mint time. Otherwise a viewer could mint agent:write and bypass
    # operator role (require_any_scope has no role check). viewers may
    # mint agent:read because read routes already floor on viewer anyway.
    if "agent:write" in scopes and current_user["role"] not in ("admin", "operator"):
        raise OdinError(
            ErrorCode.permission_denied,
            "Only operators and admins can mint agent:write tokens",
            status=403,
        )

    if "write:production" in scopes and current_user["role"] not in ("admin", "operator"):
        raise HTTPException(403, "Only operators and admins can mint write:production tokens")

    if TAG_SCAN_SCOPE in scopes and current_user["role"] not in ("admin", "operator"):
        raise HTTPException(403, "Only operators and admins can mint write:tag_scan tokens")

    from core.api_token_policy import camera_scope_combination_error, camera_token_expiry_error, CAMERA_TOKEN_DEFAULT_DAYS
    if "read:cameras" in scopes:
        # Camera tokens live in OBS configs and copied URLs: camera-only, never
        # unbounded, and never longer than the default lifetime.
        refusal = camera_scope_combination_error(scopes) or camera_token_expiry_error(expires_days)
        if refusal:
            raise HTTPException(status_code=422, detail=refusal)
        if expires_days is None:
            expires_days = CAMERA_TOKEN_DEFAULT_DAYS
    from core.api_token_policy import SLICER_SCOPE, SLICER_TOKEN_SUFFIX
    destination = {}
    if SLICER_SCOPE in scopes:
        if scopes != [SLICER_SCOPE] or current_user.get("_auth_kind") not in ("bearer_jwt", "session_jwt"):
            raise HTTPException(403, "Sign in and create a key with only the slicer permission.")
        arrival = body.get("arrival", "library")
        printer_id, center_id = body.get("printer_id"), body.get("cost_center_id")
        if arrival not in ("library", "queue", "education"):
            raise HTTPException(422, "Choose the library, queue, or Education as the destination.")
        if printer_id is not None:
            if arrival != "queue" or type(printer_id) is not int or not 0 < printer_id <= 2147483647:
                raise HTTPException(422, "Choose a printer for a queue key.")
            from core.ams_mapping import accessible_printer
            accessible_printer(db, printer_id, current_user)
        if arrival == "education":
            if type(center_id) is not int or not 0 < center_id <= 2147483647:
                raise HTTPException(422, "Choose a cost center for this key.")
            from modules.organizations.services import check_slicer_education
            from core.slicer_tokens import check_action
            check_action(db, current_user, "upload.upload")
            check_slicer_education(db, current_user, center_id)
        elif center_id is not None:
            raise HTTPException(422, "Choose Education to set a cost center.")
        destination = {"arrival": arrival, "printer_id": printer_id, "cost_center_id": center_id}
    elif any(k in body for k in ("arrival", "printer_id", "cost_center_id")):
        raise HTTPException(422, "Choose the slicer permission to set an arrival destination.")
    expires_at = None
    if expires_days is not None:
        if isinstance(expires_days, bool) or not isinstance(expires_days, int) or expires_days <= 0:
            raise HTTPException(status_code=400, detail="Expiry days must be a positive integer")
        try:
            expires_at = datetime.now(timezone.utc) + timedelta(days=expires_days)
        except (OverflowError, ValueError):
            raise HTTPException(status_code=400, detail="Expiry is out of range") from None
    parent_expiry = current_user.get("_token_expires_at")
    if current_user.get("_auth_kind") == "user_api_token" and parent_expiry is not None:
        try:
            parent = datetime.fromisoformat(parent_expiry) if isinstance(parent_expiry, str) else parent_expiry
            if parent.tzinfo is None:
                parent = parent.replace(tzinfo=timezone.utc)
            if parent <= datetime.now(timezone.utc):
                raise ValueError("Expired parent")
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=403, detail="Parent credential expiry is invalid") from None
        expires_at = min(expires_at, parent) if expires_at is not None else parent

    if display:
        # Bind the original group inside the hashed value. Moving the owner
        # must not silently move an existing wall screen into another group.
        raw_token = f"tv_{secrets.token_urlsafe(32)}.{current_user.get('group_id')}"
    else:
        raw_token = f"odin_{secrets.token_urlsafe(32)}"
        if destination:
            raw_token += SLICER_TOKEN_SUFFIX
    token_prefix = raw_token[:10]
    token_hash_val = hash_password(raw_token)

    insert_sql = """INSERT INTO api_tokens (user_id, name, token_hash, token_prefix, scopes, expires_at)
                       VALUES (:user_id, :name, :token_hash, :prefix, :scopes, :expires_at)"""
    params = {"user_id": current_user["id"], "name": name, "token_hash": token_hash_val,
              "prefix": token_prefix, "scopes": json.dumps(scopes), "expires_at": expires_at}
    token_id = execute_insert_returning_id(db, insert_sql, params)
    if destination:
        db.execute(text("UPDATE api_tokens SET arrival=:arrival,printer_id=:printer_id,cost_center_id=:cost_center_id "
                        "WHERE id=:id"), {**destination, "id": token_id})
    db.flush()
    if display:
        log_audit(db, "display_link_created", "api_token", token_id, {"name": name})
    else:
        log_audit(db, "api_token_created", "api_token", token_id, f"Token '{name}' created")
    db.commit()

    return {
        "id": token_id, "name": name, "token": raw_token, "prefix": token_prefix,
        **destination, "scopes": scopes, "expires_at": expires_at.isoformat() if expires_at else None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


SESSION_KINDS = ('jwt', 'session_jwt', 'bearer_jwt')


# Any valid scoped token may list its owner's token metadata.
@router.get("/tokens", tags=["API Tokens"], dependencies=[Depends(handler_enforces_token_scope())])
def list_api_tokens(current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db),
                    managed_square_setup: bool = False, managed_displays: bool = False, managed_slicers: bool = False):
    """Include other owners' managed keys only for signed-in administrators."""
    rows = db.execute(text(
        "SELECT id, name, token_prefix, scopes, expires_at, last_used_at, created_at, arrival, printer_id, cost_center_id "
        "FROM api_tokens WHERE user_id = :uid ORDER BY created_at DESC"),
        {"uid": current_user["id"]}).fetchall()
    tokens = [{
        "id": r.id, "name": r.name, "prefix": r.token_prefix,
        **({"arrival": r.arrival, "printer_id": r.printer_id, "cost_center_id": r.cost_center_id} if r.arrival else {}),
        "scopes": parse_token_scopes(r.scopes) or [],
        "expires_at": r.expires_at, "last_used_at": r.last_used_at, "created_at": r.created_at,
    } for r in rows]
    if managed_square_setup and current_user.get("role") == "admin" and current_user.get("_auth_kind") in SESSION_KINDS:
        rows = db.execute(text(
            "SELECT t.id, t.name, t.scopes, u.username FROM api_tokens t JOIN users u ON u.id=t.user_id "
            "WHERE t.user_id<>:uid AND (:platform OR u.group_id=:gid) AND t.scopes LIKE :pattern ORDER BY t.id"),
            {"uid": current_user["id"], "gid": current_user.get("group_id"), "platform": _is_superadmin(current_user),
             "pattern": "%" + SQUARE_SETUP_SCOPE + "%"}).all()
        tokens.extend({"id": r.id, "name": r.name, "owner_username": r.username, "scopes": [SQUARE_SETUP_SCOPE]}
                      for r in rows if SQUARE_SETUP_SCOPE in (parse_token_scopes(r.scopes) or []))
    if managed_displays and current_user["role"] == "admin" and current_user.get("_auth_kind") in SESSION_KINDS:
        rows = db.execute(text(
            "SELECT t.id, t.name, t.scopes, t.expires_at, u.username FROM api_tokens t JOIN users u ON u.id=t.user_id "
            "WHERE t.user_id<>:uid AND (u.group_id=:gid OR (u.group_id IS NULL AND :ungrouped)) "
            "AND t.scopes LIKE :pattern ORDER BY t.id"),
            {"uid": current_user["id"], "gid": current_user.get("group_id"),
             "ungrouped": current_user.get("group_id") is None, "pattern": "%display:tv%"}).all()
        tokens.extend({"id": r.id, "name": r.name, "owner_username": r.username, "expires_at": r.expires_at,
                       "scopes": scopes} for r in rows if is_display(scopes := parse_token_scopes(r.scopes)))
    if current_user.get("_auth_kind") in SESSION_KINDS:
        add_settings(db, current_user, tokens, managed_slicers)
    return tokens


@router.put("/tokens/{token_id}/drop-folder", tags=["API Tokens"], dependencies=[Depends(require_interactive_session())])
def set_drop_folder(token_id: int, body: DropSettings, current_user: dict = Depends(require_role("viewer")),
                    db: Session = Depends(get_db)):
    return configure(db, current_user, token_id, body)


class SquareSetupGrant(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool


@router.put("/tokens/{token_id}/square-setup", tags=["API Tokens"], dependencies=[Depends(require_interactive_session())])
async def set_square_setup_grant(token_id: int, body: SquareSetupGrant,
                                 current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    """An administrator may delegate only their own named token; scopes stay in api_tokens."""
    # Unlike the legacy credential guard, this grant requires known session provenance.
    if current_user.get('_auth_kind') not in SESSION_KINDS:
        raise HTTPException(403, "Sign in to change Square setup permission")
    owner_id = db.execute(text("SELECT user_id FROM api_tokens WHERE id=:id"), {"id": token_id}).scalar()
    if owner_id is None or (body.enabled and owner_id != current_user["id"]):
        raise HTTPException(404, "Token not found")
    # Serialize grants with account changes, including deletion and demotion.
    accounts = lock_accounts(db, current_user["id"], owner_id)
    actor, account = accounts.get(current_user["id"]), accounts.get(owner_id)
    if not actor or not actor["is_active"] or actor["role"] != "admin":
        raise HTTPException(403, "Sign in as an administrator to change Square setup access.")
    if account is None or not _check_org_admin_access(actor, account["group_id"]):
        raise HTTPException(403, "Cannot change tokens outside your group")
    row = db.execute(text("SELECT id, name, user_id, scopes, expires_at FROM api_tokens WHERE id=:id AND user_id=:uid"),
                     {"id": token_id, "uid": owner_id}).first()
    if row is None:
        raise HTTPException(404, "Token not found")
    if body.enabled:
        require_square_setup_available(db)
        if not can_manage_square(db, actor):
            raise HTTPException(403, "You need the Manage Square permission to grant Square setup access.")
        check_grant_expiry(row.expires_at)
    scopes = parse_token_scopes(row.scopes)
    if is_display(scopes):
        raise HTTPException(409, "A TV display link cannot have other permissions.")
    if scopes and "submit:slicer" in scopes:
        raise HTTPException(409, "A slicer key can only send files.")
    if not scopes or 'read:cameras' in scopes:
        raise HTTPException(409, "Create a valid token for Square setup; camera tokens cannot have other permissions")
    if (SQUARE_SETUP_SCOPE in scopes) != body.enabled:
        scopes = set_scopes(db, row, scopes, body.enabled, current_user)
        db.commit()
    return {"id": token_id, "scopes": scopes if owner_id == current_user["id"] else []}


@router.delete("/tokens/{token_id}", tags=["API Tokens"], dependencies=[Depends(require_interactive_session())])
async def revoke_api_token(token_id: int, current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    row = db.execute(text("SELECT * FROM api_tokens WHERE id = :id AND user_id = :uid"),
                     {"id": token_id, "uid": current_user["id"]}).fetchone()
    if not row:
        if current_user["role"] == "admin":
            row = db.execute(text("SELECT * FROM api_tokens WHERE id = :id"), {"id": token_id}).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Token not found")
        target_user = db.execute(text("SELECT group_id FROM users WHERE id = :uid"), {"uid": row.user_id}).fetchone()
        if (not target_user or not _check_org_admin_access(current_user, target_user.group_id)
                or (is_display(parse_token_scopes(row.scopes)) and target_user.group_id != current_user.get("group_id"))):
            raise HTTPException(status_code=403, detail="Cannot revoke tokens outside your group")

    clear_health(db, row._mapping.get("drop_folder"))
    db.execute(text("DELETE FROM api_tokens WHERE id = :id"), {"id": token_id})
    if is_display(parse_token_scopes(row.scopes)):
        log_audit(db, "display_link_revoked", "api_token", token_id, {"name": row.name})
    else:
        log_audit(db, "api_token_revoked", "api_token", token_id, f"Token '{row.name}' revoked")
    db.commit()
    return {"status": "ok"}


# ============== Print Quotas ==============

@router.get("/budgets/current", tags=["Quotas"])
def current_budget(current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    require_feature("print_quotas")
    group = current_user.get("group_id")
    org, settings = budget_scope(db, group)
    can_edit = current_user["role"] == "admin" and (group is None or org is not None)
    return {**budget_state(db, org, settings=settings), "can_edit": can_edit}


@router.get("/admin/budgets/unscoped", tags=["Quotas"])
def get_unscoped_budget(current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    require_feature("print_quotas")
    return budget_settings(db, None)


@router.put("/admin/budgets/unscoped", tags=["Quotas"])
def set_unscoped_budget(body: dict, current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    require_feature("print_quotas")
    if set(body) - BUDGET_KEYS or not body:
        raise HTTPException(422, "Set a monthly amount or choose how to handle prints over budget.")
    validate_budget(body)
    # Create or lock the same settings row used for admission, then merge a partial edit.
    db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,'{}') "
                    "ON CONFLICT(key) DO UPDATE SET key=excluded.key"), {"key": UNSCOPED_KEY})
    settings = {**budget_settings(db, None), **body}
    db.execute(text("UPDATE system_config SET value=:value WHERE key=:key"),
               {"key": UNSCOPED_KEY, "value": json.dumps(settings)})
    log_audit(db, "budget_updated", "system_config", details=settings)
    db.commit()
    return settings


@router.get("/quotas", tags=["Quotas"])
async def get_my_quota(current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    """Get current user's quota config and usage."""
    require_feature("print_quotas")
    period = current_user.get("quota_period") or "monthly"
    # A read: a missing period row means zero usage; charging creates it.
    usage = _get_quota_usage(db, current_user["id"], period, create=False)
    return {
        "quota_grams": current_user.get("quota_grams"),
        "quota_hours": current_user.get("quota_hours"),
        "quota_jobs": current_user.get("quota_jobs"),
        "quota_period": period,
        "usage": {"grams_used": usage["grams_used"], "hours_used": usage["hours_used"], "jobs_used": usage["jobs_used"]},
        "period_key": usage["period_key"],
    }


@router.get("/admin/quotas", tags=["Quotas"])
async def admin_list_quotas(current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    """Admin: list all users' quota config and usage."""
    require_feature("print_quotas")
    if _is_superadmin(current_user):
        users = db.execute(text(
            "SELECT id, username, quota_grams, quota_hours, quota_jobs, quota_period FROM users WHERE is_active IS TRUE"
        )).fetchall()
    else:
        users = db.execute(text(
            "SELECT id, username, quota_grams, quota_hours, quota_jobs, quota_period FROM users "
            "WHERE is_active IS TRUE AND group_id = :gid"),
            {"gid": current_user["group_id"]}).fetchall()
    result = []
    for u in users:
        period = u.quota_period or "monthly"
        usage = _get_quota_usage(db, u.id, period)
        result.append({
            "user_id": u.id, "username": u.username,
            "quota_grams": u.quota_grams, "quota_hours": u.quota_hours,
            "quota_jobs": u.quota_jobs, "quota_period": period,
            "usage": {"grams_used": usage["grams_used"], "hours_used": usage["hours_used"], "jobs_used": usage["jobs_used"]},
        })
    return result


@router.put("/admin/quotas/{user_id}", tags=["Quotas"])
async def admin_set_quota(user_id: int, body: QuotaUpdateRequest, current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    """Admin: set quotas for a user."""
    require_feature("print_quotas")
    user = db.execute(text("SELECT id, group_id FROM users WHERE id = :id"), {"id": user_id}).fetchone()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    # Org-scoped admin: verify target user is in their group
    if not _is_superadmin(current_user):
        if not _check_org_admin_access(current_user, user.group_id):
            raise HTTPException(status_code=403, detail="Cannot set quotas for users outside your group")

    body_data = body.model_dump(exclude_unset=True)
    sets = []
    params = {"id": user_id}
    for field in ["quota_grams", "quota_hours", "quota_jobs", "quota_period"]:
        if field in body_data:
            sets.append(f"{field} = :{field}")
            params[field] = body_data[field]

    if sets:
        db.execute(text(f"UPDATE users SET {', '.join(sets)} WHERE id = :id"), params)  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
        db.flush()

    log_audit(db, "quota_updated", "user", user_id, f"Quotas updated: {body_data}")
    db.commit()
    return {"status": "ok"}


# ============== GDPR Data Export & Erasure ==============

@router.get("/users/{user_id}/export", tags=["GDPR"], dependencies=[Depends(require_interactive_session())])
async def export_user_data(user_id: int, current_user: dict = Depends(require_role("viewer")), db: Session = Depends(get_db)):
    """Export all personal data for a user (GDPR Article 20)."""
    if current_user["id"] != user_id and current_user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Can only export your own data")

    user = db.execute(text("SELECT * FROM users WHERE id = :id"), {"id": user_id}).fetchone()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Org-scoped admin exporting another user: verify they're in the same group
    if current_user["id"] != user_id and not _is_superadmin(current_user):
        if not _check_org_admin_access(current_user, dict(user._mapping).get("group_id")):
            raise HTTPException(status_code=403, detail="Cannot export data for users outside your group")

    u = dict(user._mapping)
    u.pop("password_hash", None)
    u.pop("mfa_secret", None)
    u.pop("mfa_last_totp_step", None)

    jobs = [dict(r._mapping) for r in db.execute(text("SELECT * FROM jobs WHERE submitted_by = :uid"), {"uid": user_id}).fetchall()]
    # Queue jobs created by operators need no approval and have no submitted_by.
    # They still belong in the personal export through their charge attribution.
    charged_jobs = [dict(r._mapping) for r in db.execute(
        text("SELECT * FROM jobs WHERE charged_to_user_id = :uid"), {"uid": user_id}).fetchall()]
    audit = [dict(r._mapping) for r in db.execute(
        text("SELECT * FROM audit_logs WHERE entity_type = 'user' AND entity_id = :uid ORDER BY timestamp DESC LIMIT 1000"),
        {"uid": user_id}).fetchall()]
    # Actions the user performed (any entity), not only entries about the account.
    actions = [dict(r._mapping) for r in db.execute(
        text("SELECT id, timestamp, action, entity_type, entity_id, details, ip_address FROM audit_logs "
             "WHERE actor_user_id = :uid AND (entity_type IS NULL OR entity_type != 'user' "
             "OR entity_id IS NULL OR entity_id != :uid) "
             "ORDER BY timestamp DESC LIMIT 1000"),
        {"uid": user_id}).fetchall()]
    if not _is_superadmin(current_user):
        for row in audit:
            for field in ("actor_user_id", "actor_username", "actor_auth_kind"):
                row.pop(field, None)
    sessions_data = [dict(r._mapping) for r in db.execute(
        text("SELECT id, ip_address, user_agent, created_at, last_seen_at FROM active_sessions WHERE user_id = :uid"),
        {"uid": user_id}).fetchall()]
    prefs = [dict(r._mapping) for r in db.execute(text("SELECT * FROM alert_preferences WHERE user_id = :uid"), {"uid": user_id}).fetchall()]
    api_tokens_data = [dict(r._mapping) for r in db.execute(
        text("SELECT id, name, scopes, created_at, last_used_at, expires_at FROM api_tokens WHERE user_id = :uid"),
        {"uid": user_id}).fetchall()]
    quota_data = [dict(r._mapping) for r in db.execute(
        text("SELECT period_key, grams_used, hours_used, jobs_used, updated_at FROM quota_usage WHERE user_id = :uid"),
        {"uid": user_id}).fetchall()]
    def _rows(statement):
        return [dict(r._mapping) for r in db.execute(text(statement), {"uid": user_id}).fetchall()]

    alerts_data = _rows("SELECT id, alert_type, severity, title, message, is_read, is_dismissed, printer_id, job_id, "
                        "spool_id, created_at, metadata_json FROM alerts WHERE user_id = :uid ORDER BY created_at DESC")
    push_subscriptions_data = _rows("SELECT id, endpoint, created_at FROM push_subscriptions WHERE user_id = :uid")
    push_devices_data = _rows("SELECT id, device_id, platform, token, live_activity_token, preferences_json, "
                              "created_at, last_seen_at FROM push_devices WHERE user_id = :uid")
    archives_data = _rows("SELECT id, job_id, printer_id, print_name, status, started_at, completed_at, "
                          "actual_duration_seconds, filament_used_grams, cost_estimate, notes, tags, created_at "
                          "FROM print_archives WHERE user_id = :uid ORDER BY created_at DESC")
    uploads_data = _rows("SELECT id, filename, original_filename, project_name, total_weight_grams, printer_model, "
                         "storage_bytes, uploaded_at FROM print_files WHERE created_by = :uid ORDER BY uploaded_at DESC")
    projects_data = _rows("SELECT id, name, description, status, created_at, updated_at FROM projects "
                          "WHERE created_by = :uid ORDER BY created_at DESC")
    classroom_identity = [dict(r._mapping) for r in db.execute(
        text(
            "SELECT org_id, provider_user_id, normalized_email, state, last_seen_at, created_at "
            "FROM classroom_roster_identities WHERE user_id=:uid"
        ),
        {"uid": user_id},
    ).fetchall()]
    classroom_memberships = [dict(r._mapping) for r in db.execute(
        text(
            "SELECT m.provider_course_id, m.course_name, c.display_name AS cost_center_name, "
            "g.role, g.state, g.granted_at, g.revoked_at "
            "FROM education_cost_center_grants g "
            "JOIN classroom_course_mappings m ON m.cost_center_id=g.cost_center_id AND m.org_id=g.org_id "
            "JOIN education_cost_centers c ON c.id=g.cost_center_id "
            "WHERE g.user_id=:uid ORDER BY m.provider_course_id, g.role"
        ),
        {"uid": user_id},
    ).fetchall()]

    from modules.organizations.mfa_recovery import export_codes
    from modules.organizations.education_training_policy import export_training_data
    from modules.organizations.education_roster_privacy import export_roster
    from modules.organizations.education_classes_privacy import export_classes
    from modules.organizations.education_program_records import export_program_records
    from core.traceability_privacy import export_personal
    from core.controlled_siem_privacy import export_acknowledgements
    from modules.organizations.education_term_privacy import export_term_data
    export = {
        "controlled_siem_acknowledgements": export_acknowledgements(db, user_id),
        "term_retention": export_term_data(db, user_id),
        "traceability": export_personal(db, user_id, current_user),
        "training": export_training_data(db, user_id),
        "education_program_reports": export_program_records(db, user_id),
        "education_roster": export_roster(db, user_id),
        "education_classes": export_classes(db, user_id),
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "user": u,
        "jobs_submitted": jobs,
        "jobs_charged": charged_jobs,
        "audit_log_entries": audit,
        "audit_actions_performed": actions,
        "alerts": alerts_data,
        "push_subscriptions": push_subscriptions_data,
        "push_devices": push_devices_data,
        "print_archives": archives_data,
        "uploaded_print_files": uploads_data,
        "projects": projects_data,
        "active_sessions": sessions_data,
        "alert_preferences": prefs,
        "api_tokens": api_tokens_data,
        "mfa_recovery_codes": export_codes(db, user_id),
        "quota_usage": quota_data,
        "controlled_part_changes": _rows("SELECT 'file' AS resource_type,file_id AS resource_id,reason FROM controlled_files WHERE changed_by=:uid UNION ALL SELECT 'job' AS resource_type,job_id AS resource_id,reason FROM controlled_jobs WHERE changed_by=:uid"),
        "classroom_identity": classroom_identity,
        "classroom_memberships": classroom_memberships,
    }

    from core.controlled_redaction import redact_export
    export = redact_export(db, current_user, export)
    for alert in export["alerts"]:
        alert.pop("metadata_json", None)  # Used for redaction only.
    export["controlled_audience_memberships"] = _rows("SELECT audience_id FROM controlled_audience_members WHERE user_id=:uid")
    log_audit(db, "gdpr_export", "user", user_id, f"Data exported for user {user.username}")
    db.commit()
    return export


@router.delete("/users/{user_id}/erase", tags=["GDPR"], dependencies=[Depends(require_interactive_session())])
async def erase_user_data(user_id: int, current_user: dict = Depends(require_role("admin")), db: Session = Depends(get_db)):
    from starlette.concurrency import run_in_threadpool
    from modules.organizations.gdpr_erasure import erase_user_data_sync
    return await run_in_threadpool(erase_user_data_sync, user_id, current_user, db)


@router.post("/display/session", tags=["Auth"])
@limiter.limit("10/minute")
def start_display(request: Request, body: dict, db: Session = Depends(get_db)):
    """Exchange the fragment credential. Never put the link in a cookie or response."""
    import re
    from fastapi.responses import JSONResponse
    from core.audit_actor import bind_verified_actor
    from core.audit_views import audit_view
    from core.auth import create_access_token
    from core.config import settings
    from core.dependencies import resolve_user_api_token
    from core.display_session import COOKIE, COOKIE_PATH, LIFETIME, claims
    from core.remote_access import session_cookie_secure
    raw = body.get("token")
    if not isinstance(raw, str) or not re.fullmatch(r"tv_[A-Za-z0-9_-]{43}\.(?:None|[0-9]{1,19})", raw):
        raise HTTPException(401, "This display link is no longer valid")
    owner = resolve_user_api_token(raw, db, request, for_display=True)
    if not owner:
        raise HTTPException(401, "This display link is no longer valid")
    bind_verified_actor(db, owner)
    owner["_display_cameras"] = "display:cameras" in owner["_token_scopes"]
    audit_view(db, "display_session_started", "api_token", owner["_token_id"])
    response = JSONResponse({"id": owner["_token_id"], "cameras": owner["_display_cameras"]})
    response.set_cookie(COOKIE, create_access_token(claims(owner), LIFETIME), path=COOKIE_PATH,
                        httponly=True, secure=session_cookie_secure(request, settings), samesite="strict",
                        max_age=int(LIFETIME.total_seconds()))
    return response
