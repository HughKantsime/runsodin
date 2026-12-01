"""Shared printer heartbeat rule. Database timestamps are UTC."""
from sqlalchemy import text

from core.db_compat import as_utc_datetime
from core.dispatch_observation_executor import TransactionView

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


def last_online_key(printer_id_text):
    return "printer.live_state." + printer_id_text + ".last_online"


def record_online_heartbeat(connection, printer_id):
    """Capture the last online heartbeat in the same transaction as the printer update."""
    db = TransactionView(connection)
    # Both expressions store a JSON string in system_config.value. Read the
    # resulting state so a partial poll that leaves OFFLINE intact is ignored.
    stamp = "to_json(last_seen)" if db.dialect.name == "postgresql" else "json_quote(last_seen)"
    db.execute(text(f"""
        INSERT INTO system_config (key, value)
        SELECT :key, {stamp} FROM printers
        WHERE id=:id AND last_seen IS NOT NULL AND UPPER(TRIM(COALESCE(gcode_state,''))) <> 'OFFLINE'
        ON CONFLICT (key) DO UPDATE SET value=excluded.value
    """), {"key": last_online_key(str(printer_id)), "id": printer_id})
