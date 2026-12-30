"""Printer hours are local weekly rules. Compare whole runs in UTC."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from importlib import import_module
from itertools import groupby
from zoneinfo import ZoneInfo

from sqlalchemy import MetaData, select
from sqlalchemy.dialects import postgresql, sqlite

from core.farm_time import alert_local_timezone
from core.weekly_windows import DAYS, as_utc, validate_weekly, weekly_intervals

hours = import_module("core.schema.migrations.106_printer_availability").table(MetaData())
LOOKAHEAD = timedelta(days=8)
# Print-time estimates aren't exact to the minute. Only automatic starts get
# this allowance at closing time. The planner still requires a strict fit.
START_GRACE = timedelta(minutes=15)
ALWAYS = (datetime.min.replace(tzinfo=timezone.utc), datetime.max.replace(tzinfo=timezone.utc))


@dataclass(frozen=True)
class Schedule:
    intervals: list[tuple[datetime, datetime]]
    runs_past_end: bool
    weekly: dict


@dataclass(frozen=True)
class Refusal:
    code: str
    until: datetime | None


def enabled():
    from license_manager import get_license
    return get_license().has_feature("printer_availability")


def validate(raw):
    if not isinstance(raw, dict) or set(raw) - {"enabled", "runs_past_end", "weekly"}:
        raise ValueError("Only available hours and the option to run past closing time can be set here.")
    for key in ("enabled", "runs_past_end"):
        if not isinstance(raw.get(key, False), bool):
            raise ValueError("Switch each option on or off.")
    days = raw.get("weekly", {})
    if not isinstance(days, dict) or set(days) - set(DAYS) or not all(isinstance(v, list) for v in days.values()):
        raise ValueError("Give a list of times for each day of the week.")
    if any(not isinstance(window, (list, tuple)) or len(window) != 2
           for windows in days.values() for window in windows):
        raise ValueError("Give a start and end time for each period.")
    weekly = validate_weekly(days)
    if raw.get("enabled") and not any(weekly.values()):
        raise ValueError("Add at least one time, or switch available hours off.")
    return {"enabled": raw.get("enabled", False), "runs_past_end": raw.get("runs_past_end", False),
            "weekly": weekly}


def read(db, printer_id):
    row = db.execute(select(hours.c.enabled, hours.c.runs_past_end, hours.c.weekly)
                     .where(hours.c.printer_id == printer_id)).mappings().first()
    return dict(row) if row else validate({})


def save(db, printer_id, value, actor_id):
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    fields = dict(validate(value), updated_at=datetime.now(timezone.utc).replace(tzinfo=None), updated_by=actor_id)
    statement = dialect.insert(hours).values(printer_id=printer_id, **fields)
    db.execute(statement.on_conflict_do_update(index_elements=[hours.c.printer_id], set_=fields))


def load(db, printer_ids, start, end, zone=None):
    if not printer_ids or not enabled():
        return {}
    rows = db.execute(select(hours).where(hours.c.printer_id.in_(list(printer_ids)), hours.c.enabled.is_(True))).all()
    if not rows:
        return {}
    zone = zone or alert_local_timezone(db)
    if isinstance(zone, str):
        zone = ZoneInfo(zone)
    # Even a start at the end of the search needs the next eight days of openings.
    # Spring forward can skip the only weekly closure, merging two windows
    # into one that lasts just under two weeks.
    first = as_utc(start)
    last = as_utc(end) + LOOKAHEAD + timedelta(days=14)
    schedules = {}
    for row in rows:
        if all(row.weekly.get(day) == [["00:00", "24:00"]] for day in DAYS):
            intervals = [ALWAYS]
        else:
            intervals = weekly_intervals(row.weekly, first, last, zone)
        schedules[row.printer_id] = Schedule(intervals, row.runs_past_end, row.weekly)
    return schedules


def refusal(schedule, start, end, grace=timedelta()):
    if schedule is None:
        return None
    start = as_utc(start)
    duration = as_utc(end) - start if end is not None and not schedule.runs_past_end else timedelta()
    for opening, closing in schedule.intervals:
        if closing <= start:
            continue
        if opening <= start and duration <= closing - start + grace:
            return None
        if duration and opening > start + LOOKAHEAD:
            break
        if opening > start and opening + duration <= closing:
            return Refusal("outside_available_hours", opening)
    if duration:
        return Refusal("longer_than_available_hours", None)
    return Refusal("outside_available_hours", None)


def state(schedule, now):
    if schedule is None:
        return None
    now = as_utc(now)
    for opening, closing in schedule.intervals:
        if now < opening:
            return {"available": False, "until": opening}
        if now < closing:
            return {"available": True, "until": None if closing == ALWAYS[1] else closing}
    return {"available": False, "until": None}


def unavailable(schedules, start, end):
    start, end = as_utc(start), as_utc(end)
    for printer_id, schedule in schedules.items():
        cursor = start
        for opening, closing in schedule.intervals:
            if opening >= end:
                break
            if opening > cursor:
                yield dict(printer_id=printer_id, starts_at=cursor, ends_at=opening)
            cursor = max(cursor, closing)
        if cursor < end:
            yield dict(printer_id=printer_id, starts_at=cursor, ends_at=end)


def summary(weekly):
    parts = []
    for windows, group in groupby(DAYS, lambda day: weekly.get(day, [])):
        if windows:
            days = list(group)
            label = days[0].title()
            if len(days) > 1:
                label += "-" + days[-1].title()
            parts.append(label + " " + ", ".join(f"{a}-{b}" for a, b in windows))
    return ", ".join(parts)


def notice(schedule, start, end, grace=timedelta()):
    if refusal(schedule, start, end, grace=grace):
        return f"Outside this printer's available hours ({summary(schedule.weekly)})."
    return None


def expected_end(start, duration_hours):
    return start + timedelta(hours=duration_hours) if duration_hours else None
