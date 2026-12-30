"""Authorization, namespace serialization and owned payload paths for generic uploads."""
from datetime import datetime, timezone
import os
import re
import uuid
import json
from typing import Optional
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from core.storage_space import print_file_storage_root
from core.api_token_policy import parse_token_scopes, token_scope_granted
from core.display_names import filename_stem
from core.errors import ErrorCode, OdinError
from core.model_preview_access import accessible_preview_file
from core.printer_identity import BAMBU_VARIANT_SUFFIXES
from core.rbac import check_org_write


ALLOWED_PRINT_FILE_EXTENSIONS = {".3mf", ".gcode", ".bgcode"}


def _lock_upload_workflow(db):
    # Serialize only this workflow's automatic name matching, not all model writers.
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET LOCAL lock_timeout = '5s'"))
        db.execute(text("SELECT pg_advisory_xact_lock(1330071886, 1)"))
    else:
        db.execute(text("UPDATE groups SET id=id WHERE id=-1"))


def _fresh_upload_actor(db, principal, required_scope="write:models"):
    _lock_upload_workflow(db)
    row = db.execute(text("SELECT id,role,group_id,is_active FROM users WHERE id=:id"),
                     {"id": principal["id"]}).fetchone()
    if (not row or not row.is_active or row.role != principal.get("role")
            or row.group_id != principal.get("group_id")):
        raise HTTPException(status_code=403, detail="Account changed; authenticate again before uploading")
    if "_drop_folder" in principal:
        from core.drop_folders import recheck_binding
        recheck_binding(db, principal)
    fresh = dict(principal)
    if principal.get("_auth_kind") == "user_api_token":
        token = db.execute(text("SELECT user_id,scopes,expires_at FROM api_tokens WHERE id=:id"),
                           {"id": principal.get("_token_id")}).fetchone()
        if not token or token.user_id != row.id:
            raise HTTPException(status_code=403, detail="Upload authorization is no longer available")
        if token.expires_at:
            try:
                expiry = datetime.fromisoformat(token.expires_at) if isinstance(token.expires_at, str) else token.expires_at
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                expired = expiry <= datetime.now(timezone.utc)
            except (TypeError, ValueError):
                expired = True
            if expired:
                raise HTTPException(status_code=403, detail="Upload authorization is no longer available")
        fresh["_token_scopes"] = parse_token_scopes(token.scopes) or []
        if not token_scope_granted(fresh["_token_scopes"], required_scope):
            raise HTTPException(status_code=403, detail="Upload authorization is no longer available")
    # Re-check the upload.upload permission against the fresh account row (the
    # role matrix is read again, so a change since the request began applies).
    from core.rbac import _check_token_scope, _is_platform_superadmin
    from core.rbac_policy import action_roles
    if not _is_platform_superadmin(fresh) and fresh.get("role") not in action_roles(db, "upload.upload"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    _check_token_scope(fresh, required_scope)
    return fresh


def _visible_upload_duplicate(db, file_hash, principal):
    from core.controlled_parts import file_visibility
    visible, values = file_visibility(principal, 'print_files.id')
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- file_visibility emits fixed policy SQL with a validated file alias; actor and file hash are bound
    candidates = db.execute(text("SELECT id FROM print_files WHERE file_hash=:hash "
                                 "AND LOWER(TRIM(file_hash)) = LOWER(TRIM(:hash)) AND " + visible + " ORDER BY id"),
                            {"hash": file_hash, **values}).fetchall()
    for candidate in candidates:
        try:
            row = accessible_preview_file(db, candidate.id, principal)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            continue
        return {"duplicate": True, "existing_file_id": row.id, "existing_file_name": row.filename}
    return None


def _owned_queue_file(db, file_hash, principal, ext):
    """The retained library row identifies the file even if its job savepoint rolled back."""
    from core.controlled_parts import policies
    from core.model_preview_access import is_education_owned_file
    from core.print_file_binding import target_printer
    candidates = db.execute(text(
        "SELECT f.id,f.model_id,f.stored_path,m.name FROM print_files f JOIN models m ON m.id=f.model_id "
        "WHERE f.file_hash=:hash AND LOWER(TRIM(f.file_hash)) = LOWER(TRIM(:hash)) "
        "AND f.created_by=:uid AND f.org_id IS NOT DISTINCT FROM :org "
        "AND m.org_id IS NOT DISTINCT FROM f.org_id ORDER BY f.id"
    ), {"hash": file_hash, "uid": principal["id"], "org": principal.get("group_id")})
    for row in candidates:
        if os.path.splitext(row.stored_path or "")[1].lower() != ext or not os.path.isfile(row.stored_path):
            continue
        if (not is_education_owned_file(db, row.id, row.stored_path)
                and target_printer(db, row.id) is None and not policies(db, "file", row.id)
                and not policies(db, "model", row.model_id)):
            return {"id": row.id, "model_id": row.model_id, "model_name": row.name}
    return None


def _own_upload_model(db, normalized_name, raw_name, org_id):
    from core.print_file_binding import job_file_id, target_printer
    from core.controlled_parts import policies
    candidates = text(
        "SELECT m.id FROM models m WHERE m.name=:name "
        "AND (m.org_id=:org OR (m.org_id IS NULL AND :org IS NULL)) "
        "AND NOT EXISTS (SELECT 1 FROM education_submissions s WHERE s.model_id=m.id) "
        "AND NOT EXISTS (SELECT 1 FROM print_files p WHERE (p.model_id=m.id OR p.id=m.print_file_id) "
        "AND (EXISTS (SELECT 1 FROM education_submissions s WHERE s.print_file_id=p.id) "
        "OR EXISTS (SELECT 1 FROM education_upload_operations o WHERE o.final_path=p.stored_path AND o.final_path IS NOT NULL))) "
    )
    # An upload may already belong to a raw-name model from before suffix normalization.
    for name in dict.fromkeys((raw_name, normalized_name)):
        matches = []
        for row in db.execute(candidates, {"name": name, "org": org_id}):
            if target_printer(db, job_file_id(db, row.id)) is None and not policies(db, 'model', row.id):
                matches.append(row)
                if len(matches) == 2:
                    break
        if len(matches) == 1:
            return matches[0]
    return None


def _new_upload_path(file_id, filename):
    root = print_file_storage_root()
    if not root.is_absolute():
        raise HTTPException(status_code=400, detail="Print file storage root must be an absolute path")
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r'[^a-zA-Z0-9._-]', '_', filename or "file")
    path = root / f"{file_id}_{uuid.uuid4().hex}_{safe_name}"
    return path


# Preserve compact suffixes such as "A1Mini" and "KobraS1".
_SUFFIX_NAMES = '|'.join(
    re.escape(model).replace(r'\ ', r'\s*')
    for model in sorted((*BAMBU_VARIANT_SUFFIXES, 'Kobra S1'), key=len, reverse=True)
)
_MODEL_SUFFIX = re.compile(rf'\s*[(\[_-]\s*(?:{_SUFFIX_NAMES})\s*[)\]]?\s*$', re.IGNORECASE)


def _normalize_model_name(name: str) -> str:
    """Strip printer model suffixes for variant matching."""
    stem = filename_stem(name)
    return _MODEL_SUFFIX.sub('', stem).strip() or stem


def _studio_print_notes(note: Optional[str], profile_metadata: Optional[dict]) -> Optional[str]:
    pieces = []
    if note:
        pieces.append(note)
    if profile_metadata:
        pieces.append("ODIN Studio profile_metadata: " + json.dumps(profile_metadata, sort_keys=True))
    return "\n\n".join(pieces) if pieces else None


def _validate_studio_print_file_name(filename: str) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in ALLOWED_PRINT_FILE_EXTENSIONS:
        raise OdinError(
            ErrorCode.validation_failed,
            "Only .3mf, .gcode, and .bgcode files are supported",
            status=400,
            retriable=False,
        )
    return ext


def _get_accessible_printer(db: Session, printer_id: int, current_user: dict, *, allow_shared=False):
    printer = db.execute(
        text("SELECT id, name, org_id, api_type, machine_type, is_active, shared, bed_x_mm, bed_y_mm FROM printers WHERE id = :id"),
        {"id": printer_id},
    ).fetchone()
    if not printer:
        raise OdinError(
            ErrorCode.printer_not_found,
            f"Printer {printer_id} not found",
            status=404,
            retriable=False,
        )
    if not (check_org_write(current_user, printer.org_id, operate=True) or (allow_shared and printer._mapping.get("shared"))):
        raise OdinError(
            ErrorCode.printer_not_found,
            f"Printer {printer_id} not found",
            status=404,
            retriable=False,
        )
    return printer
