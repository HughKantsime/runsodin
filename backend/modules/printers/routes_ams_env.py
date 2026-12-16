"""AMS environment routes — AMS telemetry, current readings, RFID refresh, slot configuration."""
from core.license_lock import require_hardware
from core.base import FilamentType, slot_filament_value

import logging
import re
from datetime import datetime, timezone
from modules.inventory.services import assign_slot
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel as PydanticBaseModel, Field, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from modules.printers.ams_humidity import humidity_scale, reported_percent, zone_labels
from core.audit import log_audit
from core.printer_presence import is_online
from core.printer_utils import PAUSED_STATES, PRINTING_STATES, is_idle_state
from core.db import get_db
from core.db_compat import sql
from core.rbac import require_role, check_org_access, check_org_write, require_action, require_org_write
from modules.printers.models import Printer, FilamentSlot
from modules.printers.ledger_display import ensure_local_filaments

log = logging.getLogger("odin.api")
router = APIRouter()


def _ams_printer(printer_id: int, db: Session, current_user: dict, *, write: bool = False, tag_read: bool = False):
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    if write:
        require_org_write(current_user, printer.org_id, "printer", operate=True)
        require_hardware(db, printer_id)
        if not tag_read:  # Tag reads use the stricter, audited model check in _read_refusal.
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
async def get_ams_current(printer_id: int, db: Session = Depends(get_db),
                          current_user: dict = Depends(require_role("viewer", scope="read:printers"))):
    """Get latest AMS environmental readings for a printer.

    Each unit retains the stored `humidity` level (5 driest, 1 wettest).
    `humidity_index` runs from 1 (dry) to 5 (wet), with `grade` A through E.
    `humidity_label` is Dry, Low, Moderate, High, or Wet respectively.
    Missing/zero levels and AMS lite placeholders have null index/grade and label N/A.
    Other invalid levels have null index/grade and label Unknown.
    """
    _ams_printer(printer_id, db, current_user)
    rows = db.execute(text("""
        SELECT ams_unit, humidity, temperature, recorded_at, humidity_percent
        FROM (
            SELECT ams_unit, humidity, temperature, recorded_at, humidity_percent,
                   ROW_NUMBER() OVER (
                       PARTITION BY ams_unit ORDER BY recorded_at DESC, id DESC
                   ) AS reading_rank
            FROM ams_telemetry
            WHERE printer_id = :pid AND recorded_at IS NOT NULL
        ) AS latest
        WHERE reading_rank = 1
        ORDER BY ams_unit
    """), {"pid": printer_id}).fetchall()

    labels = zone_labels(db, [printer_id]).get(printer_id, {})
    units = []
    for row in rows:
        hum = row[1]
        _, index, grade, _ = humidity_scale(hum, row[2])
        missing = hum in (None, 0) or (hum == 5 and index is None)
        hum_label = {1: "Dry", 2: "Low", 3: "Moderate", 4: "High", 5: "Wet"}.get(index, "N/A" if missing else "Unknown")
        units.append({
            **({"label": labels[str(row[0])]} if str(row[0]) in labels else {}),
            "unit": row[0], "humidity": hum, "humidity_label": hum_label,
            "humidity_percent": reported_percent(row.humidity_percent),
            "humidity_index": index, "grade": grade,
            "temperature": row[2], "recorded_at": row[3],
        })

    return {"printer_id": printer_id, "units": units}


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

    printer = _ams_printer(printer_id, db, current_user, write=True, tag_read=True)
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
            current = _ams_printer(printer_id, fresh, current_user, write=True, tag_read=True)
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
