"""Camera status for chamber cameras and relay streams."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from core import printer_camera_health
from core.db import get_db
from core.rbac import check_org_access, require_role
from core.request_worker import run_serially
from modules.printers.camera_urls import CHAMBER_CAMERA_SOURCE, get_camera_url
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


def _health_inputs(db, printer_id, current_user):
    printer = camera_printer(db, printer_id, current_user, allow_off=True)
    source = get_camera_url(printer) if printer.camera_enabled else None
    if source == CHAMBER_CAMERA_SOURCE:
        return printer_camera_health.read(printer_id, db), "access_code", None
    if source and source.startswith(("http://", "https://")):
        return printer_camera_health.read(printer_id, db), None, None
    if not source or not source.startswith(("rtsp://", "rtsps://")):
        return "unknown", None, None
    hint = "liveview" if printer.api_type == "bambu" and not printer.camera_url else None
    db.close()  # Release the request connection before waiting for the relay.
    return None, hint, source


@router.get("/cameras/{printer_id}/health", tags=["Cameras"])
async def camera_health(printer_id: int, db: Session = Depends(get_db),
                        current_user: dict = Depends(require_role("viewer", scope="read:printers"))):
    state, hint, source = await run_serially(_health_inputs, db, printer_id, current_user)
    if source:
        from modules.printers import relay_camera_health
        state = await relay_camera_health.check(printer_id, source)
    if state == "no_picture" and hint:
        return {"state": state, "hint": hint}
    return {"state": state}
