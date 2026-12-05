"""Installation-wide ordering of otherwise eligible print jobs."""
from datetime import timedelta
from operator import attrgetter

from sqlalchemy import select, text

from core.base import DEFAULT_JOB_PRIORITY
from core.models import SystemConfig
from modules.jobs import not_before
from modules.jobs.education_order import education_order
from modules.jobs.models import known_duration_hours

KEY = "scheduler_job_order"
# The same native sort supplies the default order and the last ties in shortest-first.
_QUEUE_ORDER = (f"COALESCE({{job}}.priority, {DEFAULT_JOB_PRIORITY}), "
                "({job}.queue_position IS NULL), {job}.queue_position, {job}.created_at, {job}.id")
QUEUE_ORDER_SQL = _QUEUE_ORDER.format(job="j")
ORM_QUEUE_ORDER = text(_QUEUE_ORDER.format(job="jobs"))


def get_job_order(db):
    value = db.execute(select(SystemConfig.value).where(SystemConfig.key == KEY)).scalar_one_or_none()
    return "shortest_first" if value == "shortest_first" else "queue"


def set_job_order(db, mode):
    from sqlalchemy.dialects import postgresql, sqlite
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    table = SystemConfig.__table__
    insert = dialect.insert(table).values(key=KEY, value=mode)
    db.execute(insert.on_conflict_do_update(index_elements=[table.c.key], set_={"value": insert.excluded.value}))


def row_duration(row):
    return known_duration_hours(row.duration_hours, row.build_time_hours, row.quantity)


def ordered_jobs(db, rows, education_ids=(), *, now=None, duration=attrgetter("known_duration")):
    """Rows arrive in native queue order, including the database's NULL timestamp order.

    The stable sort keeps queue position, creation time and ID as the final ties.
    Education ties also retain their original queue order within each printer.
    """
    if len(rows) < 2 or get_job_order(db) == "queue":
        return education_order(rows, education_ids)
    cutoff = not_before.utc(now or not_before.now_utc()) - timedelta(hours=48)

    def key(job):
        created = not_before.utc(job.created_at) if job.created_at is not None else None
        aged = created is not None and created < cutoff
        hours = duration(job)
        priority = DEFAULT_JOB_PRIORITY if job.priority is None else job.priority
        return priority, not aged, created if aged else None, hours is None, hours

    legacy_rank = {row.id: i for i, row in enumerate(rows) if row.id in education_ids}
    return education_order(sorted(rows, key=key), education_ids, tie_order=legacy_rank)
