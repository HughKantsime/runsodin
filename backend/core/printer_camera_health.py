"""Last chamber camera result shared by API workers."""
from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite

from core.db import current_engine
from core.models import SystemConfig

log = logging.getLogger("odin.camera_relay")
STATES = ("ok", "no_picture", "unreachable", "blocked")


def cache_key(printer_id):
    return f"printer.camera_health.{printer_id}"


def save(printer_id, state):
    try:
        if state not in STATES:
            return False
        value = {"state": state, "at": datetime.now(timezone.utc).isoformat()}
        with current_engine().begin() as conn:
            dialect = postgresql if conn.dialect.name == "postgresql" else sqlite
            config = SystemConfig.__table__
            insert = dialect.insert(config).values(key=cache_key(printer_id), value=value)
            conn.execute(insert.on_conflict_do_update(
                index_elements=[config.c.key], set_={"value": insert.excluded.value}))
        return True
    except Exception:
        log.warning("Could not save camera health")
        return False


def read(printer_id, db=None):
    try:
        query = select(SystemConfig.value).where(SystemConfig.key == cache_key(printer_id))
        if db is None:
            with current_engine().connect() as conn:
                value = conn.scalar(query)
        else:
            value = db.scalar(query)
        if not isinstance(value, dict) or value.get("state") not in STATES:
            return "unknown"
        at = datetime.fromisoformat(value["at"])
        if at.tzinfo is None:
            return "unknown"
        if value["state"] != "ok" and datetime.now(timezone.utc) - at > timedelta(seconds=60):
            return "unknown"
        return value["state"]
    except Exception:
        log.warning("Could not read camera health")
        return "unknown"
