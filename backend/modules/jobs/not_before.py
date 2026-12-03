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


def requested_start(db, request, printer_id):
    from modules.jobs.models import Job
    from modules.models_library.services import Model

    if request.hold_start_until_due:
        preview = Job(quantity=request.quantity, duration_hours=request.duration_hours,
                      printer_id=printer_id, due_date=request.due_date)
        if request.model_id:
            from sqlalchemy.orm.attributes import set_committed_value
            set_committed_value(preview, "model", db.get(Model, request.model_id))
        return start_for_due(db, preview)
    return request.not_before


def apply_due_hold(db, job, enabled):
    if enabled:
        db.flush()
        db.expire(job, ["model"])
        job.not_before = start_for_due(db, job)


def adjust_scheduled_start(db, job, previous, old_booking):
    """Refit a displaced booking and return its audit action, details, and event audience."""
    from core.base import JobStatus

    if (job.status != JobStatus.SCHEDULED or job.scheduled_start is None
            or not blocks(job.not_before, job.scheduled_start)
            or (previous is not None and not blocks(job.not_before, previous))):
        return None

    from modules.jobs.scheduler import Scheduler, SchedulerConfig
    planner = Scheduler(SchedulerConfig.from_saved_settings(db))
    fit = planner.find_replacement_slot(db, job, now_utc())
    if fit:
        job.scheduled_start = fit["start_time"]
        job.scheduled_end = fit["end_time"]
    else:
        from modules.jobs.state_machine import transition_job
        db.flush()
        if not transition_job(db, job.id, JobStatus.PENDING, "scheduler", from_states=(JobStatus.SCHEDULED,),
                              extra_fields={"printer_id": None, "scheduled_start": None,
                                            "scheduled_end": None, "match_score": None}):
            raise HTTPException(409, "The job changed. Reload it and try again.")
        db.expire(job)
    old_start, old_printer_id = old_booking
    action = "job.schedule_moved" if fit else "job.returned_to_queue"
    details = {
        "old_start": old_start.isoformat() if old_start else None,
        "old_printer_id": old_printer_id,
        "new_start": job.scheduled_start.isoformat() if job.scheduled_start else None,
        "new_printer_id": job.printer_id,
    }
    audience = {"org_id": job.charged_to_org_id, "printer_id": job.printer_id or old_printer_id}
    return action, details, audience


def apply_priced_due_hold(db, job, enabled):
    """Price a due hold from the final start on the staged row."""
    if not enabled:
        return
    apply_due_hold(db, job, enabled)
    planned_start = job.scheduled_start or job.not_before
    if job.model_id and planned_start is not None:
        from modules.models_library.services import calculate_job_cost
        job.estimated_cost, job.suggested_price, _ = calculate_job_cost(
            db, model_id=job.model_id, planned_start=planned_start)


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
