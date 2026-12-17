"""Installation-wide timelapse storage policy and manual inspection."""
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from core.audit import log_audit
from core.db import get_db
from core.rbac import require_superadmin
from core.system_config_values import write_config_text
from core.timelapse_frame_retirement import SETTING, enabled
from core.timelapse_manifest import ManifestUnavailable
from core.timelapse_media_lock import MediaGuardUnavailable
from modules.archives.services import timelapse_frame_storage, archive_status, configure_archive, SameDisk

router = APIRouter()
TIMELAPSE_ROOT = Path('/data/timelapses')


class FrameSetting(BaseModel):
    remove_frames: StrictBool


@router.get('/config/timelapse-frames', tags=['Config'])
def get_frames(current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    return {'remove_frames': enabled(db)}


@router.put('/config/timelapse-frames', tags=['Config'])
def set_frames(body: FrameSetting, current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    write_config_text(db, SETTING, 'true' if body.remove_frames else 'false')
    log_audit(db, 'config.updated', 'system', details={'keys': [SETTING], SETTING: body.remove_frames})
    db.commit()
    return body


@router.get('/config/timelapse-frames/storage', tags=['Config'])
def storage(current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    try:
        return timelapse_frame_storage(db, TIMELAPSE_ROOT)
    except (MediaGuardUnavailable, ManifestUnavailable, OSError):
        raise HTTPException(503, 'Timelapse storage is unavailable. Try again shortly.') from None


class ArchiveSetting(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool
    same_disk: StrictBool = False
    remove_original: StrictBool = False
    days: int = Field(strict=True, ge=0, le=3650)


@router.get('/config/timelapse-archive', tags=['Config'])
def get_archive(current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    return archive_status(db, TIMELAPSE_ROOT)


@router.get('/config/timelapse-archive/unlisted', tags=['Config'])
def unlisted(current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    from modules.archives.services import unlisted_archive_files
    try:
        files = unlisted_archive_files(db, TIMELAPSE_ROOT)
        return {'count': len(files), 'files': files}
    except (ValueError, OSError, RuntimeError):
        raise HTTPException(503, 'Could not check the archive folder. Check its connection and try again.') from None


@router.put('/config/timelapse-archive', tags=['Config'])
def set_archive(body: ArchiveSetting, current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    try:
        configure_archive(db, TIMELAPSE_ROOT, body.enabled, body.days, same_disk=body.same_disk,
                          remove_original=body.remove_original)
    except SameDisk as error:
        raise HTTPException(409, {'code': 'same_disk', 'message': str(error)}) from None
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    log_audit(db, 'config.updated', 'system', details={
        'keys': ['timelapse_archive'], 'timelapse_archive': body.model_dump()})
    db.commit()
    return archive_status(db, TIMELAPSE_ROOT)
