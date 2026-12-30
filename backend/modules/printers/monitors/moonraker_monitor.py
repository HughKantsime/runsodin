"""
Moonraker Printer Monitor

Polls Moonraker REST API for printer status, similar to how
PrinterMonitor subscribes to Bambu MQTT. Designed to plug into
the existing MQTTMonitorDaemon alongside Bambu monitors.

Handles:
- Periodic status polling (every 3 seconds)
- Print job start/end detection and DB logging
- Progress tracking (percent, layers)
- Fan speed, nozzle diameter, speed/flow factors
- Timeseries telemetry (printer_telemetry table, 60s inserts)
- Filament slot sync (ACE/MMU → filament_slots table)
- Environment telemetry (ACE/chamber temp → ams_telemetry table)
- Filament runout detection and alerts
- Klipper error capture (hms_error_history table)
- Reconnection on failure
"""

if __name__ == "__main__":
    from core.log_redaction import install_log_redaction
    install_log_redaction()
    from core.supervised_log import setup_logging
    setup_logging()

from modules.printers.monitors.live_state import interrupt, stage_idle
from modules.printers.monitors import connection_issue
from modules.printers import firmware
from core import pending_print_ends
from core.printer_presence import bed_reading, record_online_heartbeat
from core.base import AlertType, AlertSeverity
from core.base import slot_filament_value

import json
import os
import sys
import time
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any

from sqlalchemy import DateTime, text

from modules.printers.adapters.moonraker import MoonrakerPrinter, MoonrakerState, STATUS_POLL_INTERVAL
from core.order_production import (prepare_job_write, reconcile_job_write, prepare_print_job_write,
                                   ProductionLinkageChanged, retry_production_linkage)
# Resolved at use time: never a stale engine bound at import.
from core.db import live_engine as engine
from core.db_compat import as_utc_datetime, execute_insert_returning_id, sql

# WebSocket push (same as mqtt_monitor)
try:
    from core.ws_hub import push_event as ws_push
except ImportError:
    def ws_push(*a, **kw): pass

# MQTT republish (same as mqtt_monitor)
try:
    import modules.notifications.mqtt_republish as mqtt_republish
except ImportError:
    mqtt_republish = None

log = logging.getLogger("moonraker_monitor")

POLL_INTERVAL = STATUS_POLL_INTERVAL
# A failed poll is a transient until this many fail in a row (same debounce as
# PrusaLink); then the printer is persisted OFFLINE and reconnection starts.
MAX_CONSECUTIVE_FAILURES = 5
RECONNECT_INTERVAL = 30    # seconds between reconnection attempts
PROGRESS_DB_INTERVAL = 5   # seconds between progress DB writes (throttle)
TELEMETRY_INSERT_INTERVAL = 60   # seconds between timeseries inserts
SLOT_SYNC_INTERVAL = 60         # seconds between filament slot syncs
ENV_TELEMETRY_INTERVAL = 300    # seconds between environment telemetry inserts (5 min)



from modules.printers.monitors.moonraker_job_tracking import MoonrakerJobTracking


class MoonrakerMonitor(MoonrakerJobTracking):
    """
    Monitors a single Moonraker printer via REST polling.
    
    Drop-in complement to the MQTT-based PrinterMonitor class.
    Same DB tables, same state tracking, same job logging.
    """
    
    def __init__(self, printer_id: int, name: str, host: str, port: int = 80, api_key: str = "", *, model=None, machine_type=None):
        self.printer_id = printer_id
        self.name = name
        self.host = host
        self.port = port
        
        self.printer = MoonrakerPrinter(host=host, port=port, api_key=api_key, model=model, machine_type=machine_type)
        
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._marked_offline = False
        self._issue_clear_pending = True
        self._consecutive_failures = 0
        self._status_lock = threading.RLock()
        self._retired = False
        self._klippy_unavailable = False
        self._prev_state: Optional[str] = None
        self._current_job_db_id: Optional[int] = None
        self._last_progress_write = 0.0
        self._last_filename = ""
        self._unwatched_row = None
        self._first_look = None
        self._first_look_open = True
        self._known_state_seen = False
        self._startup_idle_seen = False
        self._last_telemetry_insert = 0.0
        self._last_slot_sync = 0.0
        self._last_feeding_write = None
        self._last_env_telemetry = 0.0
        self._prev_filament_detected: Optional[bool] = None
    
    # ==================== Lifecycle ====================
    
    def connect(self) -> bool:
        """Connect to the printer and start polling thread."""
        with self._status_lock:
            self._retired = False
            self._issue_clear_pending = True
        if self.printer.connect():
            # Auto-discover camera URL and save to DB
            self._discover_and_save_camera()
            self._recover_after_reconnect()
            self._running = True
            self._thread = threading.Thread(
                target=self._poll_loop,
                name=f"moonraker-{self.name}",
                daemon=True,
            )
            self._thread.start()
            return True
        self._connection_failed()
        return False

    def _connection_failed(self):
        with self._status_lock:
            if not self._retired:
                self._issue_clear_pending = True
                connection_issue.on_failure(self.printer_id, self.printer.last_failure)

    def _discover_and_save_camera(self):
        """Save discovered webcam URL to DB via printer_events."""
        import modules.notifications.event_dispatcher as printer_events
        try:
            urls = self.printer.get_webcam_urls()
            stream_url = urls.get("stream_url", "")
            if stream_url:
                webcam = self.printer.webcam
                printer_events.discover_camera(self.printer_id, stream_url, replaces=webcam.replaces,
                                               answering_ip=webcam.answering_ip, list_authority=self.printer.authority)
                log.info("Camera discovery completed for printer %s", self.printer_id)
        except Exception as e:
            log.warning("Camera discovery failed for printer %s", self.printer_id)
    
    def disconnect(self):
        """Stop polling and disconnect."""
        with self._status_lock:
            interrupt(self)
            self._retired = True
            self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
        self.printer.disconnect()
        log.info(f"[{self.name}] Disconnected")
    
    # ==================== Poll Loop ====================
    
    def _poll_loop(self):
        """Main polling loop — runs in its own thread."""
        while self._running:
            try:
                observed_at = datetime.now(timezone.utc)
                status = self.printer.get_status()
                if status.state == MoonrakerState.DISCONNECTED:
                    self._connection_failed()
                    self._klippy_unavailable = True
                    self._observe_control(status, observed_at=observed_at)
                    # The adapter swallows transport errors and returns a default
                    # DISCONNECTED status; treat it as a lost connection so the
                    # printer goes OFFLINE without refreshing its heartbeat.
                    raise ConnectionError("Moonraker status poll failed")
                # webhooks.state describes Klipper, independently of print_stats.
                # A short Klipper restart can finish before Moonraker reconnects.
                state = getattr(status, "klippy_state", "")
                if state and state != "ready":
                    self._klippy_unavailable = True
                elif state == "ready" and self._klippy_unavailable:
                    self._klippy_unavailable = False
                    self.printer.refresh_printer_info()
                    with self._status_lock:
                        if not self._retired:
                            firmware.identity(self, self.printer.firmware_version)
                self._process_status(status)
                # A print start discovered by this poll counts against a pending Resume.
                self._observe_control(status, observed_at=observed_at)
                self._consecutive_failures = 0
            except Exception as e:
                interrupt(self)
                self._startup_idle_seen = False
                # A failed poll never refreshes the heartbeat; OFFLINE is
                # persisted only after MAX_CONSECUTIVE_FAILURES in a row.
                self._consecutive_failures = getattr(self, '_consecutive_failures', 0) + 1
                log.error(f"[{self.name}] Poll error ({self._consecutive_failures} consecutive): {e}")
                if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    self._consecutive_failures = 0
                    self._handle_disconnect()
            
            time.sleep(POLL_INTERVAL)
    
    def _handle_disconnect(self):
        """Handle lost connection — attempt reconnection."""
        self.printer._connected = False
        self._persist_offline()
        log.warning(f"[{self.name}] Connection lost, retrying in {RECONNECT_INTERVAL}s")
        
        while self._running:
            time.sleep(RECONNECT_INTERVAL)
            if not self._marked_offline:
                self._persist_offline()
            try:
                if self.printer.connect():
                    self._discover_and_save_camera()
                    log.info(f"[{self.name}] Reconnected")
                    # Recover job tracking state after reconnect
                    self._recover_after_reconnect()
                    return
                self._connection_failed()
            except Exception as e:
                log.debug(f"Reconnect attempt failed: {e}")
            log.warning(f"[{self.name}] Reconnect failed, retrying...")
    
    def _observe_control(self, status=None, *, observed_at=None):
        from sqlalchemy.orm import Session
        from core.db import concrete_engine
        from modules.printers.moonraker_controls import observe_control
        try:
            with Session(concrete_engine(engine)) as db:
                observe_control(db, self.printer_id, self.name, status, observed_at=observed_at)
        except Exception:
            log.exception("Could not check the pending command for printer %s", self.printer_id)

    def _persist_offline(self):
        with self._status_lock:
            if self._retired:
                return
            try:
                with engine.begin() as conn:
                    conn.execute(text("UPDATE printers SET gcode_state='OFFLINE',print_stage='Offline' WHERE id=:pid"), {"pid": self.printer_id})
                self._marked_offline = True
            except Exception:
                log.warning("Offline state persistence failed; retry on next observation")

    def _recover_after_reconnect(self):
        """Let the first live observation validate identity and elapsed time.

        Never recover a row from database status alone. The start observer can
        resume a plausible row, or close stale rows without terminal effects.
        """
        with self._status_lock:
            if not self._retired:
                self._klippy_unavailable = False
                firmware.reset(self)
                firmware.identity(self, getattr(self.printer, 'firmware_version', None))
            if pending_print_ends.start_pending(self.printer_id):
                return
            self._current_job_db_id = None
            self._last_filename = ""
            self._prev_state = None
            self._first_look = None
            # Reopen history recovery without repeating a resolved startup check.
            self._startup_idle_seen = False
            self._first_look_open = True

    # ==================== Status Processing ====================
    
    def _process_status(self, status):
        with self._status_lock:
            if self._retired:
                return
            if self._issue_clear_pending and getattr(status, 'state', MoonrakerState.UNKNOWN) not in (MoonrakerState.UNKNOWN, MoonrakerState.DISCONNECTED):
                self._issue_clear_pending = not connection_issue.clear(self.printer_id)
            stage_idle(self, status, 'moonraker')
            tracked = self._current_job_db_id
            filename = self._last_filename
            terminal = self._prev_state in ('RUNNING', 'PAUSE') and status.internal_state in ('IDLE', 'FAILED')
            raw_state = getattr(status, 'raw_print_state', None)
            raw_terminal = raw_state in ('complete', 'cancelled', 'error')
            first_poll = self._prev_state is None
            # First look after a restart or reconnect, and the print is already over. The first look
            # lasts through states that don't say whether it was printing: some firmware reports
            # standby or stopping for a moment before complete or cancelled.
            ended_unwatched = (raw_terminal and getattr(self, '_first_look_open', first_poll)
                               and not tracked and bool(status.filename))
            # Its end failed to commit: a retry still places history by the row, not by now.
            retrying_unwatched = terminal and tracked and tracked == getattr(self, '_unwatched_row', None)
        if first_poll:
            self._note_first_look()
        # Network I/O (adapter timeout 5s) holds neither status lock nor DB transaction.
        from modules.printers.monitors.moonraker_history import terminal_history
        history = terminal_history(self.printer, filename, time.time()) if terminal and tracked and not retrying_unwatched else None
        if ended_unwatched or retrying_unwatched:
            history = self._unwatched_end_history(status)
        with self._status_lock:
            if self._retired or self._current_job_db_id != tracked:
                return
            retry = ended_unwatched and not self._adopt_unwatched_end(status, history)
            # Unlike terminal history recovery, this check is once per monitor, not per reconnect.
            # One standby can precede the real result. An unmatched terminal report can
            # persist until the next print, so it settles the startup check immediately.
            idle = status.internal_state == 'IDLE' and not raw_terminal
            if self._current_job_db_id or pending_print_ends.start_pending(self.printer_id):
                self._known_state_seen = True
            elif (not retry and not self._known_state_seen
                  and (raw_terminal or status.internal_state == 'FAILED' or (idle and self._startup_idle_seen))):
                from modules.notifications.services import monitor_events
                monitor_events().reconcile_unconfirmed_end(self.printer_id, None, unknown=True)
                self._known_state_seen = True
            self._startup_idle_seen = idle
            self._process_status_locked(status, history=history)
            # A cold S1 prep report can say printing or paused without starting a job.
            if self._current_job_db_id or pending_print_ends.start_pending(self.printer_id):
                self._known_state_seen = True
            if retry:
                self._prev_state = None
            elif self._current_job_db_id or raw_terminal or pending_print_ends.start_pending(self.printer_id):
                self._first_look_open = False

    def _note_first_look(self):
        """This poll's heartbeat replaces last_seen, and a later poll can still be the first look."""
        try:
            with engine.connect() as conn:
                self._first_look_last_seen(conn)
        except Exception:
            log.debug(f"[{self.name}] First look not recorded; the age rule will refuse rather than guess")

    def _first_look_last_seen(self, conn):
        """printers.last_seen as the first look found it; this monitor's heartbeat replaces it."""
        if getattr(self, '_first_look', None) is None:
            self._first_look = (conn.execute(text('SELECT last_seen FROM printers WHERE id=:pid'), {'pid': self.printer_id}).scalar_one_or_none(),)
        return self._first_look[0]

    def _unwatched_end_history(self, status):
        """History for the one running row a first-seen end could belong to, if any."""
        from modules.printers.monitors.moonraker_history import terminal_history
        try:
            with engine.connect() as conn:
                self._first_look_last_seen(conn)
                rows = conn.execute(text("SELECT started_at FROM print_jobs WHERE printer_id=:pid AND status='running' "
                                         "AND (filename=:name OR job_name=:name) LIMIT 2"),
                                    {'pid': self.printer_id, 'name': status.filename}).all()
            if len(rows) != 1:
                return None
            return terminal_history(self.printer, status.filename, time.time(),
                                    row_started_at=as_utc_datetime(rows[0][0]).timestamp())
        except Exception:
            return None  # History is optional; the raw state still names the outcome.

    def _adopt_unwatched_end(self, status, history):
        """Track the one row a first-seen end belongs to, so the live end branch closes it.

        Physical-resume identity rules. Inserts nothing and closes nothing else.
        False only when the lookup itself failed: the next poll tries again.
        """
        from core.dispatch_observations import generic_observation_reserved, prepare_generic_observation
        from core.interfaces.education_policy import is_education_reserved_filename
        from core.physical_print import same_physical_print
        filename = status.filename
        if is_education_reserved_filename(filename):
            return True
        try:
            with engine.begin() as conn:
                if generic_observation_reserved(conn, printer_id=self.printer_id, observed_filename=filename):
                    identifier = prepare_generic_observation(conn, printer_id=self.printer_id, observed_filename=filename)
                else:
                    rows = conn.execute(text("SELECT p.id,p.filename,p.job_name,p.started_at FROM print_jobs p "
                                             "WHERE p.printer_id=:pid AND p.status='running' "
                                             "AND NOT EXISTS (SELECT 1 FROM education_submissions s WHERE s.job_id=p.scheduled_job_id)"),
                                        {'pid': self.printer_id}).mappings().all()
                    # A matched history entry already placed the row inside that print. Without
                    # one, the row's age when ODIN last saw this printer must fit inside the print.
                    last_seen = self._first_look_last_seen(conn)
                    elapsed = None if history else getattr(status, 'total_duration', None)
                    plausible = [row for row in rows if same_physical_print(
                        row, filename, elapsed, now=as_utc_datetime(last_seen) if last_seen else None)]
                    identifier = plausible[0]['id'] if len(plausible) == 1 else None
        except Exception as failure:
            log.warning("[%s] First-seen print end lookup failed (%s)", self.name, type(failure).__name__)
            return False
        if identifier is not None:
            self._current_job_db_id = identifier
            self._last_filename = filename
            self._prev_state = 'RUNNING'
            self._unwatched_row = identifier
            log.info(f"[{self.name}] Print {identifier} ended while unwatched")
        return True

    def _store_feeding_slot(self, slot, now):
        previous = self._last_feeding_write
        # A clock set back must not hold the refresh off: readers drop a fact dated in the future.
        if previous is not None and slot == previous[0] and 0 <= now - previous[1] < SLOT_SYNC_INTERVAL:
            return
        try:
            from core.printer_display_facts import cache_key
            with engine.begin() as conn:
                created = conn.execute(text("SELECT created_at FROM printers WHERE id=:id AND api_type='moonraker'")
                                       .columns(created_at=DateTime), {'id': self.printer_id}).scalar_one()
                value = {'printer_created_at': str(created), 'protocol': 'moonraker',
                         'facts': {'feeding_slot': {'value': slot, 'at': now}}}
                conn.execute(text('INSERT INTO system_config (key,value) VALUES (:key,:value) '
                                  'ON CONFLICT(key) DO UPDATE SET value=excluded.value'),
                             {'key': cache_key(self.printer_id), 'value': json.dumps(value)})
            self._last_feeding_write = (slot, now)
        except Exception as exc:
            log.warning("Could not save feeding slot (%s)", type(exc).__name__)

    def _process_status_locked(self, status, *, history=None):
        """Process a status update — detect state changes, track jobs."""
        import modules.notifications.event_dispatcher as printer_events
        now = time.time()

        # Update telemetry + heartbeat (throttled to every 10 seconds)
        live_state_allowed = True
        if self._marked_offline or now - getattr(self, '_last_heartbeat', 0) >= 10:
            live_state_allowed = False
            try:
              with engine.begin() as conn:
                bed_t = bed_tt = noz_t = noz_tt = None
                gstate = None
                stage = 'Idle'
                progress = None
                remaining_min = None
                current_layer = None
                total_layers = None
                # A measured 0% fan is a real reading; only a missing fan object is unknown.
                raw_status = getattr(status, 'raw_data', None) or {}
                motion = raw_status.get('gcode_move')
                factor = motion.get('speed_factor') if isinstance(motion, dict) else None
                speed_percent = round(factor * 100, 2) if type(factor) in (float, int) and 0 <= factor <= (2**53 - 1) / 100 else None
                fan_speed_val = status.fan_speed if isinstance(raw_status.get('fan'), dict) else None
                noz_dia = status.nozzle_diameter

                if hasattr(status, 'raw_data') and status.raw_data:
                    rd = status.raw_data
                    hb = rd.get('heater_bed', {})
                    ext = rd.get('extruder', {})
                    bed_t = hb.get('temperature')
                    bed_tt = hb.get('target')
                    noz_t = ext.get('temperature')
                    noz_tt = ext.get('target')
                    ps = rd.get('print_stats', {})
                    mk_state = ps.get('state', '')
                    gstate = mk_state.upper() if mk_state else None
                    if mk_state == 'printing': stage = 'Printing'
                    elif mk_state == 'paused': stage = 'Paused'
                    elif noz_tt and noz_tt > 0: stage = 'Heating hotend'
                    elif bed_tt and bed_tt > 0: stage = 'Heating bed'

                # Progress data
                disk = raw_status.get('virtual_sdcard') or {}
                progress = status.progress_percent if isinstance(disk, dict) and disk.get('progress') is not None else None
                layers = (raw_status.get('print_stats') or {}).get('info')
                current_layer = layers.get('current_layer') if isinstance(layers, dict) else None
                total_layers = layers.get('total_layer') if isinstance(layers, dict) else None

                # Calculate remaining time from elapsed + progress
                if status.print_duration and status.print_duration > 0 and progress and progress > 1:
                    elapsed_min = status.print_duration / 60.0
                    remaining_min = round(elapsed_min * (100.0 - progress) / progress)
                    if remaining_min < 0:
                        remaining_min = 0

                conn.execute(
                    text(f"UPDATE printers SET last_seen={sql.now()},"  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
                    " bed_temp=COALESCE(:bed_t,bed_temp),bed_target_temp=COALESCE(:bed_tt,bed_target_temp),"
                    " nozzle_temp=COALESCE(:noz_t,nozzle_temp),nozzle_target_temp=COALESCE(:noz_tt,nozzle_target_temp),"
                    " gcode_state=COALESCE(:gstate,gcode_state),print_stage=COALESCE(:stage,print_stage),"
                    " fan_speed=COALESCE(:fan_speed,fan_speed),nozzle_diameter=COALESCE(:noz_dia,nozzle_diameter)"
                    " WHERE id=:pid"),
                    {"bed_t": bed_t, "bed_tt": bed_tt, "noz_t": noz_t, "noz_tt": noz_tt,
                     "gstate": gstate, "stage": stage, "fan_speed": fan_speed_val,
                     "noz_dia": noz_dia, "pid": self.printer_id})
                record_online_heartbeat(conn, self.printer_id, bed=bed_reading(bed_t))
                observed = firmware.heartbeat(conn, self)

                # ---- Timeseries telemetry (60s inserts during prints) ----
                if gstate in ('RUNNING', 'PRINTING', 'PAUSE', 'PAUSED') and now - self._last_telemetry_insert >= TELEMETRY_INSERT_INTERVAL:
                    self._last_telemetry_insert = now
                    try:
                        conn.execute(
                            text("INSERT INTO printer_telemetry (printer_id, bed_temp, nozzle_temp, bed_target, nozzle_target, fan_speed) VALUES (:pid, :bed_t, :noz_t, :bed_tt, :noz_tt, :fan)"),
                            {"pid": self.printer_id, "bed_t": bed_t, "noz_t": noz_t, "bed_tt": bed_tt, "noz_tt": noz_tt, "fan": fan_speed_val})
                        conn.execute(text(f"DELETE FROM printer_telemetry WHERE recorded_at < {sql.now_offset('-90 days')}"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
                    except Exception as e:
                        log.debug(f"[{self.name}] Telemetry insert: {e}")

                # ---- Environment telemetry (5-min inserts for ACE/chamber sensors) ----
                if status.environment_sensors and now - self._last_env_telemetry >= ENV_TELEMETRY_INTERVAL:
                    self._last_env_telemetry = now
                    try:
                        for idx, (sensor_name, temp_val) in enumerate(status.environment_sensors.items()):
                            conn.execute(
                                text("INSERT INTO ams_telemetry (printer_id, ams_unit, humidity, temperature) VALUES (:pid, :unit, :hum, :temp)"),
                                {"pid": self.printer_id, "unit": idx, "hum": None, "temp": temp_val})
                        conn.execute(text(f"DELETE FROM ams_telemetry WHERE recorded_at < {sql.now_offset('-90 days')}"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
                    except Exception as e:
                        log.debug(f"[{self.name}] Env telemetry insert: {e}")

              self._last_firmware = observed
              live_state_allowed = True
              self._last_heartbeat = now
              self._marked_offline = False

              payload = {
                  'printer_id': self.printer_id, 'bed_temp': bed_t, 'bed_target': bed_tt,
                  'nozzle_temp': noz_t, 'nozzle_target': noz_tt, 'state': gstate,
                  'progress': progress, 'remaining_min': remaining_min,
                  'current_layer': current_layer, 'total_layers': total_layers,
                  'fan_speed': fan_speed_val, 'speed_percent': speed_percent,
              }
              try:
                  ws_push('printer_telemetry', payload)
              except Exception:
                  log.warning("Committed telemetry WebSocket delivery failed")
              if mqtt_republish:
                  try:
                      mqtt_republish.republish_telemetry(self.printer_id, self.name,
                          {key: value for key, value in payload.items() if key != 'printer_id'})
                  except Exception:
                      log.warning("Committed telemetry MQTT delivery failed")

            except Exception:
                log.warning("Telemetry persistence failed; retry on next observation")

        # Keep optional evidence separate and after a successful status commit;
        # reports between heartbeats still refresh live-state freshness.
        if live_state_allowed:
            from modules.printers.monitors.live_state import observe_status
            observe_status(engine, self.printer_id, status, 'moonraker', owner=self)

        internal_state = status.internal_state
        # A cold S1 prep report cannot establish a started print, including via
        # the monitor racing a dispatch whose publish is still unconfirmed.
        if (getattr(getattr(self, 'printer', None), 'is_kobra_s1', False)
                and not self._current_job_db_id and internal_state in ('RUNNING', 'PAUSE')
                and not (getattr(status, 'nozzle_target', 0) > 0)):
            internal_state = self._prev_state or 'UNKNOWN'
        # gklib has states Moonraker doesn't define. One in the middle of a tracked S1 print
        # must not hide its end: a job closes only from RUNNING or PAUSE.
        if (internal_state == 'UNKNOWN' and self._current_job_db_id and self._prev_state
                and getattr(getattr(self, 'printer', None), 'is_kobra_s1', False)):
            internal_state = self._prev_state

        if getattr(status, 'feeding_slot_known', False):
            self._store_feeding_slot(status.feeding_slot, now)

        if getattr(status, 'ace_status', None) is not None:
            self._maybe_sync_ace(status.ace_status, now)

        # ---- Filament slot sync (every 60s) ----
        if getattr(status, "ace_status", None) is None and status.filament_slots and now - self._last_slot_sync >= SLOT_SYNC_INTERVAL:
            self._last_slot_sync = now
            self._sync_filament_slots(status.filament_slots)

        # ---- Filament runout detection ----
        if status.filament_detected is not None:
            if self._prev_filament_detected is True and status.filament_detected is False:
                if internal_state in ("RUNNING",):
                    from core.job_timeline import for_printer
                    for_printer(self.printer_id, "runout")
                    log.warning(f"[{self.name}] Filament runout detected!")
            self._prev_filament_detected = status.filament_detected

        active = internal_state in ('RUNNING', 'PAUSE')
        if not pending_print_ends.retry(self.printer_id, starting=active) and active:
            return
        if pending_print_ends.start_pending(self.printer_id):
            if internal_state == 'UNKNOWN':
                return
            if pending_print_ends.poll_start(self.printer_id, active, status.filename):
                self._current_job_db_id = None
                if self._prev_state in ('RUNNING', 'PAUSE'):
                    self._prev_state = None
            elif active and pending_print_ends.start_pending(self.printer_id):
                self._prev_state = internal_state
                return

        # Detect state change
        if internal_state != self._prev_state:
            if internal_state != "PAUSE":
                from core.job_timeline import close_pause_episode
                close_pause_episode(self.printer_id)
            log.info(f"[{self.name}] State: {self._prev_state} -> {internal_state}")

            # Job started
            if internal_state == "RUNNING" and self._prev_state != "PAUSE":
                self._job_started(status)

            # Job paused
            elif internal_state == "PAUSE":
                if not self._current_job_db_id:
                    self._job_started(status)
                from core.job_timeline import for_printer
                for_printer(self.printer_id, "paused", context={"filename": status.filename,
                            "pause_reason": getattr(status, "error_message", None) or ""})
                log.info(f"[{self.name}] Print paused")

            # Job resumed
            elif internal_state == "RUNNING" and self._prev_state == "PAUSE":
                from core.job_timeline import for_printer
                for_printer(self.printer_id, "resumed")
                log.info(f"[{self.name}] Print resumed")

            # Job ended (was running/paused, now idle/error)
            elif self._prev_state in ("RUNNING", "PAUSE") and internal_state in ("IDLE", "FAILED"):
                raw_terminal = getattr(status, "raw_print_state", "unknown")
                education_terminal_status = {
                    "complete": "completed",
                    "cancelled": "cancelled",
                    "error": "failed",
                }.get(raw_terminal)
                end_status = education_terminal_status or (
                    "completed" if internal_state == "IDLE" else "failed"
                )
                # An S1 can pass through standby on its way to complete, and can land there from
                # an aborted prep. Only a print that printed something finished.
                if (end_status == "completed" and raw_terminal != "complete"
                        and getattr(getattr(self, 'printer', None), 'is_kobra_s1', False)
                        and not status.print_duration):
                    end_status = "cancelled"
                if self._keep_pending_end(end_status, status, education_terminal_status, history):
                    self._prev_state = internal_state
                    return
                education_suppressed = self._job_ended(
                    end_status,
                    status,
                    education_terminal_status=education_terminal_status, history=history,
                )
                if not education_suppressed and self._current_job_db_id:
                    # Nothing committed. Moving on would leave a stale tracked row that makes the
                    # next print look already tracked; the previous state retries this end instead.
                    return
                if not education_suppressed:
                    threading.Thread(target=self._try_dispatch, daemon=True).start()

                # Capture Klipper error message on failure
                if end_status == "failed" and status.error_message:
                    printer_events.record_error(
                        printer_id=self.printer_id,
                        error_code="KLIPPER_ERROR",
                        error_message=status.error_message,
                        source="klipper",
                        severity="error",
                        create_alert=False,  # _job_ended already dispatches alert
                        history=True,
                    )

            self._prev_state = internal_state

        # Progress updates while printing
        if internal_state == "RUNNING" and self._current_job_db_id:
            self._update_progress(status)
    


# ------------------------------------------------------------------
# Main — standalone daemon mode (supervisor entrypoint)
# ------------------------------------------------------------------
def _endpoint(api_host):
    from core.webhook_utils import DeviceDestinationBlocked
    from modules.printers.moonraker_webcam import moonraker_endpoint
    try:
        return moonraker_endpoint(api_host)
    except DeviceDestinationBlocked:
        # Leave a malformed legacy authority to the device client's policy.
        return api_host or "", 80


def _api_key(api_key_raw):
    if not api_key_raw:
        return ""
    try:
        from core.crypto import decrypt
        return decrypt(api_key_raw)
    except Exception as e:
        log.debug(f"Failed to decrypt API key (using raw): {e}")
        return api_key_raw


def _rows():
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT id, name, api_host, api_key, model, machine_type FROM printers "
            "WHERE api_type='moonraker' AND api_host IS NOT NULL AND is_active IS TRUE")
        ).mappings().fetchall()


def _inventory():
    """{printer_id: (fingerprint, (name, host, port, api_key))} for license retirement (B2c)."""
    from core.license_monitor import connection_fingerprint
    inventory = {}
    for row in _rows():
        host, port = _endpoint(row["api_host"])
        api_key = _api_key(row["api_key"] or "")
        inventory[row["id"]] = (connection_fingerprint("moonraker", host, port, api_key, row["model"], row["machine_type"]),
                                (row["name"], host, port, api_key, row["model"], row["machine_type"]))
    return inventory


class _MoonrakerSession(threading.Thread):
    """License fleet lock enabled (B2c): one printer's session. Connects on its own
    thread and retries a failed connect every RECONNECT_INTERVAL; once connected,
    the monitor's poll loop handles reconnection. Never stopped in-process for a
    license or configuration change: the daemon exits and restarts instead."""

    def __init__(self, printer_id, name, host, port, api_key, model=None, machine_type=None):
        super().__init__(name=f"moonraker-session-{name}", daemon=True)
        self.monitor = MoonrakerMonitor(printer_id=printer_id, name=name, host=host, port=port, api_key=api_key, model=model, machine_type=machine_type)
        self._stopped = threading.Event()

    def run(self):
        while not self._stopped.is_set():
            if self.monitor.connect():
                log.info(f"Started Moonraker monitor for {self.monitor.name}")
                poll = self.monitor._thread
                if poll is not None:
                    poll.join()
                return
            log.warning(f"Failed to connect Moonraker monitor for {self.monitor.name}; retrying in {RECONNECT_INTERVAL}s")
            time.sleep(RECONNECT_INTERVAL)

    def stop(self):
        self._stopped.set()
        self.monitor.disconnect()



def _deadline_status(db, row, printer_id):
    from core import license_lock
    if not row.is_active or row.api_type != "moonraker" or not row.api_host:
        return None
    try:
        if license_lock.enabled() and not license_lock.printer_allowed(license_lock.snapshot(db), printer_id, "M"):
            return None
        db.rollback()
        host, port = _endpoint(row.api_host)
        adapter = MoonrakerPrinter(host, port, api_key=_api_key(row.api_key),
                                   model=row.model, machine_type=row.machine_type)
        return adapter.get_status(timeout=POLL_INTERVAL)
    except Exception as exc:
        db.rollback()
        log.warning("No deadline observation for printer %s (%s)", printer_id, type(exc).__name__)
        return None


def _check_control_deadlines(stop_event):
    from sqlalchemy.orm import Session
    from core.db import concrete_engine
    from modules.printers.moonraker_controls import expired_printer_ids, observe_control
    while not stop_event.wait(POLL_INTERVAL):
        try:
            with Session(concrete_engine(engine)) as db:
                ids = expired_printer_ids(db, datetime.now(timezone.utc))
            for printer_id in ids:
                try:
                    with Session(concrete_engine(engine)) as db:
                        row = db.execute(text("SELECT name, is_active, api_type, api_host, api_key, model, machine_type "
                                              "FROM printers WHERE id=:id"), {"id": printer_id}).first()
                        if row is None:
                            db.execute(text("DELETE FROM system_config WHERE key=:key AND NOT EXISTS "
                                            "(SELECT 1 FROM printers WHERE id=:id)"),
                                       {"key": f"pending_control:{printer_id}", "id": printer_id})
                            db.commit()
                            continue
                        observed_at = datetime.now(timezone.utc)
                        status = _deadline_status(db, row, printer_id)
                        observe_control(db, printer_id, row.name, status, observed_at=observed_at)
                except Exception:
                    log.exception("Could not expire the command for printer %s", printer_id)
        except Exception:
            log.exception("Could not check printer command deadlines")


_deadline_thread = None


def start_control_deadlines(stop_event=None):
    """The launcher may retry an empty inventory. Keep one worker per launcher process."""
    global _deadline_thread
    if _deadline_thread is None or not _deadline_thread.is_alive():
        _deadline_thread = threading.Thread(target=_check_control_deadlines,
                                           args=(stop_event or threading.Event(),), daemon=True)
        _deadline_thread.start()


def start_moonraker_monitors():
    """Load Moonraker printers from DB and start monitors (license fleet lock off; see __main__)."""
    from core.monitor_bootstrap import bootstrap_monitor_authority
    bootstrap_monitor_authority()
    start_control_deadlines()
    monitors = []
    try:
        for row in _rows():
            printer_id = row["id"]
            name = row["name"]
            host, port = _endpoint(row["api_host"])
            api_key = _api_key(row["api_key"] or "")

            m = MoonrakerMonitor(printer_id=printer_id, name=name, host=host, port=port, api_key=api_key, model=row["model"], machine_type=row["machine_type"])
            if m.connect():
                monitors.append(m)
                log.info(f"Started Moonraker monitor for {name} ({host}:{port})")
            else:
                log.warning(f"Failed to connect Moonraker monitor for {name} ({host}:{port})")
    except Exception as e:
        log.error(f"Failed to start Moonraker monitors: {e}")
    return monitors

# Supervisor-friendly stop() alias
MoonrakerMonitor.stop = MoonrakerMonitor.disconnect


if __name__ == "__main__":
    from core.schema.bootstrap import configure_orm
    configure_orm()
    from core.job_timeline import start
    start("moonraker_monitor")
    import signal

    from core.interfaces.filament_ownership import log_external_filament_accounting
    log_external_filament_accounting(log)

    shutdown = threading.Event()

    def _shutdown(signum, frame):
        log.info(f"Received signal {signum}, shutting down Moonraker monitors...")
        shutdown.set()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    # License fleet lock enabled: restart retirement (B2c, core.license_monitor).
    # Otherwise the monitors start once (retried every 60 s while none exist), as before.
    from core.license_monitor import run_monitor_process
    from core.monitor_bootstrap import bootstrap_monitor_authority
    bootstrap_monitor_authority()
    start_control_deadlines(shutdown)
    run_monitor_process(engine, _inventory, _MoonrakerSession, start_moonraker_monitors, 'Moonraker', shutdown, log)
    log.info("Moonraker monitor daemon stopped.")
