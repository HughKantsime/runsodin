"""Farm-wide delay before a printer offline alert."""
import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import log_audit
from core.rbac import require_action, require_role
from core.system_config_values import write_config_text
from modules.notifications.offline_alerts import SETTINGS_KEY, settings

router = APIRouter()


class OfflineSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grace_minutes: int = Field(strict=True, ge=2, le=60)


@router.get("/config/printer-offline", tags=["Config"])
def get_offline_settings(db: Session = Depends(get_db), user=Depends(require_role("admin"))):
    return settings(db)


@router.put("/config/printer-offline", tags=["Config"], dependencies=[Depends(require_role("admin"))])
def update_offline_settings(body: OfflineSettings, db: Session = Depends(get_db), user=Depends(require_action("settings.edit"))):
    updated = body.model_dump()
    write_config_text(db, SETTINGS_KEY, json.dumps(updated))
    log_audit(db, "printer_offline.updated", "settings", details=updated)
    db.commit()
    return updated
