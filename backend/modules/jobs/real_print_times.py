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


# Corrections to failed update print_jobs.status. The newest rows by id bound the work on
# a large history. They leave room for prints without a usable estimate.
_HISTORY = text("""
    SELECT r.printer_id, r.id, r.started_at, r.ended_at, j.duration_hours
    FROM (SELECT id, printer_id, scheduled_job_id, started_at, ended_at,
                 ROW_NUMBER() OVER (PARTITION BY printer_id ORDER BY id DESC) AS newest
          FROM print_jobs WHERE printer_id IN :ids AND status='completed') r
    JOIN jobs j ON j.id=r.scheduled_job_id
    WHERE r.newest <= 120 AND (j.printer_id IS NULL OR j.printer_id=r.printer_id)
      AND r.started_at IS NOT NULL AND r.ended_at IS NOT NULL
      AND j.quantity=1 AND j.duration_hours >= :minimum
""").bindparams(bindparam("ids", expanding=True))


def factors(db, printer_ids) -> dict[int, PrintTimes]:
    ids = list(set(printer_ids) - {None})
    if not ids:
        return {}
    usable = defaultdict(list)
    for pid, identifier, start, end, estimate in db.execute(_HISTORY, {"ids": ids, "minimum": 1 / 6}):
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
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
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


def load(db, printer_ids, *, history=None):
    if not enabled(db) or not auto_plan.licensed():
        return Plan()
    return Plan(history if history is not None else factors(db, printer_ids))
