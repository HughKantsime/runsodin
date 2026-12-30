"""
Elegoo SDCP Monitor — WebSocket daemon for Elegoo 3D printers.

Supports: Centauri Carbon (FDM), Neptune 4 series, Saturn series (resin)
Protocol: SDCP v3.0.0 over WebSocket
Transport: ws://printer_ip:3030/websocket (no auth)  # nosemgrep: javascript.lang.security.detect-insecure-websocket.detect-insecure-websocket -- by design — Elegoo SDCP printer protocol uses ws:// on LAN, no TLS in printer firmware

Architecture:
  - One thread per Elegoo printer
  - WebSocket connection receives push status updates (no polling needed!)
  - Feeds printer_events.py universal handler (same as Bambu/Moonraker/PrusaLink)
  - WebSocket push to frontend, MQTT republish, telemetry DB updates

Key difference from PrusaLink/Moonraker:
  SDCP printers PUSH status to us via WebSocket, not pull.
  We don't need to poll — just listen. Status arrives every few seconds.
"""

from core.monitor_printers import ELEGOO

if __name__ == "__main__":
    from core.log_redaction import install_log_redaction
    install_log_redaction()
    from core.supervised_log import setup_logging
    setup_logging()
    from core.monitor_wait import wait_for_printer
    wait_for_printer(ELEGOO)

import os
import sys
import time
import logging
import threading
from datetime import datetime, timezone

from sqlalchemy import text

# Resolved at use time: never a stale engine bound at import.
from modules.printers.monitors.live_state import interrupt, stage_idle
from modules.printers import firmware
from core.printer_presence import bed_reading, record_online_heartbeat
from core.db import live_engine as engine
from core.db_compat import sql

# WebSocket push (same as all other monitors)
try:
    from core.ws_hub import push_event as ws_push
except ImportError:
    def ws_push(*a, **kw): pass

# MQTT republish (same as all other monitors)
try:
    import modules.notifications.mqtt_republish as _mqtt_republish
except ImportError:
    _mqtt_republish = None

from modules.printers.dispatch_readiness import display_state, state_needs_attention
from modules.printers.adapters.elegoo import ElegooPrinter, ElegooStatus, SDCPCurrentStatus, SDCPPrintStatus

log = logging.getLogger(__name__)

RECONNECT_INTERVAL = 30  # seconds between reconnect attempts


class ElegooMonitorThread(threading.Thread):
    """Monitor thread for a single Elegoo SDCP printer."""

    api_type = 'elegoo'

    def __init__(self, printer_id: int, name: str, host: str,
                 port: int = 3030, mainboard_id: str = ""):
        super().__init__(daemon=True)
        self.printer_id = printer_id
        self.name = name
        self.host = host
        self.client = ElegooPrinter(
            host=host, port=port, mainboard_id=mainboard_id
        )
        self._running = True
        self._last_heartbeat = 0
        self._last_state = None
        self._last_filename = None
        self._last_progress = 0.0
        self._last_telemetry_insert = 0
        self._last_ams_env = 0
        self._marked_offline = False
        self._status_lock = threading.RLock()
        self._retired = False

        # Register status callback on the adapter
        self.client.on_status(self._on_status_update)
        self.client.on_firmware = self._on_firmware
        self.client.on_connect = self._reset_firmware
        self.client.on_disconnect = lambda: interrupt(self)

    def stop(self):
        with self._status_lock:
            interrupt(self)
            self._retired = True
            self._running = False
        self.client.disconnect()

    def run(self):
        log.info(f"[{self.name}] Elegoo SDCP monitor started for {self.host}")
        camera_discovered = False

        while self._running:
            # Connect (or reconnect)
            if not self.client._connected:
                log.info(f"[{self.name}] Connecting to {self.host}...")
                self._start_witnessed = False
                connected = self.client.connect()
                if not connected:
                    # A closed socket that cannot reconnect still has to honour the
                    # 60s status timeout, otherwise a powered-off printer keeps its
                    # last state forever.
                    self._persist_offline_if_stale()
                    log.warning(f"[{self.name}] Connection failed, retrying in {RECONNECT_INTERVAL}s")
                    time.sleep(RECONNECT_INTERVAL)
                    continue
                # Auto-discover camera on first connect
                if not camera_discovered:
                    self._discover_and_save_camera()
                    camera_discovered = True

            # WebSocket is event-driven — just sleep and check connection health
            time.sleep(10)

            # Heartbeat: if no status update for 60s, try reconnecting
            reconnect = self._persist_offline_if_stale()
            if reconnect:
                camera_discovered = False
                self.client.disconnect()
                time.sleep(2)

        log.info(f"[{self.name}] Elegoo SDCP monitor stopped")

    def _persist_offline_if_stale(self) -> bool:
        """Persist OFFLINE once no status frame arrived for 60s; True when stale."""
        with self._status_lock:
            if self._retired or self._last_heartbeat <= 0 or time.time() - self._last_heartbeat <= 60:
                return False
            if not self._marked_offline:
                try:
                    with engine.begin() as conn:
                        conn.execute(text("UPDATE printers SET gcode_state='OFFLINE',print_stage='Offline' WHERE id=:pid"), {"pid": self.printer_id})
                    self._marked_offline = True
                except Exception:
                    log.warning("Offline state persistence failed; retry on next observation")
            return True

    def _discover_and_save_camera(self):
        """Discover camera URL and save to DB via printer_events."""
        import modules.notifications.event_dispatcher as printer_events
        try:
            cam_url = self.client.get_webcam_url()
            if cam_url:
                printer_events.discover_camera(self.printer_id, cam_url)
                log.info("Camera discovery completed for printer %s", self.printer_id)
        except Exception as e:
            log.warning("Camera discovery failed for printer %s", self.printer_id)

    def _reset_firmware(self):
        with self._status_lock:
            firmware.reset(self)

    def _on_firmware(self, version):
        with self._status_lock:
            if not self._retired:
                firmware.identity(self, version)

    def _on_status_update(self, status: ElegooStatus):
        """Called by the adapter whenever a status WebSocket message arrives."""
        try:
            self._process_status(status)
        except Exception as e:
            interrupt(self)
            log.warning(f"[{self.name}] Status processing error: {e}")

    def _process_status(self, status):
        with self._status_lock:
            if self._retired:
                return
            firmware.identity(self, getattr(status, 'firmware_version', None))
            stage_idle(self, status, 'elegoo')
            self._process_status_locked(status)

    def _process_status_locked(self, status):
        """Process status update — detect transitions, update DB, push events."""
        import modules.notifications.event_dispatcher as printer_events
        from core import pending_print_ends
        active = ("PRINTING", "HEATING", "HOMING", "LEVELING", "PAUSED")
        starting = status.internal_state in active
        pending_print_ends.retry(self.printer_id, starting=starting)

        # ----------------------------------------------------------
        # 1. Detect state transitions via printer_events.py
        # ----------------------------------------------------------
        from modules.printers.monitors.live_state import elegoo_has_state, elegoo_report
        report = elegoo_report(status)
        current_state = status.internal_state
        if self.api_type == 'elegoo' and getattr(status, 'raw_data', None) and not elegoo_has_state(report):
            current_state = 'UNKNOWN'
        replacement = False
        if pending_print_ends.start_pending(self.printer_id):
            self._last_progress = 0
            replacement = pending_print_ends.poll_start(
                self.printer_id, current_state in active, status.filename,
                resumed=current_state != 'PAUSED' and self._last_state == 'PAUSED')
            if replacement:
                self._last_state = None
        # A frame naming no state says nothing about the print, so the first look lasts until a known one.
        witnessed = getattr(self, '_start_witnessed', False)
        if current_state != 'UNKNOWN':
            self._start_witnessed = current_state in ('IDLE', 'FINISHED', 'STOPPING')
        first_look = not getattr(self, '_known_state_seen', False)
        if first_look and current_state == 'IDLE':
            printer_events.reconcile_unconfirmed_end(self.printer_id, None, unknown=True)
        # Unnamed preparation cannot identify a print. Keep reporting telemetry while
        # waiting for a name or a real print state, without creating an extra running row.
        preparing = current_state in ('HEATING', 'HOMING', 'LEVELING')
        deferred = first_look and preparing and (not status.filename or status.filename == 'Unknown')
        if not deferred and current_state not in ('UNKNOWN', 'OFFLINE'):
            self._known_state_seen = True

        # Map to O.D.I.N. states
        if current_state == "PRINTING":
            odin_state = "RUNNING"
        elif current_state == "PAUSED":
            odin_state = "PAUSE"
        elif current_state == "FINISHED":
            odin_state = "FINISH"
        elif current_state in ("STOPPING",):
            odin_state = "STOPPED"  # user/firmware abort, not a successful finish
        elif preparing:
            odin_state = "RUNNING"  # Pre-print activity
        else:
            odin_state = "IDLE"

        # A paused print is still the same print: resume is not a new start, and a
        # finish, stop or drop to idle from pause still ends it.
        # Only fire events on transitions
        if not deferred and current_state != 'UNKNOWN' and current_state != self._last_state:
            if odin_state != "PAUSE":
                from core.job_timeline import close_pause_episode
                close_pause_episode(self.printer_id)
            if self._last_state == 'PAUSED' and odin_state == 'RUNNING':printer_events.on_print_resumed(self.printer_id)
            if replacement or (odin_state == "RUNNING" and self._last_state not in active):
                # Print started
                remaining_min = status.time_remaining // 60 if status.time_remaining else None
                from core.physical_print import continuing_print_limit
                printer_events.on_print_start(
                    self.printer_id,
                    status.filename or "Unknown",
                    status.total_layers,
                    None,  # layer count from file
                    remaining_min,
                    witnessed=witnessed,
                    observed_elapsed=continuing_print_limit(status.current_ticks, first_look=first_look),
                )
            elif odin_state == "FINISH" and (self._last_state in active or first_look):
                # Print completed
                printer_events.on_print_complete(
                    self.printer_id,
                    status.filename or self._last_filename or "Unknown",
                    status.current_ticks,
                    None,  # filament_used_g
                )
            elif odin_state == "STOPPED" and (self._last_state in active or first_look):
                printer_events.on_print_cancelled(
                    self.printer_id,
                    status.filename or self._last_filename or "Unknown",
                )
            elif odin_state == "IDLE" and self._last_state in active:
                # Went from active print to idle without FINISH — print failed
                printer_events.on_print_failed(
                    self.printer_id,
                    status.filename or self._last_filename or "Unknown",
                    "Print stopped unexpectedly",
                )
            if odin_state == "PAUSE":
                printer_events.on_print_paused(self.printer_id, status.filename)

            self._last_state = current_state

        # Track filename
        if status.filename:
            self._last_filename = status.filename

        # ----------------------------------------------------------
        # 2. Progress updates (while printing)
        # ----------------------------------------------------------
        if current_state == "PRINTING" and status.progress_percent > 0:
            if abs(status.progress_percent - self._last_progress) >= 1.0:
                remaining_min = status.time_remaining // 60 if status.time_remaining else None
                printer_events.on_progress_update(
                    self.printer_id,
                    status.progress_percent,
                    status.current_layer,
                    status.total_layers,
                    remaining_min,
                )
                self._last_progress = status.progress_percent

        # ----------------------------------------------------------
        # 3. Telemetry + heartbeat (throttled to every 10 seconds)
        # ----------------------------------------------------------
        live_state_allowed = True
        if self._marked_offline or time.time() - self._last_heartbeat >= 10:
            live_state_allowed = False
            try:
                with engine.begin() as conn:
                    bed_t = status.bed_temp
                    bed_tt = status.bed_target
                    noz_t = status.nozzle_temp
                    noz_tt = status.nozzle_target
                    gstate = current_state
                    fan_speed_val = status.model_fan  # Primary fan speed (0-100)

                    # Stage determination
                    if current_state == "PRINTING":
                        stage = "Printing"
                    elif current_state == "PAUSED":
                        stage = "Paused"
                    elif current_state == "HEATING":
                        stage = "Heating"
                    elif current_state == "HOMING":
                        stage = "Homing"
                    elif current_state == "LEVELING":
                        stage = "Leveling"
                    else:
                        stage = "Idle"

                    conn.execute(
                        text(f"UPDATE printers SET last_seen={sql.now()},"  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
                        " bed_temp=COALESCE(:bed_t,bed_temp),bed_target_temp=COALESCE(:bed_tt,bed_target_temp),"
                        " nozzle_temp=COALESCE(:noz_t,nozzle_temp),nozzle_target_temp=COALESCE(:noz_tt,nozzle_target_temp),"
                        " gcode_state=COALESCE(:gstate,gcode_state),print_stage=COALESCE(:stage,print_stage),"
                        " fan_speed=COALESCE(:fan_speed,fan_speed) WHERE id=:pid"),
                        {"bed_t": bed_t, "bed_tt": bed_tt, "noz_t": noz_t, "noz_tt": noz_tt,
                         "gstate": gstate, "stage": stage, "fan_speed": fan_speed_val, "pid": self.printer_id}
                    )
                    reading = (getattr(status, 'bed_reading', None) if self.api_type == 'anycubic_lan'
                               else bed_reading(report.get('TempOfHotbed')))
                    record_online_heartbeat(conn, self.printer_id, bed=reading)
                    observed = firmware.heartbeat(conn, self)

                    # ---- Timeseries Telemetry Capture ----
                    # Record temps + fan speed every 60s during active prints
                    if gstate in ('PRINTING', 'HEATING', 'PAUSED') and time.time() - self._last_telemetry_insert >= 60:
                        self._last_telemetry_insert = time.time()
                        try:
                            conn.execute(
                                text("INSERT INTO printer_telemetry (printer_id, bed_temp, nozzle_temp, bed_target, nozzle_target, fan_speed) VALUES (:pid, :bed_t, :noz_t, :bed_tt, :noz_tt, :fan)"),
                                {"pid": self.printer_id, "bed_t": bed_t, "noz_t": noz_t, "bed_tt": bed_tt, "noz_tt": noz_tt, "fan": fan_speed_val}
                            )
                            conn.execute(text(f"DELETE FROM printer_telemetry WHERE recorded_at < {sql.now_offset('-90 days')}"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
                        except Exception as e:
                            log.debug(f"[{self.name}] Telemetry insert: {e}")

                    # ---- Enclosure Environmental Data Capture ----
                    # Record box/enclosure temp every 5 minutes (same table as AMS env data)
                    if time.time() - self._last_ams_env >= 300:
                        self._last_ams_env = time.time()
                        try:
                            box_temp = status.box_temp
                            if box_temp and box_temp > 0:
                                conn.execute(
                                    text("INSERT INTO ams_telemetry (printer_id, ams_unit, humidity, temperature) VALUES (:pid, :unit, :hum, :temp)"),
                                    {"pid": self.printer_id, "unit": 0, "hum": None, "temp": box_temp}
                                )
                                conn.execute(text(f"DELETE FROM ams_telemetry WHERE recorded_at < {sql.now_offset('-90 days')}"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
                        except Exception as e:
                            log.debug(f"[{self.name}] Enclosure env capture: {e}")

                self._last_firmware = observed
                live_state_allowed = True
                self._last_heartbeat = time.time()
                self._marked_offline = False

                payload = {
                    'printer_id': self.printer_id, 'bed_temp': bed_t, 'bed_target': bed_tt,
                    'nozzle_temp': noz_t, 'nozzle_target': noz_tt, 'state': gstate,
                    **getattr(status, 'live_values', {}),
                    'fan_speed': fan_speed_val,
                }
                try:
                    attention = state_needs_attention(gstate)
                    ws_push('printer_telemetry', {**payload, 'state_needs_attention': attention,
                                                 'display_state': display_state(gstate, attention, self.api_type)})
                except Exception:
                    log.warning("Committed telemetry WebSocket delivery failed")
                if _mqtt_republish:
                    try:
                        _mqtt_republish.republish_telemetry(self.printer_id, self.name,
                            {key: value for key, value in payload.items() if key != 'printer_id'})
                    except Exception:
                        log.warning("Committed telemetry MQTT delivery failed")

            except Exception:
                log.warning("Telemetry persistence failed; retry on next observation")

        # Keep optional evidence separate and after a successful status commit;
        # reports between heartbeats still refresh live-state freshness.
        if live_state_allowed:
            from modules.printers.monitors.live_state import observe_status
            observe_status(engine, self.printer_id, status, 'elegoo', owner=self)


# ------------------------------------------------------------------
# Main — standalone daemon mode
# ------------------------------------------------------------------
def _mainboard(api_key):
    # api_key stores mainboard_id for Elegoo (no auth needed)
    if not api_key:
        return ""
    try:
        from core.crypto import decrypt
        return decrypt(api_key)
    except Exception:
        return api_key


def _rows():
    with engine.connect() as conn:
        return conn.execute(
            text(ELEGOO.rows)
        ).mappings().fetchall()


def _inventory():
    """{printer_id: (fingerprint, (name, host, mainboard_id))} for license retirement (B2c)."""
    from core.license_monitor import connection_fingerprint
    inventory = {}
    for row in _rows():
        mainboard_id = _mainboard(row["api_key"])
        inventory[row["id"]] = (connection_fingerprint("elegoo", row["api_host"], mainboard_id),
                                (row["name"], row["api_host"], mainboard_id))
    return inventory


def _session(printer_id, name, host, mainboard_id):
    log.info(f"Starting Elegoo monitor for {name} ({host})")
    return ElegooMonitorThread(printer_id=printer_id, name=name, host=host, mainboard_id=mainboard_id)


def start_elegoo_monitors():
    """
    Load Elegoo printers from DB and start monitor threads.
    License fleet lock off; see __main__.
    """
    from core.monitor_bootstrap import bootstrap_monitor_authority
    bootstrap_monitor_authority()
    threads = []
    try:
        for row in _rows():
            printer_id = row["id"]
            name = row["name"]
            host = row["api_host"]
            mainboard_id = _mainboard(row["api_key"])

            t = ElegooMonitorThread(
                printer_id=printer_id,
                name=name,
                host=host,
                mainboard_id=mainboard_id,
            )
            t.start()
            threads.append(t)
            log.info(f"Started Elegoo monitor for {name} ({host})")

    except Exception as e:
        log.error(f"Failed to start Elegoo monitors: {e}")

    return threads

if __name__ == "__main__":
    from core.schema.bootstrap import configure_orm
    configure_orm()
    from core.job_timeline import start
    start("elegoo_monitor")
    from core.interfaces.filament_ownership import log_external_filament_accounting
    log_external_filament_accounting(log)

    # Optional: run discovery first
    if "--discover" in sys.argv:
        log.info("Discovering Elegoo printers on network...")
        printers = ElegooPrinter.discover()
        if printers:
            for p in printers:
                log.info(f"  Found: {p['name']} ({p['machine_name']}) at {p['ip']} — FW {p['firmware']}")
        else:
            log.info("  No printers found.")
        sys.exit(0)

    import signal

    shutdown = threading.Event()

    def _shutdown(signum, frame):
        log.info(f"Received signal {signum}, shutting down Elegoo monitors...")
        shutdown.set()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    # License fleet lock enabled: restart retirement (B2c, core.license_monitor).
    # Otherwise the monitors start once (retried every 60 s while none exist), as before.
    from core.license_monitor import run_monitor_process
    run_monitor_process(engine, _inventory, _session, start_elegoo_monitors, 'Elegoo', shutdown, log)
    log.info("Elegoo monitor daemon stopped.")
