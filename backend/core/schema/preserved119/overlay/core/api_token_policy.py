"""Shared allowlist and parsing for scoped API credentials."""
import json

SLICER_SCOPE = "submit:slicer"
# General perimeter-only endpoints admit odin_ carriers before route-level authentication.
# Keep their cheap rejection possible without weakening the random lookup prefix.
SLICER_TOKEN_SUFFIX = ".slicer"
SQUARE_SETUP_SCOPE = "write:square_setup"
TAG_SCAN_SCOPE = "write:tag_scan"

DISPLAY_SCOPES = frozenset({"display:tv", "display:cameras"})


def is_display(scopes):
    return bool(scopes) and "display:tv" in scopes and set(scopes) <= DISPLAY_SCOPES and len(set(scopes)) == len(scopes)


VALID_SCOPES = {
    *DISPLAY_SCOPES,
    "read", "write",
    # Explicit opt-in for inspected stock operations; broad write/admin do not imply it.
    "write:production",
    SQUARE_SETUP_SCOPE, SLICER_SCOPE,
    # Explicit opt-in for tag reader scans only; broad write/admin/write:spools do not imply it.
    TAG_SCAN_SCOPE,
    "read:printers", "write:printers",
    "read:jobs", "write:jobs",
    "read:spools", "write:spools",
    "read:models", "write:models",
    "read:analytics",
    # Camera images only (the OBS overlay stream); grants no other read.
    "read:cameras",
    "read:education", "write:education",
    # Phase 2 (v1.9.0): agent-surface scopes for the MCP tool layer.
    # agent:write grants routes that explicitly accept it. See
    # core/rbac.py::require_any_scope for enforcement. Minting these scopes
    # is role-gated (viewers can mint agent:read; only
    # operator+ can mint agent:write).
    "agent:read", "agent:write",
    "admin",
}

def parse_token_scopes(value):
    try:
        scopes = json.loads(value) if isinstance(value, str) else value
    except (ValueError, TypeError):
        return None
    if not isinstance(scopes, list) or not scopes or any(not isinstance(scope, str) or scope not in VALID_SCOPES for scope in scopes):
        return None
    if DISPLAY_SCOPES.intersection(scopes) and not is_display(scopes):
        return None
    if SLICER_SCOPE in scopes and scopes != [SLICER_SCOPE]:
        return None
    return scopes


def token_scope_granted(scopes, required):
    """Broad permissions never imply explicit production, Square or tag-scan delegation."""
    if required in DISPLAY_SCOPES or DISPLAY_SCOPES.intersection(scopes):
        return False
    if required in ("write:production", SQUARE_SETUP_SCOPE, TAG_SCAN_SCOPE, SLICER_SCOPE):
        return required in scopes
    if required in scopes or "admin" in scopes:
        return True
    action, separator, resource = required.partition(":")
    return bool(separator and resource and action in ("read", "write") and action in scopes)


# Compare the stored list in the same statement that replaces it. The runtime
# credential guard recognizes this statement only for exact scope subtraction.
SET_TOKEN_SCOPES_SQL = "UPDATE api_tokens SET scopes=:scopes WHERE id=:id AND user_id=:uid AND scopes=:previous"
REMOVE_INELIGIBLE_SETUP_SQL = (
    SET_TOKEN_SCOPES_SQL + " AND EXISTS (SELECT 1 FROM users WHERE users.id=api_tokens.user_id "
    "AND (role IS NULL OR role <> 'admin' OR is_active IS NOT TRUE))"
)


def can_manage_square(db, user):
    from core.rbac import _is_platform_superadmin
    from core.rbac_policy import action_roles
    return (user.get("role") == "admin" and
            (_is_platform_superadmin(user) or "admin" in action_roles(db, "products.square_manage")))


def require_square_setup_available(db):
    """Keep the existing products entitlement; delegation is off in Education mode."""
    from fastapi import HTTPException
    from core.education_mode import education_mode_enabled
    from license_manager import require_feature
    require_feature("products")
    if education_mode_enabled(db):
        raise HTTPException(403, "Square setup permission is unavailable in Education mode")


# Scopes that authenticate only the OBS overlay camera relay. A token holding
# nothing else is not a general credential: get_current_user refuses it on
# every route, whatever scope (or none) the route declares.
CAMERA_ONLY_SCOPES = frozenset({"read:cameras"})
CAMERA_TOKEN_DEFAULT_DAYS = 365  # default lifetime of a camera-only token


# read:cameras is strictly camera-only: it must be the token's only scope. A
# token that also reads printers (or everything) would be a general credential
# sitting in an OBS URL, and the overlay relay accepts nothing but camera-only
# tokens.


def camera_scope_combination_error(scopes):
    """Mint-time rule; returns an error message or None."""
    if "read:cameras" not in scopes:
        return None
    if set(scopes) != CAMERA_ONLY_SCOPES:
        return "read:cameras must be the token's only scope"
    return None


def camera_token_expiry_error(expires_days):
    """Camera tokens never outlive the default lifetime; a longer request is refused."""
    if isinstance(expires_days, int) and not isinstance(expires_days, bool) and expires_days > CAMERA_TOKEN_DEFAULT_DAYS:
        return f"read:cameras tokens expire within {CAMERA_TOKEN_DEFAULT_DAYS} days"
    return None


def is_camera_only(scopes) -> bool:
    return bool(scopes) and set(scopes) <= CAMERA_ONLY_SCOPES


TAG_SCAN_ONLY_SCOPES = frozenset({TAG_SCAN_SCOPE})


def is_tag_scan_only(scopes) -> bool:
    return bool(scopes) and set(scopes) <= TAG_SCAN_ONLY_SCOPES


def is_legacy_camera_combination(scopes) -> bool:
    """read:cameras together with other scopes: mintable only before the camera-only
    rule (never in a release). Such tokens are revoked."""
    return bool(scopes) and "read:cameras" in scopes and set(scopes) != CAMERA_ONLY_SCOPES


def revoke_legacy_camera_tokens(db) -> int:
    """Delete (ODIN's token revocation) every combined read:cameras token, with an audit
    row each. Idempotent; runs at startup. Returns how many were revoked."""
    from sqlalchemy import text
    from core.audit import log_audit
    rows = db.execute(text("SELECT id, user_id, scopes FROM api_tokens WHERE scopes LIKE :pattern"),
                      {"pattern": "%read:cameras%"}).fetchall()
    revoked = [row for row in rows if is_legacy_camera_combination(parse_token_scopes(row.scopes) or [])]
    for row in revoked:
        db.execute(text("DELETE FROM api_tokens WHERE id = :id"), {"id": row.id})
        log_audit(db, "api_token_revoked", "api_token", row.id,
                  {"reason": "legacy_camera_token", "user_id": row.user_id})
    db.commit()
    return len(revoked)


def revoke_invalid_displays(db):
    """Remove mixed or incomplete display grants, including unknown companion scopes."""
    from sqlalchemy import text
    from core.audit import log_audit
    rows = db.execute(text("SELECT id, scopes FROM api_tokens")).all()
    for row in rows:
        try:
            scopes = json.loads(row.scopes)
        except (ValueError, TypeError):
            continue
        if (isinstance(scopes, list) and any(s in DISPLAY_SCOPES for s in scopes if isinstance(s, str))
                and not is_display(parse_token_scopes(scopes))):
            db.execute(text("DELETE FROM api_tokens WHERE id=:id"), {"id": row.id})
            log_audit(db, "display_link_revoked", "api_token", row.id, {"reason": "invalid_scopes"})
    db.commit()
