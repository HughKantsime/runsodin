"""Printer reservations on the farm calendar."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core import printer_reservations as bookings
from core.db import get_db
from core.dependencies import log_audit
from core.rbac import check_org_access, require_role, should_filter_org
from license_manager import require_feature
from modules.printers.models import Printer, PrinterReservation

router = APIRouter(tags=["Printers"])


class ReservationInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    org_id: int | None = Field(None, gt=0)
    reserved_for_user_id: int | None = Field(None, gt=0)
    note: str = Field("", max_length=120)

    @model_validator(mode="after")
    def valid_window(self):
        duration = bookings.utc(self.ends_at) - bookings.utc(self.starts_at)
        if not timedelta(0) < duration <= timedelta(days=14):
            raise ValueError("Choose an end after the start and within 14 days.")
        return self


def require_calendar():
    access = bookings.mode()
    if access is None:
        require_feature("maintenance")
    return access


@router.get("/printers/reservations", response_model=list[bookings.ReservationView])
def list_reservations(start: datetime = Query(alias="from"), end: datetime = Query(alias="to"),
                      db: Session = Depends(get_db),
                      current_user=Depends(require_role("viewer", scope="read:printers"))):
    require_calendar()
    if bookings.utc(start) >= bookings.utc(end):
        raise HTTPException(422, "Choose an end after the start.")
    query = select(Printer.id)
    org = current_user.get("group_id")
    if should_filter_org(current_user, org):
        query = query.where((Printer.org_id == org) | Printer.org_id.is_(None) | Printer.shared.is_(True))
    return bookings.calendar(db, db.scalars(query), start, end, current_user)


def lock_printer(db, printer_id, actor, not_found="Printer not found."):
    from modules.jobs.services import lock_booking_printer
    printer = lock_booking_printer(db, printer_id)
    if not printer or not (check_org_access(actor, printer.org_id) or printer.shared):
        raise HTTPException(404, not_found)


def check_holder(db, body, actor):
    admin = actor["role"] == "admin"
    own_org = actor.get("group_id")
    uid, org = body.reserved_for_user_id, body.org_id
    if not actor.get("id"):
        raise HTTPException(403, "Sign in with a user account to reserve a printer.")
    if not admin and (uid not in (None, actor["id"]) or org not in (None, own_org)
                      or (uid is None and org is None)):
        raise HTTPException(403, "Choose yourself or your organisation.")
    if uid is not None:
        user = db.execute(text("SELECT group_id FROM users WHERE id=:id AND is_active IS TRUE"), {"id": uid}).first()
        if not user or (own_org and user.group_id != own_org):
            raise HTTPException(404, "Person not found.")
        if org is not None and user.group_id != org:
            raise HTTPException(422, "Choose a person in that organisation.")
    if org is not None:
        if (own_org and own_org != org) or not db.scalar(text("SELECT id FROM groups WHERE id=:id AND is_org IS TRUE"), {"id": org}):
            raise HTTPException(404, "Organisation not found.")


@router.post("/printers/{printer_id}/reservations", status_code=201, response_model=bookings.ReservationView)
def create_reservation(printer_id: int, body: ReservationInput, db: Session = Depends(get_db),
                       current_user=Depends(require_role("operator", scope="write:printers"))):
    if body.reserved_for_user_id is not None or body.org_id is not None:
        require_feature("print_quotas")
    else:
        require_calendar()
    lock_printer(db, printer_id, current_user)
    check_holder(db, body, current_user)
    start, end = bookings.utc(body.starts_at), bookings.utc(body.ends_at)
    if bookings.windows(db, [printer_id], start, end):
        raise HTTPException(409, "This printer already has a reservation during that time.")
    row = PrinterReservation(**body.model_dump(exclude={"starts_at", "ends_at"}), printer_id=printer_id,
                             starts_at=start, ends_at=end, created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                             created_by=current_user["id"])
    db.add(row)
    db.flush()
    log_audit(db, "printer.reservation_created", "printer", printer_id, {"reservation_id": row.id})
    result = bookings.calendar(db, [printer_id], start, end, current_user)[0]
    db.commit()
    return result


@router.delete("/printers/reservations/{reservation_id}")
def cancel_reservation(reservation_id: int, db: Session = Depends(get_db),
                       current_user=Depends(require_role("viewer", scope="write:printers"))):
    access = require_calendar()
    r = PrinterReservation
    table = bookings.reservations
    query = bookings.reservation_query(access).where(table.c.id == reservation_id)
    printer_id = db.scalar(query.with_only_columns(table.c.printer_id))
    if printer_id is None:
        raise HTTPException(404, "Reservation not found.")
    lock_printer(db, printer_id, current_user, "Reservation not found.")
    row = db.execute(query).first()
    if row is None:
        raise HTTPException(404, "Reservation not found.")
    if not bookings.can_cancel(row, current_user):
        raise HTTPException(403, "Only the creator or an administrator can cancel this reservation.")
    if row.cancelled_at is None:
        db.execute(r.__table__.update().where(r.id == row.id).values(cancelled_at=bookings.utc(datetime.now(timezone.utc))))
        log_audit(db, "printer.reservation_cancelled", "printer", printer_id, {"reservation_id": row.id})
    db.commit()
    return {"status": "cancelled"}
