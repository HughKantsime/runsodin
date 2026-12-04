"""
Printer health and telemetry helpers.

Provides update_telemetry(), mark_online(), mark_offline(), discover_camera(),
increment_care_counters(), increment_nozzle_lifecycle(), reset_maintenance_counters().
Called by all monitor daemons on state updates.
"""

import logging
from typing import Optional

# Resolved at call time: never a stale get_db bound at import.
from core.db_live import live_get_db as get_db
from core.db_compat import sql
from core.printer_presence import record_online_heartbeat

log = logging.getLogger("printer_events")


def update_telemetry(
    printer_id: int,
    bed_temp: float = None,
    bed_target: float = None,
    nozzle_temp: float = None,
    nozzle_target: float = None,
    state: str = None,
    stage: str = None,
    progress_percent: int = None,
    remaining_minutes: int = None,
    current_layer: int = None,
    total_layers: int = None,
    # Brand-specific (optional)
    lights_on: bool = None,
    nozzle_type: str = None,
    nozzle_diameter: float = None,
    hms_errors: str = None,
):
    """
    Update printer telemetry in database.
    Called by all monitors on each status update.
    Only updates fields that are provided (not None).
    """
    updates = [f"last_seen = {sql.now()}"]
    params = []

    field_map = {
        "bed_temp": bed_temp,
        "bed_target_temp": bed_target,
        "nozzle_temp": nozzle_temp,
        "nozzle_target_temp": nozzle_target,
        "gcode_state": state,
        "print_stage": stage,
        "lights_on": lights_on,
        "nozzle_type": nozzle_type,
        "nozzle_diameter": nozzle_diameter,
        "hms_errors": hms_errors,
    }

    for col, val in field_map.items():
        if val is not None:
            updates.append(f"{col} = ?")
            params.append(val)

    params.append(printer_id)

    try:
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- verified safe — params bound via ?, f-string interpolates only sql.* dialect helpers or allowlisted symbols
                f"UPDATE printers SET {', '.join(updates)} WHERE id = ?",
                params
            )
            record_online_heartbeat(conn, printer_id)
            conn.commit()
    except Exception as e:
        log.error(f"Failed to update telemetry for printer {printer_id}: {e}")


def mark_online(printer_id: int):
    """Mark printer as online (update last_seen)."""
    try:
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- verified safe — params bound via ?, f-string interpolates only sql.* dialect helpers or allowlisted symbols
                f"UPDATE printers SET last_seen = {sql.now()} WHERE id = ?",
                (printer_id,)
            )
            record_online_heartbeat(conn, printer_id)
            conn.commit()
    except Exception as e:
        log.error(f"Failed to mark printer {printer_id} online: {e}")


def mark_offline(printer_id: int):
    """Mark printer as offline (clear state)."""
    try:
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(
                """UPDATE printers SET
                    gcode_state = 'offline',
                    print_stage = NULL
                WHERE id = ?""",
                (printer_id,)
            )
            conn.commit()
    except Exception as e:
        log.error(f"Failed to mark printer {printer_id} offline: {e}")


def discover_camera(printer_id: int, rtsp_url: str, *, replaces: str | None = None, answering_ip=None, list_authority=None):
    """Register an approved local discovery source, then use existing config sync.

    Bambu reports are presence signals only. Other protocols may discover an
    HTTP(S) or RTSP(S) camera endpoint on their configured printer host;
    cross-host cameras need explicit configuration. HTTP sources are streamed
    through ODIN's pinned loopback relay (route_utils.go2rtc_stream_source).
    Sources are encrypted before storage.
    """
    try:
        from core import crypto
        from core.webhook_utils import DeviceDestinationBlocked
        from fastapi import HTTPException
        from modules.printers.services import camera_pickup_refusal, discovered_camera_for_storage, sync_discovered_cameras

        with get_db() as conn:
            cur = conn.cursor()
            row = cur.execute(
                "SELECT api_type, api_host, camera_url, camera_enabled FROM printers "
                "WHERE id = ? AND is_active IS TRUE",
                (printer_id,),
            ).fetchone()
            if not row:
                return
            protocol, configured_host, existing_source, enabled = row
            # Bambu reports only trigger a relay sync for an enabled camera.
            if protocol != "bambu" or not enabled:
                has_explicit_source = bool(existing_source) and not (
                    enabled and protocol == "moonraker" and replaces and replaces != rtsp_url
                    and crypto.decrypt(existing_source) == replaces)
                reason = camera_pickup_refusal(protocol, enabled, has_explicit_source)
                if reason:
                    log.debug("Camera pickup for printer %s declined: %s", printer_id, reason)
                    return
                try:
                    encrypted = discovered_camera_for_storage(rtsp_url, configured_host, list_authority=list_authority,
                                                              answering_ip=answering_ip if protocol == "moonraker" else None)
                except (ValueError, DeviceDestinationBlocked, HTTPException) as exc:
                    reason = camera_pickup_refusal(protocol, enabled, has_explicit_source, exc)
                    log.warning("Camera pickup for printer %s declined: %s", printer_id, reason)
                    return
                cur.execute(
                    "UPDATE printers SET camera_url = ? WHERE id = ? "
                    "AND api_type = ? AND api_host = ? "
                    "AND is_active IS TRUE AND camera_enabled IS TRUE "
                    "AND COALESCE(camera_url, '') = ?",
                    (encrypted, printer_id, protocol, configured_host, existing_source or ""),
                )
                if cur.rowcount != 1:
                    return
                conn.commit()
        sync_discovered_cameras()
        log.info("go2rtc config synced after camera discovery for printer %s", printer_id)
    except Exception:
        # Transport/config exceptions can contain credential-bearing URLs.
        log.warning("Camera discovery registration failed for printer %s", printer_id)


def increment_care_counters(printer_id: int, print_hours: float, print_count: int = 1):
    """
    Increment measured hours and nozzle usage after job completion.
    Migration 067 counts prints atomically when print_jobs records success.
    Called by all monitors when a print finishes successfully.
    """
    try:
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(
                """UPDATE printers SET
                    total_print_hours = COALESCE(total_print_hours, 0) + ?,
                    hours_since_maintenance = COALESCE(hours_since_maintenance, 0) + ?
                WHERE id = ?""",
                (print_hours, print_hours, printer_id)
            )
            conn.commit()
        log.debug(f"Incremented care hours for printer {printer_id}: +{print_hours:.2f}h")
        # Also increment nozzle lifecycle counters
        increment_nozzle_lifecycle(printer_id, print_hours, print_count)
    except Exception as e:
        log.error(f"Failed to increment care counters for printer {printer_id}: {e}")


def increment_nozzle_lifecycle(printer_id: int, print_hours: float, print_count: int = 1):
    """Increment the current (active) nozzle's usage counters after job completion."""
    try:
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(
                """UPDATE nozzle_lifecycle SET
                    print_hours_accumulated = print_hours_accumulated + ?,
                    print_count = print_count + ?
                WHERE printer_id = ? AND removed_at IS NULL""",
                (print_hours, print_count, printer_id)
            )
            conn.commit()
    except Exception as e:
        log.debug(f"Nozzle lifecycle update for printer {printer_id}: {e}")


def reset_maintenance_counters(printer_id: int):
    """
    Reset maintenance counters after maintenance is performed.
    Called from maintenance API endpoint.
    """
    try:
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(
                """UPDATE printers SET
                    hours_since_maintenance = 0,
                    prints_since_maintenance = 0
                WHERE id = ?""",
                (printer_id,)
            )
            conn.commit()
        log.info(f"Reset maintenance counters for printer {printer_id}")
    except Exception as e:
        log.error(f"Failed to reset maintenance counters for printer {printer_id}: {e}")
