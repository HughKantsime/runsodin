"""Weekly printer availability in the farm's time zone."""
from fastapi import APIRouter, Depends, HTTPException, Path
from sqlalchemy import text
from sqlalchemy.orm import Session

from core import printer_availability as availability
from core.db import get_db
from core.dependencies import log_audit
from core.farm_time import farm_zone_source
from core.rbac import require_role
from license_manager import require_feature
from modules.printers.routes_maintenance_state import visible

router = APIRouter(tags=["Printers"])


def _response(db, value):
    return {**value, "timezone": farm_zone_source(db)[0], "licensed": availability.enabled()}


@router.get("/printers/{printer_id}/availability")
def get_availability(printer_id: int = Path(gt=0), db: Session = Depends(get_db),
                     current_user=Depends(require_role("viewer", scope="read:printers"))):
    visible(db, printer_id, current_user)
    return _response(db, availability.read(db, printer_id))


@router.put("/printers/{printer_id}/availability")
def set_availability(body: dict, printer_id: int = Path(gt=0), db: Session = Depends(get_db),
                     current_user=Depends(require_role("admin", scope="write:printers"))):
    visible(db, printer_id, current_user, write=True)
    require_feature("printer_availability")
    try:
        value = availability.validate(body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        # Serialize changes with admission, then check the locked printer's owner.
        db.execute(text("UPDATE printers SET is_active=is_active WHERE id=:id"), {"id": printer_id})
        db.expire_all()
        visible(db, printer_id, current_user, write=True)
        availability.save(db, printer_id, value, current_user.get("id"))
        log_audit(db, "printer.availability_updated", "printer", printer_id, {"enabled": value["enabled"]})
        response = _response(db, value)
        db.commit()
        return response
    except Exception:
        db.rollback()
        raise
