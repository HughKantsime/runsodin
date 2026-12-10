"""Read-only fleet status for home automation integrations (Home Assistant).

Spec: .claude/specs/home-assistant-integration.md (Part A).

Every value comes from ODIN's database. This route never contacts a printer,
an adapter or an MQTT broker, so an integration may poll it every few seconds
without taking printer connection slots (unlike /printers/live-status, which
opens a session to each printer per call).
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from core.db import get_db
from core.printer_presence import is_online
from core.printer_utils import is_idle_state
from core.display_names import display_names
from core.hms_state import distinct_entries, is_notice, historical_hms_notice
from core.rbac import get_org_scope, require_role, require_scope, should_filter_org
from modules.printers.integration_floor import HIDDEN_ERROR_MESSAGE, Floor, iso as _iso, to_utc as _utc
from modules.printers.models import Printer
from modules.printers.route_utils import get_camera_url

router = APIRouter()

SCHEMA_VERSION = 2
LIVE_CLEAR_AFTER = timedelta(minutes=10)
PRINTING_STATES = frozenset({"RUNNING", "PRINTING"})
PAUSED_STATES = frozenset({"PAUSE", "PAUSED"})
ERROR_STATES = frozenset({"FAILED", "ERROR"})
QUEUED_JOB_STATES = ("pending", "submitted", "scheduled")
STATUSES = ("printing", "paused", "error", "offline", "idle")
# HIDDEN_ERROR_MESSAGE comes from integration_floor (imported above).


# _utc and _iso (database timestamps are UTC) live in integration_floor, imported above.


def hms_counts(stored) -> tuple[int, int]:
    try:
        entries = json.loads(stored or "[]")
    except (TypeError, ValueError):
        return 0, 0
    displayed = distinct_entries(entries) if isinstance(entries, list) else []
    notices = sum(is_notice(entry) for entry in displayed)
    return len(displayed) - notices, notices


def _odin_version() -> str:
    """The VERSION file, as system health reports it (no cross-module import)."""
    version_file = Path(__file__).resolve().parents[3] / "VERSION"
    try:
        if version_file.exists():
            return version_file.read_text().strip() or "0.0.0"
        from main import __version__
        return __version__
    except (OSError, ImportError):
        return "0.0.0"


def has_live_fault_list(api_type) -> bool:
    return api_type == "bambu"


def unresolved_error(last_error_at, latest_print_start, last_completed_at=None, *, bambu_code=None,
                     gcode_state=None, api_type=None, online=False, hms_count=None, last_seen=None) -> bool:
    """A later print start, completion, or fault-free idle heartbeat can resolve a recorded error."""
    at = _utc(last_error_at)
    if at is None:
        return False
    if historical_hms_notice(bambu_code) and (gcode_state or '').strip().upper() not in PAUSED_STATES | ERROR_STATES:
        return False
    started = _utc(latest_print_start)
    if started is not None and started > at:
        return False
    completed = _utc(last_completed_at)
    if completed is not None and completed > at:
        return False
    if has_live_fault_list(api_type) and online and is_idle_state(gcode_state) and hms_count == 0:
        seen = _utc(last_seen)
        if seen is not None and seen - at >= LIVE_CLEAR_AFTER:
            return False
    return True


def derive_status(gcode_state, online: bool, hms_count: int, error_unresolved: bool = False) -> str:
    """One status per printer, in this order: offline, printing, paused, error, idle.

    A printing or paused printer keeps that status even with an HMS warning
    (the integration exposes the error separately); a stopped printer with an
    active HMS entry, an unresolved recorded error, or a FAILED/ERROR state is
    'error'.
    """
    state = (gcode_state or "").strip().upper()
    if not online:
        return "offline"
    if state in PRINTING_STATES:
        return "printing"
    if state in PAUSED_STATES:
        return "paused"
    if state in ERROR_STATES or hms_count > 0 or error_unresolved:
        return "error"
    return "idle"


def _number(value):
    if value is None:
        return None
    try:
        return round(float(value), 1)
    except (TypeError, ValueError):
        return None


def _integer(value):
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@router.get("/integrations/home-assistant/status", tags=["Integrations"], responses={
    200: {"content": {"application/json": {"schema": {
        "type": "object", "properties": {"fleet": {
            "type": "object", "properties": {"today": {
                "type": "object", "required": ["plates_done", "plates_failed", "plates_stopped", "plates_did_not_complete", "since"],
                "properties": {
                    "plates_done": {"type": "integer", "minimum": 0, "description": "Prints completed today."},
                    "plates_failed": {"type": "integer", "minimum": 0, "description": "Prints failed today."},
                    "plates_stopped": {"type": "integer", "minimum": 0, "description": "Prints stopped mid-run today."},
                    "plates_did_not_complete": {"type": "integer", "minimum": 0, "description": "Failed plus stopped prints today."},
                    "since": {"type": "string", "format": "date-time", "description": "Midnight in the farm time zone, in UTC."},
                },
            }},
        }},
    }}}},
})
def home_assistant_status(
    current_user: dict = Depends(require_role("viewer", scope="read:printers")),
    _jobs_scope: dict = Depends(require_scope("read:jobs")),
    db: Session = Depends(get_db),
):
    """Fleet and per-printer status for Home Assistant. Read-only, database only.

    fleet.today counts completed, failed and stopped prints separately since midnight
    in the farm time zone. plates_did_not_complete is plates_failed plus plates_stopped.
    Only prints visible to the caller count.
    """
    now = datetime.now(timezone.utc)
    query = db.query(Printer).filter(Printer.is_active.isnot(False))
    scope = get_org_scope(current_user)
    if should_filter_org(current_user, scope):
        query = query.filter((Printer.org_id == scope) | (Printer.org_id.is_(None)) | (Printer.shared.is_(True)))
    printers = query.order_by(Printer.display_order, Printer.id).all()

    from core.controlled_parts import allowed, any_controlled_data
    controlled = any_controlled_data(db)
    running, latest_start = {}, {}
    if printers:
        ids = {"ids": [p.id for p in printers]}
        rows = db.execute(
            text("SELECT id, printer_id, economic_uid, progress_percent, current_layer, total_layers, remaining_minutes "
                 "FROM print_jobs WHERE status = 'running' AND printer_id IN :ids "
                 "ORDER BY started_at DESC, id DESC").bindparams(bindparam("ids", expanding=True)), ids,
        ).mappings().all()
        for row in rows:
            running.setdefault(row["printer_id"], row)
        latest_start = dict(db.execute(
            text("SELECT printer_id, MAX(started_at) FROM print_jobs WHERE printer_id IN :ids "
                 "GROUP BY printer_id").bindparams(bindparam("ids", expanding=True)), ids,
        ).all())
    # One batch of display names for exactly the rows reported above, with the
    # same controlled-work rules as the printer cards (core.display_names).
    names = display_names(db, "print_job", [row["id"] for row in running.values()], current_user)
    hidden_details = controlled and _caller_has_hidden_work(db, current_user)
    # Next job, bench state, day totals and queue hours: database only (integration_floor).
    from zoneinfo import ZoneInfo
    from core.farm_time import farm_zone_source
    farm_timezone = farm_zone_source(db)[0]  # where the day totals' "today" starts
    floor = Floor.load(db, current_user, scope, controlled, printers, running, now, QUEUED_JOB_STATES, ZoneInfo(farm_timezone))

    items = []
    counts = {name: 0 for name in STATUSES}
    for printer in printers:
        online = is_online(printer.gcode_state, printer.last_seen, now)
        hms_count, notices = hms_counts(printer.hms_errors)
        error_unresolved = unresolved_error(printer.last_error_at, latest_start.get(printer.id),
                                            floor.completed_at(printer.id), gcode_state=printer.gcode_state,
                                            api_type=printer.api_type, online=online,
                                            hms_count=hms_count, last_seen=printer.last_seen,
                                            bambu_code=printer.last_error_code if printer.api_type == "bambu" else None)
        status = derive_status(printer.gcode_state, online, hms_count, error_unresolved)
        counts[status] += 1
        job = running.get(printer.id) if status in ("printing", "paused") else None
        names_allowed = not controlled or allowed(db, "printer_names", printer.id, current_user)
        job_name = None
        if job:
            job_name = names.get(job["id"]) if names_allowed else "Controlled work"
        remaining = _number(job["remaining_minutes"]) if job else None
        last_error = None
        if printer.last_error_code or printer.last_error_message:
            from modules.printers.hms_codes import display_last_error
            message = display_last_error(printer)
            # Monitors write job and file names into error text ("Print failed:
            # <name>"); never pass that text to a caller who cannot see all work.
            if message and (hidden_details or not names_allowed):
                message = HIDDEN_ERROR_MESSAGE
            last_error = {"code": printer.last_error_code, "message": message,
                          "at": _iso(printer.last_error_at), "unresolved": error_unresolved}
        items.append({
            "id": printer.id,
            "name": printer.nickname or printer.name,
            "model": printer.model,
            "api_type": printer.api_type,
            "status": status,
            "online": online,
            "raw_state": printer.gcode_state,
            "progress": _number(job["progress_percent"]) if job else None,
            "current_layer": _integer(job["current_layer"]) if job else None,
            "total_layers": _integer(job["total_layers"]) if job else None,
            "remaining_minutes": remaining,
            "eta": _iso(now + timedelta(minutes=remaining)) if remaining is not None and remaining >= 0 else None,
            "job_name": job_name,
            "active_errors": hms_count,
            "notices": notices,
            "last_error": last_error,
            "last_error_at": _iso(printer.last_error_at),
            "last_seen": _iso(printer.last_seen),
            "camera_available": bool(printer.camera_enabled and get_camera_url(printer)),
            **floor.for_printer(printer, status, job, names_allowed, hidden_details or not names_allowed, error_unresolved),
        })

    fleet_floor = floor.fleet()
    # Pro: how many products need a plate. Recorded stock only; this payload never contacts Square.
    from modules.orders.services import print_next_count
    print_next = print_next_count(db, current_user)
    if print_next is not None:
        fleet_floor = {**fleet_floor, "print_next_count": print_next}

    return {
        "schema_version": SCHEMA_VERSION,
        "odin_version": _odin_version(),
        "generated_at": _iso(now),
        "timezone": farm_timezone,
        "fleet": {**counts, "total": len(items), "queue_length": floor.queue["count"], **fleet_floor},
        "printers": items,
    }


def _caller_has_hidden_work(db, actor) -> bool:
    """True when any controlled job, file or print is hidden from this caller."""
    from core.controlled_redaction import denied_ids
    return any(denied_ids(db, actor).values())


# The caller-visible queue (queue_length, queued_hours) is computed by
# integration_floor.queue_totals, with the same predicates as every job surfaced.
