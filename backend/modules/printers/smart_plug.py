"""
Smart Plug Controller for O.D.I.N.
Supports: Tasmota (HTTP), Home Assistant (REST API), Generic MQTT
Each printer can optionally have a smart plug configured for:
- Auto power-on before print
- Auto power-off after print (with cooldown delay)
- Energy consumption tracking
- Manual on/off control
"""

import hashlib
import json
import math
import logging
import threading
import time
from datetime import datetime, timezone
from typing import NamedTuple, Optional, Dict, Any, Tuple, Union
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from sqlalchemy import text

# Resolved at use time: never a stale engine bound at import.
from core.db import live_engine as engine, concrete_engine
import core.crypto as crypto
from modules.printers import plug_http_protocol, plug_safety

log = logging.getLogger("smart_plug")


# ---- HTTP helper (no requests dependency — use urllib) ----

def _http_request(url: str, method: str = "GET", headers: dict = None,
                  data: str = None, timeout: int = 5) -> Tuple[int, str]:
    return plug_http_protocol.http_request(url, method, headers, data, timeout)


def tasmota_power(host: str, action: str = "TOGGLE", *, request=None) -> Optional[bool]:
    return plug_http_protocol.tasmota_power(host, action, request=request or _http_request)


def tasmota_energy(host: str, *, require_total=False) -> Optional[Dict]:
    """
    Get energy data from Tasmota plug with energy monitoring.
    Include the reset marker only when supplied by the meter.
    """
    url = f"http://{host}/cm?cmnd=Status%208"
    status, body = _http_request(url)
    if status == 200:
        try:
            data = json.loads(body)
            energy = data.get("StatusSNS", {}).get("ENERGY", {})
            # Preserve the live API's zero fallback, never use it as a counter.
            if require_total and "Total" not in energy:
                return None
            reading = {
                "total_kwh": energy.get("Total", 0),
                "power_w": energy.get("Power", 0),
                "voltage": energy.get("Voltage", 0),
                "current": energy.get("Current", 0),
            }
            if isinstance(energy.get("TotalStartTime"), str) and energy["TotalStartTime"]:
                reading["meter_epoch"] = energy["TotalStartTime"]
            return reading
        except (ValueError, KeyError, TypeError, AttributeError):
            log.debug("Failed to parse Tasmota energy response")
    return None


# ---- Home Assistant ----

def ha_switch(ha_url: str, entity_id: str, token: str, action: str = "toggle") -> Optional[bool]:
    return plug_http_protocol.ha_switch(ha_url, entity_id, token, action,
                                       request=_http_request, readback=ha_get_state)


def ha_get_state(ha_url: str, entity_id: str, token: str, *, request=None) -> Optional[bool]:
    return plug_http_protocol.ha_get_state(ha_url, entity_id, token, request=request or _http_request)


# ---- Generic MQTT (via O.D.I.N.'s MQTT republish connection) ----

@dataclass(frozen=True)
class MqttPowerReceipt:
    status: str
    power_state: None = None


def mqtt_power(topic: str, action: str = "TOGGLE", *, before_publish=None) -> MqttPowerReceipt:
    """Broker command receipt without inventing a physical power observation."""
    from modules.notifications.mqtt_republish import publish_power_command
    if before_publish is not None:
        return MqttPowerReceipt(publish_power_command(topic, action, before_publish=before_publish))
    return MqttPowerReceipt(publish_power_command(topic, action))


# ---- Unified Interface ----

def _plug_token(value):
    if value:
        try:
            return crypto.decrypt(value)
        except Exception:
            pass  # Pre-encryption data.
    return value


def get_plug_config(printer_id: int, *, include_storage_identity=False) -> Optional[Dict]:
    """Get smart plug config for a printer."""
    with engine.connect() as conn:
        row = conn.execute(
            text("""SELECT plug_type, plug_host, plug_entity_id, plug_auth_token,
                      plug_auto_on, plug_auto_off, plug_cooldown_minutes, plug_power_state, plug_energy_source
               FROM printers WHERE id = :pid"""),
            {"pid": printer_id}
        ).fetchone()

    if not row or not row[0]:
        return None

    config = {
        "type": row[0],
        "host": row[1],
        "entity_id": row[2],
        "auth_token": _plug_token(row[3]),
        "auto_on": bool(row[4]),
        "auto_off": bool(row[5]),
        "cooldown_minutes": row[6] if row[6] is not None else 5,
        "power_state": row[7],
    }
    if config["type"] == "mqtt":
        config.update(printer_id=printer_id, energy_source=row[8])
    if include_storage_identity:
        config['_stored_auth_token'] = row[3]
    return config


@dataclass(frozen=True)
class ReplayedPower:
    """A previous Tasmota result. No command was sent for this request."""
    power_state: bool


def _explicit_power(printer_id, purpose, authority):
    # A bare printer ID is neither manual authority nor a physical observation.
    from modules.printers.power_authority import ManualPowerAuthority
    if type(authority) is not ManualPowerAuthority:
        return None
    config = get_plug_config(printer_id)
    if config and config['type'] in ('homeassistant', 'mqtt'):
        # These protocols cannot prove command completion. Preserve the legacy
        # process-local commands without claiming cross-process fencing.
        return {'manual_on': power_on, 'manual_off': power_off,
                'manual_toggle': power_toggle}[purpose](printer_id)
    from modules.printers.power_fence import run
    import sys
    return run(sys.modules[__name__], printer_id, purpose, authority=authority)


def power_on(printer_id: int, expected_config=None, *, authority=None) -> Optional[Union[bool, MqttPowerReceipt, ReplayedPower]]:
    """Turn on a printer's smart plug."""
    # Low-level legacy helper retained for existing dispatch/protocol callers.
    # Tasmota manual routes supply selected-request authority and automatic
    # callbacks use power_fence. HA/MQTT retain the legacy protocol path.
    if authority is not None:
        return _explicit_power(printer_id, 'manual_on', authority)
    config = get_plug_config(printer_id)
    if not config:
        return None
    if expected_config is not None and (_plug_identity(config) != expected_config or not config["auto_on"]):
        return None
    
    result = None
    if config["type"] == "tasmota":
        result = tasmota_power(config["host"], "ON")
    elif config["type"] == "homeassistant":
        result = ha_switch(config["host"], config["entity_id"], config["auth_token"], "turn_on")
    elif config["type"] == "mqtt":
        result = mqtt_power(config["entity_id"], "ON")
    
    if type(result) is bool:
        _update_power_state(printer_id, result, config)
    
    return result


def power_off(printer_id: int, expected_config=None, *, authority=None, scheduled=None) -> Optional[Union[bool, MqttPowerReceipt, ReplayedPower]]:
    """Turn off a printer's smart plug."""
    # Low-level legacy helper retained for existing dispatch/protocol callers.
    # Tasmota manual routes supply selected-request authority and automatic
    # callbacks use power_fence. HA/MQTT retain the legacy protocol path.
    if authority is not None:
        return _explicit_power(printer_id, 'manual_off', authority)
    config = get_plug_config(printer_id)
    if not config:
        return None
    
    if expected_config is not None and (_plug_identity(config) != expected_config or not config["auto_off"]):
        return None

    def allowed():
        return plug_safety.allow_cooldown(concrete_engine(engine), printer_id, config, scheduled)

    if scheduled is not None and not allowed():
        return None
    result = None
    if config["type"] == "tasmota":
        result = tasmota_power(config["host"], "OFF")
    elif config["type"] == "homeassistant":
        result = ha_switch(config["host"], config["entity_id"], config["auth_token"], "turn_off")
    elif config["type"] == "mqtt":
        if scheduled is not None:
            result = mqtt_power(config["entity_id"], "OFF", before_publish=allowed)
        else:
            result = mqtt_power(config["entity_id"], "OFF")

    if type(result) is bool:
        _update_power_state(printer_id, result, config)

    return result


def power_toggle(printer_id: int, *, authority=None) -> Optional[Union[bool, MqttPowerReceipt, ReplayedPower]]:
    """Toggle a printer's smart plug."""
    # Low-level legacy helper retained for existing dispatch/protocol callers.
    # Tasmota manual routes supply selected-request authority and automatic
    # callbacks use power_fence. HA/MQTT retain the legacy protocol path.
    if authority is not None:
        return _explicit_power(printer_id, 'manual_toggle', authority)
    config = get_plug_config(printer_id)
    if not config:
        return None
    
    result = None
    if config["type"] == "tasmota":
        result = tasmota_power(config["host"], "TOGGLE")
    elif config["type"] == "homeassistant":
        result = ha_switch(config["host"], config["entity_id"], config["auth_token"], "toggle")
    elif config["type"] == "mqtt":
        result = mqtt_power(config["entity_id"], "TOGGLE")
    
    if type(result) is bool:
        _update_power_state(printer_id, result, config)
    
    return result


def _energy_entity(config):
    return config["entity_id"].replace("switch.", "sensor.") + "_energy"


def get_energy(printer_id: int, *, config=None) -> Optional[Dict]:
    """The public reading excludes the internal meter reset marker."""
    if config is None:
        config = get_plug_config(printer_id)
    elif config.get("type") == "mqtt":
        config = dict(config, printer_id=printer_id)
    reading = _read_energy(config)
    if reading is not None:
        reading.pop("meter_epoch", None)
    return reading


def _read_energy(config, *, require_total=False):
    if not config:
        return None
    
    if config["type"] == "tasmota":
        return tasmota_energy(config["host"], require_total=require_total)
    
    if config["type"] == "mqtt":
        from modules.printers.mqtt_energy import meter_report, reading
        if not config.get("energy_source"):
            return None
        with engine.connect() as conn:
            row = meter_report(conn, config["printer_id"])
        if row and row.plug_energy_source == config["energy_source"]:
            return reading(row, include_epoch=True)
        return None

    # HA energy tracking via sensor entity
    if config["type"] == "homeassistant":
        # Try to read energy sensor — entity_id might be switch.printer_plug
        # Energy sensor is usually sensor.printer_plug_energy
        energy_entity = _energy_entity(config)
        # Need the raw state value (a number), not ha_get_state which returns bool
        url = f"{config['host'].rstrip('/')}/api/states/{energy_entity}"
        headers = {"Authorization": f"Bearer {config['auth_token']}"}
        status_code, body = _http_request(url, headers=headers)
        if status_code == 200:
            try:
                data = json.loads(body)
                if isinstance(data["state"], bool):
                    return None
                return {"total_kwh": float(data["state"]), "power_w": 0, "voltage": 0, "current": 0}
            except (KeyError, ValueError, TypeError):
                pass
    
    return None


def _read_power_state(config, **kwargs) -> Optional[bool]:
    if config["type"] == "tasmota":
        return tasmota_power(config["host"], "", **kwargs)  # Empty = status query
    if config["type"] == "homeassistant":
        return ha_get_state(config["host"], config["entity_id"], config["auth_token"], **kwargs)
    return None


def check_power_state(config):
    """Read without updating the cache. Only a fixed reason can leave this boundary."""
    reason = "bad_response"

    def diagnostic_request(url, **kwargs):
        nonlocal reason
        status, body = _http_request(url, **kwargs)
        if status in (401, 403):
            reason = "refused"
        elif status == 0:
            if body in ("Destination blocked by local policy", "Destination policy could not be verified"):
                reason = "blocked"
            elif body != "HTTP response exceeds limit":
                reason = "unreachable"
        return status, body

    state = _read_power_state(config, request=diagnostic_request)
    return state, reason if state is None else None


def get_power_state(printer_id: int) -> Optional[bool]:
    """Query current power state from smart plug."""
    config = get_plug_config(printer_id)
    if not config:
        return None

    result = _read_power_state(config)
    if type(result) is bool:
        _update_power_state(printer_id, result, config)
    
    return result


def _update_power_state(printer_id: int, state: bool, config):
    """Update cached power state in database."""
    try:
        with engine.begin() as conn:
            # A response from a previous destination cannot describe the new plug.
            conn.execute(text("""
                UPDATE printers SET plug_power_state=:state
                WHERE id=:pid AND plug_type=:kind AND plug_host=:host
                  AND (plug_type='tasmota' OR plug_entity_id=:entity)
            """), {"state": state, "pid": printer_id, "kind": config["type"],
                   "host": config["host"], "entity": config["entity_id"]})
    except Exception as e:
        log.error("Failed to update plug power state")


# ---- Lifecycle Hooks ----

_cooldown_timers = {}  # Process-local; not a durable or cross-worker scheduler.
_power_locks = {}
_power_locks_guard = threading.Lock()


def _printer_power_lock(printer_id):
    with _power_locks_guard:
        return _power_locks.setdefault(printer_id, threading.RLock())


def _plug_identity(config):
    return tuple(config.get(key) for key in ("type", "host", "entity_id", "auth_token"))


@dataclass(frozen=True)
class PowerPreparation:
    accepted: bool
    required: bool
    identity: Optional[tuple] = field(default=None, repr=False)
    error: Optional[str] = None
    connection: object = field(default=None, repr=False)


def prepare_dispatch_power(printer_id: int) -> PowerPreparation:
    """Cancel pending shutdown and request guarded ON, not printer readiness.

    Caller must already authorize the job and must independently verify fresh
    printer readiness and revalidate authority/configuration before uploading.
    """
    with _printer_power_lock(printer_id):
        timer = _cooldown_timers.pop(printer_id, None)
        if timer is not None:
            timer.cancel()
        try:
            config = get_plug_config(printer_id)
            if not config or not config["auto_on"]:
                return PowerPreparation(accepted=True, required=False)
            identity = _plug_identity(config)
            result = power_on(printer_id, expected_config=identity)
            current = get_plug_config(printer_id)
            if not current or not current["auto_on"] or _plug_identity(current) != identity:
                return PowerPreparation(False, True, error="Plug configuration changed; check before retrying")
            if result is True or isinstance(result, MqttPowerReceipt) and result.status == "accepted":
                return PowerPreparation(True, True, identity=identity)
            return PowerPreparation(False, True, error="Power-on was not confirmed; check plug state before retrying")
        except Exception:
            log.warning("Dispatch power preparation could not be confirmed")
            return PowerPreparation(False, True, error="Power-on was not confirmed; check plug state before retrying")


def _conditional_power_observation(printer_id, state, config, *, enable_flag="auto_on"):
    """Persist a measured boolean only against the exact stored plug identity."""
    if type(state) is not bool or '_stored_auth_token' not in config:
        return False
    try:
        with engine.begin() as conn:
            flag_clause = (" AND plug_auto_on=:enabled" if enable_flag == 'auto_on' else
                           " AND plug_auto_off=:enabled" if enable_flag == 'auto_off' else "")
            result = conn.execute(text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe: internal constant SQL fragments only; all values bound
                f"""
                UPDATE printers SET plug_power_state=:state
                WHERE id=:pid {flag_clause}
                AND (plug_type=CAST(:kind AS VARCHAR) OR (plug_type IS NULL AND CAST(:kind AS VARCHAR) IS NULL))
                AND (plug_host=CAST(:host AS VARCHAR) OR (plug_host IS NULL AND CAST(:host AS VARCHAR) IS NULL))
                AND (plug_entity_id=CAST(:entity AS VARCHAR) OR (plug_entity_id IS NULL AND CAST(:entity AS VARCHAR) IS NULL))
                AND (plug_auth_token=CAST(:token AS VARCHAR) OR (plug_auth_token IS NULL AND CAST(:token AS VARCHAR) IS NULL))
            """), {'pid': printer_id, 'state': state, 'enabled': True,
                   'kind': config['type'], 'host': config['host'],
                   'entity': config['entity_id'], 'token': config['_stored_auth_token']})
            return result.rowcount == 1
    except Exception:
        log.warning('Power observation could not be stored')
        return False


def prepare_bounded_dispatch_power(printer_id, deadline):
    """Own the pending-off lock through one bounded command and cleanup.

    Database reads/writes have their engine's timeout, not a hard process
    bound. Caller must perform final authority/configuration/readiness checks.
    """
    import math
    from modules.printers.plug_power_acquisition import bounded_power_on
    failure = PowerPreparation(False, True, error='Power-on was not confirmed; check plug state before retrying')
    lock = None
    acquired = False
    try:
        if isinstance(deadline, bool) or not isinstance(deadline, (int, float)):
            return failure
        deadline = float(deadline)
        remaining = deadline - time.monotonic()
        if not math.isfinite(deadline) or not 0 < remaining <= threading.TIMEOUT_MAX:
            return failure
        lock = _printer_power_lock(printer_id)
        acquired = lock.acquire(timeout=remaining)
        if not acquired:
            return failure
        timer = _cooldown_timers.pop(printer_id, None)
        if timer is not None:
            timer.cancel()
        config = get_plug_config(printer_id, include_storage_identity=True)
        if time.monotonic() >= deadline:
            return failure
        if not config or not config['auto_on']:
            return PowerPreparation(True, False)
        identity = _plug_identity(config)
        connection = None
        if config['type'] == 'mqtt':
            from modules.notifications.mqtt_republish import get_power_connection_snapshot
            connection = get_power_connection_snapshot()
            if connection is None:
                return failure
        from core import license_lock
        if license_lock.printer_refusal(concrete_engine(engine), printer_id) is not None:
            # Rechecked right before the plug command: a selection change after the
            # dispatch entry check must not power on a newly locked printer.
            return PowerPreparation(False, True, error='This printer is not in the active license selection; no command was sent')
        attempt = bounded_power_on(config, deadline, connection)
        current = get_plug_config(printer_id, include_storage_identity=True)
        if (not current or not current['auto_on'] or _plug_identity(current) != identity
                or current['_stored_auth_token'] != config['_stored_auth_token']):
            return PowerPreparation(False, True, error='Plug configuration changed; check before retrying')
        if config['type'] == 'mqtt' and get_power_connection_snapshot() != connection:
            return PowerPreparation(False, True, error='Broker configuration changed; check before retrying')
        if time.monotonic() >= deadline or attempt.status != 'accepted':
            return failure
        if type(attempt.power_state) is bool:
            if attempt.power_state is not True or not _conditional_power_observation(printer_id, attempt.power_state, config):
                return failure
        elif attempt.power_state is not None or config['type'] != 'mqtt':
            return failure
        if time.monotonic() >= deadline:
            return failure
        return PowerPreparation(True, True, identity=identity, connection=connection)
    except Exception:
        log.warning('Bounded dispatch power preparation could not be confirmed')
        return failure
    finally:
        if acquired:
            lock.release()


def _auto_off_safe(printer_id):
    """Refuse unknown/stale telemetry or an active persisted print."""
    from core import pending_print_ends
    if pending_print_ends.start_pending(printer_id):
        return False
    with engine.connect() as conn:
        row = conn.execute(text("SELECT gcode_state,last_seen FROM printers WHERE id=:pid"), {"pid": printer_id}).fetchone()
        if not row or row[0] not in ("IDLE", "FINISH") or not row[1]:
            return False
        stamp = row[1] if isinstance(row[1], datetime) else datetime.fromisoformat(row[1].replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        from modules.printers.power_fence import _db_now
        age = (_db_now(conn) - stamp).total_seconds()
        if not 0 <= age <= 90:
            return False
        active = conn.execute(text("SELECT 1 FROM print_jobs WHERE printer_id=:pid AND status='running' LIMIT 1"), {"pid": printer_id}).first()
        queued = conn.execute(text("SELECT 1 FROM jobs WHERE printer_id=:pid AND status IN ('printing','paused') LIMIT 1"), {"pid": printer_id}).first()
        claimed = conn.execute(text("SELECT 1 FROM printer_dispatch_claims WHERE printer_id=:pid LIMIT 1"), {"pid": printer_id}).first()
        return (active is None and queued is None and claimed is None
                and not pending_print_ends.start_pending(printer_id))


# HA/MQTT cannot prove remote completion. These callbacks deliberately retain
# origin/main process-local locking and command behavior, without durable fences.
def _unfenced_on_print_start(printer_id: int, *, print_job_id=None):
    """Cancel pending off for every start; auto-on remains an observed-start hook."""
    with _printer_power_lock(printer_id):
        timer = _cooldown_timers.pop(printer_id, None)
        if timer is not None:
            timer.cancel()
        if print_job_id is not None:
            from core.auth import SECRET_KEY
            from core.dispatch_observations import bind_generic_observation
            key=SECRET_KEY.encode() if isinstance(SECRET_KEY,str) else None
            outcome=bind_generic_observation(engine,printer_id=printer_id,print_job_id=print_job_id,key=key)
            if outcome!='no_claim':
                return
        config = get_plug_config(printer_id)
        if config and config["auto_on"]:
            # A retained dispatch attempt already owns power preparation. Never
            # replay ON from telemetry, including uncertain/crashed attempts.
            # Exact observation binding is a separate durable receipt contract.
            with engine.connect() as conn:
                claimed = conn.execute(text(
                    "SELECT 1 FROM printer_dispatch_claims WHERE printer_id=:pid LIMIT 1"
                ), {"pid": printer_id}).first()
            if claimed is not None:
                return
            from core import license_lock
            if license_lock.printer_refusal(concrete_engine(engine), printer_id) is not None:
                return  # never auto-on a printer outside the license selection
            power_on(printer_id)


def _unfenced_on_print_complete(printer_id: int, *, print_job_id=None):
    """Schedule an identity-guarded off; cancellation cannot undo sent commands."""
    with _printer_power_lock(printer_id):
        previous = _cooldown_timers.pop(printer_id, None)
        if previous is not None:
            previous.cancel()
        config = get_plug_config(printer_id)
        if not config or not config["auto_off"]:
            return
        minutes = config["cooldown_minutes"]
        if type(minutes) is not int or not 0 <= minutes <= 1440:
            log.warning("Automatic power-off skipped: invalid cooldown")
            return
        identity = _plug_identity(config)
        scheduled = plug_safety.dispatch_counts(concrete_engine(engine))

        def delayed_off():
            with _printer_power_lock(printer_id):
                if _cooldown_timers.get(printer_id) is not timer:
                    return
                try:
                    current = get_plug_config(printer_id)
                    from core import license_lock
                    if (current and current["auto_off"] and _plug_identity(current) == identity
                            and license_lock.completion_allowed(concrete_engine(engine), printer_id, print_job_id, 'cooldown_off')):
                        if _auto_off_safe(printer_id):
                            power_off(printer_id, expected_config=identity, scheduled=scheduled)
                        else:
                            # The existing telemetry gate can also catch a busy printer.
                            plug_safety.allow_cooldown(concrete_engine(engine), printer_id, current, scheduled)
                except Exception:
                    log.warning("Automatic power-off could not be completed")
                finally:
                    if _cooldown_timers.get(printer_id) is timer:
                        del _cooldown_timers[printer_id]

        timer = threading.Timer(minutes * 60, delayed_off)
        timer.daemon = True
        _cooldown_timers[printer_id] = timer
        try:
            timer.start()
        except Exception:
            if _cooldown_timers.get(printer_id) is timer:
                del _cooldown_timers[printer_id]
            timer.cancel()
            log.warning("Automatic power-off timer could not start")


def on_print_start(printer_id: int, *, print_job_id=None):
    """Route legacy protocols separately from target-first Tasmota admission."""
    config = get_plug_config(printer_id)
    if config and config["type"] in ("homeassistant", "mqtt"):
        return _unfenced_on_print_start(printer_id, print_job_id=print_job_id)
    # Cancel first under the local lock; target acquisition never nests inside it.
    with _printer_power_lock(printer_id):
        timer = _cooldown_timers.pop(printer_id, None)
        if timer is not None:
            timer.cancel()
    if type(print_job_id) is not int or print_job_id <= 0:
        return
    from core.auth import SECRET_KEY
    from core.dispatch_observations import bind_generic_observation
    key = SECRET_KEY.encode() if isinstance(SECRET_KEY, str) else SECRET_KEY
    if bind_generic_observation(engine, printer_id=printer_id, print_job_id=print_job_id, key=key) != 'no_claim':
        return
    from modules.printers.power_fence import run
    import sys
    run(sys.modules[__name__], printer_id, 'observed_on', physical_id=print_job_id)


def on_print_complete(printer_id: int, *, print_job_id=None):
    """Keep legacy timers; Tasmota OFF requires physical observation authority."""
    config = get_plug_config(printer_id)
    if config and config["type"] in ("homeassistant", "mqtt"):
        return _unfenced_on_print_complete(printer_id, print_job_id=print_job_id)
    # For Tasmota, bare IDs schedule inert metadata and never authorize OFF.
    from modules.printers.power_fence import run, _snapshot
    import sys
    module = sys.modules[__name__]
    # No target acquisition while scheduling under the process lock.
    scheduled = None
    try:
        scheduled = plug_safety.dispatch_counts(concrete_engine(engine)) if print_job_id is not None and config else None
        expected = _snapshot(module, printer_id, 'cooldown_off', print_job_id, admission=False) if print_job_id is not None else None
    except Exception:
        expected = None
    with _printer_power_lock(printer_id):
        previous = _cooldown_timers.pop(printer_id, None)
        if previous is not None:
            previous.cancel()
        # This is scheduling metadata only; the fenced callback refreshes
        # the complete configuration and authority before any command.
        if not config or not config['auto_off']:
            return
        minutes = config['cooldown_minutes']
        if type(minutes) is not int or not 0 <= minutes <= 1440:
            log.warning('Automatic power-off skipped: invalid cooldown')
            return
        def delayed_off():
            try:
                if _cooldown_timers.get(printer_id) is not timer or scheduled is None or expected is None:
                    return
                current = get_plug_config(printer_id)
                if (current and current['auto_off'] and _plug_identity(current) == _plug_identity(config)
                        and plug_safety.allow_cooldown(concrete_engine(engine), printer_id, current, scheduled)):
                    run(module, printer_id, 'cooldown_off', physical_id=print_job_id,
                        expected=expected, timer=timer, scheduled=scheduled)
            except Exception:
                log.warning('Automatic power-off could not be completed')
            finally:
                with _printer_power_lock(printer_id):
                    if _cooldown_timers.get(printer_id) is timer:
                        del _cooldown_timers[printer_id]
        timer = threading.Timer(minutes * 60, delayed_off)
        timer.daemon = True
        _cooldown_timers[printer_id] = timer
    # An immediate timer must also enter target-first, outside the local lock.
    try:
        timer.start()
    except Exception:
        with _printer_power_lock(printer_id):
            if _cooldown_timers.get(printer_id) is timer:
                del _cooldown_timers[printer_id]
        timer.cancel()
        log.warning('Automatic power-off timer could not start')


# Per-print energy: only the terminal event reads the end counter. Archive
# retries and duplicate events share the first worker's stored reading.
_ENERGY_APPLY_ATTEMPTS = 10
_ENERGY_APPLY_INTERVAL = 1.0
_LATEST_PRINT = "SELECT id FROM print_jobs WHERE printer_id=:pid ORDER BY started_at DESC, id DESC LIMIT 1"


def _meter_fingerprint(config, *, connection=None):
    try:
        kind = config["type"]
        if kind == "mqtt":
            source = config.get("energy_source")
            if not source:
                return None
            if connection is None:
                with engine.connect() as conn:
                    broker = plug_safety._broker(conn, kind)
            else:
                broker = plug_safety._broker(connection, kind)
            if not broker:
                return None
            facts = [kind, *broker, source]
            return hashlib.sha256(json.dumps(facts, separators=(",", ":")).encode()).hexdigest()
        host = config["host"]
        if not host or kind not in ("tasmota", "homeassistant"):
            return None
        url = urlsplit("http://" + host if kind == "tasmota" else host)
        if (not url.hostname or url.scheme not in ("http", "https") or url.username is not None
                or (kind == "tasmota" and url.path not in ("", "/"))
                or url.query or url.fragment or url.port == 0):
            return None
        port = url.port or (443 if url.scheme == "https" else 80)
        channel = "Status 8" if kind == "tasmota" else _energy_entity(config)
        facts = [kind, url.scheme, url.hostname.lower(), port, channel]
        if kind == "homeassistant" and url.path.rstrip("/"):
            facts.append(url.path.rstrip("/"))
        return hashlib.sha256(json.dumps(facts, separators=(",", ":")).encode()).hexdigest()
    except (ValueError, TypeError, AttributeError):
        return None


class _EnergyReading(NamedTuple):
    print_job_id: int
    plug_fingerprint: str
    start_kwh: float
    meter_epoch: Optional[str]
    end_kwh: Optional[float]


def _energy_snapshot(printer_id):
    # A single config read also detects a pending row if the plug was removed.
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT p.plug_type, p.plug_host, p.plug_entity_id, p.plug_auth_token, p.plug_energy_source,
                   e.print_job_id, e.start_kwh, e.plug_fingerprint, e.meter_epoch, e.end_kwh
            FROM (SELECT :pid AS id) target
            LEFT JOIN printers p ON p.id=target.id
            LEFT JOIN plug_energy_open e ON e.printer_id=target.id
        """), {"pid": printer_id}).one()
    config = {"type": row.plug_type, "host": row.plug_host, "entity_id": row.plug_entity_id}
    if row.plug_type == "mqtt":
        config.update(printer_id=printer_id, energy_source=row.plug_energy_source)
    if row.plug_type == "homeassistant":
        config["auth_token"] = _plug_token(row.plug_auth_token)
    start = None
    if row.print_job_id is not None:
        start = _EnergyReading(row.print_job_id, row.plug_fingerprint, row.start_kwh, row.meter_epoch, row.end_kwh)
    return config, start


def _energy_counter(config):
    try:
        energy = _read_energy(config, require_total=True)
        value = energy.get("total_kwh") if energy else None
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0):
            return None
        return float(value), energy.get("meter_epoch")
    except Exception:
        return None


def _sweep_energy(conn):
    # Some abandoned attempts are closed without a known end time.
    recent = ("datetime(COALESCE(j.ended_at, plug_energy_open.started_at)) >= datetime('now', '-10 minutes')"
              if conn.dialect.name == "sqlite" else
              "COALESCE(j.ended_at, plug_energy_open.started_at) >= CURRENT_TIMESTAMP - INTERVAL '10 minutes'")
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- recent is one of two literals above; no other input
    conn.execute(text(f"""
        DELETE FROM plug_energy_open
        WHERE NOT EXISTS (SELECT 1 FROM printers WHERE id=plug_energy_open.printer_id)
           OR NOT EXISTS (SELECT 1 FROM print_jobs j WHERE j.id=plug_energy_open.print_job_id
                          AND j.printer_id=plug_energy_open.printer_id
                          AND (j.status='running' OR {recent}))
    """))


def sweep_open_energy():
    try:
        with engine.begin() as conn:
            _sweep_energy(conn)
    except Exception:
        log.warning("Could not clear expired plug readings")


def _energy_licensed(printer_id, print_job_id):
    from core import license_lock
    return license_lock.completion_allowed(concrete_engine(engine), printer_id, print_job_id, 'energy')


def record_energy_start(printer_id: int, print_job_id: int) -> None:
    config, pending = _energy_snapshot(printer_id)
    if pending is None and config["type"] not in ("tasmota", "homeassistant") and not config.get("energy_source"):
        return
    fingerprint = _meter_fingerprint(config)
    reading = _energy_counter(config) if fingerprint and _energy_licensed(printer_id, print_job_id) else None
    with engine.begin() as conn:
        # Serialize starts for the printer, then lock the current job against
        # cancellation. Different jobs can have meter requests in flight at once.
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            lock = ""
        else:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('plug_energy_open'), :pid)"),
                         {"pid": printer_id})
            lock = " FOR UPDATE"
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- lock is one of two literals above; the printer id is bound
        current = conn.execute(text("""
            SELECT id FROM print_jobs WHERE printer_id=:pid AND status='running'
            ORDER BY started_at DESC, id DESC LIMIT 1
        """ + lock), {"pid": printer_id}).scalar_one_or_none()
        if current != print_job_id:
            return
        _sweep_energy(conn)
        # A duplicate start must never replace the first end claim.
        conn.execute(text("DELETE FROM plug_energy_open WHERE printer_id=:pid "
                          "AND (print_job_id<>:pj OR end_claimed_at IS NULL)"),
                     {"pid": printer_id, "pj": print_job_id})
        if reading is not None:
            conn.execute(text("""
                INSERT INTO plug_energy_open(printer_id, print_job_id, plug_fingerprint, meter_epoch, start_kwh)
                VALUES (:pid, :pj, :fingerprint, :epoch, :kwh) ON CONFLICT DO NOTHING
            """),
                {"pid": printer_id, "pj": print_job_id, "fingerprint": fingerprint,
                 "epoch": reading[1], "kwh": reading[0]})


def _discard_energy(printer_id, print_job_id):
    try:
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM plug_energy_open WHERE printer_id=:pid AND print_job_id=:pj"),
                         {"pid": printer_id, "pj": print_job_id})
    except Exception:
        log.warning("Could not discard the plug reading")


def _capture_energy_end(printer_id, print_job_id, config):
    # Reserve the only read before contacting the plug. Never hold a database
    # lock during HTTP or let another worker sample cooldown if this one dies.
    params = {"pid": printer_id, "pj": print_job_id}
    with engine.begin() as conn:
        recent = ("julianday(j.ended_at) BETWEEN julianday(CURRENT_TIMESTAMP, '-60 seconds') "
                  "AND julianday(CURRENT_TIMESTAMP, '+60 seconds')" if conn.dialect.name == "sqlite" else
                  "ABS(EXTRACT(EPOCH FROM (clock_timestamp() - j.ended_at))) <= 60")
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- recent is one of two literals above and _LATEST_PRINT is a module constant; ids are bound
        row = conn.execute(text(f"""
            UPDATE plug_energy_open SET end_claimed_at=CURRENT_TIMESTAMP
            WHERE printer_id=:pid AND print_job_id=:pj AND end_claimed_at IS NULL
              AND EXISTS (SELECT 1 FROM print_jobs j WHERE j.id=:pj AND j.printer_id=:pid
                          AND ({recent} OR (j.ended_at IS NULL AND j.status='running'
                                            AND j.id=({_LATEST_PRINT}))))
            RETURNING print_job_id, plug_fingerprint, start_kwh, meter_epoch, end_kwh
        """), params).one_or_none()
        if row is None:
            # A competing worker may already own the only end sample.
            conn.execute(text("DELETE FROM plug_energy_open WHERE printer_id=:pid AND print_job_id=:pj "
                              "AND end_claimed_at IS NULL"), params)
            return None
    start = _EnergyReading(*row)
    fingerprint = _meter_fingerprint(config)
    end = (_energy_counter(config) if fingerprint == start.plug_fingerprint
           and _energy_licensed(printer_id, print_job_id) else None)
    if (end is None or end[0] < start.start_kwh
            or (start.meter_epoch is not None and end[1] is not None and start.meter_epoch != end[1])):
        _discard_energy(printer_id, print_job_id)
        return None
    with engine.begin() as conn:
        saved = conn.execute(text("""
            UPDATE plug_energy_open SET end_kwh=:kwh
            WHERE printer_id=:pid AND print_job_id=:pj AND end_claimed_at IS NOT NULL AND end_kwh IS NULL
              AND plug_fingerprint=:fingerprint AND start_kwh=:start AND meter_epoch IS NOT DISTINCT FROM :epoch
        """), {**params, "kwh": end[0], "fingerprint": fingerprint,
               "start": start.start_kwh, "epoch": start.meter_epoch}).rowcount
    if saved != 1:
        _discard_energy(printer_id, print_job_id)
        return None
    return start._replace(end_kwh=end[0])


def record_energy_for_print(printer_id: int, print_job_id: int) -> Optional[float]:
    """Read once at the terminal event, even if the archive is not ready yet."""
    try:
        config, reading = _energy_snapshot(printer_id)
        if reading is None or reading.print_job_id != print_job_id:
            return None
        if reading.end_kwh is None:
            reading = _capture_energy_end(printer_id, print_job_id, config)
            if reading is None:
                return None
    except Exception:
        log.warning("Could not capture the final plug reading")
        return None
    consumed = round(reading.end_kwh - reading.start_kwh, 4)
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT value FROM system_config WHERE key = 'energy_cost_per_kwh'")).fetchone()
        rate = float(row[0]) if row else 0.12
        if not math.isfinite(rate) or rate < 0:
            rate = None
    except Exception:
        rate = None
    return _apply_energy(printer_id, print_job_id, reading, consumed, rate, _ENERGY_APPLY_ATTEMPTS)


def _apply_energy(printer_id, print_job_id, reading, consumed, rate, attempts):
    """Write once to the print's archive; retry while the archive row does not exist yet."""
    try:
        with engine.begin() as conn:
            exists = conn.execute(text("SELECT 1 FROM print_archives WHERE print_job_id = :pj LIMIT 1"),
                                  {"pj": print_job_id}).first()
            if exists is None and attempts > 1:
                applied = None
            else:
                claimed = conn.execute(text("""
                    DELETE FROM plug_energy_open WHERE printer_id=:pid AND print_job_id=:pj
                    RETURNING print_job_id, plug_fingerprint, start_kwh, meter_epoch, end_kwh
                """), {"pid": printer_id, "pj": print_job_id}).one_or_none()
                # Revalidate both counters used for the delta and reset check.
                if claimed != reading:
                    return None
                if exists is None:
                    log.warning("Plug energy measured but no print archive appeared to store it")
                    return None
                # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- adds only a literal lock clause; the printer id is bound
                current = conn.execute(text("""
                    SELECT plug_type AS type, plug_host AS host, plug_entity_id AS entity_id,
                           plug_energy_source AS energy_source
                    FROM printers WHERE id=:pid
                """ + (" FOR UPDATE" if conn.dialect.name == "postgresql" else "")),
                    {"pid": printer_id}).mappings().first()
                if current is None or _meter_fingerprint(current, connection=conn) != reading.plug_fingerprint:
                    return None
                from sqlalchemy.orm import Session
                from core.energy_settings import histories
                from core.energy_tariff import average_price
                from core.farm_time import farm_zone
                price = rate
                with Session(bind=conn) as db:
                    tariffs, _ = histories(db)
                    if tariffs and rate is not None:
                        span = db.execute(text("SELECT started_at, ended_at FROM print_jobs WHERE id=:id"),
                                          {"id": print_job_id}).first()
                        if span:
                            price = average_price(tariffs, farm_zone(db), *span, rate)
                cost = round(consumed * price, 4) if price is not None else None
                # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- _LATEST_PRINT is a module constant; every value is bound
                applied = conn.execute(text(
                    "UPDATE print_archives SET energy_kwh = :kwh, energy_cost = :cost "
                    "WHERE print_job_id = :pj AND energy_kwh IS NULL "
                    f"AND :pj=({_LATEST_PRINT})"),
                    {"kwh": consumed, "cost": cost, "pj": print_job_id, "pid": printer_id}).rowcount
                if applied:
                    conn.execute(text("UPDATE printers SET plug_energy_kwh = COALESCE(plug_energy_kwh, 0) + :kwh WHERE id = :pid"),
                                 {"kwh": consumed, "pid": printer_id})
    except Exception:
        log.warning("Failed to record plug energy")
        _discard_energy(printer_id, print_job_id)
        return None
    if applied is None:
        timer = threading.Timer(_ENERGY_APPLY_INTERVAL, _apply_energy,
                                (printer_id, print_job_id, reading, consumed, rate, attempts - 1))
        timer.daemon = True
        timer.start()
    return consumed if applied != 0 else None


def _in_background(function, *args):
    worker = threading.Thread(target=function, args=args, daemon=True)
    worker.start()
    return worker


# ---------------------------------------------------------------------------
# Event bus integration
# ---------------------------------------------------------------------------

def _on_job_started_event(event) -> None:
    """Handle job.started event — energy start reading, auto power-on if configured."""
    _on_energy_start_event(event)
    printer_id = event.data.get("printer_id")
    if printer_id is not None:
        try:
            on_print_start(printer_id, print_job_id=event.data.get("print_job_id"))
        except Exception as e:
            log.warning("Smart plug start hook failed")


_ENERGY_START_DELAY = 2.0


def _on_energy_start_event(event) -> None:
    """Keep the delayed start read off the monitor's event thread."""
    printer_id = event.data.get("printer_id")
    print_job_id = event.data.get("print_job_id")
    if type(printer_id) is int and type(print_job_id) is int:
        _in_background(_delayed_energy_start, printer_id, print_job_id)


def _delayed_energy_start(printer_id, print_job_id):
    time.sleep(_ENERGY_START_DELAY)
    record_energy_start(printer_id, print_job_id)


def _on_energy_end_event(event) -> None:
    """Completed, failed and cancelled prints all consumed energy."""
    printer_id = event.data.get("printer_id")
    print_job_id = event.data.get("print_job_id")
    if type(printer_id) is int and type(print_job_id) is int:
        _in_background(record_energy_for_print, printer_id, print_job_id)


def _on_job_completed_event(event) -> None:
    """Handle job.completed / job.failed event — energy reading, auto power-off if configured."""
    _on_energy_end_event(event)
    printer_id = event.data.get("printer_id")
    success = event.data.get("success", True)
    if printer_id is not None and success:
        try:
            on_print_complete(printer_id, print_job_id=event.data.get("print_job_id"))
        except Exception as e:
            log.warning("Smart plug completion hook failed")


def register_subscribers(bus) -> None:
    """
    Register smart plug handlers on the event bus.

    Called from modules/printers/__init__.py register_subscribers().
    """
    from core import events as ev

    bus.subscribe(ev.JOB_STARTED, _on_job_started_event)
    bus.subscribe(ev.JOB_COMPLETED, _on_job_completed_event)
    bus.subscribe(ev.JOB_FAILED, _on_energy_end_event)
    bus.subscribe(ev.JOB_CANCELLED, _on_energy_end_event)
    log.debug("smart_plug subscribed to event bus")
