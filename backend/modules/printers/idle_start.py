"""Eligibility for the scheduler's one deferred attempt on an already idle printer."""
from datetime import datetime, timedelta, timezone
import logging
import time

from sqlalchemy import text
from sqlalchemy.orm import Session

from core.auto_start_gap import idle_start_enabled, mark_deferred
from core.license_monitor import connection_fingerprint
from core.monitor_observations import IDLE_STATES, watch_id, watched_idle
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


def remember(db, printer, actor, at):
    if (actor.get("_auth_kind") in ("session_jwt", "bearer_jwt")
            and type(actor.get("id")) is int and actor.get("_token_id") is None):
        _confirmations[printer.id] = (at, _configuration(printer), watch_id(db, printer.id))


def _configuration(printer):
    return connection_fingerprint(printer.created_at, printer.api_type, printer.api_host, printer.api_key)


def now_utc():
    return datetime.now(timezone.utc)


def _reason(db, printer_id):
    from modules.printers.models import Printer
    from modules.printers.plate_clear import current_plate_confirmations, select_plate_clear

    if not auto_dispatch_enabled():
        return "automatic_sending_off"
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
    identity = info.get("api_key") if info["api_type"] == "elegoo" else info.get("serial")
    target = connection_fingerprint(info["api_type"], info["ip"], info["port"], identity)
    if not period or not watched_idle(db, printer_id, target, printer.gcode_state, confirmed.timestamp(),
                                      now.timestamp(), expected_id=period):
        return "monitoring_interrupted"


def refusal(conn, printer_id, *, starting=False):
    try:
        with Session(bind=conn) as db:
            reason = _reason(db, printer_id)
            if starting and not reason:
                from core.scheduler_settings import is_in_quiet_hours
                if is_in_quiet_hours(conn):
                    reason = "quiet_hours"
    except Exception as exc:
        reason = "unverified_" + type(exc).__name__
    if reason:
        log.info("Idle start refused for printer %s (%s)", printer_id, reason)
        return "The printer is no longer ready to start automatically. Check the printer and the plate."


def defer_bookings(engine, printer_ids):
    """Run only after commit. A failed check cannot undo or repeat a booking."""
    if not auto_dispatch_enabled():
        return
    for pid in dict.fromkeys(printer_ids):
        try:
            with engine.begin() as conn:
                if not idle_start_enabled(conn):
                    return
                if not refusal(conn, pid):
                    mark_deferred(conn, pid, after_plate_clear=True, idle_start=True)
        except Exception as exc:
            log.warning("Could not queue an idle start for printer %s (%s)", pid, type(exc).__name__)


def start_gate(engine, printer_id, previous, creds):
    """Recheck after a potentially long upload, inside the existing license gate."""
    from modules.printers.dispatch_ams_gate import record_refusal
    from modules.printers.dispatch_acquisition import bounded_status_is_idle

    def checked():
        try:
            # Bambu's capability gate already acquires a fresh MQTT report
            # after upload and checks its age again at the command.
            deadline = time.monotonic() + 10
            if creds["api_type"] != "bambu" and bounded_status_is_idle(creds, deadline) is not True:
                log.info("Idle start refused for printer %s (live_read_failed)", printer_id)
                return record_refusal(checked, "idle_start",
                                      "ODIN could not confirm the printer is idle. Check the printer and the plate.")
            with engine.connect() as conn:
                reason = refusal(conn, printer_id, starting=True)
            if not reason and time.monotonic() >= deadline:
                log.info("Idle start refused for printer %s (live_read_expired)", printer_id)
                reason = "The printer check took too long. Check the printer and the plate."
        except Exception as exc:
            log.warning("Idle start check failed (%s)", type(exc).__name__)
            reason = "ODIN could not check the printer. Check the printer and the plate."
        if reason:
            return record_refusal(checked, "idle_start", reason)
        return prior(previous)

    def prior(callback):
        if callback is None or callback() is True:
            return True
        checked.refusal = getattr(previous, "refusal", None)
        return False

    checked.prepare = lambda: prior(getattr(previous, "prepare", None))
    checked.refusal = None
    return checked
