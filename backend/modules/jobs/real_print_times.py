"""Printer-local timing history and the duration used for planning only."""
from collections import defaultdict
from dataclasses import dataclass
from math import ceil
from statistics import median

from fastapi import HTTPException
from sqlalchemy import bindparam, text
from sqlalchemy.dialects import postgresql, sqlite

from core.models import SystemConfig
from modules.jobs import auto_plan, not_before

KEY = "scheduler_real_print_times"


@dataclass(frozen=True)
class PrintTimes:
    factor: float
    samples: int


# Corrections to failed update print_jobs.status. Both forms read the newest 120 likely prints per
# printer, and leave room for those whose estimate turns out to be the measured time. SQLite finds
# them through the printer index. PostgreSQL is faster ranking them in one pass.
_SQLITE = text("""
    SELECT r.printer_id, r.id, r.started_at, r.ended_at, j.duration_hours
    FROM printers p JOIN print_jobs r ON r.id IN (
        SELECT h.id FROM print_jobs h JOIN jobs e ON e.id=h.scheduled_job_id
        WHERE h.printer_id=p.id AND h.status='completed' AND (e.printer_id IS NULL OR e.printer_id=h.printer_id)
          AND h.started_at IS NOT NULL AND h.ended_at IS NOT NULL
          AND e.quantity=1 AND e.duration_hours >= :minimum
        ORDER BY h.id DESC LIMIT 120)
    JOIN jobs j ON j.id=r.scheduled_job_id
    WHERE p.id IN :ids
""").bindparams(bindparam("ids", expanding=True))
_POSTGRES = text("""
    SELECT r.printer_id, r.id, r.started_at, r.ended_at, r.duration_hours
    FROM (SELECT h.printer_id, h.id, h.started_at, h.ended_at, e.duration_hours,
                 ROW_NUMBER() OVER (PARTITION BY h.printer_id ORDER BY h.id DESC) AS newest
          FROM print_jobs h JOIN jobs e ON e.id=h.scheduled_job_id
          WHERE h.printer_id IN :ids AND h.status='completed' AND (e.printer_id IS NULL OR e.printer_id=h.printer_id)
            AND h.started_at IS NOT NULL AND h.ended_at IS NOT NULL
            AND e.quantity=1 AND e.duration_hours >= :minimum) r
    WHERE r.newest <= 120
""").bindparams(bindparam("ids", expanding=True))


def _dialect(db):
    return (db.get_bind() if hasattr(db, "get_bind") else db).dialect.name


def factors(db, printer_ids) -> dict[int, PrintTimes]:
    ids = list(set(printer_ids) - {None})
    if not ids:
        return {}
    usable = defaultdict(list)
    query = _POSTGRES if _dialect(db) == "postgresql" else _SQLITE
    for pid, identifier, start, end, estimate in db.execute(query, {"ids": ids, "minimum": 1 / 6}):
        try:
            end = not_before.utc(end)
            actual = (end - not_before.utc(start)).total_seconds() / 3600
            estimate = float(estimate)
        except (ValueError, TypeError, OverflowError):
            continue
        # Monitors fill missing estimates with the measured time rounded to four decimal places.
        # The median already tolerates the odd print that someone paused.
        if actual > 0 and abs(actual - estimate) >= 0.0006 and 0.5 <= actual / estimate <= 3:
            usable[pid].append((end, identifier, actual / estimate))

    result = {}
    for pid, rows in usable.items():
        ratios = [ratio for _, _, ratio in sorted(rows)[-30:]]
        if len(ratios) >= 8:
            result[pid] = PrintTimes(round(min(1.5, max(0.8, median(ratios))), 3), len(ratios))
    return result


def enabled(db):
    # Daemon starts also use this through a text-only transaction view.
    value = db.execute(text("SELECT CAST(value AS TEXT) FROM system_config WHERE key=:key"), {"key": KEY}).scalar()
    return value == "true"


def set_enabled(db, value):
    if value and not auto_plan.licensed():
        if enabled(db):
            return
        raise HTTPException(403, "Planning with real print times requires Pro, Education or Enterprise.",
                            headers={"X-ODIN-License-Feature": auto_plan.FEATURE})
    dialect = postgresql if _dialect(db) == "postgresql" else sqlite
    table = SystemConfig.__table__
    insert = dialect.insert(table).values(key=KEY, value=value)
    db.execute(insert.on_conflict_do_update(index_elements=[table.c.key], set_={"value": insert.excluded.value}))


@dataclass(frozen=True)
class Plan:
    """One snapshot per batch. None means off, an empty mapping means no usable history yet."""
    times: dict[int, PrintTimes] | None = None

    def hours(self, printer_id, duration):
        if duration is None or not self.times or printer_id not in self.times:
            return duration
        return duration * self.times[printer_id].factor

    def slots(self, hours, minutes):
        count = hours * (60 / minutes)
        return max(1, int(count) if self.times is None else ceil(round(count, 10)))


def load(db, printer_ids, *, history=None, settings=None):
    """Load the timing plan. Optional settings map keys to raw stored text."""
    use_history = enabled(db) if settings is None else settings.get(KEY) == "true"
    if not use_history or not auto_plan.licensed():
        return Plan()
    return Plan(history if history is not None else factors(db, printer_ids))
