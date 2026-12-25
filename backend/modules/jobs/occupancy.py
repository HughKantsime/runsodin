"""Read current bookings and reservations while the caller owns the printer."""
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, text
from sqlalchemy.engine import Connection, Row

from core import printer_availability, printer_reservations as calendar
from core.base import JobStatus
from modules.jobs import not_before, power_circuits, real_print_times
from modules.jobs.models import Job
from modules.printers.models import Printer


def sqlite_writer(db):
    # pysqlite does not start a transaction for SELECT or an outer SAVEPOINT.
    conn = db if isinstance(db, Connection) else db.connection()
    if conn.dialect.name == "sqlite" and not conn.connection.driver_connection.in_transaction:
        db.execute(text("BEGIN IMMEDIATE"))


def lock_booking_job(db, job_id):
    sqlite_writer(db)
    return db.query(Job).filter_by(id=job_id).with_for_update().populate_existing().first()


def lock_booking_printer(db, printer_id, *, skip_locked=False):
    # Take the destination before the job. Planners skip busy destinations.
    sqlite_writer(db)
    return (db.query(Printer).filter_by(id=printer_id).populate_existing()
            .with_for_update(skip_locked=skip_locked).first())


def lock_replacement_printer(db, printer_id):
    """Keep a schedule edit's fast busy refusal when the planner owns the printer."""
    printer = lock_booking_printer(db, printer_id, skip_locked=True)
    if printer is None and db.query(Printer.id).filter_by(id=printer_id, is_active=True).first():
        from fastapi import HTTPException
        db.rollback()
        raise HTTPException(409, "The schedule is being updated. Try again in a moment.")
    return printer


@dataclass
class Conflict:
    until: datetime | None
    job_id: int | None = None
    item_name: str | None = None
    reservation: Row | None = None


def booking_conflict(db, job, printer_id, start, end: datetime, *, reservation_end=None,
                     earliest_end=None, ready_at=None, schedules=None, circuits=None, print_start=None):
    """Check a half-open interval. A planner may extend it for setup or bed clearing."""
    start = calendar.utc(start)
    end = calendar.utc(end)
    reservation_end = calendar.utc(reservation_end) if reservation_end is not None else end
    windows = calendar.windows(db, [printer_id], start, reservation_end).get(printer_id)
    if windows:
        uid = calendar.job_user(job)
        blocked = calendar.reservation_blocks(windows, uid, calendar.memberships(db, [job]).get(uid),
                                              start, reservation_end)
        if blocked:
            return Conflict(blocked.ends_at, reservation=blocked)

    if schedules is None:
        schedules = printer_availability.load(db, [printer_id], start, reservation_end)
    refused = printer_availability.refusal(schedules.get(printer_id), start, reservation_end)
    if refused:
        return Conflict(calendar.utc(refused.until) if refused.until else None)

    if circuits is None:
        circuits = power_circuits.load(db, not_before.now_utc(), exclude_job=job.id)
    circuit = circuits.get(printer_id)
    if circuit and (blocked := circuit.refusal(printer_id, print_start or start, reservation_end)):
        return Conflict(blocked.until)

    # SQLite stores both offset-bearing text and ORM timestamps. Include ties in
    # its coarse SQL prefilter and compare exact instants below.
    def before(left, right):
        if db.get_bind().dialect.name == "sqlite":
            return func.julianday(left) <= func.julianday(right)
        return left < right

    rows = db.query(Job.id, Job.item_name, Job.scheduled_start, Job.scheduled_end).filter(
        Job.printer_id == printer_id, Job.id != job.id,
        Job.status.in_([JobStatus.SCHEDULED, JobStatus.PRINTING]),
        Job.scheduled_end.isnot(None), before(Job.scheduled_start, end))
    if earliest_end is not None:
        rows = rows.filter(before(calendar.utc(earliest_end), Job.scheduled_end))
    conflict = None
    for row in rows:
        if calendar.utc(row.scheduled_start) >= end:
            continue
        until = calendar.utc(ready_at(row.scheduled_end) if ready_at else row.scheduled_end)
        if until > start and (conflict is None or until > conflict.until):
            conflict = Conflict(until, row.id, row.item_name)
    return conflict


def immediate_booking(db, job_id, printer_id):
    """Record the interval of an operator-confirmed Education start."""
    power_circuits.lock(db, [printer_id])
    if lock_booking_printer(db, printer_id) is None:
        return None
    job = lock_booking_job(db, job_id)
    if job is None or job.printer_id != printer_id:
        return None
    return immediate_booking_times(db, printer_id, job.known_duration)


def immediate_booking_times(db, printer_id, duration):
    """The occupied interval when a job starts now, without guessing its length."""
    if printer_id and duration is not None:
        duration = real_print_times.load(db, [printer_id]).hours(printer_id, duration)
    start = not_before.now_utc()
    end = start + timedelta(hours=duration) if duration is not None else None
    return {"scheduled_start": start, "scheduled_end": end}
