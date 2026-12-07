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
# Use only with an unaliased Job query: this fragment names the jobs table.
# nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- module constant formatted with the literal alias "jobs" and the DEFAULT_JOB_PRIORITY constant; no values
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


def ordered_jobs(db, rows, education_ids=(), *, now=None, duration=attrgetter("known_duration"), mode=None):
    """Rows arrive in native queue order, including the database's NULL timestamp order.

    The stable sort keeps queue position, creation time and ID as the final ties.
    Education jobs keep their manual queue slots in shortest-first mode.
    """
    queue = education_order(rows, education_ids)
    if len(queue) < 2 or (mode or get_job_order(db)) == "queue":
        return queue
    cutoff = not_before.utc(now or not_before.now_utc()) - timedelta(hours=48)

    def key(job):
        # No pending-since timestamp: scheduled and held time after this point counts.
        age_from = max((not_before.utc(t) for t in (job.created_at, job.not_before) if t is not None),
                       default=None)
        aged = age_from is not None and age_from < cutoff
        hours = duration(job)
        priority = DEFAULT_JOB_PRIORITY if job.priority is None else job.priority
        return priority, not aged, age_from if aged else None, hours is None, hours

    generic = iter(sorted((job for job in queue if job.id not in education_ids), key=key))
    return [job if job.id in education_ids else next(generic) for job in queue]
