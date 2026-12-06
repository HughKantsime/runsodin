"""Read current bookings and reservations while the caller owns the printer."""
from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import func, text
from sqlalchemy.engine import Row
from sqlalchemy.exc import OperationalError

from core import printer_reservations as calendar
from core.base import JobStatus
from modules.jobs import not_before
from modules.jobs.models import Job
from modules.printers.models import Printer


def sqlite_writer(db):
    # pysqlite does not start a transaction for SELECT or an outer SAVEPOINT.
    if db.get_bind().dialect.name == "sqlite" and not db.connection().connection.driver_connection.in_transaction:
        db.execute(text("BEGIN IMMEDIATE"))


def lock_booking_job(db, job_id):
    sqlite_writer(db)
    return db.query(Job).filter_by(id=job_id).with_for_update().populate_existing().first()


def lock_booking_printer(db, printer_id, *, skip_locked=False):
    # A planner can skip contention. Interactive edits use the same retry response
    # as a Timeline refit, without waiting behind a physical start holding the printer.
    try:
        return (db.query(Printer).filter_by(id=printer_id).populate_existing()
                .with_for_update(skip_locked=skip_locked, nowait=not skip_locked).first())
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":
            raise
        db.rollback()
        raise HTTPException(409, "The schedule is being updated. Try again in a moment.") from None


@dataclass
class Conflict:
    until: datetime | None
    job_id: int | None = None
    item_name: str | None = None
    reservation: Row | None = None


def booking_conflict(db, job, printer_id, start, end, *, reservation_end=None,
                     earliest_end=None, ready_at=None):
    """Check a half-open interval. A planner may extend it for setup or bed clearing."""
    start = calendar.utc(start)
    end = calendar.utc(end) if end is not None else None
    reservation_end = calendar.utc(reservation_end) if reservation_end is not None else end
    windows = calendar.windows(db, [printer_id], start, reservation_end).get(printer_id)
    if windows:
        uid = calendar.job_user(job)
        blocked = calendar.reservation_blocks(windows, uid, calendar.memberships(db, [job]).get(uid),
                                              start, reservation_end or datetime.max)
        if blocked:
            return Conflict(blocked.ends_at, reservation=blocked)

    # SQLite stores both offset-bearing text and ORM timestamps. Include ties in
    # its coarse SQL prefilter and compare exact instants below.
    def before(left, right):
        if db.get_bind().dialect.name == "sqlite":
            return func.julianday(left) <= func.julianday(right)
        return left < right

    # Older Education transitions have no recoverable interval. While still
    # scheduled (or printing), an untimed booking cannot safely release the lane.
    open_education = Job.scheduled_end.is_(None) & Job.id.in_(text(
        "SELECT job_id FROM education_submissions"))
    rows = db.query(Job.id, Job.item_name, Job.scheduled_start, Job.scheduled_end).filter(
        Job.printer_id == printer_id, Job.id != job.id,
        Job.status.in_([JobStatus.SCHEDULED, JobStatus.PRINTING]),
        (Job.scheduled_start.isnot(None) & Job.scheduled_end.isnot(None)) | open_education)
    if end is not None:
        rows = rows.filter(before(Job.scheduled_start, end) | Job.scheduled_start.is_(None))
    if earliest_end is not None:
        rows = rows.filter(before(calendar.utc(earliest_end), Job.scheduled_end) | open_education)
    conflict = None
    for row in rows:
        if end is not None and row.scheduled_start is not None and calendar.utc(row.scheduled_start) >= end:
            continue
        if row.scheduled_end is None:
            return Conflict(None, row.id, row.item_name)
        until = calendar.utc(ready_at(row.scheduled_end) if ready_at else row.scheduled_end)
        if until > start and (conflict is None or until > conflict.until):
            conflict = Conflict(until, row.id, row.item_name)
    return conflict


def immediate_booking(db, job_id, printer_id):
    """Start next needs the printer now, so it cannot accept a later free slot."""
    job = lock_booking_job(db, job_id)
    if job is None or job.printer_id != printer_id or lock_booking_printer(db, printer_id, skip_locked=True) is None:
        return None
    start = not_before.now_utc()
    duration = job.effective_duration
    end = start + timedelta(hours=duration) if duration is not None else None
    if booking_conflict(db, job, printer_id, start, end, earliest_end=start):
        return None
    return {"scheduled_start": start, "scheduled_end": end}
