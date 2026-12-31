"""O.D.I.N. — Scheduler blackout hours (saved in Settings > General).

Stored in system_config so a save takes effect on the next scheduler run.
The BLACKOUT_START / BLACKOUT_END environment settings are the defaults when
nothing has been saved.

The saved value is {"start", "end", "timezone"}: the clock times are in that IANA
time zone. A value saved before the time zone existed, and the environment
defaults, have no time zone and mean UTC, as they always did.
"""

from datetime import datetime, timezone
import json
import logging
import os
import re
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

from core.config import settings as defaults
from core.models import SystemConfig
from core.request_settings import read_settings, stored_json

log = logging.getLogger("odin.scheduler")

AUTO_DISPATCH_KEY = "auto_dispatch_enabled"
BLACKOUT_KEY = "scheduler_blackout"
SKIP_OFFLINE_KEY = "scheduler_skip_offline_hours"
# A window whose start equals its end blocks nothing: that is how "off" is stored.
BLACKOUT_OFF = ("00:00", "00:00")


def auto_dispatch_enabled(db_or_conn=None, *, settings=None) -> bool:
    """Use the saved JSON boolean, falling back to the server default until set."""
    if settings is None:
        if db_or_conn is None:
            from core.db import engine
            with engine.connect() as conn:
                settings = read_settings(conn, [AUTO_DISPATCH_KEY])
        else:
            settings = read_settings(db_or_conn, [AUTO_DISPATCH_KEY])
    value = stored_json(settings.get(AUTO_DISPATCH_KEY))
    if type(value) is bool:
        return value
    return os.environ.get("AUTO_DISPATCH", "false").lower() == "true"


def get_skip_offline_hours(db: Session, *, settings=None) -> int:
    hours = (stored_json(settings.get(SKIP_OFFLINE_KEY)) if settings is not None else
             db.query(SystemConfig.value).filter_by(key=SKIP_OFFLINE_KEY).scalar())
    return hours if type(hours) is int and 1 <= hours <= 720 else 0


def set_skip_offline_hours(db: Session, hours: int) -> None:
    from sqlalchemy.dialects import postgresql, sqlite
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    table = SystemConfig.__table__
    insert = dialect.insert(table).values(key=SKIP_OFFLINE_KEY, value=hours)
    db.execute(insert.on_conflict_do_update(index_elements=[table.c.key], set_={"value": insert.excluded.value}))


def check_blackout_clock(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"([01]?[0-9]|2[0-3]):[0-5][0-9]", value):
        raise ValueError("Invalid time format. Use HH:MM (e.g., 22:30)")
    return value


def blackout_is_off(start: str, end: str) -> bool:
    return start == end


_warned_blackout_zones: set[str] = set()


def _blackout_zone(name):
    try:
        return ZoneInfo(name)
    except Exception:
        if name not in _warned_blackout_zones:
            _warned_blackout_zones.add(name)
            log.warning("Quiet hours: unknown time zone %r; applying the window in UTC", name)
        return timezone.utc


def is_blackout_time(
    dt: datetime,
    start: str,
    end: str,
    tz_name: str | None = None,
) -> bool:
    """True when ``dt`` falls inside the quiet-hours window [start, end) in ``tz_name`` (UTC when None).

    Shared by the scheduler, waiting-reason display, and auto-dispatch (B136).
    """
    if blackout_is_off(start, end):
        return False
    start_h, start_m = map(int, start.split(":"))
    end_h, end_m = map(int, end.split(":"))
    check_dt = dt
    if tz_name:
        if check_dt.tzinfo is None:
            check_dt = check_dt.replace(tzinfo=timezone.utc)
        check_dt = check_dt.astimezone(_blackout_zone(tz_name if isinstance(tz_name, str) else "<invalid>"))
    minutes = check_dt.hour * 60 + check_dt.minute
    blackout_start = start_h * 60 + start_m
    blackout_end = end_h * 60 + end_m
    if blackout_start > blackout_end:
        return minutes >= blackout_start or minutes < blackout_end
    return blackout_start <= minutes < blackout_end


def read_blackout_config(db_or_conn, *, settings=None) -> tuple[str, str, str | None]:
    """Read start, end and timezone. Optional settings map keys to raw stored text."""
    mapped = settings is not None
    if not mapped:
        row = db_or_conn.execute(
            text("SELECT value FROM system_config WHERE key = :key"),
            {"key": BLACKOUT_KEY},
        ).fetchone()
        settings = {} if row is None else {BLACKOUT_KEY: row[0]}
    if BLACKOUT_KEY not in settings:
        start, end, tz_name = defaults.blackout_start, defaults.blackout_end, None
    else:
        raw = settings[BLACKOUT_KEY]
        if mapped:
            raw = stored_json(raw)
        value = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(value, dict):
            raise ValueError("Invalid quiet-hours window")
        start, end = value.get("start"), value.get("end")
        tz_name = value.get("timezone")
    return check_blackout_clock(start), check_blackout_clock(end), tz_name


def is_in_quiet_hours(db_or_conn, now: datetime | None = None, settings=None) -> bool:
    """Check quiet hours at UTC now. Optional settings map keys to raw stored text."""
    start, end, tz_name = read_blackout_config(db_or_conn, settings=settings)
    ref = datetime.now(timezone.utc) if now is None else now
    return is_blackout_time(ref, start, end, tz_name)


def disable_blackout(db: Session) -> None:
    """Save "no quiet hours"; the caller commits. New installs start this way (setup wizard);
    an install that never saved a window keeps the BLACKOUT_START / BLACKOUT_END defaults."""
    set_blackout(db, *BLACKOUT_OFF)


def check_timezone(name: str) -> str:
    """Return ``name`` when it is an IANA time zone this server knows; ValueError otherwise."""
    try:
        ZoneInfo(name)
    except Exception:  # unknown key, empty, a directory name, a path outside the zone database
        raise ValueError("Unknown time zone. Use an IANA name such as America/New_York.") from None
    return name


def get_blackout_timezone(db: Session) -> str | None:
    """IANA zone the saved window's clock times are in; None means UTC (never saved with a zone)."""
    row = db.query(SystemConfig).filter(SystemConfig.key == BLACKOUT_KEY).first()
    value = row.value if row and isinstance(row.value, dict) else {}
    return value.get("timezone") or None


def get_blackout(db: Session) -> tuple[str, str]:
    """Effective (start, end) blackout window as HH:MM strings, in get_blackout_timezone (UTC when None)."""
    row = db.query(SystemConfig).filter(SystemConfig.key == BLACKOUT_KEY).first()
    value = row.value if row and isinstance(row.value, dict) else {}
    return (value.get("start") or defaults.blackout_start, value.get("end") or defaults.blackout_end)


def set_blackout(db: Session, start: str | None, end: str | None, timezone: str | None = None) -> None:
    """Save either end of the window and, when given, its time zone; the caller commits.
    Without a time zone the saved one is kept: a window with none stays UTC."""
    current_start, current_end = get_blackout(db)
    value = {"start": start or current_start, "end": end or current_end}
    zone = check_timezone(timezone) if timezone else get_blackout_timezone(db)
    if zone:
        value["timezone"] = zone
    row = db.query(SystemConfig).filter(SystemConfig.key == BLACKOUT_KEY).first()
    if row:
        row.value = value
    else:
        db.add(SystemConfig(key=BLACKOUT_KEY, value=value))
