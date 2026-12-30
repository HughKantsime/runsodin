"""System backup routes with online creation and offline restore staging."""

import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from core.multipart_bounds import BoundedUploadRoute
from core.controlled_csrf import require_controlled_ack
from core.rbac import require_action
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from core.config import settings
from modules.system.audit_backup import companion
from modules.system.backup_failure_alerts import BackupBusy
from core.audit import audit_download
from core.db import get_db
from core.db_compat import sql
from core.dependencies import log_audit
from core.rbac import require_superadmin, require_interactive_session
from modules.system.backup_service import (
    MAX_BACKUP_BYTES,
    BackupValidationError,
    create_online_backup,
    paths_from_database_url,
    stage_restore,
)
from modules.system.postgres_backup_service import (
    create_postgres_backup,
    log_backup_refusal,
    postgres_paths,
    quarantined_restores,
    stage_postgres_restore,
)

router = APIRouter(route_class=BoundedUploadRoute)


def _sqlite_paths():
    if sql.is_postgres:
        raise HTTPException(
            status_code=501,
            detail="SQLite backup is unavailable for PostgreSQL; use pg_dump/pg_restore.",
        )
    try:
        return paths_from_database_url(settings.database_url)
    except BackupValidationError as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc


def _postgres_maintenance_config() -> tuple[str, str | None, str]:
    maintenance_url = os.getenv("DATABASE_MAINTENANCE_URL")
    maintenance_password_file = os.getenv("DATABASE_MAINTENANCE_PASSWORD_FILE")
    if not maintenance_url:
        raise HTTPException(
            status_code=503,
            detail="PostgreSQL backup validation requires DATABASE_MAINTENANCE_URL",
        )
    if not maintenance_password_file:
        raise HTTPException(
            status_code=503,
            detail=(
                "PostgreSQL backup validation requires a dedicated "
                "DATABASE_MAINTENANCE_PASSWORD_FILE"
            ),
        )
    return (
        maintenance_url,
        os.getenv("DATABASE_PASSWORD_FILE"),
        maintenance_password_file,
    )


def _backup_paths():
    return postgres_paths() if sql.is_postgres else _sqlite_paths()


@router.post("/backups/restore", tags=["System"], dependencies=[Depends(require_interactive_session())])
async def restore_backup(
    file: UploadFile = File(...),
    current_user: dict = Depends(require_superadmin(scope="admin")),
    db: Session = Depends(get_db),
    acknowledge_controlled: bool = False,
    request: Request = None,
):
    """Validate and stage a database restore for the next process start."""
    from core.controlled_exports import acknowledge_export
    if acknowledge_controlled:
        require_controlled_ack(request)
    acknowledge_export(db, current_user, acknowledge_controlled, 'restore', record=False)
    expected_suffix = ".dump" if sql.is_postgres else ".db"
    if not file.filename or not file.filename.lower().endswith(expected_suffix):
        raise HTTPException(
            status_code=400,
            detail=f"Only {expected_suffix} files are supported for this database",
        )
    descriptor, temporary_name = tempfile.mkstemp(prefix="odin-restore-upload-", suffix=".db")
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            size = 0
            while True:
                chunk = await file.read(min(1024 * 1024, MAX_BACKUP_BYTES - size + 1))
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_BACKUP_BYTES:
                    raise HTTPException(status_code=413, detail="Backup file too large")
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(0o600)
        if sql.is_postgres:
            maintenance_url, password_file, maintenance_password_file = (
                _postgres_maintenance_config()
            )
            result = await run_in_threadpool(
                stage_postgres_restore,
                temporary,
                settings.database_url,
                maintenance_url,
                actor_id=current_user.get("id"),
                password_file=password_file,
                maintenance_password_file=maintenance_password_file,
            )
        else:
            # Off the event loop: it waits on the restore lock, which a running backup holds.
            result = await run_in_threadpool(
                stage_restore,
                temporary,
                settings.database_url,
                actor_id=current_user.get("id"),
            )
    except BackupValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        temporary.unlink(missing_ok=True)
    acknowledge_export(db, current_user, acknowledge_controlled, 'restore')
    return {
        "status": "staged",
        "message": "Restore validated and staged. Restart ODIN to apply it offline.",
        "restart_required": True,
        "pre_restore_backup": result.get("pre_restore_backup"),
        "candidate_sha256": result.get("candidate_sha256"),
    }


@router.post("/backups", tags=["System"], dependencies=[Depends(require_interactive_session())])
def create_backup(current_user: dict = Depends(require_superadmin(scope="admin")), db: Session = Depends(get_db)):
    """Create and verify a restrictive SQLite online backup."""
    try:
        if sql.is_postgres:
            maintenance_url, password_file, maintenance_password_file = (
                _postgres_maintenance_config()
            )
            path, metadata = create_postgres_backup(
                settings.database_url,
                maintenance_url=maintenance_url,
                password_file=password_file,
                maintenance_password_file=maintenance_password_file,
            )
        else:
            path, metadata = create_online_backup(settings.database_url)
    except BackupBusy as exc:
        raise HTTPException(503, 'The database is busy. Try the backup again in a moment.',
                            headers={'Retry-After': '2'}) from exc
    except (BackupValidationError, OSError) as exc:
        from modules.system.backup_failure_alerts import backup_failure_reason
        if sql.is_postgres and isinstance(exc, BackupValidationError):
            log_backup_refusal(exc)
        _reason, message = backup_failure_reason(exc)
        raise HTTPException(status_code=500, detail=message) from exc
    log_audit(
        db,
        "backup_created",
        "system",
        details={"filename": path.name, "size_bytes": metadata["size_bytes"]},
    )
    db.commit()
    return {
        "filename": path.name,
        "audit_keys": companion(path).is_file(),
        "size_bytes": metadata["size_bytes"],
        "size_mb": round(int(metadata["size_bytes"]) / 1048576, 2),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/backups", tags=["System"])
def list_backups(current_user: dict = Depends(require_superadmin(scope="admin"))):
    paths = _backup_paths()
    if not paths.backups.exists():
        return []
    entries = [
        {
            "filename": item.name,
            "audit_keys": companion(item).is_file(),
            "size_bytes": item.stat().st_size,
            "size_mb": round(item.stat().st_size / 1048576, 2),
            "created_at": datetime.fromtimestamp(item.stat().st_mtime, tz=timezone.utc).isoformat(),
        }
        for item in sorted(
            paths.backups.glob(
                "odin_backup_*.dump" if sql.is_postgres else "odin_backup_*.db"
            ),
            reverse=True,
        )
    ]
    if sql.is_postgres:
        # Staged restores the startup coordinator refused before changing the database.
        for record in quarantined_restores():
            if record["archive"] is None:
                continue
            item = paths.backups / record["archive"]
            entries.insert(0, {
                "filename": item.name,
                "size_bytes": item.stat().st_size,
                "size_mb": round(item.stat().st_size / 1048576, 2),
                "created_at": record.get("failed_at") or datetime.fromtimestamp(item.stat().st_mtime, tz=timezone.utc).isoformat(),
                "quarantined": True,
                "reason": record.get("reason"),
                "action": record.get("action"),
            })
    return entries


_QUARANTINED_PREFIX = "failed_restore_"

# Routes that stage a database restore. They refuse API-token callers and require an
# interactive superadmin session (cert-fix-F's require_interactive_session on each);
# test_cert_F_B_credential_census pins every entry as enforced.
BACKUP_ROUTES_REQUIRING_INTERACTIVE = (
    ("POST", "/backups/restore"),
    ("POST", "/backups/{filename}/stage"),
)
BACKUPS_LINK = "/settings?tab=system#backups"


def active_system_notices() -> list[dict]:
    """Superadmin notices derived from current state; each clears when its cause is gone."""
    if not sql.is_postgres:
        return []
    notices = []
    for record in quarantined_restores():
        if record["archive"] is None:
            continue
        notices.append({
            "kind": "restore_quarantined",
            "severity": "critical",
            "title": "Database restore was not applied",
            "message": f"{record.get('reason')} {record.get('action') or ''} "
                       "Re-stage or delete the archive in Settings > System > Backups.".replace("  ", " "),
            "archive": record["archive"],
            "failed_at": record.get("failed_at"),
            "link": BACKUPS_LINK,
        })
    return notices


@router.get("/system/notices", tags=["System"])
def system_notices(current_user: dict = Depends(require_superadmin(scope="admin")), db: Session = Depends(get_db)):
    """Active system notices for superadmins (restore quarantine, license expiring, Pro trial ending)."""
    from modules.system.license_notices import license_notices
    from core.controlled_retention import pending_notice
    from modules.archives.services import recording_removal_notices
    from modules.system.update_check import update_notices
    user_id = current_user.get("id")
    return {"notices": active_system_notices() + license_notices(user_id) + pending_notice(db) + recording_removal_notices(db) + update_notices(db, user_id)}


@router.post("/system/notices/{kind}/dismiss", tags=["System"])
def dismiss_system_notice(kind: str, current_user: dict = Depends(require_superadmin(scope="admin")), db: Session = Depends(get_db)):
    """Dismiss a dismissible notice for the calling admin (the license expiry notices are)."""
    from modules.system.license_notices import DISMISSIBLE_KINDS, dismiss_license_notice
    if kind.startswith("update_available:"):
        from modules.system.update_check import dismiss_update
        dismiss_update(db, current_user["id"], kind.split(":", 1)[1])
        return {"status": "dismissed", "kind": kind}
    if kind not in DISMISSIBLE_KINDS:
        raise HTTPException(status_code=404, detail="Unknown or non-dismissible notice")
    if not dismiss_license_notice(kind, current_user.get("id")):
        raise HTTPException(status_code=404, detail="No active notice to dismiss")
    return {"status": "dismissed", "kind": kind}


def _safe_backup_path(filename: str) -> Path:
    paths = _backup_paths()
    candidate = (paths.backups / filename).resolve()
    expected_suffix = ".dump" if sql.is_postgres else ".db"
    allowed = filename.startswith("odin_backup_") or (sql.is_postgres and filename.startswith(_QUARANTINED_PREFIX))
    if (
        candidate.parent != paths.backups.resolve()
        or not allowed
        or candidate.suffix != expected_suffix
    ):
        raise HTTPException(status_code=400, detail="Invalid filename")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Backup not found")
    return candidate


def _download_backup(filename: str, current_user: dict = Depends(require_superadmin(scope="admin")), db: Session = Depends(get_db), acknowledge_controlled: bool = False, bundle: bool = False):
    from core.controlled_exports import acknowledge_export
    path = _safe_backup_path(filename)
    acknowledge_export(db, current_user, acknowledge_controlled, "backup")
    from modules.system.backup_api_export import download_response
    response = download_response(path, bundle)
    if isinstance(response, JSONResponse) and response.status_code == 202:
        return response
    try:
        # Refused/pending exports are not downloaded. Only record a fully
        # prepared artifact, before any successful response bytes are sent.
        audit_download(db, "backup.downloaded", "system", details={"filename": path.name, "bundle": bundle})
    except BaseException:
        response.discard()
        raise
    return response


@router.delete("/backups/{filename}", status_code=status.HTTP_204_NO_CONTENT, tags=["System"], dependencies=[Depends(require_interactive_session())])
def delete_backup(
    filename: str,
    current_user: dict = Depends(require_superadmin(scope="admin")),
    db: Session = Depends(get_db),
):
    path = _safe_backup_path(filename)
    from modules.system.audit_backup import companion
    companion(path).unlink(missing_ok=True)
    path.unlink()
    if path.name.startswith(_QUARANTINED_PREFIX):
        path.with_suffix(".json").unlink(missing_ok=True)
    log_audit(db, "backup_deleted", "system", details={"filename": path.name})
    db.commit()


@router.post("/backups/{filename}/stage", tags=["System"], dependencies=[Depends(require_interactive_session())])
def stage_existing_backup(
    filename: str,
    current_user: dict = Depends(require_superadmin(scope="admin")),
    db: Session = Depends(get_db),
    acknowledge_controlled: bool = False,
    request: Request = None,
):
    """Validate and stage a listed PostgreSQL backup (or quarantined restore) for the next start."""
    from core.controlled_exports import acknowledge_export
    if acknowledge_controlled:
        require_controlled_ack(request)
    acknowledge_export(db, current_user, acknowledge_controlled, 'restore_stage', record=False)
    if not sql.is_postgres:
        raise HTTPException(status_code=501, detail="Staging a listed backup is available for PostgreSQL")
    path = _safe_backup_path(filename)
    maintenance_url, password_file, maintenance_password_file = _postgres_maintenance_config()
    try:
        result = stage_postgres_restore(
            path,
            settings.database_url,
            maintenance_url,
            actor_id=current_user.get("id"),
            password_file=password_file,
            maintenance_password_file=maintenance_password_file,
        )
    except BackupValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if path.name.startswith(_QUARANTINED_PREFIX):
        # The staged copy replaces the quarantined pair.
        path.unlink(missing_ok=True)
        path.with_suffix(".json").unlink(missing_ok=True)
    log_audit(db, "restore_staged_from_list", "system", details={"filename": path.name, "candidate_sha256": result.get("candidate_sha256")})
    db.commit()
    acknowledge_export(db, current_user, acknowledge_controlled, 'restore_stage')
    return {
        "status": "staged",
        "message": "Restore validated and staged. Restart ODIN to apply it offline.",
        "restart_required": True,
        "candidate_sha256": result.get("candidate_sha256"),
    }


@router.get("/backups/{filename}", tags=["System"], dependencies=[Depends(require_interactive_session())])
def download_backup(filename: str, bundle: bool = False, current_user: dict = Depends(require_superadmin(scope="admin")), db: Session = Depends(get_db)):
    return _download_backup(filename, current_user, db, False, bundle=bundle)


@router.post("/backups/{filename}/acknowledge", dependencies=[Depends(require_interactive_session()), Depends(require_controlled_ack), Depends(require_action("settings.edit"))])
def acknowledge_download_backup(filename: str, bundle: bool = False, current_user: dict = Depends(require_superadmin(scope="admin")), db: Session = Depends(get_db)):
    return _download_backup(filename, current_user, db, True, bundle=bundle)
