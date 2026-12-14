"""Installation-wide timelapse storage policy and manual inspection."""
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StrictBool
from sqlalchemy.orm import Session

from core.audit import log_audit
from core.db import get_db
from core.rbac import require_superadmin
from core.system_config_values import write_config_text
from core.timelapse_frame_retirement import SETTING, enabled
from core.timelapse_manifest import ManifestUnavailable
from core.timelapse_media_lock import MediaGuardUnavailable
from modules.archives.services import timelapse_frame_storage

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
