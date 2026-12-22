"""Weekly wall-clock windows shared by farm attendance and printer hours."""
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_WINDOWS_PER_DAY = 4
_TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")


def as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_hhmm(value: Any, *, allow_24: bool = False) -> tuple[int, int]:
    if not isinstance(value, str):
        raise ValueError("Time must be HH:MM (for example 09:00).")
    raw = value.strip()
    if allow_24 and raw == "24:00":
        return 24, 0
    m = _TIME_RE.match(raw)
    if not m:
        raise ValueError("Invalid time format. Use HH:MM in 24-hour time (for example 09:00).")
    return int(m.group(1)), int(m.group(2))


def format_hhmm(h: int, m: int) -> str:
    return f"{h:02d}:{m:02d}"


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


def merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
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


def validate_weekly(raw_weekly):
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
            sh, sm = parse_hhmm(win[0], allow_24=False)
            eh, em = parse_hhmm(win[1], allow_24=True)
            if (sh, sm) >= (eh, em):
                raise ValueError(
                    f"Window {win[0]}–{win[1]} on {day} must end after it starts (split overnight windows across two days)."
                )
            normalized_day.append([format_hhmm(sh, sm), format_hhmm(eh, em)])
        normalized_day.sort(key=lambda pair: (pair[0], pair[1]))
        merged = []
        for start, end in normalized_day:
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        weekly[day] = merged
    return weekly


def weekly_intervals(weekly, start_utc, end_utc, tz):
    """Merge windows from one local day before the range through one day after.

    An interval that began earlier starts at the first window of that extra day.
    """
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
                sh, sm = parse_hhmm(win[0], allow_24=False)
                eh, em = parse_hhmm(win[1], allow_24=True)
            except ValueError:
                continue
            if (sh, sm) >= (eh, em):
                continue
            s_utc = local_wall_to_utc(day, sh, sm, tz)
            e_utc = local_wall_to_utc(day, eh, em, tz)
            if s_utc < e_utc:
                weekly_spans.append((s_utc, e_utc))
        day += timedelta(days=1)

    return merge_intervals(weekly_spans)
