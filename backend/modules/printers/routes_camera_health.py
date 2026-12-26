"""Camera status from local observations only."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from core import printer_camera_health
from core.db import get_db
from core.rbac import check_org_access, require_role
from modules.printers.bambu_chamber_camera import chamber_source
from modules.printers.models import Printer

router = APIRouter()


def camera_printer(db, printer_id, current_user, *, allow_off=False):
    from core.controlled_parts import assert_access
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer or (not check_org_access(current_user, printer.org_id) and not printer.shared):
        raise HTTPException(status_code=404, detail="Printer not found")
    if not printer.is_active or (not allow_off and not printer.camera_enabled):
        raise HTTPException(status_code=404, detail="Camera not found")
    assert_access(db, 'printer', printer_id, current_user)
    return printer


@router.get("/cameras/{printer_id}/health", tags=["Cameras"])
def camera_health(printer_id: int, db: Session = Depends(get_db),
                  current_user: dict = Depends(require_role("viewer", scope="read:printers"))):
    printer = camera_printer(db, printer_id, current_user, allow_off=True)
    if not printer.camera_enabled or not chamber_source(printer):
        return {"state": "unknown"}
    return {"state": printer_camera_health.read(printer_id, db)}
