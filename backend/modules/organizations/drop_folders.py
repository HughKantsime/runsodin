"""Interactive management of the local path attached to a slicer key."""
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import text

from core import drop_folders as folders
from core.api_token_policy import SLICER_SCOPE, parse_token_scopes
from core.audit import log_audit
from core.dependencies import api_token_expired
from modules.organizations.routes_users import _check_org_admin_access, _is_superadmin
from modules.organizations.square_setup_grants import lock_accounts


class DropSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    hold: StrictBool = True


def status(db, row, available):
    name = row.drop_folder
    active = bool(name and row.drop_hold is not None)
    result = {"available": available, "enabled": active, "hold": row.drop_hold != 0,
              "path": folders.display_path(name) if name else None, "warning": False}
    if active and available and not api_token_expired(row.expires_at):
        try:
            with folders.open_folder(name):
                pass
        except (OSError, ValueError):
            result["warning"] = True
    if name:
        last = db.execute(folders.pickups(name).limit(1)).first()
        if last:
            result.update(last_at=last.timestamp, last_result=last.action)
    return result


def add_settings(db, user, tokens, managed):
    available = folders.enabled(db) and not folders.education_plan()
    admin = available and managed and user["role"] == "admin"
    if not admin and not any(t["scopes"] == [SLICER_SCOPE] for t in tokens):
        return
    rows = db.execute(text(
        "SELECT t.id,t.user_id,t.scopes,t.name,t.arrival,t.printer_id,t.cost_center_id,t.expires_at,"
        "t.drop_folder,t.drop_hold,u.username FROM api_tokens t JOIN users u ON u.id=t.user_id "
        "WHERE t.arrival IS NOT NULL AND (t.user_id=:uid OR (:admin AND (:platform OR u.group_id=:gid)))"
    ), {"uid": user["id"], "admin": admin, "platform": _is_superadmin(user), "gid": user.get("group_id")})
    own = {t["id"]: t for t in tokens}
    for row in rows:
        if parse_token_scopes(row.scopes) != [SLICER_SCOPE]:
            continue
        if row.user_id != user["id"]:
            if row.arrival not in ("library", "queue"):
                continue
            entry = {"id": row.id, "owner_username": row.username, "name": row.name, "arrival": row.arrival,
                     "printer_id": row.printer_id, "scopes": [SLICER_SCOPE], "expires_at": row.expires_at}
            tokens.append(entry)
        elif row.id in own:
            entry = own[row.id]
        else:
            continue
        entry["drop"] = status(db, row, available and row.arrival in ("queue", "library"))


def configure(db, user, key_id, settings):
    owner = db.scalar(text("SELECT user_id FROM api_tokens WHERE id=:id"), {"id": key_id})
    if owner is None or (owner != user["id"] and user["role"] != "admin"):
        raise HTTPException(404, "Slicer key not found.")
    accounts = lock_accounts(db, user["id"], owner)
    actor, target = accounts.get(user["id"]), accounts.get(owner)
    if (not actor or not target or not actor["is_active"] or
            owner != user["id"] and (actor["role"] != "admin" or not _check_org_admin_access(actor, target["group_id"]))):
        raise HTTPException(403, "You cannot change this slicer key.")
    row = db.execute(text(
        "SELECT scopes, arrival, expires_at, drop_folder FROM api_tokens WHERE id=:id AND user_id=:owner"
    ), {"id": key_id, "owner": owner}).first()
    if not row or parse_token_scopes(row.scopes) != [SLICER_SCOPE]:
        raise HTTPException(404, "Slicer key not found.")
    folders.require_available(db, row.arrival)
    name = row.drop_folder
    if settings.enabled:
        if not target["is_active"] or api_token_expired(row.expires_at) or row.arrival not in ("library", "queue"):
            raise HTTPException(409, "Check your account and create a new slicer key.")
        name = name or f"key-{key_id}-{uuid4().hex}"
        try:
            with folders.open_folder(name, create=True):
                pass
        except (OSError, ValueError):
            raise HTTPException(409, "Ask an administrator to check the drop folder and its permissions.") from None
    updated = db.execute(text(
        "UPDATE api_tokens SET drop_folder=:name, drop_hold=:hold WHERE id=:id AND user_id=:owner"
    ), {"name": name, "hold": settings.hold if settings.enabled else None, "id": key_id, "owner": owner})
    if updated.rowcount != 1:
        raise HTTPException(404, "Slicer key not found.")
    log_audit(db, "drop_folder.updated", "api_token", key_id, settings.model_dump())
    db.commit()
    return {"id": key_id}
