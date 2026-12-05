"""Installation-wide automatic start clock and per-printer replay markers."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql, sqlite

from core.models import SystemConfig

GAP_KEY = "auto_start_gap_seconds"
CLOCK_KEY = "auto_start_last_at"
MARKER_PREFIX = "quiet-dispatch:"
config = SystemConfig.__table__


def now_utc():
    return datetime.now(timezone.utc)


def gap_seconds(db):
    return db.execute(select(config.c.value).where(config.c.key == GAP_KEY)).scalar_one_or_none() or 0


def _insert(conn):
    dialect = postgresql if conn.dialect.name == "postgresql" else sqlite
    return dialect.insert(config)


def set_gap_seconds(db, seconds):
    conn = db.connection()
    stmt = _insert(conn).values(key=GAP_KEY, value=seconds)
    conn.execute(stmt.on_conflict_do_update(index_elements=[config.c.key], set_={"value": stmt.excluded.value}))


def marker_key(printer_id):
    return f"{MARKER_PREFIX}{printer_id}"


def mark_deferred(conn, printer_id, job_id=None):
    # updated_at is the FIRST deferral, including time spent waiting for quiet hours.
    # Keep that place in line as the reason, job or earliest retry changes.
    value = {"job_id": job_id, "revision": uuid4().hex}
    stmt = _insert(conn).values(key=marker_key(printer_id), value=value,
                                updated_at=now_utc().replace(tzinfo=None))
    conn.execute(stmt.on_conflict_do_update(index_elements=[config.c.key],
                                            set_={"value": stmt.excluded.value}))


def record_start(engine, *, automatic, printer_id=None, job_id=None):
    """Commit before any automatic hardware work. A manual send can only advance the clock."""
    with engine.begin() as conn:
        gap = gap_seconds(conn)
        if not gap:
            return True
        now = now_utc()
        stamp = now.isoformat(timespec="microseconds")
        cutoff = (now - timedelta(seconds=gap) if automatic else now).isoformat(timespec="microseconds")
        stmt = _insert(conn).values(key=CLOCK_KEY, value={"at": stamp})
        eligible = config.c.value["at"].as_string() <= cutoff
        if automatic:
            # A duplicate idle event or a second replay worker must not pass an
            # older staggered printer. Other kinds of waits are independently gated.
            key = marker_key(printer_id)
            markers = config.alias("markers")
            queued = markers.c.value["job_id"].as_integer().is_not(None) | (markers.c.key == key)
            oldest = (
                select(markers.c.key)
                .where(markers.c.key.like(MARKER_PREFIX + "%"), queued)
                .order_by(markers.c.updated_at.asc().nulls_first(), markers.c.key)
                .limit(1).scalar_subquery()
            )
            eligible = eligible & (func.coalesce(oldest, key) == key)
        won = conn.execute(stmt.on_conflict_do_update(
            index_elements=[config.c.key], set_={"value": stmt.excluded.value},
            where=eligible,
        )).rowcount == 1
        if automatic and not won:
            mark_deferred(conn, printer_id, job_id)
            return False
    return True


def retry_at(db):
    gap = gap_seconds(db)
    if gap:
        stamp = db.execute(select(config.c.value["at"].as_string()).where(config.c.key == CLOCK_KEY)).scalar()
        if stamp:
            return datetime.fromisoformat(stamp) + timedelta(seconds=gap)
    return None


def staggered_jobs(db, printer_ids):
    """Match only the job actually deferred. Old boolean quiet-hours markers have no job."""
    keys = [marker_key(pid) for pid in printer_ids]
    rows = db.execute(select(config.c.key, config.c.value["job_id"].as_integer()).where(config.c.key.in_(keys)))
    return {key: job_id for key, job_id in rows if job_id is not None}
