"""The earliest instant at which a job may start. Stored times are naive UTC."""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from core.datetime_wire import to_storage_utc
from core.farm_time import farm_zone


def utc(value):
    return datetime.fromisoformat(to_storage_utc(value))


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def sql_cutoff(value, dialect):
    # SQLite ORM DateTime values always include six fractional digits, even at
    # an exact minute. Match their storage form for inclusive SQL comparisons.
    value = utc(value)
    return value.isoformat(sep=" ", timespec="microseconds") if dialect == "sqlite" else value


def blocks(not_before, now=None) -> bool:
    return not_before is not None and utc(not_before) > (now_utc() if now is None else utc(now))


def message(not_before, db=None) -> str:
    if db is None:
        from core.db import engine
        from sqlalchemy.orm import Session
        with Session(engine) as session:
            return message(not_before, session)
    local = utc(not_before).replace(tzinfo=timezone.utc).astimezone(farm_zone(db))
    return f"Set to start after {local:%a %b} {local.day}, {local:%H:%M}"


def validate_start(value):
    if blocks(value, now_utc() + timedelta(days=365)):
        raise ValueError("Choose a start time within the next 365 days.")
    return utc(value) if value is not None else None


def preview_start(db, request, printer_id):
    from modules.jobs.models import Job
    from modules.models_library.services import Model
    from core.datetime_wire import to_wire

    if request.hold_start_until_due:
        preview = Job(quantity=request.quantity, duration_hours=request.duration_hours,
                      printer_id=printer_id, due_date=request.due_date)
        if request.model_id:
            from sqlalchemy.orm.attributes import set_committed_value
            set_committed_value(preview, "model", db.get(Model, request.model_id))
        return {"not_before": to_wire(start_for_due(db, preview))}
    return {"not_before": to_wire(request.not_before)} if request.not_before is not None else {}


def apply_due_hold(db, job, enabled):
    if enabled:
        db.flush()
        db.expire(job, ["model"])
        job.not_before = start_for_due(db, job)


def start_for_due(db, job):
    from core.attended_hours import bed_clear_minutes_for, get_attended_hours
    from modules.jobs.pinning import job_pin
    from modules.printers.services import printer_bed_clear_minutes

    hours = job.effective_duration
    if hours is None:
        raise HTTPException(422, "Set a quantity before holding the start time.")
    printer_id = job_pin(job) or job.printer_id
    minutes = printer_bed_clear_minutes(db, printer_id) if printer_id else None
    if minutes is None:
        minutes = bed_clear_minutes_for(get_attended_hours(db))
    try:
        start = utc(job.due_date) - timedelta(hours=hours, minutes=minutes)
        return validate_start(start) if blocks(start) else None
    except (ValueError, OverflowError):
        raise HTTPException(422, "Choose a duration and finish time with a start within the next 365 days.") from None
