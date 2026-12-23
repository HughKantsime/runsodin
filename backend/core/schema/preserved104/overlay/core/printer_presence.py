"""Shared printer heartbeat rule. Database timestamps are UTC."""
import json
import math
import time

from sqlalchemy import text

from core.db_compat import as_utc_datetime
from core.dispatch_observation_executor import TransactionView

ONLINE_SECONDS = 90
OFFLINE_STATE_KEY = "printer_offline_alert_state"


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


def bed_reading(temperature, age=0):
    """Stamp the measurement before partial reports are merged or defaulted."""
    if type(temperature) in (int, float) and math.isfinite(temperature):
        return {"temperature": temperature, "at": time.time() - age}


def bed_reading_key(printer_id):
    return f"printer.live_state.{printer_id}.bed"


def record_online_heartbeat(connection, printer_id, *, bed=None):
    """Record the first heartbeat and the first recovery from each observed outage."""
    db = TransactionView(connection)
    if bed is not None:
        db.execute(text("INSERT INTO system_config (key,value) VALUES (:key,:value) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value"),
                   {"key": bed_reading_key(printer_id), "value": json.dumps(bed)})
    # The checker remembers the marker it saw while offline. Once a recovery
    # replaces that marker, later heartbeats can skip the write.
    if db.dialect.name == "postgresql":
        stamp = "to_json(last_seen)"
        # write_config_text stores the outage document as a JSON string here.
        observed = """(CASE WHEN (outage.value #>> '{}') IS JSON OBJECT
                            THEN CAST(outage.value #>> '{}' AS json) END)
                      -> CAST(:printer AS text) ->> 'last_online'"""
        marker = "marker.value #>> '{}'"
    else:
        stamp = "json_quote(last_seen)"
        observed = """json_extract(CASE WHEN json_valid(outage.value) THEN outage.value END,
                                   '$."' || :printer || '".last_online')"""
        marker = "marker.value"
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- stamp/observed/marker are literals chosen by dialect in this function; key, printer id and outage key are bound
    db.execute(text(f"""
        INSERT INTO system_config (key, value)
        SELECT :key, {stamp} FROM printers
        LEFT JOIN system_config AS marker ON marker.key=:key
        WHERE id=:id AND last_seen IS NOT NULL AND UPPER(TRIM(COALESCE(gcode_state,''))) <> 'OFFLINE'
          AND (marker.key IS NULL OR EXISTS (
              SELECT 1 FROM system_config AS outage
              WHERE outage.key=:outage_key AND ({observed}) = ({marker})
          ))
        ON CONFLICT (key) DO UPDATE SET value=excluded.value
    """), {"key": last_online_key(str(printer_id)), "id": printer_id,
           "printer": str(printer_id), "outage_key": OFFLINE_STATE_KEY})
