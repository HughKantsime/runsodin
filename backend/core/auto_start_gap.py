"""Installation-wide automatic start clock and per-printer replay markers."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Connection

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


def idle_start_enabled(db):
    return db.execute(select(config.c.value).where(config.c.key == "idle_start")).scalar_one_or_none() is True


def settings(db):
    from core.scheduler_settings import auto_dispatch_enabled
    return {"idle_start": idle_start_enabled(db), "auto_start_gap_seconds": gap_seconds(db),
            "auto_dispatch_enabled": auto_dispatch_enabled()}


def set_idle_start(db, enabled):
    conn = db.connection()
    stmt = _insert(conn).values(key="idle_start", value=enabled)
    conn.execute(stmt.on_conflict_do_update(index_elements=[config.c.key], set_={"value": stmt.excluded.value}))


def set_gap_seconds(db, seconds):
    conn = db.connection()
    stmt = _insert(conn).values(key=GAP_KEY, value=seconds)
    conn.execute(stmt.on_conflict_do_update(index_elements=[config.c.key], set_={"value": stmt.excluded.value}))


def marker_key(printer_id):
    return f"{MARKER_PREFIX}{printer_id}"


def mark_deferred(conn, printer_id, job_id=None, *, after_plate_clear=False, idle_start=False):
    # updated_at is the FIRST deferral, including time spent waiting for quiet hours.
    # Keep that place in line as the reason, job or earliest retry changes.
    value = {"job_id": job_id, "revision": uuid4().hex}
    if after_plate_clear:
        value["after_plate_clear"] = True
    if idle_start:
        value["idle_start"] = True
    stmt = _insert(conn).values(key=marker_key(printer_id), value=value,
                                updated_at=now_utc().replace(tzinfo=None))
    if idle_start and job_id is None:
        # A booking must never replace a real idle or plate-clear transition.
        conn.execute(stmt.on_conflict_do_nothing(index_elements=[config.c.key]))
    else:
        conn.execute(stmt.on_conflict_do_update(index_elements=[config.c.key], set_={"value": stmt.excluded.value}))


class StartSlot:
    """Restore a late power refusal only if no other start has advanced the clock."""
    def __init__(self):
        self.owner = None
        self.previous = None

    def restore(self, engine):
        if self.owner is None:
            return
        with engine.begin() as conn:
            owned = (config.c.key == CLOCK_KEY) & (config.c.value["owner"].as_string() == self.owner)
            if self.previous is None:
                conn.execute(config.delete().where(owned))
            else:
                conn.execute(config.update().where(owned).values(value=self.previous))


def record_start(engine, *, automatic, printer_id=None, job_id=None, after_plate_clear=False, idle_start=False,
                 slot=None):
    """Commit before hardware work, in the caller's claim transaction when provided."""
    with (nullcontext(engine) if isinstance(engine, Connection) else engine.begin()) as conn:
        gap = gap_seconds(conn)
        if not gap:
            return True
        now = now_utc()
        stamp = now.isoformat(timespec="microseconds")
        cutoff = (now - timedelta(seconds=gap) if automatic else now).isoformat(timespec="microseconds")
        value = {"at": stamp}
        if slot is not None:
            previous = conn.scalar(select(config.c.value).where(config.c.key == CLOCK_KEY).with_for_update())
            # Idle replay renews the same reservation just before the command.
            if slot.owner is None or not previous or previous.get("owner") != slot.owner:
                slot.previous = previous
                slot.owner = uuid4().hex
            value["owner"] = slot.owner
        stmt = _insert(conn).values(key=CLOCK_KEY, value=value)
        eligible = config.c.value["at"].as_string() <= cutoff
        claimed_key = conn.execute(stmt.on_conflict_do_update(
            index_elements=[config.c.key], set_={"value": stmt.excluded.value},
            where=eligible,
        ).returning(config.c.key)).scalar_one_or_none()
        if automatic and claimed_key is None:
            mark_deferred(conn, printer_id, job_id, after_plate_clear=after_plate_clear, idle_start=idle_start)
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
