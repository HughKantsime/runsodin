"""Apply changes to a locked account in the caller's audit transaction."""
from sqlalchemy import text

from modules.organizations.square_setup_grants import revoke_owner_grants


def apply_user_updates(db, user_id, updates, current_user, target):
    if updates.keys() - {"username", "email", "role", "is_active", "password_hash", "group_id"}:
        raise ValueError("Invalid user fields")
    role_changed = "role" in updates
    changes_access = role_changed or "is_active" in updates
    if changes_access and (not target["is_active"] or target["role"] != "admin"):
        # Clear grants retained by older versions before restoring access.
        revoke_owner_grants(db, user_id, current_user, "owner_previously_ineligible")
    if updates:
        set_clause = ", ".join(f"{k} = :{k}" for k in updates.keys())
        params = {**updates, 'id': user_id}
        db.execute(text(f"UPDATE users SET {set_clause} WHERE id = :id"), params)  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
        db.flush()
    if "is_active" in updates and not updates["is_active"]:
        revoke_owner_grants(db, user_id, current_user, "owner_deactivated")
    elif role_changed and updates["role"] != "admin":
        revoke_owner_grants(db, user_id, current_user, "owner_role_changed")
    if any(k in updates for k in ('role', 'group_id', 'is_active')):
        from modules.organizations.education_program_policy import deactivate_schedules
        deactivate_schedules(db)
