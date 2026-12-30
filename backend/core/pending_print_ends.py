"""Keep observed print boundaries in order until their monitor can save them."""
from dataclasses import dataclass, field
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
_starts = {}
START_PENDING = object()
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
        starts = _starts.get(printer_id)
        if starts:
            if starts[-1].end:
                starts[-1].dispatch = dispatch
            return True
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


def now():
    return datetime.now(timezone.utc)


def _delay(attempts):
    return _DELAYS[min(attempts, len(_DELAYS)) - 1]


def _running(end):
    with end.database() as conn:
        return conn.execute("SELECT 1 FROM print_jobs WHERE id=? AND printer_id=? AND status='running'",
                            (end.print_id, end.printer_id)).fetchone() is not None


def observe(printer_id, print_id, write, database, *, observed=None):
    """The closure captures only the values for this attempt, never live telemetry."""
    end = _End(printer_id, print_id, write, database, observed or now())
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
                end.due = monotonic() + _delay(end.attempts)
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


@dataclass
class _Start:
    name: str
    uid: str | None
    write: Callable
    publish: Callable
    replaced: Callable
    busy: bool = False
    attempts: int = 0
    errors: int = 0
    due: float = 0
    end: Callable | None = None
    dispatch: Callable | None = None
    attention: dict[str, Callable] = field(default_factory=dict)

    def different(self, name, uid):
        if self.uid and uid:
            return self.uid != uid
        return bool(name and name != 'Unknown' and self.name and self.name != 'Unknown' and name != self.name)


def start_pending(printer_id):
    with _lock:
        return bool(_starts.get(printer_id))


def defer_attention(printer_id, kind, deliver):
    """Keep only the latest of each fault for the print currently on the printer."""
    with _lock:
        queue = _starts.get(printer_id)
        if not queue:
            return False
        current = queue[-1]
        if kind == 'resumed':
            current.attention.clear()
        elif not current.end:
            # Reinsert so a runout and pause replay in observation order.
            current.attention.pop(kind, None)
            current.attention[kind] = deliver
        return True


def keep_end(printer_id, finish, *, dispatch=None):
    """Save the first terminal reading even if the next poll has already changed."""
    with _lock:
        queue = _starts.get(printer_id)
        if not queue:
            return False
        if not queue[-1].end:
            observed = now()
            queue[-1].attention.clear()
            queue[-1].end = lambda identifier: finish(identifier, observed)
            queue[-1].dispatch = dispatch
    _save_starts(printer_id)
    return True


def record_start(printer_id, name, uid, write, publish, replaced):
    """Return a committed id, START_PENDING, or None for a final refusal."""
    with _lock:
        queue = _starts.setdefault(printer_id, [])
        if not queue or queue[-1].end:
            queue.append(_Start(name, uid, write, publish, replaced))
        elif queue[-1].different(name, uid):
            return START_PENDING
        force = len(queue) == 1
    identifier = _save_starts(printer_id, force=force)
    return START_PENDING if start_pending(printer_id) else identifier


def poll_start(printer_id, active, name, uid=None, *, cancel_replaced=False, resumed=False):
    """Return True if this active reading must enter the monitor's new-print branch."""
    with _lock:
        queue = _starts.get(printer_id)
        if not queue:
            return False
        current = queue[-1]
        if active:
            current.dispatch = None
            if current.end:
                return True
            if current.different(name, uid):
                # Capture the next start before doing any more (potentially slow) I/O.
                observed = now()
                current.attention.clear()
                current.end = lambda identifier: current.replaced(identifier, observed, cancel_replaced)
                return True
            # The retry can succeed on the very poll that reports the resume.
            if resumed:
                current.attention.clear()
            # Later packets can supply missing identity. Keep the original write unchanged.
            current.uid = current.uid or uid
            if current.name == 'Unknown' and name:
                current.name = name
        elif not current.end:
            return False  # The monitor decides which readings actually prove an end.
    _save_starts(printer_id)
    return False


def _save_starts(printer_id, *, force=False):
    """Only the head can write. Hand its end to the existing end retry before advancing."""
    from core.attempt_start_plan import StartRefused
    while True:
        with _lock:
            queue = _starts.get(printer_id)
            if not queue or printer_id in _pending:
                return None
            start = queue[0]
            if start.busy or (not force and monotonic() < start.due):
                return None
            start.busy = True
            start.attempts += 1
        force = False
        result = None
        try:
            result = start.write()
        except StartRefused as refusal:
            # The owner deliberately declined tracking this observation.
            log.warning("Print start on printer %s is not tracked: %s", printer_id, refusal)
        except Exception as error:
            if not _transient(error):
                start.errors += 1
            if start.errors < 5:
                if start.attempts == 1:
                    log.warning("Print start on printer %s could not be saved yet; will retry", printer_id)
                with _lock:
                    start.due = monotonic() + _delay(start.attempts)
                    start.busy = False
                return None
            log.error("Print start on printer %s could not be saved after five errors", printer_id)
        identifier = result.id if result else None
        if identifier:
            if start.attempts > 1:
                log.info("Print start on printer %s saved", printer_id)
            try:
                start.publish(result)
            except Exception as error:
                log.error("Committed print start delivery failed on printer %s (%s)", printer_id, type(error).__name__)
        # Keep the busy head in place during handoff so a later start cannot
        # write before observe() has registered this end. Check and pop together.
        handed_off = False
        while True:
            with _lock:
                finish = start.end
                if handed_off or not identifier or not finish:
                    start.busy = False
                    queue.pop(0)
                    last = not queue
                    if last:
                        del _starts[printer_id]
                    break
            try:
                finish(identifier)
            except Exception as error:
                log.error("Print end handoff failed on printer %s (%s)", printer_id, type(error).__name__)
            handed_off = True
        for deliver in start.attention.values():
            try:
                deliver(identifier)
            except Exception as error:
                log.error("Print attention delivery failed on printer %s (%s)", printer_id, type(error).__name__)
        if last:
            if start.dispatch and not defer_dispatch(printer_id, start.dispatch):
                Thread(target=start.dispatch, daemon=True).start()
            return identifier
