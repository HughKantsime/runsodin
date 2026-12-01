"""Shared printer heartbeat rule. Database timestamps are UTC."""
from core.db_compat import as_utc_datetime

ONLINE_SECONDS = 90


def heartbeat_time(last_seen):
    try:
        value = last_seen.strip() if isinstance(last_seen, str) else last_seen
        return as_utc_datetime(value)
    except (ValueError, TypeError):
        return None


def is_online(gcode_state, last_seen, now) -> bool:
    if (gcode_state or "").strip().upper() == "OFFLINE":
        return False
    seen = heartbeat_time(last_seen)
    return seen is not None and 0 <= (now - seen).total_seconds() < ONLINE_SECONDS
