"""O.D.I.N. — Attended hours: when someone is at the printers (B135).

Stored in one ``system_config`` key ``attended_hours``:
    {
        "enabled": bool,
        "weekly": {"mon": [["09:00", "17:00"], ...], ..., "sun": [...]},
        "visits": [{"start": ISO-8601, "end": ISO-8601}, ...],
        "away":   [{"start": ISO-8601, "end": ISO-8601}, ...],
        "bed_clear_minutes": int (0..120, default 5),
    }

Weekly clock times are interpreted in the farm's effective time zone (``core.farm_time``).
``visits`` are one-off attended windows; ``away`` are one-off absences that cut the weekly
pattern. Both are absolute instants and are pruned once past.

When ``enabled`` is False, every instant is attended and nothing changes.
All scheduling math runs in the zone and compares as UTC instants (DST-safe).
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from core.models import SystemConfig

log = logging.getLogger("odin.scheduler")

ATTENDED_HOURS_KEY = "attended_hours"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_BED_CLEAR_MINUTES = 5
MAX_BED_CLEAR_MINUTES = 120
MAX_WINDOWS_PER_DAY = 4
MAX_ONE_OFF_ENTRIES = 200
NEXT_ATTENDED_HORIZON_DAYS = 14

_TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")


def default_attended_hours() -> dict[str, Any]:
    """Default disabled attended-hours payload."""
    return {
        "enabled": False,
        "weekly": {day: [] for day in DAYS},
        "visits": [],
        "away": [],
        "bed_clear_minutes": DEFAULT_BED_CLEAR_MINUTES,
    }


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_hhmm(value: Any, *, allow_24: bool = False) -> tuple[int, int]:
    if not isinstance(value, str):
        raise ValueError("Time must be HH:MM (for example 09:00).")
    raw = value.strip()
    if allow_24 and raw == "24:00":
        return 24, 0
    m = _TIME_RE.match(raw)
    if not m:
        raise ValueError("Invalid time format. Use HH:MM in 24-hour time (for example 09:00).")
    return int(m.group(1)), int(m.group(2))


def _format_hhmm(h: int, m: int) -> str:
    return f"{h:02d}:{m:02d}"


class MissingTimeOffset(ValueError):
    pass


def _parse_instant(value: Any) -> datetime:
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise MissingTimeOffset("Give the time with a time zone offset.")
        return _as_utc(value)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("One-off windows need a valid ISO-8601 date and time.")
    text = value.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("One-off windows need a valid ISO-8601 date and time.") from None
    if parsed.utcoffset() is None:
        raise MissingTimeOffset("Give the time with a time zone offset.")
    return _as_utc(parsed)


def _format_utc(dt: datetime) -> str:
    return _as_utc(dt).isoformat().replace("+00:00", "Z")


def _resolve_zone(zone_name: str | None) -> timezone | ZoneInfo:
    if not zone_name or zone_name == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(zone_name)
    except Exception:
        log.warning("Attended hours: unknown time zone %r; falling back to UTC", zone_name)
        return timezone.utc


def local_wall_to_utc(day: date, hour: int, minute: int, tz: timezone | ZoneInfo) -> datetime:
    """Convert a local wall time on ``day`` in ``tz`` to an aware UTC instant, DST-safely.

    - Normal times map to their exact UTC instant.
    - Fall-back ambiguous times map to their first occurrence (fold=0).
    - Spring-forward non-existent times (e.g. 02:30 when 02:00 jumps to 03:00) map to the
      exact transition instant when the local clock first reaches or passes that time.
    """
    if hour == 24 and minute == 0:
        day = day + timedelta(days=1)
        hour, minute = 0, 0
    if tz is timezone.utc:
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)

    dt0 = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz, fold=0)
    u0 = dt0.astimezone(timezone.utc)
    rt0 = u0.astimezone(tz)
    if (rt0.year, rt0.month, rt0.day, rt0.hour, rt0.minute) == (day.year, day.month, day.day, hour, minute):
        return u0

    # Spring-forward gap: dt0 uses the pre-transition offset (later UTC), dt1 uses the
    # post-transition offset (earlier UTC). Binary-search the transition instant in [u1, u0].
    u1 = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz, fold=1).astimezone(timezone.utc)
    lo, hi = (u1, u0) if u1 < u0 else (u0, u1)
    lo_offset = lo.astimezone(tz).utcoffset()
    while (hi - lo).total_seconds() > 1:
        mid = lo + (hi - lo) / 2
        if mid.astimezone(tz).utcoffset() == lo_offset:
            lo = mid
        else:
            hi = mid
    return hi.replace(microsecond=0)


def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    cleaned = [(s, e) for s, e in intervals if s < e]
    if not cleaned:
        return []
    cleaned.sort(key=lambda pair: (pair[0], pair[1]))
    merged = [cleaned[0]]
    for start, end in cleaned[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _subtract_intervals(
    base: list[tuple[datetime, datetime]],
    cuts: list[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    if not base or not cuts:
        return base
    merged_cuts = _merge_intervals(cuts)
    result: list[tuple[datetime, datetime]] = []
    for s, e in base:
        segments = [(s, e)]
        for cs, ce in merged_cuts:
            if ce <= s or cs >= e:
                continue
            next_segments: list[tuple[datetime, datetime]] = []
            for seg_s, seg_e in segments:
                if ce <= seg_s or cs >= seg_e:
                    next_segments.append((seg_s, seg_e))
                else:
                    if seg_s < cs:
                        next_segments.append((seg_s, cs))
                    if ce < seg_e:
                        next_segments.append((ce, seg_e))
            segments = next_segments
            if not segments:
                break
        result.extend(segments)
    return result


def validate_attended_hours(raw: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """Validate and normalize an ``attended_hours`` payload, pruning past visits/absences."""
    if not isinstance(raw, dict):
        raise ValueError("attended_hours must be an object.")
    allowed_keys = {"enabled", "weekly", "visits", "away", "bed_clear_minutes"}
    unknown = set(raw) - allowed_keys
    if unknown:
        raise ValueError(f"Unknown attended_hours fields: {', '.join(sorted(unknown))}")

    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false.")

    bed_clear = raw.get("bed_clear_minutes", DEFAULT_BED_CLEAR_MINUTES)
    if isinstance(bed_clear, bool) or not isinstance(bed_clear, int) or not (0 <= bed_clear <= MAX_BED_CLEAR_MINUTES):
        raise ValueError(f"bed_clear_minutes must be a whole number from 0 to {MAX_BED_CLEAR_MINUTES}.")

    raw_weekly = raw.get("weekly")
    if raw_weekly is None:
        raw_weekly = {}
    if not isinstance(raw_weekly, dict):
        raise ValueError("weekly must be an object keyed by mon..sun.")
    bad_days = set(raw_weekly) - set(DAYS)
    if bad_days:
        raise ValueError(f"Unknown weekday keys: {', '.join(sorted(bad_days))}")

    weekly: dict[str, list[list[str]]] = {}
    for day in DAYS:
        day_windows = raw_weekly.get(day, [])
        if day_windows is None:
            day_windows = []
        if not isinstance(day_windows, list):
            raise ValueError(f"weekly.{day} must be a list of [start, end] windows.")
        if len(day_windows) > MAX_WINDOWS_PER_DAY:
            raise ValueError(f"At most {MAX_WINDOWS_PER_DAY} windows are allowed per day ({day}).")
        normalized_day: list[list[str]] = []
        for win in day_windows:
            if not isinstance(win, (list, tuple)) or len(win) != 2:
                raise ValueError(f"Each window in weekly.{day} must be [start, end].")
            sh, sm = _parse_hhmm(win[0], allow_24=False)
            eh, em = _parse_hhmm(win[1], allow_24=True)
            if (sh, sm) >= (eh, em):
                raise ValueError(
                    f"Window {win[0]}–{win[1]} on {day} must end after it starts (split overnight windows across two days)."
                )
            normalized_day.append([_format_hhmm(sh, sm), _format_hhmm(eh, em)])
        normalized_day.sort(key=lambda pair: (pair[0], pair[1]))
        merged = []
        for start, end in normalized_day:
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        weekly[day] = merged

    cutoff = _as_utc(now) if now is not None else datetime.now(timezone.utc)

    def _validate_one_offs(field_name: str) -> list[dict[str, str]]:
        entries = raw.get(field_name, [])
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            raise ValueError(f"{field_name} must be a list of {{start, end}} windows.")
        if len(entries) > MAX_ONE_OFF_ENTRIES:
            raise ValueError(f"At most {MAX_ONE_OFF_ENTRIES} entries are allowed in {field_name}.")
        out: list[tuple[datetime, datetime]] = []
        for entry in entries:
            if not isinstance(entry, dict) or "start" not in entry or "end" not in entry:
                raise ValueError(f"Each entry in {field_name} needs start and end.")
            s = _parse_instant(entry["start"])
            e = _parse_instant(entry["end"])
            if s >= e:
                raise ValueError(f"Each entry in {field_name} must end after it starts.")
            if e <= cutoff:
                continue  # prune past one-off entries
            out.append((s, e))
        out.sort(key=lambda pair: (pair[0], pair[1]))
        return [{"start": _format_utc(s), "end": _format_utc(e)} for s, e in out]

    return {
        "enabled": enabled,
        "weekly": weekly,
        "visits": _validate_one_offs("visits"),
        "away": _validate_one_offs("away"),
        "bed_clear_minutes": bed_clear,
    }


def _one_off_intervals(entries: Any) -> list[tuple[datetime, datetime]]:
    if not isinstance(entries, list):
        return []
    result: list[tuple[datetime, datetime]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            s = _parse_instant(entry.get("start"))
            e = _parse_instant(entry.get("end"))
        except ValueError:
            continue
        if s < e:
            result.append((s, e))
    return result


def attended_intervals(
    range_start: datetime,
    range_end: datetime,
    config: Optional[dict[str, Any]] = None,
    zone_name: str = "UTC",
) -> list[tuple[datetime, datetime]]:
    """Merged, sorted UTC half-open [start, end) attended intervals clipped to [range_start, range_end]."""
    start_utc = _as_utc(range_start)
    end_utc = _as_utc(range_end)
    if start_utc >= end_utc:
        return []
    if not config or not config.get("enabled"):
        return [(start_utc, end_utc)]

    tz = _resolve_zone(zone_name)
    weekly = config.get("weekly") if isinstance(config.get("weekly"), dict) else {}

    first_day = (start_utc.astimezone(tz).date()) - timedelta(days=1)
    last_day = (end_utc.astimezone(tz).date()) + timedelta(days=1)

    weekly_spans: list[tuple[datetime, datetime]] = []
    day = first_day
    while day <= last_day:
        day_key = DAYS[day.weekday()]
        for win in weekly.get(day_key, ()) or ():
            if not isinstance(win, (list, tuple)) or len(win) != 2:
                continue
            try:
                sh, sm = _parse_hhmm(win[0], allow_24=False)
                eh, em = _parse_hhmm(win[1], allow_24=True)
            except ValueError:
                continue
            if (sh, sm) >= (eh, em):
                continue
            s_utc = local_wall_to_utc(day, sh, sm, tz)
            e_utc = local_wall_to_utc(day, eh, em, tz)
            if s_utc < e_utc and e_utc > start_utc and s_utc < end_utc:
                weekly_spans.append((s_utc, e_utc))
        day += timedelta(days=1)

    weekly_merged = _merge_intervals(weekly_spans)
    away_spans = _one_off_intervals(config.get("away"))
    after_away = _subtract_intervals(weekly_merged, away_spans)
    visit_spans = [
        (s, e) for s, e in _one_off_intervals(config.get("visits"))
        if e > start_utc and s < end_utc
    ]
    combined = _merge_intervals(after_away + visit_spans)

    clipped: list[tuple[datetime, datetime]] = []
    for s, e in combined:
        cs = max(s, start_utc)
        ce = min(e, end_utc)
        if cs < ce:
            clipped.append((cs, ce))
    return clipped


def is_attended(
    instant: datetime,
    config: Optional[dict[str, Any]] = None,
    zone_name: str = "UTC",
) -> bool:
    """True when someone is at the printers at ``instant`` (disabled = always True)."""
    if not config or not config.get("enabled"):
        return True
    t = _as_utc(instant)
    spans = attended_intervals(t - timedelta(minutes=1), t + timedelta(minutes=1), config, zone_name)
    return any(s <= t < e for s, e in spans)


def next_attended(
    instant: datetime,
    config: Optional[dict[str, Any]] = None,
    zone_name: str = "UTC",
    horizon_days: int = NEXT_ATTENDED_HORIZON_DAYS,
) -> Optional[datetime]:
    """Return ``instant`` (UTC) if attended, else the next attended instant within ``horizon_days``, else None."""
    t = _as_utc(instant)
    if not config or not config.get("enabled"):
        return t
    end_horizon = t + timedelta(days=horizon_days)
    spans = attended_intervals(t, end_horizon, config, zone_name)
    for s, e in spans:
        if s <= t < e:
            return t
        if s > t:
            return s
    return None


def bed_clear_minutes_for(config: Optional[dict[str, Any]] = None) -> int:
    """Farm default bed-clear time in minutes (0..120, default 5)."""
    if not isinstance(config, dict):
        return DEFAULT_BED_CLEAR_MINUTES
    val = config.get("bed_clear_minutes", DEFAULT_BED_CLEAR_MINUTES)
    if isinstance(val, bool) or not isinstance(val, int) or not (0 <= val <= MAX_BED_CLEAR_MINUTES):
        return DEFAULT_BED_CLEAR_MINUTES
    return val


def printer_ready_at(
    end: datetime,
    config: Optional[dict[str, Any]] = None,
    zone_name: str = "UTC",
    bed_clear_minutes: Optional[int] = None,
    horizon_days: int = NEXT_ATTENDED_HORIZON_DAYS,
) -> Optional[datetime]:
    """When the printer is free for the next job after a print ends at ``end``.

    When attended hours are off, returns ``end`` (UTC) unchanged.
    When on, returns ``next_attended(end) + bed_clear_minutes``, or None if no attended
    window occurs within ``horizon_days``.
    """
    end_utc = _as_utc(end)
    if not config or not config.get("enabled"):
        return end_utc
    attended_at = next_attended(end_utc, config, zone_name, horizon_days=horizon_days)
    if attended_at is None:
        return None
    clear_min = bed_clear_minutes_for(config) if bed_clear_minutes is None else bed_clear_minutes
    return attended_at + timedelta(minutes=clear_min)


def current_or_next_window(
    instant: datetime,
    config: Optional[dict[str, Any]] = None,
    zone_name: str = "UTC",
    horizon_days: int = NEXT_ATTENDED_HORIZON_DAYS,
) -> Optional[tuple[datetime, Optional[datetime], bool]]:
    """Return ``(start, end, is_active)`` for the current or next attended window, or None when disabled/none."""
    if not config or not config.get("enabled"):
        return None
    t = _as_utc(instant)
    limit = t + timedelta(days=horizon_days)
    # Probe past the boundary so a window ending exactly there keeps its real end.
    spans = attended_intervals(t - timedelta(days=1), limit + timedelta(microseconds=1), config, zone_name)
    for s, e in spans:
        if e > t and s < limit:
            return s, e if e <= limit else None, s <= t
    return None


def completed_deadline(status, actual_end, due_date):
    return "late" if status == "completed" and actual_end and due_date and _as_utc(actual_end) > _as_utc(due_date) else None


def compute_finish_facts(
    expected_end: Optional[datetime],
    due_date: Optional[datetime],
    duration_hours: Optional[float],
    config: Optional[dict[str, Any]],
    zone_name: str = "UTC",
) -> dict[str, Any]:
    """Read-side expected finish facts: finish_attended, ready_at, and deadline_state."""
    if expected_end is None:
        return {"finish_attended": None, "ready_at": None, "deadline_state": None}
    end_utc = _as_utc(expected_end)
    if config and config.get("enabled"):
        attended = is_attended(end_utc, config, zone_name)
        finish_attended: Optional[bool] = attended
        ready = end_utc if attended else next_attended(end_utc, config, zone_name)
    else:
        finish_attended = None
        ready = end_utc

    deadline_state: Optional[str] = None
    if due_date is not None:
        due_utc = _as_utc(due_date)
        dur_seconds = (
            float(duration_hours) * 3600.0
            if duration_hours is not None and duration_hours > 0
            else 3600.0
        )
        tight_margin = timedelta(seconds=max(30 * 60.0, 0.10 * dur_seconds))
        if end_utc > due_utc:
            deadline_state = "late"
        elif (due_utc - end_utc) <= tight_margin:
            deadline_state = "tight"

    return {
        "finish_attended": finish_attended,
        "ready_at": ready,
        "deadline_state": deadline_state,
    }


def _decode_row(raw_value: Any) -> dict[str, Any]:
    if isinstance(raw_value, str):
        try:
            raw_value = json.loads(raw_value)
        except ValueError:
            return default_attended_hours()
    if not isinstance(raw_value, dict):
        return default_attended_hours()
    return raw_value


def attendance_setting_keys():
    """Settings for interpreting attended windows, including the quiet-hours zone fallback."""
    from core.farm_time import FARM_TIMEZONE_KEY
    from core.scheduler_settings import BLACKOUT_KEY
    return ATTENDED_HOURS_KEY, FARM_TIMEZONE_KEY, BLACKOUT_KEY


def get_attended_hours(db: Session, *, now: datetime | None = None, settings=None) -> dict[str, Any]:
    """Read and prune attended hours. Optional settings map keys to raw stored text."""
    if settings is None:
        row = db.query(SystemConfig).filter(SystemConfig.key == ATTENDED_HOURS_KEY).first()
        if not row:
            return default_attended_hours()
        value = row.value
    else:
        if ATTENDED_HOURS_KEY not in settings:
            return default_attended_hours()
        # Match the JSON column's decoding before handling legacy string values.
        value = json.loads(settings[ATTENDED_HOURS_KEY])
    raw = _decode_row(value)
    try:
        return validate_attended_hours(raw, now=now)
    except ValueError:
        log.warning("Attended hours: stored config is invalid; falling back to disabled defaults")
        return default_attended_hours()


class AttendanceSaveConflict(Exception):
    pass


class ExpiredAttendanceEntry(ValueError):
    pass


class AttendanceEntryNotFound(ValueError):
    pass


def set_attended_hours(db: Session, value: dict[str, Any], *, now: datetime | None = None,
                       exception=None) -> dict[str, Any]:
    """Merge a patch or change one exception, retrying if another writer saved first."""
    from sqlalchemy import Text, cast, select, update
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    table = SystemConfig.__table__
    key = table.c.key == ATTENDED_HOURS_KEY
    source = cast(table.c.value, Text)
    for _ in range(5):
        cutoff = now if now is not None else datetime.now(timezone.utc)
        row = db.execute(select(source).where(key)).one_or_none()
        previous = row[0] if row is not None else None
        current = _decode_row(previous)
        patch = {**current, **value}
        if isinstance(value.get("weekly"), dict) and isinstance(current.get("weekly"), dict):
            patch["weekly"] = {**current["weekly"], **value["weekly"]}
        if exception:
            patch = validate_attended_hours(patch, now=cutoff)
            field, entry, remove = exception
            entries = validate_attended_hours({field: [entry]}, now=cutoff)[field]
            if remove:
                if not entries or entries[0] not in patch[field]:
                    raise AttendanceEntryNotFound("That entry was not found.")
                patch[field].remove(entries[0])
            else:
                if not entries:
                    raise ExpiredAttendanceEntry("That time has already passed.")
                patch[field].extend(entries)
        normalized = validate_attended_hours(patch, now=cutoff)
        if row is None:
            insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
            statement = insert(table).values(key=ATTENDED_HOURS_KEY, value=normalized).on_conflict_do_nothing(
                index_elements=[table.c.key])
        else:
            statement = update(table).where(key, source == previous).values(value=normalized)
        if db.execute(statement).rowcount:
            return normalized
    raise AttendanceSaveConflict("The setting changed while saving. Try again.")


def get_attended_window_summary(db: Session, *, now: datetime | None = None) -> Optional[dict[str, Any]]:
    """Summary of the current or next attended window for UI header cards, or None when off/empty."""
    from core.farm_time import farm_zone_source

    cfg = get_attended_hours(db, now=now)
    if not cfg.get("enabled"):
        return None
    zone_name = farm_zone_source(db)[0]
    ref = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    found = current_or_next_window(ref, cfg, zone_name)
    if found is None:
        return None
    start, end, active = found
    return {
        "start": _format_utc(start),
        "end": _format_utc(end) if end is not None else None,
        "active": active,
    }
