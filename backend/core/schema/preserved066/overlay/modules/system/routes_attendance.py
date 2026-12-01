"""Individual changes to the farm's attended hours."""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import log_audit
from core.rbac import require_superadmin
from modules.system.schemas import AttendedException, AttendedHoursResponse

router = APIRouter()


def save_attendance(db, patch, exception=None):
    from core.attended_hours import (AttendanceEntryNotFound, AttendanceSaveConflict, ExpiredAttendanceEntry,
                                     MissingTimeOffset, set_attended_hours)
    try:
        return set_attended_hours(db, patch, exception=exception)
    except AttendanceSaveConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except AttendanceEntryNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except (MissingTimeOffset, ExpiredAttendanceEntry) as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/config/attended-hours/visits", response_model=AttendedHoursResponse, tags=["Config"])
@router.post("/config/attended-hours/visits/remove", response_model=AttendedHoursResponse, tags=["Config"])
@router.post("/config/attended-hours/absences", response_model=AttendedHoursResponse, tags=["Config"])
@router.post("/config/attended-hours/absences/remove", response_model=AttendedHoursResponse, tags=["Config"])
def edit_attended_exception(entry: AttendedException, request: Request,
                            current_user: dict = Depends(require_superadmin()), db: Session = Depends(get_db)):
    path = request.url.path
    remove = path.endswith("/remove")
    field = "visits" if path.removesuffix("/remove").endswith("/visits") else "away"
    saved = save_attendance(db, {}, (field, entry.model_dump(), remove))
    log_audit(db, "config.updated", "system", details={"keys": ["attended_hours"], "field": field})
    db.commit()
    return saved
