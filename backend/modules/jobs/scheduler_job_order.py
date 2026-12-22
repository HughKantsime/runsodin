"""Installation-wide ordering of otherwise eligible print jobs."""
import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from math import ceil
from operator import attrgetter
from typing import Callable, NamedTuple

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from core.base import DEFAULT_JOB_PRIORITY
from core.models import SystemConfig
from modules.jobs import not_before, real_print_times
from modules.jobs.education_order import education_order
from modules.jobs.models import known_duration_hours

KEY = "scheduler_job_order"
# The same native sort supplies the default order and the last ties in shortest-first.
_QUEUE_ORDER = (f"COALESCE({{job}}.priority, {DEFAULT_JOB_PRIORITY}), "
                "({job}.queue_position IS NULL), {job}.queue_position, {job}.created_at, {job}.id")
QUEUE_ORDER_SQL = _QUEUE_ORDER.format(job="j")
# Use only with an unaliased Job query: this fragment names the jobs table.
# nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- module constant formatted with the literal alias "jobs" and the DEFAULT_JOB_PRIORITY constant; no values
ORM_QUEUE_ORDER = text(_QUEUE_ORDER.format(job="jobs"))


def get_job_order(db, *, settings=None):
    if settings is None:
        value = db.execute(select(SystemConfig.value).where(SystemConfig.key == KEY)).scalar_one_or_none()
    else:
        value = json.loads(settings.get(KEY, 'null'))
    return value if value in ("shortest_first", "attended_finish") else "queue"


def set_job_order(db, mode):
    from sqlalchemy.dialects import postgresql, sqlite
    if mode == "attended_finish":
        from fastapi import HTTPException
        from license_manager import get_license
        if not get_license().has_feature(mode):
            if get_job_order(db) == mode:
                return
            raise HTTPException(403, "Finish when someone is there requires Pro, Education or Enterprise.",
                                headers={"X-ODIN-License-Feature": mode})
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    table = SystemConfig.__table__
    insert = dialect.insert(table).values(key=KEY, value=mode)
    db.execute(insert.on_conflict_do_update(index_elements=[table.c.key], set_={"value": insert.excluded.value}))


def row_duration(row):
    return known_duration_hours(row.duration_hours, row.build_time_hours, row.quantity)


class JobOrder(NamedTuple):
    mode: str
    print_plan: real_print_times.Plan = real_print_times.Plan()
    standing: Callable[[datetime, float | None, int | None], float] | None = None


def load_job_order(db, now, *, hours=None, zone=None, mode=None, printer_ids=None, print_plan=None, settings=None):
    """Resolve once per batch. Keep the saved choice across license and hours changes."""
    mode = mode or get_job_order(db, settings=settings)
    if print_plan is None:
        print_plan = real_print_times.load(db, printer_ids, settings=settings) if printer_ids else real_print_times.Plan()
    if mode != "attended_finish":
        return JobOrder(mode, print_plan)
    from license_manager import get_license
    from core.attended_hours import attendance_setting_keys, get_attended_hours, printer_ready_at
    from core.farm_time import farm_zone_source

    if not get_license().has_feature(mode):
        return JobOrder("queue", print_plan)
    if hours is None:
        # Dispatch holds a Connection, while Start next and plate-clear use a Session.
        with (nullcontext(db) if isinstance(db, Session) else Session(bind=db)) as session:
            saved = None
            if settings is not None:
                # The printer snapshot keeps raw text so malformed telemetry can be ignored.
                saved = {key: json.loads(settings[key]) for key in attendance_setting_keys() if key in settings}
            hours = get_attended_hours(session, now=now, settings=saved)
            zone = farm_zone_source(session, settings=saved)[0]
    if not hours.get("enabled"):
        return JobOrder("queue", print_plan)

    @lru_cache(maxsize=512)
    def standing(start, duration, clear):
        if duration is None:
            return float("inf")
        try:
            end = not_before.utc(start).replace(tzinfo=timezone.utc) + timedelta(hours=duration)
            ready = printer_ready_at(end, hours, zone, bed_clear_minutes=clear)
        except OverflowError:
            # A legacy estimate can place the finish beyond datetime's range.
            return float("inf")
        # Equal when there is no next window. Known times still precede unknown ones.
        return ceil((ready - end).total_seconds() / 900) if ready else float("inf")

    return JobOrder(mode, print_plan, standing)


def age_cutoff(now):
    return not_before.utc(now) - timedelta(hours=48)


def age_key(job, cutoff):
    # No pending-since timestamp: scheduled and held time after this point counts.
    age_from = max((not_before.utc(t) for t in (job.created_at, job.not_before) if t is not None),
                   default=None)
    aged = age_from is not None and age_from < cutoff
    return not aged, age_from if aged else None


def ordered_jobs(db, rows, education_ids=(), *, now=None, duration=attrgetter("known_duration"),
                 mode=None, order=None, bed_clear_minutes=None, printer_id=None):
    """Stable ties retain native queue order, including the database's NULL timestamp order."""
    queue = education_order(rows, education_ids)
    if len(queue) < 2:
        return queue
    now = now or not_before.now_utc()
    order = order or load_job_order(db, now, mode=mode, printer_ids=[printer_id] if printer_id else None)
    if order.mode == "queue":
        return queue
    cutoff = age_cutoff(now)

    def key(job):
        hours = order.print_plan.hours(printer_id, duration(job))
        priority = DEFAULT_JOB_PRIORITY if job.priority is None else job.priority
        rank = order.standing(now, hours, bed_clear_minutes) if order.standing else hours
        return priority, *age_key(job, cutoff), hours is None, rank

    generic = iter(sorted((job for job in queue if job.id not in education_ids), key=key))
    return [job if job.id in education_ids else next(generic) for job in queue]
