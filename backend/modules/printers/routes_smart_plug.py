"""Smart plug routes — plug configuration, power control, energy monitoring."""

import logging
import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictInt

from fastapi.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.audit import log_audit
from core.license_lock import require_hardware
from core.db import get_db
from core.db_compat import sql
from core.rbac import require_role, check_org_access, require_org_write, require_action
import core.crypto as crypto
import modules.printers.smart_plug as smart_plug
from modules.printers.models import Printer
from modules.printers import mqtt_energy, plug_safety, power_blockers

log = logging.getLogger("odin.api")
router = APIRouter()


def _require_printer_org_access(printer_id: int, current_user: dict, db: Session, *, operate: bool | None = None) -> Printer:
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    if operate is not None:
        require_org_write(current_user, printer.org_id, "printer", operate=operate)
    elif not check_org_access(current_user, printer.org_id):
        raise HTTPException(404, "Printer not found")
    return printer


def _require_visible_plug_printer(printer_id: int, current_user: dict, db: Session) -> Printer:
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer or (not check_org_access(current_user, printer.org_id) and not printer.shared):
        raise HTTPException(status_code=404, detail="Printer not found")
    return printer


@router.get("/printers/{printer_id}/plug", tags=["Smart Plug"])
async def get_plug_config(printer_id: int, current_user: dict = Depends(require_role("viewer", scope="read:printers")), db: Session = Depends(get_db)):
    """Get smart plug configuration for a printer."""
    _require_printer_org_access(printer_id, current_user, db)
    result = db.execute(text("""
        SELECT plug_type, plug_host, plug_entity_id, plug_auto_on, plug_auto_off,
               plug_cooldown_minutes, plug_power_state, plug_energy_kwh, plug_energy_source
        FROM printers WHERE id = :id
    """), {"id": printer_id}).fetchone()

    if not result:
        raise HTTPException(status_code=404, detail="Printer not found")

    return {
        "type": result[0],
        "host": result[1],
        "entity_id": result[2],
        "auto_on": bool(result[3]) if result[3] is not None else True,
        "auto_off": bool(result[4]) if result[4] is not None else True,
        "cooldown_minutes": result[5] if result[5] is not None else 5,
        "power_state": result[6],
        "energy_kwh": result[7] or 0,
        "energy_source": result[8] if result[0] == "mqtt" else None,
        "configured": result[0] is not None,
        **plug_safety.status(db, printer_id, *result[:3], result[6], current_user),
    }


PLUG_TYPES = ("tasmota", "homeassistant", "mqtt")
PLUG_COOLDOWN_MAX_MINUTES = 1440


class _InvalidPlugAddress(HTTPException):
    """The address failed format checks before any destination policy ran."""


def _parse_plug_host(plug_type, host):
    """Return the authority and URL without resolving a stored address."""
    if not isinstance(host, str) or not host.strip():
        raise _InvalidPlugAddress(422, "Plug host must be a non-empty string")
    import urllib.parse
    if plug_type == "homeassistant":
        try:
            parsed = urllib.parse.urlsplit(host.strip())
            parsed.port
        except ValueError:
            raise _InvalidPlugAddress(400, "Home Assistant URL is malformed")
        # scheme://host[:port] only: no userinfo, path, query or fragment.
        if (parsed.scheme.lower() not in ("http", "https") or not parsed.hostname
                or "@" in parsed.netloc or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise _InvalidPlugAddress(400, "Home Assistant URL must be http(s)://host[:port] with no path or query")
        hostname = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        if parsed.port:
            hostname += f":{parsed.port}"
        url = host.strip()
    else:
        if "://" in host or "/" in host:
            raise _InvalidPlugAddress(400, "Tasmota host must be a host or host:port")
        hostname, url = host.strip(), f"http://{host.strip()}/"
    from core.webhook_utils import DeviceDestinationBlocked, split_device_host
    try:
        split_device_host(hostname)
    except DeviceDestinationBlocked as exc:
        raise _InvalidPlugAddress(400, "Invalid printer host") from exc
    return hostname, url


def _checked_plug_host(plug_type, host):
    """Apply the printer blocklist and the ITAR check repeated at request time."""
    if plug_type == "mqtt" or host is None:
        return host
    hostname, url = _parse_plug_host(plug_type, host)
    from modules.printers.route_utils import _check_ssrf_blocklist
    _check_ssrf_blocklist(hostname)
    from core.itar import enforce_request_destination, ItarOutboundBlocked
    try:
        enforce_request_destination(url)
    except ItarOutboundBlocked:
        raise HTTPException(400, "Plug host blocked by outbound policy")
    from core.webhook_utils import normalize_device_host, normalize_device_url
    return normalize_device_url(host) if plug_type == "homeassistant" else normalize_device_host(host)


@router.put("/printers/{printer_id}/plug", tags=["Smart Plug"])
async def update_plug_config(printer_id: int, request: Request, current_user: dict = Depends(require_action("printers.edit", scope="write:printers")), db: Session = Depends(get_db)):
    """Update smart plug configuration (merge semantics).

    Only fields present in the body change; omitted fields keep their stored
    values. Clearing the configuration is DELETE, not a null type. The stored
    Home Assistant token is kept only while type and host are unchanged.
    """
    _require_printer_org_access(printer_id, current_user, db, operate=False)
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(422, "Body must be a JSON object")

    current = db.execute(text(
        "SELECT plug_type, plug_host, plug_entity_id, plug_auth_token, plug_auto_on, plug_auto_off,"
        " plug_cooldown_minutes, plug_energy_source FROM printers WHERE id = :id"
    ), {"id": printer_id}).fetchone()
    cur_type, cur_host, cur_entity, cur_token, cur_on, cur_off, cur_cool, cur_source = current

    if "type" in data and data["type"] not in PLUG_TYPES:
        if data["type"] in (None, ""):
            raise HTTPException(400, "Use DELETE /printers/{id}/plug to remove the plug configuration")
        raise HTTPException(400, "Invalid plug type. Use: tasmota, homeassistant, mqtt")
    for key in ("auto_on", "auto_off"):
        if key in data and type(data[key]) is not bool:
            raise HTTPException(422, f"{key} must be a boolean")
    if "cooldown_minutes" in data:
        value = data["cooldown_minutes"]
        if type(value) is not int or not 0 <= value <= PLUG_COOLDOWN_MAX_MINUTES:
            raise HTTPException(422, f"cooldown_minutes must be an integer from 0 to {PLUG_COOLDOWN_MAX_MINUTES}")
    for key in ("host", "entity_id", "auth_token"):
        if key in data and data[key] is not None and not isinstance(data[key], str):
            raise HTTPException(422, f"{key} must be a string")

    plug_type = data.get("type", cur_type)
    source = data.get("energy_source", cur_source) if plug_type == "mqtt" else None
    if source is not None and not mqtt_energy.valid_source(source):
        raise HTTPException(422, "Enter a topic of up to 255 characters without wildcards, control characters, "
                                 "a leading $ or spaces at either end.")
    host = data["host"] if "host" in data else cur_host
    if "type" in data or "host" in data:
        host = await run_in_threadpool(_checked_plug_host, plug_type, host)
    if "auth_token" in data:
        auth_token = crypto.encrypt(data["auth_token"]) if data["auth_token"] else None
    elif plug_type == cur_type and host == cur_host:
        auth_token = cur_token
    else:
        # Never send a stored token to a different plug destination.
        auth_token = None

    entity = data.get("entity_id", cur_entity)
    db.execute(text("""
        UPDATE printers SET
            plug_wake_failed_at = NULL,
            plug_power_state = CASE WHEN :changed THEN NULL ELSE plug_power_state END,
            plug_type = :plug_type,
            plug_host = :plug_host,
            plug_entity_id = :plug_entity_id,
            plug_energy_source = :plug_energy_source,
            plug_auth_token = :plug_auth_token,
            plug_auto_on = :plug_auto_on,
            plug_auto_off = :plug_auto_off,
            plug_cooldown_minutes = :plug_cooldown_minutes
        WHERE id = :id
    """), {
        "id": printer_id,
        "plug_type": plug_type,
        "plug_host": host,
        "changed": (plug_type, host, entity) != (cur_type, cur_host, cur_entity),
        "plug_entity_id": entity,
        "plug_energy_source": source,
        "plug_auth_token": auth_token,
        "plug_auto_on": data["auto_on"] if "auto_on" in data else (cur_on if cur_on is not None else True),
        "plug_auto_off": data["auto_off"] if "auto_off" in data else (cur_off if cur_off is not None else True),
        "plug_cooldown_minutes": data["cooldown_minutes"] if "cooldown_minutes" in data else (cur_cool if cur_cool is not None else 5),
    })
    if (plug_type, source) != (cur_type, cur_source):
        db.execute(text("DELETE FROM plug_energy_reading WHERE printer_id=:id"), {"id": printer_id})
    db.commit()
    mqtt_energy.settings_changed()

    return {"status": "ok", "message": "Smart plug configuration updated"}


@router.delete("/printers/{printer_id}/plug", tags=["Smart Plug"])
async def remove_plug_config(printer_id: int, current_user: dict = Depends(require_action("printers.edit", scope="write:printers")), db: Session = Depends(get_db)):
    """Remove smart plug configuration from a printer."""
    _require_printer_org_access(printer_id, current_user, db, operate=False)
    db.execute(text("""
        UPDATE printers SET
            plug_type = NULL, plug_host = NULL, plug_entity_id = NULL, plug_energy_source = NULL,
            plug_auth_token = NULL, plug_auto_on = TRUE, plug_auto_off = TRUE,
            plug_cooldown_minutes = 5, plug_power_state = NULL, plug_wake_failed_at = NULL
        WHERE id = :id
    """), {"id": printer_id})
    db.execute(text("DELETE FROM plug_energy_reading WHERE printer_id=:id"), {"id": printer_id})
    db.commit()
    mqtt_energy.settings_changed()
    return {"status": "ok"}


def _power_receipt(result, *, fenced=True):
    if isinstance(result, smart_plug.ReplayedPower):
        return {"power_state": result.power_state}
    if isinstance(result, smart_plug.MqttPowerReceipt):
        if result.status == "accepted":
            return {"accepted": True, "power_state": None}
        if result.status == "unconfirmed":
            raise HTTPException(409, "Power command may have been sent; confirmation unavailable. Check before retrying.")
        raise HTTPException(400, "Power command was not accepted")
    if type(result) is not bool:
        if not fenced:
            raise HTTPException(400, "No smart plug configured or plug unreachable")
        raise HTTPException(409, "Power command was refused or its outcome is uncertain; reconcile before retrying.")
    return {"power_state": result}


def _capture_authority(db, request, current_user, printer_id, purpose):
    from core.bounded_table_lock import lock_refused
    from modules.printers.power_authority import capture
    from modules.printers.power_fence import PLUG_BUSY
    try:
        return capture(db.get_bind(), request, current_user, printer_id, purpose)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except Exception as exc:
        if lock_refused(exc):
            raise HTTPException(409, PLUG_BUSY) from exc
        raise


def _manual_power(command, printer_id, authority):
    from modules.printers.power_fence import PowerBusy, PowerStorageRefusal, UnconfirmedPower
    try:
        return command(printer_id, authority=authority)
    except (PowerBusy, UnconfirmedPower) as exc:
        raise HTTPException(409, str(exc)) from exc
    except PowerStorageRefusal as exc:
        raise HTTPException(409, {'storage_reason': exc.reason, 'message': str(exc)}) from exc


@router.post("/printers/{printer_id}/plug/on", tags=["Smart Plug"])
def plug_power_on(printer_id: int, request: Request, current_user: dict = Depends(require_action("printers.plug", scope="write:printers")), db: Session = Depends(get_db)):
    """Turn on a printer's smart plug."""
    printer = _require_printer_org_access(printer_id, current_user, db, operate=True)
    require_hardware(db, printer_id)
    if printer.plug_type in ('homeassistant', 'mqtt'):
        # A frontend nonce is accepted, but these protocols cannot prove
        # command completion and retain legacy process-local behavior.
        return _power_receipt(smart_plug.power_on(printer_id), fenced=False)
    # Finish the request's read transaction before target-first admission.
    db.rollback()
    authority = _capture_authority(db, request, current_user, printer_id, 'manual_on')
    return _power_receipt(_manual_power(smart_plug.power_on, printer_id, authority))


def _manual_cut(printer_id, request, current_user, db, body, *, toggle):
    printer = _require_printer_org_access(printer_id, current_user, db, operate=True)
    require_hardware(db, printer_id)
    kind, host, entity = printer.plug_type, printer.plug_host, printer.plug_entity_id
    command = smart_plug.power_toggle if toggle else smart_plug.power_off
    db.rollback()
    confirmed = []
    if not (toggle and kind == 'mqtt'):
        _, busy, _ = plug_safety.busy_printers(db.connection(), kind, host, entity)
        db.rollback()
        if busy and (not toggle or smart_plug.get_power_state(printer_id) is True):
            if not body or body.get('confirm_power_cut') is not True:
                names = [p.name for p in busy if plug_safety.visible(current_user, p)]
                raise HTTPException(409, {'code': 'plug_busy', 'busy_printers': names,
                                          'hidden_count': len(busy) - len(names),
                                          'message': 'Turning off this plug will cut power to busy printers.'})
            if current_user.get('role') not in ('admin', 'operator'):
                raise HTTPException(403, 'Only operators and administrators can confirm a power cut.')
            confirmed = [p.name for p in busy]
    authority = None
    if kind not in ('homeassistant', 'mqtt'):
        authority = _capture_authority(db, request, current_user, printer_id,
                                       'manual_toggle' if toggle else 'manual_off')
    try:
        result = _manual_power(command, printer_id, authority) if authority else command(printer_id)
        receipt = _power_receipt(result, fenced=authority is not None)
    except HTTPException as exc:
        if not confirmed or exc.status_code not in (400, 409):
            raise
        detail = dict(exc.detail) if isinstance(exc.detail, dict) else {}
        reason = str(detail.get('message') or exc.detail).rstrip('. ')
        detail.update(code='plug_cut_refused', message=reason + '. To cut power now, do it at the plug or printer.')
        raise HTTPException(exc.status_code, detail) from exc
    if confirmed and not isinstance(result, smart_plug.ReplayedPower):
        log_audit(db, 'plug_power_cut_confirmed', 'printer', printer_id, {'busy_printers': confirmed})
        db.commit()
    return receipt


@router.post("/printers/{printer_id}/plug/off", tags=["Smart Plug"])
def plug_power_off(printer_id: int, request: Request, current_user: dict = Depends(require_action("printers.plug", scope="write:printers")), db: Session = Depends(get_db), body: dict | None = None):
    """Turn off a printer's smart plug."""
    return _manual_cut(printer_id, request, current_user, db, body, toggle=False)


@router.post("/printers/{printer_id}/plug/toggle", tags=["Smart Plug"])
def plug_power_toggle(printer_id: int, request: Request, current_user: dict = Depends(require_action("printers.plug", scope="write:printers")), db: Session = Depends(get_db), body: dict | None = None):
    """Toggle a printer's smart plug."""
    return _manual_cut(printer_id, request, current_user, db, body, toggle=True)


@router.get("/printers/{printer_id}/plug/energy", tags=["Smart Plug"])
def plug_energy(printer_id: int, current_user: dict = Depends(require_role("viewer", scope="read:printers")), db: Session = Depends(get_db)):
    """Get current energy data from smart plug."""
    _require_visible_plug_printer(printer_id, current_user, db)
    require_hardware(db, printer_id)
    data = smart_plug.get_energy(printer_id)
    if data is None:
        raise HTTPException(400, "No energy data available")
    return data


@router.get("/printers/{printer_id}/plug/mqtt-energy", tags=["Smart Plug"])
def plug_mqtt_energy(printer_id: int, current_user: dict = Depends(require_role("viewer", scope="read:printers")),
                     db: Session = Depends(get_db)):
    """Show whether an MQTT energy topic is set and return the latest reading from the last 10 minutes."""
    _require_visible_plug_printer(printer_id, current_user, db)
    require_hardware(db, printer_id)
    report = mqtt_energy.meter_report(db, printer_id)
    return {"topic_set": report is not None, "reading": mqtt_energy.reading(report)}


async def _plug_test_body(request: Request):
    # Keep validation errors independent of the input, including malformed tokens.
    try:
        data = await request.json() if await request.body() else {}
    except ValueError:
        raise HTTPException(422, "Invalid plug settings") from None
    if not isinstance(data, dict) or any(
        key not in ("type", "host", "entity_id", "auth_token")
        or (value is not None and not isinstance(value, str)) for key, value in data.items()
    ):
        raise HTTPException(422, "Invalid plug settings")
    return data


def _plug_test_result(state=None, reason=None):
    return {"ok": reason is None, "power_state": None if state is None else ("on" if state else "off"),
            "reason": reason}


def _same_home_assistant_host(host, saved_host):
    from core.webhook_utils import normalize_device_url
    try:
        _, url = _parse_plug_host("homeassistant", saved_host)
        return normalize_device_url(url).rstrip("/") == host.rstrip("/")
    except (_InvalidPlugAddress, ValueError):
        return False


@router.post("/printers/{printer_id}/plug/test", tags=["Smart Plug"])
def test_plug(printer_id: int, current_user: dict = Depends(require_action("printers.edit", scope="write:printers")),
              db: Session = Depends(get_db), data: dict = Depends(_plug_test_body)):
    """Read the proposed connection without storing settings or power observations."""
    from core.webhook_utils import DeviceHostUnresolved

    printer = _require_printer_org_access(printer_id, current_user, db, operate=False)
    require_hardware(db, printer_id)
    saved_type, saved_host, saved_entity = printer.plug_type, printer.plug_host, printer.plug_entity_id
    kind = data.get("type", saved_type)
    host = data.get("host", saved_host)
    entity = data.get("entity_id", saved_entity)
    if kind == "mqtt":
        if not entity or not entity.strip():
            return _plug_test_result(reason="invalid")
        same = (kind, entity) == (saved_type, saved_entity)
        return _plug_test_result(printer.plug_power_state if same else None, "not_supported")
    if kind not in PLUG_TYPES or not host:
        return _plug_test_result(reason="invalid")
    if kind == "homeassistant" and not re.fullmatch(r"[a-zA-Z0-9_]+\.[a-zA-Z0-9_]+", entity or ""):
        return _plug_test_result(reason="invalid")
    saved_token = printer.plug_auth_token
    db.rollback()
    try:
        host = _checked_plug_host(kind, host)
    except _InvalidPlugAddress:
        return _plug_test_result(reason="invalid")
    except HTTPException as exc:
        return _plug_test_result(reason="unreachable" if isinstance(exc.__cause__, DeviceHostUnresolved) else "blocked")

    token = data.get("auth_token")
    if kind == "homeassistant":
        if "auth_token" not in data and kind == saved_type and _same_home_assistant_host(host, saved_host):
            token = smart_plug._plug_token(saved_token)
        if not token:
            return _plug_test_result(reason="refused")
    return _plug_test_result(*smart_plug.check_power_state({
        "type": kind, "host": host, "entity_id": entity, "auth_token": token,
    }))


@router.get("/printers/{printer_id}/plug/state", tags=["Smart Plug"])
def plug_state(printer_id: int, include_status: bool = False, current_user: dict = Depends(require_role("viewer", scope="read:printers")), db: Session = Depends(get_db)):
    """Query current power state from smart plug."""
    printer = _require_visible_plug_printer(printer_id, current_user, db)
    require_hardware(db, printer_id)
    kind, host, entity = printer.plug_type, printer.plug_host, printer.plug_entity_id
    db.rollback()
    state = smart_plug.get_power_state(printer_id)
    if include_status:
        return {'power_state': state, **plug_safety.status(db, printer_id, kind, host, entity, state, current_user)}
    if state is None:
        raise HTTPException(400, "No smart plug configured or plug unreachable")
    return {"power_state": state}


@router.get("/settings/energy-rate", tags=["Smart Plug"])
async def get_energy_rate(current_user: dict = Depends(require_role("viewer", scope="read:printers")), db: Session = Depends(get_db)):
    """Get energy cost per kWh."""
    result = db.execute(text("SELECT value FROM system_config WHERE key = 'energy_cost_per_kwh'")).fetchone()
    try:
        rate = float(result[0]) if result else 0.12
    except (TypeError, ValueError):
        raise HTTPException(409, "Stored energy rate is invalid") from None
    if not math.isfinite(rate) or rate < 0:
        raise HTTPException(409, "Stored energy rate is invalid")
    return {"energy_cost_per_kwh": rate}


@router.put("/settings/energy-rate", tags=["Smart Plug"])
async def set_energy_rate(request: Request, current_user: dict = Depends(require_action("settings.edit", scope="admin")), db: Session = Depends(get_db)):
    """Set energy cost per kWh."""
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(422, "Expected an energy rate object")
    rate = data.get("energy_cost_per_kwh", 0.12)
    if type(rate) not in (int, float):
        raise HTTPException(422, "Energy rate must be a finite nonnegative number")
    try:
        valid_rate = math.isfinite(rate) and rate >= 0
    except OverflowError:
        valid_rate = False
    if not valid_rate:
        raise HTTPException(422, "Energy rate must be a finite nonnegative number")
    db.execute(text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
        f"{sql.upsert_prefix()} system_config (key, value) VALUES ('energy_cost_per_kwh', :rate)"
        f"{sql.on_conflict_suffix('key', ['value'])}"
    ), {"rate": str(rate)})
    db.commit()
    return {"energy_cost_per_kwh": rate}


@router.get("/settings/energy-tariff", tags=["Smart Plug"])
async def get_energy_tariff(current_user: dict = Depends(require_role("viewer", scope="read:printers")),
                            db: Session = Depends(get_db)):
    from core.energy_settings import EMPTY, histories
    from core.energy_tariff import weekly_average
    from core.farm_time import farm_zone_source
    from modules.models_library.services import saved_pricing_config

    tariffs, intensities = histories(db)
    current = tariffs[-1] if tariffs else EMPTY
    zone, source = farm_zone_source(db)
    plug = await get_energy_rate(current_user, db)
    pricing, _ = saved_pricing_config(db)
    return {day: current[day] for day in EMPTY} | {
        "g_co2e_per_kwh": intensities[-1]["g_co2e_per_kwh"] if intensities else None,
        "zone": zone, "zone_source": source,
        "has_carbon_history": any(row["g_co2e_per_kwh"] is not None for row in intensities),
        "weekly_average": {"energy_cost_per_kwh": weekly_average(current, plug["energy_cost_per_kwh"]),
                           "electricity_rate": weekly_average(current, pricing.get("electricity_rate", 0.12))}}


@router.put("/settings/energy-tariff", tags=["Smart Plug"])
async def set_energy_tariff(request: Request, current_user: dict = Depends(require_action("settings.edit", scope="admin")),
                            db: Session = Depends(get_db)):
    from core.energy_settings import save_settings
    if current_user.get("role") != "admin":
        raise HTTPException(403, "Only administrators can change electricity prices and carbon settings.")
    try:
        save_settings(db, await request.json())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    db.flush()
    result = await get_energy_tariff(current_user, db)
    db.commit()
    return result


@router.get("/printers/{printer_id}/plug/blockers", tags=["Smart Plug"])
def list_power_blockers(printer_id: int, current_user: dict = Depends(require_role("viewer", scope="read:printers")),
                        db: Session = Depends(get_db)):
    printer = _require_printer_org_access(printer_id, current_user, db)
    return power_blockers.list_blockers(db, printer, current_user)


@router.get("/printers/{printer_id}/plug/blockers/{operation}/plug-state", tags=["Smart Plug"])
def read_blocked_plug(printer_id: int, operation: str,
                      current_user: dict = Depends(require_role("admin", scope="read:printers")),
                      db: Session = Depends(get_db)):
    printer = _require_printer_org_access(printer_id, current_user, db)
    return {"state": power_blockers.plug_state(db, printer, operation, current_user)}


class PowerConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: Literal["CHECKED"]
    revision: StrictInt


@router.post("/printers/{printer_id}/plug/blockers/{operation}/attest", tags=["Smart Plug"],
             dependencies=[Depends(require_action("printers.power_attest", scope="write:printers"))])
def attest_power_blocker(printer_id: int, operation: str, body: PowerConfirmation,
                         current_user: dict = Depends(require_role("admin", scope="write:printers")),
                         db: Session = Depends(get_db)):
    _require_printer_org_access(printer_id, current_user, db, operate=False)
    return power_blockers.attest(db, printer_id, operation, current_user, body.revision)
