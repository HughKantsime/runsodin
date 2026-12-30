"""Keep one print end per printer until its monitor can save it."""
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import sqlite3
from threading import Condition, Lock, Thread
from time import monotonic
from typing import Callable

from sqlalchemy import exc as sa

from core.order_production import ProductionLinkageChanged

log = logging.getLogger(__name__)
_DELAYS = (5, 10, 20, 30)
_pending = {}
_lock = Lock()
_attempt_finished = Condition(_lock)


@dataclass
class _End:
    printer_id: int
    print_id: int
    write: Callable
    database: Callable
    observed: datetime
    attempts: int = 0
    errors: int = 0
    due: float = 0
    busy: bool = False
    starting: bool = False
    dispatch: Callable | None = None


def pending(printer_id):
    with _lock:
        return printer_id in _pending


def retry_delay(printer_id):
    """Let reconnect recovery use the same deadline as the live end."""
    with _lock:
        end = _pending.get(printer_id)
        return max(0, end.due - monotonic()) if end else None


def defer_dispatch(printer_id, dispatch):
    """Keep the idle edge until the end is saved, unless another print starts."""
    with _lock:
        end = _pending.get(printer_id)
        if end is None:
            return False
        end.starting = False
        end.dispatch = dispatch
        return True


def _transient(error):
    if isinstance(error, (ProductionLinkageChanged, sqlite3.OperationalError, ConnectionError, TimeoutError,
                          sa.OperationalError, sa.InterfaceError, sa.DisconnectionError, sa.TimeoutError)):
        return True
    if isinstance(error, sa.DBAPIError):
        return error.connection_invalidated or _transient(error.orig)
    # psycopg is optional on SQLite installations.
    if type(error).__module__.startswith('psycopg'):
        import psycopg
        return isinstance(error, (psycopg.OperationalError, psycopg.InterfaceError))
    return False


def _running(end):
    with end.database() as conn:
        return conn.execute("SELECT 1 FROM print_jobs WHERE id=? AND printer_id=? AND status='running'",
                            (end.print_id, end.printer_id)).fetchone() is not None


def observe(printer_id, print_id, write, database):
    """The closure captures only the values for this attempt, never live telemetry."""
    end = _End(printer_id, print_id, write, database, datetime.now(timezone.utc))
    with _lock:
        if printer_id in _pending:
            return
        _pending[printer_id] = end
    retry(printer_id)


def retry(printer_id, *, starting=False, force=False, stop_deadline=None):
    """Return whether the printer is clear. Never hold the registry lock during I/O."""
    with _lock:
        end = _pending.get(printer_id)
        if end is None:
            return True
        if stop_deadline is not None:
            if not _attempt_finished.wait_for(lambda: not end.busy, stop_deadline - monotonic()):
                return False
            if _pending.get(printer_id) is not end:
                return True
            if monotonic() >= stop_deadline:
                return False
        # Force the first new start, then pace its repeated status packets.
        if starting and not end.starting:
            end.dispatch = None
            # A start seen during another attempt keeps its one forced try.
            if not end.busy:
                force = end.starting = True
        if end.busy or (not force and monotonic() < end.due):
            return False
        end.busy = True
        end.attempts += 1

    saved = False
    try:
        # If even the read after an ambiguous commit failed, check again before
        # touching the row. A successful policy refusal is final, even if running.
        if end.attempts == 1 or _running(end):
            end.write(end.observed)
        saved = True
    except Exception as error:
        try:
            saved = not _running(end)
        except Exception:
            pass
        if not saved:
            if not _transient(error):
                end.errors += 1
            if end.errors >= 5:
                log.error("Print end on printer %s could not be saved after five errors", printer_id)
            else:
                if end.attempts == 1:
                    log.warning("Print end on printer %s could not be saved yet; will retry", printer_id)
                end.due = monotonic() + _DELAYS[min(end.attempts, len(_DELAYS)) - 1]
                return False
    finally:
        with _lock:
            end.busy = False
            _attempt_finished.notify_all()
            if saved or end.errors >= 5:
                del _pending[printer_id]
    if saved:
        if end.attempts > 1:
            log.info("Print end on printer %s saved", printer_id)
        # The caller is about to record a new print. Its own end brings the next idle edge.
        if end.dispatch and not starting and stop_deadline is None:
            Thread(target=end.dispatch, daemon=True).start()
    return saved


def flush(seconds=4):
    """A stuck connection must not extend the monitor's shutdown deadline."""
    deadline = monotonic() + seconds
    with _lock:
        workers = [Thread(target=retry, args=(pid,), kwargs=dict(force=True, stop_deadline=deadline),
                          daemon=True) for pid in _pending]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(max(0, deadline - monotonic()))
