"""Eligibility for the scheduler's one deferred attempt on an already idle printer."""
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Event
from datetime import datetime, timedelta, timezone
import logging
import time

from sqlalchemy import text
from sqlalchemy.orm import Session

from core.auto_start_gap import idle_start_enabled, mark_deferred
from core.license_monitor import connection_fingerprint
from core.monitor_observations import IDLE_STATES, WatchStamp, watch_id, watch_stamp, watched_idle
from core.printer_presence import is_online
from core.scheduler_settings import auto_dispatch_enabled
from modules.printers.dispatch_loading import _get_printer_info
from modules.printers.dispatch_support import automatic_dispatch_unsupported_reason
from modules.printers.support_levels import dispatch_refusal

log = logging.getLogger("odin.dispatch")
MAX_CLEAR_AGE = timedelta(hours=12)
# Only the API records confirmations and replays bookings. A new API worker
# cannot vouch for an earlier worker's confirmation. A rollback cannot match
# the exact timestamp required from the committed plate history below.
_confirmations = {}
shutdown = ContextVar("idle_replay_shutdown", default=Event())


@dataclass
class IdleAttempt:
    """One candidate, shared by admission, adapter gates and the replay loop."""
    admitted: WatchStamp | None = None  # replaced by the first report read after the upload
    reason: str | None = None

    def refuse(self, printer_id, reason):
        self.reason = reason
        log.info("Idle start refused for printer %s (%s)", printer_id, reason)
        return "The printer is no longer ready to start automatically. Check the printer and the plate."


def _wait_for_renewal(engine, printer_id, attempt):
    """A report committed during the upload proves nothing about its end. Start from a new baseline."""
    stop = shutdown.get()
    deadline = time.monotonic() + 25
    with engine.connect() as conn:
        uploaded = watch_stamp(conn, printer_id)
    if (not attempt.admitted or not uploaded or uploaded.id != attempt.admitted.id
            or uploaded.at < attempt.admitted.at):
        return False
    attempt.admitted = admitted = uploaded
    while not stop.is_set() and time.monotonic() < deadline:
        with engine.connect() as conn:
            current = watch_stamp(conn, printer_id)
        remaining = deadline - time.monotonic()
        if not current or current.id != admitted.id or current.at < admitted.at or remaining <= 0:
            return False
        if current.renews(admitted):
            return not stop.is_set()
        if stop.wait(min(1, remaining)):
            break
    return False


def remember(db, printer, actor, at):
    if (actor.get("_auth_kind") in ("session_jwt", "bearer_jwt")
            and type(actor.get("id")) is int and actor.get("_token_id") is None):
        _confirmations[printer.id] = (at, _configuration(printer), watch_id(db, printer.id))


def _configuration(printer):
    return connection_fingerprint(printer.created_at, printer.api_type, printer.api_host, printer.api_key)


def now_utc():
    return datetime.now(timezone.utc)


def _reason(db, printer_id, attempt, admitting, before_upload):
    from modules.printers.models import Printer
    from modules.printers.plate_clear import current_plate_confirmations, select_plate_clear

    from core import pending_print_ends
    if pending_print_ends.start_pending(printer_id):
        return "busy_or_waiting_for_plate"
    if not idle_start_enabled(db):
        return "idle_start_off"
    printer = db.get(Printer, printer_id)
    if printer is None or not printer.is_active:
        return "inactive"
    # SQLite can contain non-boolean values which the ORM renders as true.
    if db.execute(text("SELECT wait_for_plate_clear FROM printers WHERE id=:id"),
                  {"id": printer_id}).scalar_one() not in (True, 1):
        return "plate_check_off"
    if (not printer.api_type or automatic_dispatch_unsupported_reason(printer)
            or dispatch_refusal(db, printer_id, printer.api_type)):
        return "unsupported_printer"
    now = now_utc()
    if printer.gcode_state not in IDLE_STATES or not is_online(printer.gcode_state, printer.last_seen, now):
        return "no_fresh_idle_reading"
    waiting, latest, busy = select_plate_clear(db, [printer_id], strict=True)
    if printer_id in busy or printer_id in waiting:
        return "busy_or_waiting_for_plate"
    confirmed = current_plate_confirmations(db, [printer], {"role": "admin", "group_id": None},
                                            strict=True).get(printer_id)
    if confirmed is None:
        return "no_current_confirmation"
    if printer_id not in latest or confirmed <= latest[printer_id].ended:
        return "no_confirmation_after_last_print"
    if not timedelta(0) <= now - confirmed <= MAX_CLEAR_AGE:
        return "confirmation_out_of_range"
    at, configuration, period = _confirmations.get(printer_id, (None, None, None))
    if at != confirmed or configuration != _configuration(printer):
        return "no_personal_confirmation_this_session"
    info = _get_printer_info(printer_id, connection=db.connection())
    if not info or not info["is_active"] or not info["ip"]:
        return "unknown_printer"
    if info["api_type"] == "prusalink":
        from modules.printers.adapters.prusalink import dispatch_printer
        if dispatch_printer(info).split_unavailable(printer_id):
            return "starts_with_the_upload"
    identity = info.get("api_key") if info["api_type"] == "elegoo" else info.get("serial")
    target = connection_fingerprint(info["api_type"], info["ip"], info["port"], identity)
    stamp = watched_idle(db, printer_id, target, printer.gcode_state, confirmed.timestamp(),
                         now_utc().timestamp(), expected_id=period)
    if not period or not stamp:
        return "monitoring_interrupted"
    if attempt is not None:
        if admitting:
            attempt.admitted = stamp
        elif not stamp.renews(attempt.admitted) and not (before_upload and stamp == attempt.admitted):
            return "monitoring_not_renewed"
        if shutdown.get().is_set():
            return "shutting_down"


def refusal(conn, printer_id, *, attempt=None, admitting=False, before_upload=False, sending=None):
    from modules.printers.dispatch import sending_allowed
    try:
        if sending is None:
            sending = sending_allowed(conn) if attempt else auto_dispatch_enabled(conn)
        if not sending:
            return (attempt or IdleAttempt()).refuse(printer_id, "automatic_sending_off")
        with Session(bind=conn) as db:
            reason = _reason(db, printer_id, attempt, admitting, before_upload)
            if attempt is not None and not reason:
                from core.scheduler_settings import is_in_quiet_hours
                if is_in_quiet_hours(conn):
                    reason = "quiet_hours"
    except Exception as exc:
        reason = "unverified_" + type(exc).__name__
    if reason:
        return (attempt or IdleAttempt()).refuse(printer_id, reason)


def defer_bookings(engine, printer_ids, *, sending=None):
    """Run only after commit. A failed check cannot undo or repeat a booking."""
    if sending is False:
        return
    for pid in dict.fromkeys(printer_ids):
        try:
            with engine.begin() as conn:
                if sending is None:
                    sending = auto_dispatch_enabled(conn)
                if not sending or not idle_start_enabled(conn):
                    return
                if not refusal(conn, pid, sending=sending):
                    mark_deferred(conn, pid, after_plate_clear=True, idle_start=True)
        except Exception as exc:
            log.warning("Could not queue an idle start for printer %s (%s)", pid, type(exc).__name__)


def start_gate(engine, printer_id, previous, creds, attempt):
    """Recheck after a potentially long upload, inside the existing license gate."""
    from modules.printers.dispatch_ams_gate import record_refusal
    from modules.printers.dispatch_acquisition import bounded_status_is_idle

    def reject(reason):
        return record_refusal(checked, "idle_start", attempt.refuse(printer_id, reason))

    def prepare():
        # Before license admission and Bambu's time-limited capability read.
        try:
            if not _wait_for_renewal(engine, printer_id, attempt):
                return reject("monitoring_not_renewed")
        except Exception:
            return reject("monitoring_not_renewed")
        return prior(getattr(previous, "prepare", None))

    def checked(*, before_upload=False):
        try:
            # Bambu's capability gate already acquires a fresh MQTT report
            # after upload and checks its age again at the command.
            deadline = time.monotonic() + 10
            if creds["api_type"] != "bambu" and bounded_status_is_idle(creds, deadline) is not True:
                return reject("live_read_failed")
            with engine.connect() as conn:
                message = refusal(conn, printer_id, attempt=attempt, before_upload=before_upload)
            if message:
                return record_refusal(checked, "idle_start", message)
            if time.monotonic() >= deadline:
                return reject("live_read_expired")
            if before_upload:
                return prior(getattr(previous, "before_upload", None))
            # The staggered start was reserved before the upload and the wait. Count from here.
            from core.auto_start_gap import record_start
            record_start(engine, automatic=False)
        except Exception as exc:
            return reject("unverified_" + type(exc).__name__)
        return prior(previous)

    def prior(callback):
        if callback is None or callback() is True:
            return True
        checked.refusal = getattr(previous, "refusal", None)
        # Any failed check of this printer ends the attempt for every candidate.
        attempt.reason = attempt.reason or getattr(checked.refusal, "code", None) or "start_check_failed"
        return False

    # Only the command check waits for renewal and stamps the staggered start.
    checked.before_upload = lambda: checked(before_upload=True)
    checked.prepare = prepare
    checked.refusal = None
    return checked
