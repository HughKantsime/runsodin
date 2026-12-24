"""Printer status routes — live status, telemetry, HMS error history, nozzle status."""

import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.db import get_db
from core.db_compat import sql
from core.printer_display_facts import read_facts
from core.rbac import require_role, check_org_access
import core.crypto as crypto
from modules.printers.models import Printer

log = logging.getLogger("odin.api")
router = APIRouter()


def _visible_printer(printer_id: int, db: Session, current_user: dict) -> Printer:
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer or (not check_org_access(current_user, printer.org_id) and not printer.shared):
        raise HTTPException(status_code=404, detail="Printer not found")
    return printer


# ====================================================================
# Live Status
# ====================================================================

def _fetch_printer_live_status(printer_id: int, db: Session) -> dict:
    """Read monitor-owned status where available, otherwise query MQTT."""
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")

    from core import license_lock
    policy = license_lock.printer_snapshot(db, printer_id)
    locked = not license_lock.printer_allowed(policy, printer_id, 'M')
    if locked or printer.api_type in ("anycubic_lan", "moonraker"):
        # The daemon owns acquisition; no credential-dependent MQTT route here.
        status = {"printer_id": printer.id, "printer_name": printer.name,
                  "gcode_state": printer.gcode_state, "bed_temp": printer.bed_temp,
                  "bed_target": printer.bed_target_temp, "nozzle_temp": printer.nozzle_temp,
                  "nozzle_target": printer.nozzle_target_temp, "fan_speed": printer.fan_speed,
                  "last_seen": printer.last_seen}
        if locked:
            status['license_state'] = 'locked'
        elif printer.api_type == 'moonraker':
            status['feeding_slot'] = read_facts(db, [printer]).get(printer.id, {}).get('feeding_slot')
        return status

    if not printer.api_host or not printer.api_key:
        return {"error": "Printer not configured for MQTT"}

    try:
        parts = crypto.decrypt(printer.api_key).split("|")
        if len(parts) != 2:
            return {"error": "Invalid credentials format"}
        serial, access_code = parts
    except Exception:
        return {"error": "Could not decrypt credentials"}

    # Route through V2 when ODIN_TELEMETRY_V2=1; legacy path otherwise.
    from modules.printers.telemetry.feature_flag import is_v2_enabled
    fetch = _fetch_live_status_v2 if is_v2_enabled() else _fetch_live_status_legacy
    status = fetch(printer_id, printer, serial, access_code)
    from modules.printers.printer_models import printer_rack
    if 'error' not in status and printer.api_type == 'bambu' and printer_rack(printer, serial=serial):
        from modules.printers.schemas import FilamentSlotResponse
        status['filament_slots'] = [FilamentSlotResponse.model_validate(slot).model_dump(mode='json')
                                    for slot in printer.filament_slots]
        status['feeding_slot'] = read_facts(db, [printer]).get(printer.id, {}).get('feeding_slot')
    return status


def _fetch_live_status_v2(printer_id, printer, serial, access_code) -> dict:
    """V2 path — uses BambuTelemetryAdapter via read_status_once."""
    from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
    from modules.printers.telemetry.bambu.broker_policy import resolve_bambu_broker_config
    from modules.printers.telemetry.bambu.session import read_status_once

    endpoint = resolve_bambu_broker_config(
        printer.api_host, printer_id=f"legacy-route-{printer.id}",
    )
    config = BambuAdapterConfig(
        printer_id=f"legacy-route-{printer.id}",
        serial=serial,
        host=endpoint.host,
        port=endpoint.port,
        use_tls=endpoint.use_tls,
        access_code=access_code,
    )
    try:
        result = read_status_once(config, timeout=5.0)
    except Exception as e:
        log.debug("V2 live status fetch error for printer %s: %s", printer_id, e, exc_info=True)
        return {"error": "Unable to fetch live status"}

    if not result.success:
        return {"error": result.error or "Connection failed"}
    if result.section is None:
        return {"error": "Timeout waiting for status"}

    s = result.section
    printer.reported_model = getattr(getattr(result, 'view', None), 'printer_type', None) or getattr(s, 'printer_type', None)
    temperatures = _live_temperatures(printer, s.model_dump(exclude_unset=True), serial)
    return {
        "printer_id": printer_id,
        "printer_name": printer.name,
        "gcode_state": s.gcode_state.value if s.gcode_state else None,
        "job_name": s.subtask_name,
        "progress": s.mc_percent,
        "layer": s.layer_num,
        "total_layers": s.total_layer_num,
        "time_remaining": s.mc_remaining_time,
        "bed_temp": s.bed_temper,
        "bed_target": s.bed_target_temper,
        "nozzle_temp": temperatures[0],
        "nozzle_target": temperatures[1],
        "wifi_signal": s.wifi_signal,
    }


def _live_temperatures(printer, packet, serial=None):
    from modules.printers.printer_models import is_p3c
    from modules.printers.monitors.mqtt_telemetry import p3c_temperatures
    if is_p3c(printer, packet.get('printer_type'), serial=serial):
        temperatures = p3c_temperatures(packet)
        if temperatures:
            current, target = temperatures
            if target is None:
                from collections.abc import Mapping
                target = printer.get('nozzle_target_temp') if isinstance(printer, Mapping) else getattr(printer, 'nozzle_target_temp', None)
            return current, target
    return packet.get('nozzle_temper'), packet.get('nozzle_target_temper')


def _fetch_live_status_legacy(printer_id, printer, serial, access_code) -> dict:
    """Legacy path — unchanged behavior for ODIN_TELEMETRY_V2=0."""
    from modules.printers.adapters.bambu import BambuPrinter

    status_data = {}
    def on_status(s):
        nonlocal status_data
        status_data = s.raw_data.get('print', {})
        printer.reported_model = getattr(s, 'printer_type', None) or status_data.get('printer_type')

    try:
        bp = BambuPrinter(
            ip=printer.api_host,
            serial=serial,
            access_code=access_code,
            on_status_update=on_status,
        )
        if bp.connect():
            try:
                timeout = 5
                start = time.time()
                while not status_data and (time.time() - start) < timeout:
                    time.sleep(0.2)
            finally:
                bp.disconnect()

            if status_data:
                temperatures = _live_temperatures(printer, status_data, serial)
                return {
                    "printer_id": printer_id,
                    "printer_name": printer.name,
                    "gcode_state": status_data.get('gcode_state'),
                    "job_name": status_data.get('subtask_name'),
                    "progress": status_data.get('mc_percent'),
                    "layer": status_data.get('layer_num'),
                    "total_layers": status_data.get('total_layer_num'),
                    "time_remaining": status_data.get('mc_remaining_time'),
                    "bed_temp": status_data.get('bed_temper'),
                    "bed_target": status_data.get('bed_target_temper'),
                    "nozzle_temp": temperatures[0],
                    "nozzle_target": temperatures[1],
                    "wifi_signal": status_data.get('wifi_signal'),
                }
            else:
                return {"error": "Timeout waiting for status"}
        else:
            return {"error": "Connection failed"}
    except Exception as e:
        log.debug("Live status fetch error for printer %s: %s", printer_id, e, exc_info=True)
        return {"error": "Unable to fetch live status"}


@router.get("/printers/{printer_id}/live-status", tags=["Printers"])
def get_printer_live_status(printer_id: int, db: Session = Depends(get_db), current_user: dict = Depends(require_role("viewer", scope="read:printers"))):
    """Get the printer's latest status."""
    _visible_printer(printer_id, db, current_user)
    from core.controlled_redaction import printer_status
    return printer_status(db, printer_id, current_user, _fetch_printer_live_status(printer_id, db))


# ====================================================================
# Telemetry
# ====================================================================

@router.get("/printers/{printer_id}/telemetry", tags=["Telemetry"])
def get_printer_telemetry(printer_id: int, hours: int = Query(24, ge=1, le=168),
                          current_user: dict = Depends(require_role("viewer", scope="read:printers")), db: Session = Depends(get_db)):
    """Get timeseries telemetry data for a printer (recorded during prints)."""
    _visible_printer(printer_id, db, current_user)
    cutoff_expr = sql.now_offset(f"-{hours} hours")
    rows = db.execute(text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
        f"SELECT recorded_at, bed_temp, nozzle_temp, bed_target, nozzle_target, fan_speed "
        f"FROM printer_telemetry WHERE printer_id = :pid AND recorded_at > {cutoff_expr} "
        f"ORDER BY recorded_at ASC"
    ), {"pid": printer_id}).fetchall()
    return [{"recorded_at": r[0], "bed_temp": r[1], "nozzle_temp": r[2],
             "bed_target": r[3], "nozzle_target": r[4], "fan_speed": r[5]} for r in rows]


# ====================================================================
# HMS Error History
# ====================================================================

@router.get("/printers/{printer_id}/hms-history", tags=["Telemetry"])
def get_hms_error_history(printer_id: int, days: int = Query(30, ge=1, le=90),
                          current_user: dict = Depends(require_role("viewer", scope="read:printers")), db: Session = Depends(get_db)):
    """Get HMS error history with occurrence timestamps."""
    _visible_printer(printer_id, db, current_user)
    cutoff_expr = sql.now_offset(f"-{days} days")
    rows = db.execute(text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
        f"SELECT id, printer_id, code, message, severity, source, occurred_at "
        f"FROM hms_error_history WHERE printer_id = :pid AND occurred_at > {cutoff_expr} "
        f"ORDER BY occurred_at DESC"
    ), {"pid": printer_id}).fetchall()
    entries = [{"id": r[0], "printer_id": r[1], "code": r[2], "message": r[3],
                "severity": r[4], "source": r[5], "occurred_at": r[6]} for r in rows]
    freq = {}
    for e in entries:
        if e["source"] == "bambu_notice":
            continue
        key = e["code"]
        freq[key] = freq.get(key, 0) + 1
    return {"entries": entries, "frequency": freq, "total": len(entries)}


# ====================================================================
# Nozzle Status (H2D dual-nozzle aware)
# ====================================================================

@router.get("/printers/{printer_id}/nozzle-status", tags=["Printers"])
def get_nozzle_status(printer_id: int, current_user: dict = Depends(require_role("viewer", scope="read:printers")),
                      db: Session = Depends(get_db)):
    """Get live nozzle temperature status. Dual-nozzle models (H2D, H2D Pro, H2C) return both nozzles."""
    printer = _visible_printer(printer_id, db, current_user)

    from modules.printers.printer_models import bambu_nozzle_count, is_rack_printer
    from modules.printers.nozzle_capability import display_nozzles
    nozzles = display_nozzles(printer.installed_nozzles, rack=is_rack_printer(printer))
    observed = {item['extruder']: item for item in nozzles if 'extruder' in item}
    nozzle_0 = {
        "temp": printer.nozzle_temp,
        "target": printer.nozzle_target_temp,
        "type": observed.get(0, {}).get("type", printer.nozzle_type),
        "diameter": observed.get(0, {}).get("diameter", printer.nozzle_diameter),
    }

    if bambu_nozzle_count(printer.machine_type) == 2:
        return {
            "nozzle_count": 2,
            "installed_nozzles": nozzles,
            "nozzle_0": nozzle_0,
            "nozzle_1": {
                "temp": printer.nozzle_1_temp,
                "target": printer.nozzle_1_target_temp,
                "temp_observed_at": printer.nozzle_1_temp_observed_at,
                "target_observed_at": printer.nozzle_1_target_observed_at,
                "type": observed.get(1, {}).get("type"),
                "diameter": observed.get(1, {}).get("diameter"),
            },
        }

    return {
        "nozzle_count": 1,
        "installed_nozzles": nozzles,
        "nozzle_0": nozzle_0,
        "nozzle_1": None,
    }
