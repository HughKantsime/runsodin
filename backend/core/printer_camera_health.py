"""Last chamber or HTTP camera result shared by API workers."""
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
import logging
import threading
from time import monotonic

from sqlalchemy import column, literal, select, table
from sqlalchemy.dialects import postgresql, sqlite

from core.db import current_engine
from core.models import SystemConfig

log = logging.getLogger("odin.camera_relay")
STATES = ("ok", "no_picture", "unreachable", "blocked")
_http_writes = OrderedDict()
_http_lock = threading.Condition()
_http_pending = deque(maxlen=256)
_http_writer = None


def cache_key(printer_id):
    return f"printer.camera_health.{printer_id}"


def record_http(printer_id, state):
    """Reserve the write before trying it so concurrent fetches and failed saves are throttled."""
    global _http_writer
    try:
        with _http_lock:
            now = monotonic()
            previous = _http_writes.get(printer_id)
            if previous and previous[0] == state and now - previous[1] < 30:
                _http_writes.move_to_end(printer_id)
                return
            _http_writes[printer_id] = (state, now)
            _http_writes.move_to_end(printer_id)
            if len(_http_writes) > 4096:
                _http_writes.popitem(last=False)
            if len(_http_pending) == _http_pending.maxlen:
                return
            if _http_writer is None or not _http_writer.is_alive():
                _http_writer = threading.Thread(target=_write_http, name="http-camera-health", daemon=True)
                _http_writer.start()
            _http_pending.append((printer_id, state))
            _http_lock.notify()
    except Exception:
        log.warning("Could not save camera health")


def _write_http():
    while True:
        with _http_lock:
            _http_lock.wait_for(lambda: _http_pending)
            # Leave the active write in the queue until save finishes, outside the lock.
            printer_id, state = _http_pending[0]
        try:
            save(printer_id, state)
        except Exception:
            log.warning("Could not save camera health")
        finally:
            with _http_lock:
                _http_pending.popleft()
                if not _http_pending:
                    _http_lock.notify_all()


def flush_http(timeout):
    """For tests only: wait for queued and in-progress saves to finish."""
    with _http_lock:
        return _http_lock.wait_for(lambda: not _http_pending, timeout)


def save(printer_id, state):
    try:
        if state not in STATES:
            return False
        value = {"state": state, "at": datetime.now(timezone.utc).isoformat()}
        with current_engine().begin() as conn:
            dialect = postgresql if conn.dialect.name == "postgresql" else sqlite
            config = SystemConfig.__table__
            printers = table("printers", column("id"))
            # Serialize with printer deletion on PostgreSQL. SQLite locks writes itself.
            source = (select(literal(cache_key(printer_id)), literal(value, type_=config.c.value.type))
                      .select_from(printers).where(printers.c.id == printer_id)
                      .with_for_update(read=True, key_share=True))
            insert = dialect.insert(config).from_select(["key", "value"], source)
            result = conn.execute(insert.on_conflict_do_update(
                index_elements=[config.c.key], set_={"value": insert.excluded.value}))
            return result.rowcount == 1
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
