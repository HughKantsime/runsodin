"""AMS environment routes — AMS telemetry, current readings, RFID refresh, slot configuration."""
from core.license_lock import require_hardware
from core.base import FilamentType, slot_filament_value

import logging
import re
from datetime import datetime, timezone
from modules.inventory.services import flush_bambu_inventory, assign_slot
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel as PydanticBaseModel, Field, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from modules.printers.ams_humidity import drying_reading, humidity_scale, latest_readings, reported_percent, zone_labels
from core.audit import log_audit
from core.system_config_values import ams_drying_enabled
from modules.printers import ams_drying, ams_drying_lease
from core.dispatch_identity import serial_target_key
from core.printer_presence import is_online
from core.printer_utils import PAUSED_STATES, PRINTING_STATES, is_idle_state
from core.db import get_db
from core.db_compat import sql
from core.rbac import require_role, check_org_access, check_org_write, require_action, require_org_write
from modules.printers.models import Printer, FilamentSlot
from modules.printers.ledger_display import ensure_local_filaments

log = logging.getLogger("odin.api")
router = APIRouter()


def _ams_printer(printer_id: int, db: Session, current_user: dict, *, write: bool = False, strict_rack_check: bool = False,
                 stopping_drying: bool = False):
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    if write:
        require_org_write(current_user, printer.org_id, "printer", operate=True)
        if not stopping_drying:  # A license limit must not leave a heater on.
            require_hardware(db, printer_id)
        if not strict_rack_check:  # Tag reads and drying perform a stricter, audited rack check.
            from modules.printers.support_levels import require_control_capable_model
            require_control_capable_model(printer)
    elif not (check_org_access(current_user, printer.org_id) or printer.shared):
        raise HTTPException(status_code=404, detail="Printer not found")
    return printer


# ====================================================================
# AMS Environment
# ====================================================================

@router.get("/printers/{printer_id}/ams/environment", tags=["AMS"])
async def get_ams_environment(
    printer_id: int,
    hours: int = Query(default=24, ge=1, le=168),
    unit: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_role("viewer", scope="read:printers")),
):
    """Get AMS humidity/temperature history for charts."""
    printer = _ams_printer(printer_id, db, current_user)
    _cutoff = sql.now_offset(f"-{hours} hours")
    query = f"""
        SELECT ams_unit, humidity, temperature, recorded_at, humidity_percent
        FROM ams_telemetry
        WHERE printer_id = :printer_id
        AND recorded_at >= {_cutoff}
    """
    params = {"printer_id": printer_id}

    if unit is not None:
        query += " AND ams_unit = :unit"
        params["unit"] = unit

    query += " ORDER BY recorded_at ASC"

    rows = db.execute(text(query), params).fetchall()  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)

    units = {}
    for row in rows:
        u = row[0]
        if u not in units:
            units[u] = []
        units[u].append({"humidity": row.humidity, "humidity_percent": reported_percent(row.humidity_percent),
                         "temperature": row.temperature, "time": row.recorded_at})

    labels = zone_labels(db, [printer_id]).get(printer_id, {})
    return {"printer_id": printer_id, "hours": hours, "units": units, **({"labels": labels} if labels else {}),
            "humidity_unit": "level" if printer.api_type == "bambu" else "unknown"}


@router.get("/printers/{printer_id}/ams/current", tags=["AMS"])
async def get_ams_current(request: Request, printer_id: int, db: Session = Depends(get_db),
                          current_user: dict = Depends(require_role("viewer", scope="read:printers"))):
    """Get latest AMS environmental readings for a printer.

    Each unit retains the stored `humidity` level (5 driest, 1 wettest).
    `humidity_index` runs from 1 (dry) to 5 (wet), with `grade` A through E.
    `humidity_label` is Dry, Low, Moderate, High, or Wet respectively.
    Missing/zero levels and AMS lite placeholders have null index/grade and label N/A.
    Other invalid levels have null index/grade and label Unknown.
    """
    printer = _ams_printer(printer_id, db, current_user)
    rows = latest_readings(db, [printer_id])
    now = datetime.now(timezone.utc)
    labels = zone_labels(db, [printer_id]).get(printer_id, {})
    units = []
    for row in rows:
        hum = row.humidity
        _, index, grade, _ = humidity_scale(hum, row.temperature)
        missing = hum in (None, 0) or (hum == 5 and index is None)
        hum_label = {1: "Dry", 2: "Low", 3: "Moderate", 4: "High", 5: "Wet"}.get(index, "N/A" if missing else "Unknown")
        units.append({
            **({"label": labels[str(row.ams_unit)]} if str(row.ams_unit) in labels else {}),
            "unit": row.ams_unit, "humidity": hum, "humidity_label": hum_label,
            "humidity_percent": reported_percent(row.humidity_percent),
            "humidity_index": index, "grade": grade,
            "temperature": row.temperature, "recorded_at": row.recorded_at,
            "drying": drying_reading(row, now),
        })

    can_stop = _can_stop_drying(request, db, printer, current_user)
    if can_stop and units:
        _drying_options(db, printer, units)
    return {"printer_id": printer_id, "units": units, "can_stop_drying": can_stop}


# ====================================================================
# AMS RFID Re-read & Slot Config (Bambu)
# ====================================================================

class AMSRefreshRequest(PydanticBaseModel, extra="forbid"):
    slot_number: int | None = Field(default=None, strict=True)

    @field_validator("slot_number")
    @classmethod
    def require_number_if_present(cls, value):
        if value is None:
            raise ValueError("Enter a slot number or leave the field out.")
        return value


def _read_targets(printer, number):
    from modules.printers.bambu_slots import unreported_slots
    from modules.printers.telemetry.bambu.ams_identity import unit_and_tray
    missing = unreported_slots(printer)
    targets = {}
    for slot in printer.filament_slots:
        n = slot.slot_number
        if n in missing or (number is not None and number != n):
            continue
        try:
            targets[n] = unit_and_tray(n)
        except ValueError:
            continue  # not a physical AMS position
    return targets


def _read_refusal(db, printer):
    from core.printer_utils import get_printer_api_key
    from modules.printers.printer_models import TAG_RACK_REFUSAL, rack_printer_refusal, stored_rack_refusal
    if rack_printer_refusal(printer):
        return TAG_RACK_REFUSAL
    serial = (get_printer_api_key(printer) or '').partition('|')[0]
    reason = stored_rack_refusal(printer.id, host=printer.api_host, serial=serial, tag_read_db=db)
    if reason:
        return reason
    state = (printer.gcode_state or "").strip().upper()
    if state in PRINTING_STATES + PAUSED_STATES or db.execute(text(
        "SELECT 1 FROM jobs WHERE printer_id=:id AND status IN ('printing', 'paused') LIMIT 1"
    ), {"id": printer.id}).scalar():
        return "Wait until the print has finished."
    if not is_idle_state(state) or not is_online(state, printer.last_seen, datetime.now(timezone.utc)):
        return "ODIN cannot confirm this printer is idle. Try again when it is connected."


@router.post("/printers/{printer_id}/ams/refresh", tags=["AMS"])
def refresh_ams_rfid(
    printer_id: int,
    body: AMSRefreshRequest | None = None,
    current_user: dict = Depends(require_action("printers.edit", scope="write:printers")),
    db: Session = Depends(get_db),
):
    """Ask an idle Bambu printer to read one spool tag or all known AMS tags again."""
    from fastapi.responses import JSONResponse
    from modules.printers.telemetry.bambu.ams_configuration import load_ams_configuration, AMSConfigurationUnavailable
    from modules.printers.telemetry.bambu.tray_setting import read_tags

    printer = _ams_printer(printer_id, db, current_user, write=True, strict_rack_check=True)
    if printer.api_type != "bambu":
        raise HTTPException(status_code=400, detail="AMS refresh is only supported on Bambu printers")
    number = body.slot_number if body else None
    targets = _read_targets(printer, number)
    reason = _read_refusal(db, printer)
    if not targets and (number is not None or not reason):
        raise HTTPException(404, "AMS slot not found." if number is not None else "No AMS slots found for this printer.")

    if not reason:
        try:
            bound = load_ams_configuration(db, printer_id)
        except AMSConfigurationUnavailable:
            reason = "ODIN cannot connect with the saved printer settings. Check the printer connection."

    def recheck():
        # Check again after the live idle report. Close the transaction before
        # the first tag request, including on any authorization error.
        with Session(engine) as fresh:
            current = _ams_printer(printer_id, fresh, current_user, write=True, strict_rack_check=True)
            try:
                if (load_ams_configuration(fresh, printer_id) != bound
                        or _read_targets(current, number) != targets):
                    return "The printer settings changed. Check the slots and try again."
            except AMSConfigurationUnavailable:
                return "ODIN can no longer confirm the printer settings. Check the printer connection."
            return _read_refusal(fresh, current)

    if reason:
        slots = [{"slot_number": n, "result": "refused", "reason": reason} for n in targets]
    else:
        # A synchronous FastAPI endpoint runs in the worker pool.
        engine = db.get_bind()
        db.commit()
        slots = read_tags(bound.transport, targets, recheck)

    accepted = sum(slot["result"] == "accepted" for slot in slots)
    refused = [slot for slot in slots if slot["result"] == "refused"]
    success = bool(slots) and accepted == len(slots)
    if accepted:
        action = "printer.ams_reread_requested"
        if success:
            which = f"slot {slots[0]['slot_number']}" if accepted == 1 else f"all {accepted} slots"
            message = f"The printer is reading {which} again."
        else:
            message = f"The printer agreed to read {accepted} of {len(slots)} slots."
            if refused:
                message += " " + refused[0]["reason"]
            if accepted + len(refused) < len(slots):
                message += " Some slots had no answer."
        message += " The spool details update when it reports back."
    elif reason or refused:
        action = "printer.ams_reread_refused"
        message = reason or refused[0]["reason"]
    else:
        action = "printer.ams_reread_failed"
        message = slots[0]["reason"]

    details = {"actor_token_id": current_user.get("_token_id"), "slots": slots}
    if not accepted:
        details["reason"] = message
    log_audit(db, action, "printer", printer_id, details)
    db.commit()
    response = {"success": success, "message": message, "slots": slots}
    if not accepted:
        return JSONResponse(status_code=409 if reason or refused else 503, content={**response, "detail": message})
    return response


class AMSSlotConfigRequest(PydanticBaseModel):
    preset_id: str = Field(strict=True)
    material: str = Field(strict=True, min_length=1, max_length=64)
    color: str = Field(strict=True)
    nozzle_temp_min: int = Field(strict=True, ge=0, le=350)
    nozzle_temp_max: int = Field(strict=True, ge=0, le=350)
    spool_id: Optional[int] = None

    @field_validator("material", mode="before")
    @classmethod
    def trim_material(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("preset_id")
    @classmethod
    def valid_preset_id(cls, value):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
            raise ValueError("Supply a preset id (1–64 letters, digits, underscores or hyphens)")
        return value

    @field_validator("color")
    @classmethod
    def valid_rgb_color(cls, value):
        if not re.fullmatch(r"#?[0-9A-Fa-f]{6}(?:[Ff]{2})?", value):
            raise ValueError("Supply an RGB colour with optional opaque alpha")
        return value

    @model_validator(mode="after")
    def ordered_temperatures(self):
        if self.nozzle_temp_min > self.nozzle_temp_max:
            raise ValueError("Minimum nozzle temperature must not exceed maximum")
        return self


@router.get("/printers/{printer_id}/ams/presets", tags=["AMS"])
def reported_tray_presets(printer_id: int, db: Session = Depends(get_db),
                         current_user: dict = Depends(require_role("viewer", scope="read:printers"))):
    """Only caller-visible reports with complete temperatures; no guessed profiles."""
    import json
    from modules.printers.telemetry.validators import coerce_int_or_raise
    _ams_printer(printer_id, db, current_user)
    found = {}
    for slot in db.query(FilamentSlot).filter(FilamentSlot.printer_id == printer_id).all():
        try:
            report = json.loads(slot.tray_observation or '{}').get('reported_preset', {})
            body = AMSSlotConfigRequest(
                preset_id=report.get('tray_info_idx'), material=report.get('tray_type'), color='FFFFFF',
                nozzle_temp_min=coerce_int_or_raise(report['nozzle_temp_min']), nozzle_temp_max=coerce_int_or_raise(report['nozzle_temp_max']))
            item = body.model_dump(exclude={'color', 'spool_id'})
            found[tuple(item.values())] = item
        except (ValueError, TypeError, KeyError, AttributeError, HTTPException):
            continue
    return list(found.values())


@router.put("/printers/{printer_id}/ams/{ams_id}/slots/{slot_id}", tags=["AMS"])
async def configure_ams_slot(
    printer_id: int,
    ams_id: int,
    slot_id: int,
    body: AMSSlotConfigRequest,
    current_user: dict = Depends(require_action("printers.edit", scope="write:printers")),
    db: Session = Depends(get_db),
):
    """Configure an AMS slot's filament settings (Bambu only).

    Requires explicit preset, material, colour and temperature limits.
    """
    from core.dependencies import log_audit
    from modules.printers.telemetry.bambu.ams_configuration import load_ams_configuration, AMSConfigurationUnavailable
    from modules.printers.telemetry.bambu.tray_setting import set_tray
    from starlette.concurrency import run_in_threadpool
    printer = _ams_printer(printer_id, db, current_user, write=True)
    ensure_local_filaments(printer_id)
    if printer.api_type != "bambu":
        raise HTTPException(status_code=400, detail="AMS slot config is only supported on Bambu printers")
    from modules.printers.printer_models import identified_h3c
    from modules.printers.telemetry.bambu.ams_identity import ams_slot_number
    rack = identified_h3c(printer)
    slot_number = ams_slot_number(ams_id, slot_id, h3c=rack)
    if rack and slot_number is None:
        raise HTTPException(400, 'Choose a tray in the H3C rack.')
    if not rack and (ams_id < 0 or ams_id > 3 or slot_id < 0 or slot_id > 3):
        raise HTTPException(status_code=400, detail="ams_id and slot_id must be 0-3")

    material = body.material
    color = body.color
    spool_id = body.spool_id

    slot = db.query(FilamentSlot).filter(
        FilamentSlot.printer_id == printer_id,
        FilamentSlot.slot_number == slot_number,
    ).first()
    if spool_id is not None:
        from modules.inventory.models import Spool
        spool = db.query(Spool).filter(Spool.id == spool_id).first()
        if not spool or not check_org_write(current_user, spool.org_id, operate=True):
            raise HTTPException(status_code=404, detail="Spool not found")
        if not slot:
            raise HTTPException(status_code=404, detail="Filament slot not found")

    try:
        config = load_ams_configuration(db, printer_id).transport
    except AMSConfigurationUnavailable as exc:
        raise HTTPException(409, str(exc)) from None
    await run_in_threadpool(flush_bambu_inventory, {printer.id: printer.api_type}, db=db,
                            spool=spool if spool_id is not None else None, current_user=current_user)
    if slot is not None:
        # The flush can change even values the operator is setting back to their original state.
        db.refresh(slot)
    reply = await run_in_threadpool(set_tray, config, ams_id, slot_id, body.preset_id,
                                   material, color, body.nozzle_temp_min, body.nozzle_temp_max)
    accepted = str(reply.get('result')).lower() == 'success'
    log_audit(db, 'printer.tray_set_requested', 'printer', printer_id,
              {'printer_id': printer_id, 'ams_id': ams_id, 'slot_id': slot_id,
               'preset_id': body.preset_id, 'outcome': reply})
    if not accepted:
        db.commit()
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=503 if reply.get('result') is None else 409,
                            content={'success': False, **reply, 'detail': {'message': 'Tray setting not confirmed', **reply}})

    if slot is not None:
        # The printer accepted this material and colour; record both. A later
        # report without a colour keeps it (ams_identity.slot_color).
        slot.filament_type = FilamentType(slot_filament_value(material))
        from modules.printers.telemetry.bambu.ams_identity import hex_color
        accepted = hex_color(color)
        if accepted is not None:  # never fail after the printer accepted the command
            slot.color_hex = accepted
        if spool_id is not None:
            slot.color = body.color
            assign_slot(db, slot, spool_id, current_user)
    db.commit()
    return {"success": True, **reply}


class DryingStart(PydanticBaseModel, extra="forbid"):
    hardware_id: int = Field(strict=True)
    temp_c: int = Field(strict=True)
    hours: int = Field(strict=True)


def _drying_rack(db, printer):
    from core.printer_utils import get_printer_api_key
    from modules.printers.printer_models import rack_printer_refusal, stored_rack_refusal
    serial = (get_printer_api_key(printer) or '').partition('|')[0]
    return rack_printer_refusal(printer) or stored_rack_refusal(
        printer.id, host=printer.api_host, serial=serial, tag_read_db=db)


def _can_stop_drying(request, db, printer, actor):
    if printer.api_type != 'bambu' or not check_org_write(actor, printer.org_id, operate=True):
        return False
    try:
        require_action("printers.edit", scope="write:printers")(request, actor, db)
    except HTTPException:
        return False
    return not _drying_rack(db, printer)


def _drying_busy(db, printer):
    from core.crypto import decrypt
    from core.printer_utils import get_printer_api_key
    serial = (get_printer_api_key(printer) or '').partition('|')[0].upper()
    if (printer.gcode_state or '').strip().upper() in PRINTING_STATES + PAUSED_STATES or db.execute(text(
        "SELECT 1 FROM printer_dispatch_claims WHERE printer_id=:id OR physical_key=:key LIMIT 1"
    ), {"id": printer.id, "key": serial_target_key('bambu', serial)}).scalar():
        return True
    # Only decrypt other Bambu rows that actually have a job in progress.
    active = db.execute(text(
        "SELECT id, api_key FROM printers WHERE api_type='bambu' AND id IN ("
        "SELECT printer_id FROM jobs WHERE status IN ('printing','paused') "
        "UNION SELECT printer_id FROM print_jobs WHERE status='running')"
    ))
    return any(row.id == printer.id or (serial and (decrypt(row.api_key) or '').partition('|')[0].upper() == serial)
               for row in active)


def _dryer_hints(db, printer_id):
    from core.display_json import display_object
    return display_object(db.execute(text(
        "SELECT c.value FROM printers p JOIN system_config c ON c.key='ams.dryer.' || CAST(p.id AS TEXT) "
        "|| '.' || CAST(p.created_at AS TEXT) WHERE p.id=:id"
    ), {"id": printer_id}).scalar()) or {}


def _roster_id(roster, number):
    from core.display_json import display_object
    ids = (display_object(roster) or {}).get('units')
    if (isinstance(ids, list) and len(ids) >= number and all(type(i) is int for i in ids)
            and sorted(set(ids)) == ids):
        return ids[number - 1]


def _stop_id(roster, number, hints):
    hardware = _roster_id(roster, number)
    if hardware is not None:
        return hardware
    hint = hints.get(str(number - 1))
    if isinstance(hint, dict) and type(hint.get('id')) is int:
        return hint['id']


def _matches_unit(roster, number, hardware, hints):
    hint = hints.get(str(number - 1))
    if hint is not None and (not isinstance(hint, dict) or type(hint.get('id')) is not int or hint['id'] != hardware):
        return False
    if roster is not None:
        return _roster_id(roster, number) == hardware
    return hint is not None


def _loaded_materials(printer, hardware):
    from core.display_json import display_tray_state
    from modules.printers.telemetry.bambu.ams_identity import unit_and_tray
    materials = []
    for slot in sorted(printer.filament_slots, key=lambda s: s.slot_number):
        if not 1 <= slot.slot_number <= 24 or unit_and_tray(slot.slot_number)[0] != hardware:
            continue
        observed = display_tray_state(slot.tray_observation).get('observed')
        label = slot.filament_type
        if isinstance(observed, dict) and observed.get('exists') is True:
            if label in (None, FilamentType.EMPTY):
                label = FilamentType.UNKNOWN
            if label == FilamentType.OTHER and observed.get('type') in ('PET', 'PCTG'):
                label = observed['type']
        materials.append(label)
    return materials


def _start_refusal(db, printer):
    if not ams_drying_enabled(db):
        return 403, 'Starting AMS drying is turned off in Settings.'
    if _drying_busy(db, printer):
        return 409, ams_drying.BUSY
    try:
        ensure_local_filaments(printer.id)
    except HTTPException as exc:
        return exc.status_code, 'ODIN cannot confirm the filament in this AMS. Use the printer to start drying.'


def _drying_options(db, printer, units):
    hints = _dryer_hints(db, printer.id)
    if not hints and not any(u['drying'] and u['drying']['status'] != 'off' for u in units):
        return
    blocked = _start_refusal(db, printer)
    hidden = blocked and blocked[0] == 403
    for unit in units:
        status = unit['drying'] and unit['drying']['status']
        hint = hints.get(str(unit['unit']))
        dryer = isinstance(hint, dict) and hint.get('kind') in (3, 4)
        if status not in (None, 'off') or (dryer and (status is None or hint.get('active') is True)):
            # Offer a stop whenever the heater could be on, including when its state is unknown.
            hardware = _stop_id(printer.ams_reported_units, unit['unit'] + 1, hints)
            unit['drying_control'] = {'stop': True, **({'hardware_id': hardware} if hardware is not None else {})}
            continue
        if hidden or not dryer:
            continue
        hardware = hint.get('id')
        if type(hardware) is not int:
            continue
        profile = ams_drying.stored_limits(hint['kind'], _loaded_materials(printer, hardware))
        reason = hint.get('reason')
        if not _matches_unit(printer.ams_reported_units, unit['unit'] + 1, hardware, hints):
            reason = ams_drying.MISMATCH
        elif blocked:
            reason = blocked[1]
        elif printer.shared or not printer.is_active:
            reason = 'ODIN cannot start drying on a shared or inactive printer.'
        elif not profile:
            reason = ams_drying.EMPTY
        elif not is_online(printer.gcode_state, printer.last_seen, datetime.now(timezone.utc)):
            reason = 'Wait until the printer is connected.'
        unit['drying_control'] = {'hardware_id': hardware, 'reason': reason, **({
            'filament': profile.filament, 'temp_c': profile.temp_c, 'hours': profile.hours,
            'max_hours': profile.max_hours,
        } if profile else {})}


def _drying_checks(db, printer_id, actor, starting):
    from modules.printers.telemetry.bambu.ams_configuration import load_ams_configuration, AMSConfigurationUnavailable
    printer = _ams_printer(printer_id, db, actor, write=True, strict_rack_check=True, stopping_drying=not starting)
    if printer.api_type != 'bambu':
        raise HTTPException(400, 'AMS drying is only available on Bambu printers.')
    if _drying_rack(db, printer):
        raise HTTPException(409, ams_drying.RACK)
    if starting and (blocked := _start_refusal(db, printer)):
        raise HTTPException(*blocked)
    try:
        return printer, load_ams_configuration(db, printer_id, stopping_drying=not starting)
    except AMSConfigurationUnavailable:
        raise HTTPException(409, 'Check the saved printer connection settings.') from None


def _audit_drying(db, actor, printer_id, unit, action, outcome, temp_c, hours, pending_start=False):
    log_audit(db, f'printer.ams_drying_{action}_{outcome}', 'printer', printer_id, {
        'actor_token_id': actor.get('_token_id'), 'outcome': outcome, 'unit': unit,
        'temp_c': temp_c, 'hours': hours,
        **({'pending_start': True} if pending_start else {}),
    })
    try:
        db.commit()
    except OperationalError:
        db.rollback()
        log.error('Could not audit AMS drying %s (%s) for printer %s', action, outcome, printer_id)


def _drying_actor(printer_id: int, unit: int, db: Session = Depends(get_db),
                  actor: dict = Depends(require_action("printers.edit", scope="write:printers"))):
    from fastapi.exceptions import RequestValidationError
    try:
        yield actor
    except RequestValidationError as exc:
        # Never copy unchecked strings or extra fields into the audit.
        fields = exc.body if isinstance(exc.body, dict) else {}
        values = [fields.get(k) if type(fields.get(k)) is int else None for k in ('temp_c', 'hours')]
        _audit_drying(db, actor, printer_id, unit, 'start', 'refused', *values)
        raise HTTPException(422, 'Enter the AMS hardware ID, temperature and hours as whole numbers with no other fields.') from None


def _control_drying(request, db, actor, printer_id, unit, body, *, hardware_id=None, unexpected_body=False):
    from fastapi.responses import JSONResponse
    from core.auth_headers import bearer_token
    from core.dependencies import resolve_current_user_sync
    from modules.printers.telemetry.bambu.tray_setting import control_drying
    starting = body is not None
    pending_start = False
    headers = None
    engine = db.get_bind()

    def recheck(target, packet):
        with Session(engine) as fresh:
            current = resolve_current_user_sync(request, bearer_token(request), fresh, side_effects=False)
            require_action("printers.edit", scope="write:printers")(request, current, fresh)
            if any(actor.get(k) != current.get(k) for k in ('id', '_token_id', 'group_id', '_auth_kind')):
                raise HTTPException(403, 'Your access changed. Sign in again.')
            printer, config = _drying_checks(fresh, printer_id, current, starting)
            if config != bound:
                raise HTTPException(409, 'The printer settings changed. Check the printer and try again.')
            if starting:
                hardware = int(target['id'])
                if (not _matches_unit(roster, unit, hardware, hints)
                        or not _matches_unit(printer.ams_reported_units, unit, hardware, _dryer_hints(fresh, printer_id))):
                    raise HTTPException(409, ams_drying.MISMATCH)
                materials = _loaded_materials(printer, hardware)
                kind = int(target['info'][-1], 16)
                try:
                    live = ams_drying.live_materials(target, packet['ams'])
                except ValueError:
                    raise HTTPException(409, ams_drying.UNKNOWN) from None
                stored = ams_drying.stored_limits(kind, materials)
                reported = ams_drying.limits(kind, live or [])
                if not reported or not stored:
                    raise HTTPException(409, ams_drying.EMPTY)
                profile = ams_drying.combined_limits(stored, reported)
                if reason := ams_drying.limit_refusal(stored, profile, body.temp_c, body.hours):
                    raise HTTPException(422, reason)
                return profile

    try:
        if unexpected_body:
            raise HTTPException(422, 'Leave the request body empty to stop drying.')
        if hardware_id is not None:
            if not re.fullmatch('[0-9]{1,3}', hardware_id):
                raise HTTPException(422, 'Enter the AMS hardware ID as a whole number.')
            hardware_id = int(hardware_id)
        if not 1 <= unit <= 12 or str(unit) != request.path_params['unit']:
            raise HTTPException(422, 'Choose an AMS number from 1 to 12.')
        initial, bound = _drying_checks(db, printer_id, actor, starting)
        hints = _dryer_hints(db, printer_id)
        roster = initial.ams_reported_units
        key = 'ams.drying.start.' + serial_target_key('bambu', bound.transport.serial)
        db.commit()
        lease = None
        if starting:
            hardware_id = body.hardware_id
            lease, state = ams_drying_lease.acquire(engine, key)
            if not lease:
                if state == 'stopping':
                    raise HTTPException(409, 'Drying was just stopped. Wait a few seconds and try again.')
                if state == 'sent':
                    raise HTTPException(409, 'A request to start drying was just sent. Wait for the printer to report it.')
                raise HTTPException(409, 'Another request to start drying is being sent.')
        else:
            if hardware_id is None:
                hardware_id = _stop_id(roster, unit, hints)
            try:
                pending_start = ams_drying_lease.stop(engine, key)
            except ams_drying_lease.LeaseUnavailable:
                pending_start = None  # Send the stop first and retry afterwards.
        try:
            code, message = control_drying(
                bound.transport, unit, body, recheck, hardware_id=hardware_id, lease=lease,
            )
        finally:
            if lease:
                lease.release_if_unsent()
            elif pending_start is None:
                # A start may have gone out between this stop and the late reservation.
                pending_start = True
                try:
                    ams_drying_lease.stop(engine, key)
                except ams_drying_lease.LeaseUnavailable:
                    log.warning('Could not block AMS drying starts on printer %s after a stop', printer_id)
        if pending_start and code == 200:
            message += ' A start may still have been on its way. Check the AMS.'
    except ams_drying_lease.LeaseUnavailable:
        code, message = 503, 'ODIN could not reserve the AMS. No drying command was sent.'
    except HTTPException as exc:
        code, message = exc.status_code, exc.detail
        headers = exc.headers
    outcome = 'accepted' if code == 200 else 'failed' if code == 503 else 'refused'
    action = 'start' if starting else 'stop'
    _audit_drying(db, actor, printer_id, unit, action, outcome,
                  body.temp_c if starting else 0, body.hours if starting else 0, pending_start)
    result = {'success': code == 200, 'message': message}
    if code != 200:
        return JSONResponse(status_code=code, headers=headers, content={**result, 'detail': message})
    return result


@router.post("/printers/{printer_id}/ams/{unit}/drying/start", tags=["AMS"])
def start_ams_drying(
    request: Request, printer_id: int, unit: int, body: DryingStart,
    current_user: dict = Depends(_drying_actor),
    db: Session = Depends(get_db),
):
    return _control_drying(request, db, current_user, printer_id, unit, body)


async def _has_stop_body(request: Request):
    return bool(await request.body())


@router.post("/printers/{printer_id}/ams/{unit}/drying/stop", tags=["AMS"])
def stop_ams_drying(
    request: Request, printer_id: int, unit: int,
    hardware_id: str | None = Query(default=None),
    current_user: dict = Depends(require_action("printers.edit", scope="write:printers")),
    db: Session = Depends(get_db), has_body=Depends(_has_stop_body),
):
    return _control_drying(request, db, current_user, printer_id, unit, None,
                           hardware_id=hardware_id, unexpected_body=has_body)
