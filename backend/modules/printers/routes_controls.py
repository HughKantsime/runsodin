"""Printer control routes — stop, pause, resume, lights, speed, fans, clear-errors, skip-objects, plate-cleared."""

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from contextvars import copy_context
from weakref import WeakKeyDictionary, WeakValueDictionary

from fastapi import BackgroundTasks, Body, APIRouter, Depends, HTTPException, Request
from sqlalchemy import String, cast, text
from sqlalchemy.orm import Session

from core.audit_actor_handoff import capture_request_actor
from core.license_lock import require_hardware
from core.db import get_db
from core.errors import ErrorCode, OdinError
from core.middleware.dry_run import dry_run_preview, is_dry_run
from core.rbac import (
    require_action,
    AGENT_WRITE_SCOPE,
    check_org_access,
    check_org_write,
    require_any_scope,
    require_role,
)
from core.responses import build_next_actions, next_action
import core.crypto as crypto
from modules.printers.models import Printer
from modules.printers.printer_models import rack_printer_refusal
from modules.printers.moonraker_controls import send_control
from modules.printers.schemas import PlateClearConfirmation, PlateClearState
from modules.printers.route_utils import _send_printer_command, _bambu_command_direct
from modules.printers.resume_guard import resume_refusal

log = logging.getLogger("odin.api")
router = APIRouter()


# ====================================================================
# Printer Commands (Stop / Pause / Resume)
# ====================================================================

_control_executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix="printer-control")
# Each loop owns its locks. Waiters and the completion callback keep a
# printer's entry alive until it is idle.
_control_locks = WeakKeyDictionary()


def _control_lock(printer_id):
    locks = _control_locks.setdefault(asyncio.get_running_loop(), WeakValueDictionary())
    return locks.setdefault(printer_id, asyncio.Lock())


async def _run_control(db, printer_id, command, *args):
    bind = db.get_bind().engine
    bind_actor = capture_request_actor(db)
    db.rollback()  # Don't hold a request connection while waiting for this printer.

    def run():
        with Session(bind) as worker, bind_actor(worker) if bind_actor else nullcontext():
            return command(worker, *args)

    lock = _control_lock(printer_id)
    await lock.acquire()
    try:
        work = asyncio.get_running_loop().run_in_executor(_control_executor, copy_context().run, run)
    except BaseException:
        lock.release()
        raise

    # A cancelled request can leave immediately. Only the worker finishing
    # its command and writes may let the next command start.
    def finished(future):
        lock.release()
        if not future.cancelled():
            future.exception()  # Retrieve failures even if the request went away.

    work.add_done_callback(finished)
    return await asyncio.shield(work)


def _send_and_record(db, printer, action, actor):
    from core.audit import log_audit

    sent = _send_printer_command(printer, action + "_print")
    if sent:
        if action == "stop":
            db.execute(text("UPDATE printers SET gcode_state = 'IDLE', print_stage = 'Idle' WHERE id = :id"),
                       {"id": printer.id})
        else:
            state = "PAUSED" if action == "pause" else "RUNNING"
            db.execute(text("UPDATE printers SET gcode_state = :state WHERE id = :id"),
                       {"id": printer.id, "state": state})
    # A failed send may still have reached the printer, so it leaves a trace.
    outcome = "requested" if sent else "failed"
    log_audit(db, f"printer.{action}_{outcome}", "printer", printer.id,
              {"actor_token_id": actor.get("_token_id")})
    db.commit()
    if not sent:
        message = "Printer unreachable or command failed"
        if action == "stop":
            raise HTTPException(status_code=503, detail=message)
        raise OdinError(ErrorCode.upstream_unavailable, message, status=503, retriable=True)
    if action == "stop":
        return {"success": True, "message": "Print stopped"}
    return {"success": True, "message": "Print paused" if action == "pause" else "Print resumed", "state": state}


async def _printer_command(db, printer, action, actor):
    db.expunge(printer)
    if printer.api_type == "elegoo_cc2":
        db.commit()

    def send(worker):
        if printer.api_type == "elegoo_cc2":
            from modules.printers.elegoo_cc2_controls import route_control
            return route_control(worker, printer, action, actor)
        if printer.api_type == "moonraker":
            receipt = send_control(worker, printer, action, actor)
            if receipt["outcome"] == "confirmed" and action != "stop":
                receipt["state"] = "PAUSED" if action == "pause" else "RUNNING"
            return receipt
        return _send_and_record(worker, printer, action, actor)

    return await _run_control(db, printer.id, send)


@router.post("/printers/{printer_id}/stop", tags=["Printers"])
async def stop_printer(printer_id: int, current_user: dict = Depends(require_action("printers.edit", scope="write:printers")), db: Session = Depends(get_db)):
    """Emergency stop - cancel current print."""
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    if not check_org_write(current_user, printer.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Printer not found")
    require_hardware(db, printer_id, 'C')

    return await _printer_command(db, printer, "stop", current_user)


@router.post("/printers/{printer_id}/pause", tags=["Printers"])
async def pause_printer(
    printer_id: int,
    request: Request,
    # Stacked auth (Phase 2 canonical pattern — see
    # conductor/tracks/agent-native-phase2-safety_20260415/spec.md R3):
    #   * require_action("printers.edit") (the role matrix; operators by
    #     default) is the authoritative gate for JWT /
    #     cookie sessions. require_any_scope bypasses non-token auth
    #     entirely (core/rbac.py:193-196), so dropping the role dep
    #     would let any authenticated JWT — including viewers — pause
    #     printers. That is the regression Phase 2 spec revision caught.
    #   * require_any_scope enforces the allowed token scopes
    #     after the role check for per-user tokens.
    # BOTH must be present. Do not "simplify" to one.
    current_user: dict = Depends(require_action("printers.edit")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE, "write:printers")),
    db: Session = Depends(get_db),
):
    """Pause current print.

    Agent-surface (v1.8.9 Phase 2):
      - Requires printers.edit and, for tokens, admin, agent:write or write:printers.
      - Honors `X-Dry-Run: true` — returns a preview without touching MQTT or DB.
      - Emits `next_actions` on success so agents can chain verification.
    """
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer or not check_org_write(current_user, printer.org_id, operate=True):
        raise OdinError(
            ErrorCode.printer_not_found,
            f"Printer {printer_id} not found",
            status=404,
        )
    require_hardware(db, printer_id, 'C')

    resume_hint = None if rack_printer_refusal(printer, "resume") else next_action(
        "resume_printer", {"printer_id": printer_id}, "when ready to continue",
    )
    if is_dry_run(request):
        return dry_run_preview(
            would_execute={
                "action": "pause_print",
                "printer_id": printer_id,
                "printer_name": printer.name,
                "current_gcode_state": printer.gcode_state,
                "target_gcode_state": "PAUSED",
            },
            next_actions=build_next_actions(
                next_action("get_printer", {"printer_id": printer_id}, "verify paused state"),
                resume_hint,
            ),
            notes="Would send MQTT pause_print command; no DB or printer side effects.",
        )

    receipt = await _printer_command(db, printer, "pause", current_user)
    return {
        **receipt,
        "printer_id": printer_id,
        "next_actions": build_next_actions(
            next_action(
                "get_printer",
                {"printer_id": printer_id},
                "confirm paused state",
            ),
            resume_hint,
        ),
    }


@router.post("/printers/{printer_id}/resume", tags=["Printers"])
async def resume_printer(
    printer_id: int,
    request: Request,
    # Stacked auth — see pause_printer above for rationale. BOTH deps required.
    # write:printers is accepted too: it already holds clear-errors, speed, fan and stop here.
    current_user: dict = Depends(require_action("printers.edit")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE, "write:printers")),
    db: Session = Depends(get_db),
):
    """Resume paused print.

    Agent-surface (v1.9.0 Phase 2):
      - Accepts JWT operator role OR an `agent:write` or `write:printers` scoped token.
      - Honors `X-Dry-Run: true` — returns preview without MQTT or DB write.
      - Requires human review for non-interactive resumes over faults/detections.
      - Emits `next_actions` on success. Pause accepts the same scopes as resume.
    """
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer or not check_org_write(current_user, printer.org_id, operate=True):
        raise OdinError(
            ErrorCode.printer_not_found,
            f"Printer {printer_id} not found",
            status=404,
        )
    require_hardware(db, printer_id, 'C')

    from core.audit import log_audit
    refusal = resume_refusal(db, printer, current_user)
    if refusal:
        if not is_dry_run(request):
            log_audit(db, "printer.resume_refused", "printer", printer_id,
                      {"actor_token_id": current_user.get("_token_id"), "reason": refusal.value})
            db.commit()
        raise OdinError(
            refusal,
            "A person must review the printer and resume it from the ODIN web app.",
            status=409,
        )

    if is_dry_run(request):
        return dry_run_preview(
            would_execute={
                "action": "resume_print",
                "printer_id": printer_id,
                "printer_name": printer.name,
                "current_gcode_state": printer.gcode_state,
                "target_gcode_state": "RUNNING",
            },
            next_actions=build_next_actions(
                next_action(
                    "get_printer",
                    {"printer_id": printer_id},
                    "verify running state",
                ),
                next_action(
                    "pause_printer",
                    {"printer_id": printer_id},
                    "if mid-print intervention needed",
                ),
            ),
            notes="Would send MQTT resume_print command; no DB or printer side effects.",
        )

    receipt = await _printer_command(db, printer, "resume", current_user)
    return {
        **receipt,
        "printer_id": printer_id,
        "next_actions": build_next_actions(
            next_action(
                "get_printer",
                {"printer_id": printer_id},
                "confirm running state",
            ),
            next_action(
                "pause_printer",
                {"printer_id": printer_id},
                "if intervention needed",
            ),
        ),
    }


# ====================================================================
# Bambu-specific printer controls
# ====================================================================

@router.post("/printers/{printer_id}/clear-errors", tags=["Printers"])
async def clear_printer_errors(printer_id: int, current_user: dict = Depends(require_action("printers.edit", scope="write:printers")), db: Session = Depends(get_db)):
    """Clear the stored error and send the clear command to Bambu printers."""
    return await _run_control(db, printer_id, _clear_printer_errors, printer_id, current_user)


def _clear_printer_errors(db, printer_id, current_user):
    from core.audit import log_audit
    from modules.printers.support_levels import normalize
    # Compare the database's timestamp representation exactly, including older
    # SQLite values written with different fractional-second precision.
    error_stamp = cast(Printer.last_error_at, String)
    target = db.query(Printer).filter_by(id=printer_id)
    row = target.add_columns(error_stamp).first()
    if not row or not check_org_write(current_user, row[0].org_id, operate=True):
        raise HTTPException(status_code=404, detail="Printer not found")
    require_hardware(db, printer_id)
    printer, stamp = row
    code, detail = printer.last_error_code, printer.last_error_message
    command_sent = normalize(printer.api_type) == "bambu"
    if command_sent and not _bambu_command_direct(printer, "clear_print_errors"):
        raise HTTPException(503, "Could not send the clear command to the printer. ODIN kept the stored error.")

    # Preserve a new fault reported while the command was in flight.
    observed = target.filter_by(org_id=printer.org_id, api_type=printer.api_type,
                                last_error_code=code, last_error_message=detail).filter(error_stamp == stamp)
    if observed.update({Printer.last_error_code: None, Printer.last_error_message: None,
                        Printer.last_error_at: None}, synchronize_session=False) != 1:
        raise HTTPException(409, "The printer record changed. Refresh the printer before clearing errors again.")
    cleared = any(value is not None for value in (code, detail, stamp))
    log_audit(db, "printer.errors_cleared", "printer", printer_id, {"error_code": code})
    db.commit()
    message = "Stored error cleared." if cleared else "There was no stored error to clear."
    if command_sent:
        message += " Clear command sent to the printer."
    return {"success": True, "stored_error_cleared": cleared, "command_sent": command_sent, "message": message}


@router.post("/printers/{printer_id}/skip-objects", tags=["Printers"])
def skip_printer_objects(
    printer_id: int,
    body: object = Body(None),
    current_user: dict = Depends(require_action("printers.edit", scope="write:printers")),
    db: Session = Depends(get_db),
):
    """Send selected identify_id values once, fenced to the listed running print."""
    from core.audit import log_audit
    from modules.printers.print_objects import running_print_objects
    from modules.printers.monitor_commands import request_command
    from starlette.responses import JSONResponse
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer or not check_org_write(current_user, printer.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Printer not found")
    require_hardware(db, printer_id)
    invalid = "Send print_job_id and object_ids exactly as the object list gave them (1 to 64 objects)."
    if type(body) is not dict:
        raise OdinError('invalid_request', invalid, status=422)
    job_id, ids = body.get('print_job_id'), body.get('object_ids')
    if (type(job_id) is not int or job_id <= 0 or type(ids) is not list or not 1 <= len(ids) <= 64
            or any(not (type(i) is str and 1 <= len(i) <= 128 or type(i) is int and i >= 0) for i in ids)):
        raise OdinError('invalid_request', invalid, status=422)
    ids = [str(i) for i in ids]
    if len(set(ids)) != len(ids):
        raise OdinError('invalid_request', invalid, status=422)
    listing = running_print_objects(db, printer, current_user)
    if not listing['supported']:
        error = OdinError(listing['reason_code'], listing['reason'], status=409)
        if listing['retry_after_seconds'] is not None:
            return JSONResponse(error.to_envelope(), status_code=409,
                                headers={'Retry-After': str(listing['retry_after_seconds'])})
        raise error
    changed = 'The print on this printer has changed since the list was loaded. Reload the list and choose again.'
    if job_id != listing['print']['print_job_id']:
        raise OdinError('print_changed', changed, status=409)
    objects = {o['id']: o for o in listing['objects']}
    for identifier in ids:
        if identifier not in objects:
            raise OdinError('unknown_object', f'Object {identifier} is not in the running print. Reload the list and choose again.', status=422)
    already = [i for i in ids if objects[i]['state'] == 'skipped']
    pending = [i for i in ids if i not in already]
    if not pending:
        return dict(success=True, outcome='nothing_to_send', sent=[], already_skipped=already,
                    message='That object is already skipped.' if len(already) == 1 else 'Those objects are already skipped.')
    if len(pending) >= sum(o['state'] == 'printing' for o in objects.values()):
        raise OdinError('would_skip_everything', 'That would skip every object left in this print. To end the print, use Stop.', status=409)
    outcome = request_command(printer_id, 'skip_objects', print_job_id=job_id, object_ids=[int(i) for i in pending])
    action = {'accepted': 'requested', 'unavailable': 'failed', 'refused': 'failed'}.get(outcome, 'unconfirmed')
    unknown = 'ODIN could not confirm that the printer received the skip. Reload the object list before trying again.'
    try:
        log_audit(db, 'printer.skip_objects_' + action, 'printer', printer_id,
                  dict(print_job_id=job_id, job_id=listing['print']['job_id'], source=listing['source'],
                       object_ids=pending if outcome in ('accepted', 'unknown') else [],
                       object_ids_not_sent=pending if outcome in ('unavailable', 'refused') else [],
                       already_skipped=already, outcome=outcome, actor_token_id=current_user.get('_token_id')))
        db.commit()
    except Exception:
        db.rollback()
        raise OdinError('outcome_unknown', unknown, status=503, retriable=False) from None
    if outcome == 'unavailable':
        raise OdinError('not_connected', 'ODIN is not connected to this printer right now, so nothing was sent. Check that the printer is online and try again.', status=503)
    if outcome == 'refused':
        raise OdinError('print_changed', changed, status=409)
    if outcome != 'accepted':
        raise OdinError('outcome_unknown', unknown, status=503, retriable=False)
    return dict(success=True, outcome='accepted', sent=pending, already_skipped=already,
                message=(f"Skip sent for {len(pending)} {'object' if len(pending) == 1 else 'objects'}. "
                         f"{'It shows' if len(pending) == 1 else 'They show'} as skipped in the list once the printer confirms."))


@router.post("/printers/{printer_id}/speed", tags=["Printers"])
async def set_printer_speed(
    printer_id: int,
    body: dict,
    current_user: dict = Depends(require_action("printers.edit", scope="write:printers")),
    db: Session = Depends(get_db),
):
    """Set print speed on a Bambu printer. Body: {"speed": 2} (1=Silent, 2=Standard, 3=Sport, 4=Ludicrous)"""
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    if not check_org_write(current_user, printer.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Printer not found")
    require_hardware(db, printer_id)
    if printer.api_type != "bambu":
        raise HTTPException(status_code=400, detail="Speed control is only supported on Bambu printers")
    speed = body.get("speed")
    if type(speed) is not int or speed not in (1, 2, 3, 4):
        raise HTTPException(status_code=422, detail="speed must be 1 (Silent), 2 (Standard), 3 (Sport), or 4 (Ludicrous)")
    db.expunge(printer)
    return await _run_control(db, printer_id, _set_printer_speed, printer, speed)


def _set_printer_speed(db, printer, speed):
    if _bambu_command_direct(printer, "set_print_speed", speed):
        speed_names = {1: "Silent", 2: "Standard", 3: "Sport", 4: "Ludicrous"}
        return {"success": True, "message": f"Speed set to {speed_names[speed]}"}
    raise HTTPException(status_code=503, detail="Printer unreachable or command failed")


# ====================================================================
# Fan Speed Controls (Bambu)
# ====================================================================

@router.post("/printers/{printer_id}/fan", tags=["Printers"])
async def set_fan_speed(
    printer_id: int,
    body: dict,
    current_user: dict = Depends(require_action("printers.edit", scope="write:printers")),
    db: Session = Depends(get_db),
):
    """Set fan speed on a Bambu printer.

    Body: {"fan": "part_cooling"|"auxiliary"|"chamber", "speed": 0-255}
    """
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    if not check_org_write(current_user, printer.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Printer not found")
    require_hardware(db, printer_id)
    if printer.api_type != "bambu":
        raise HTTPException(status_code=400, detail="Fan control is only supported on Bambu printers")
    fan = body.get("fan")
    if fan not in ("part_cooling", "auxiliary", "chamber"):
        raise HTTPException(status_code=422, detail="fan must be 'part_cooling', 'auxiliary', or 'chamber'")
    speed = body.get("speed")
    if type(speed) is not int or speed < 0 or speed > 255:
        raise HTTPException(status_code=422, detail="speed must be integer 0-255")
    db.expunge(printer)
    return await _run_control(db, printer_id, _set_fan_speed, printer, fan, speed)


def _set_fan_speed(db, printer, fan, speed):
    if _bambu_command_direct(printer, "set_fan_speed", fan, speed):
        return {"success": True, "message": f"{fan} fan set to {speed}/255"}
    raise HTTPException(status_code=503, detail="Printer unreachable or command failed")


# ====================================================================
# Lights (Bambu)
# ====================================================================

@router.post("/printers/{printer_id}/lights", tags=["Printers"])
def toggle_printer_lights(printer_id: int, current_user: dict = Depends(require_action("printers.edit", scope="write:printers")), db: Session = Depends(get_db)):
    """Toggle chamber lights on/off for a Bambu printer."""
    from datetime import datetime, timezone
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    if not check_org_write(current_user, printer.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Printer not found")
    require_hardware(db, printer_id)

    if not printer.api_type or printer.api_type.lower() != "bambu":
        raise HTTPException(status_code=400, detail="Light control only supported for Bambu printers")
    if not printer.api_host or not printer.api_key:
        raise HTTPException(status_code=400, detail="Printer connection not configured")

    from modules.printers.monitor_commands import request_command
    turn_on = not printer.lights_on
    outcome = request_command(printer_id, "light", on=turn_on)
    if outcome != "accepted":
        detail = ("Printer monitor is not connected" if outcome == "unavailable" else
                  "Light command outcome unknown; refresh before any further action" if outcome == "unknown" else
                  "Monitor refused light command")
        raise HTTPException(503, detail={"outcome": outcome, "message": detail})
    printer.lights_on = turn_on
    printer.lights_toggled_at = datetime.now(timezone.utc)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(503, detail={"outcome": "unknown", "message": "Command accepted; persistence unconfirmed. Refresh before further action"}) from None
    return {"lights_on": turn_on, "outcome": "accepted", "message": f"Lights {'on' if turn_on else 'off'}"}


# ====================================================================
# Clear Plate Confirmation
# ====================================================================

@router.post("/printers/{printer_id}/plate-cleared", tags=["Printers"])
async def plate_cleared(
    printer_id: int,
    background: BackgroundTasks,
    current_user: dict = Depends(require_action("printers.edit", scope="write:printers")),
    db: Session = Depends(get_db),
    body: PlateClearConfirmation | None = None,
):
    """Confirm plate is cleared, allowing the next queued job to dispatch.

    Clients without a confirmation step (including Home Assistant) may omit the
    precondition and retain the legacy behavior: release the current selection.
    """
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    if not check_org_write(current_user, printer.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Printer not found")

    from modules.printers.plate_clear import plate_clear_states, record_plate_clear, select_plate_clear
    selection = select_plate_clear(db, [printer_id])
    waiting = selection[0].get(printer_id)
    from core.scheduler_settings import auto_dispatch_enabled
    sending = printer.wait_for_plate_clear and auto_dispatch_enabled(db)
    state = plate_clear_states(db, [printer], current_user, selection=selection,
                               sending=sending)[printer_id] if printer.wait_for_plate_clear else None
    release_id = waiting
    has_waiting = waiting is not None
    if state is not None:
        has_waiting = state['has_waiting_job']
        if state['releases_job']:
            release_id = state['releases_job']['id']
    if body is not None and (
        ('expected_release_job_id' in body.model_fields_set
         and (body.expected_release_job_id != release_id or (release_id is None and has_waiting)))
        or ('expected_has_waiting_job' in body.model_fields_set and body.expected_has_waiting_job != has_waiting)
    ):
        raise HTTPException(status_code=409, detail={
            'message': 'The queue changed since you looked. Check what is waiting and confirm again.',
            'plate_clear': PlateClearState.model_validate(state or plate_clear_states(
                db, [printer], current_user, selection=selection)[printer_id]).model_dump(mode='json'),
        })

    def retry_after_response(confirmed):
        # FastAPI runs this only after the committed success response, outside
        # the event loop. A rolled-back confirmation cannot start the printer.
        if confirmed is not None and state and state['needed'] and printer.is_active and sending:
            from core.auto_start_gap import mark_deferred
            from modules.printers.quiet_dispatch import dispatch_after_idle
            # Persist the existing idle retry with the confirmation so a restart
            # between commit and the background task cannot lose the release.
            mark_deferred(db.connection(), printer_id, after_plate_clear=True)
            background.add_task(dispatch_after_idle, printer_id, after_plate_clear=True)

    if waiting is None:
        confirmed = record_plate_clear(db, printer, current_user)
        if confirmed is None:
            return {"success": True, "message": "No jobs waiting for plate clear"}
        retry_after_response(confirmed)
        db.commit()
        return {"success": True, "message": "Plate clear recorded", "plate_clear_confirmed_at": confirmed.isoformat()}

    from core.order_production import prepare_job_write, reconcile_job_write
    from core.registry import registry
    policy = registry.get_provider("EducationPolicyProvider")
    if policy is None:
        raise HTTPException(status_code=503, detail="Education policy unavailable")
    policy.assert_generic_job_mutation_allowed(db, waiting)
    parents = prepare_job_write(db, [waiting])
    owner = db.execute(text("SELECT charged_to_org_id FROM jobs WHERE id=:id"),
                       {'id':waiting}).first()
    if owner is None or not check_org_access(current_user, owner[0]):
        raise HTTPException(404, 'Job not found')
    from modules.jobs.services import transition_job
    changed = transition_job(db, waiting, "pending", "plate",
                             where="printer_id=:pid", params={"pid": printer_id}) or None
    reconcile_job_write(db, parents)
    confirmed = record_plate_clear(db, printer, current_user)
    retry_after_response(confirmed)
    db.commit()
    if changed is None:
        return {"success": True, "message": "Waiting job changed; current state preserved"}
    return {"success": True, "message": f"Job {waiting} released for dispatch"}
