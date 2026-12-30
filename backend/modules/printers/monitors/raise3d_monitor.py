"""Read-only RaiseTouch monitor. Poll one printer per thread, with no camera discovery."""

from core.monitor_printers import RAISE3D

if __name__ == "__main__":
    from core.log_redaction import install_log_redaction
    install_log_redaction()
    from core.supervised_log import setup_logging
    setup_logging()
    from core.monitor_wait import wait_for_printer
    wait_for_printer(RAISE3D)

import time
import logging
import threading

from sqlalchemy import text

# Resolved at use time: never a stale engine bound at import.
from core.printer_presence import bed_reading, record_online_heartbeat
from core.db import live_engine as engine
from core.db_compat import sql

from core.ws_hub import push_event as ws_push
from modules.notifications.services import monitor_events, republish_telemetry
from modules.printers import firmware
from modules.printers.adapters.raise3d import Raise3DPrinter, Raise3DState
from modules.printers.monitors import connection_issue

log = logging.getLogger(__name__)

POLL_INTERVAL = 10           # seconds between polls
HEARTBEAT_INTERVAL = 10      # seconds between telemetry + last_seen writes
PROGRESS_DB_INTERVAL = 5     # at most one progress write per this many seconds
MAX_CONSECUTIVE_FAILURES = 3  # unanswered polls in a row before OFFLINE is persisted

_ACTIVE = ("PRINTING", "PAUSED")


class Raise3DMonitorThread(threading.Thread):
    """Monitor thread for a single Raise3D printer."""

    def __init__(self, printer_id: int, name: str, host: str, port: int = 10800, api_key: str = ""):
        super().__init__(daemon=True)
        self.printer_id = printer_id
        self.name = name
        self.host = host
        self.client = Raise3DPrinter(host=host, port=port, api_key=api_key)
        self._running = True
        self._consecutive_failures = 0
        self._last_heartbeat = 0
        self._last_state = None
        self._start_witnessed = False
        self._last_filename = None
        self._job_id = None
        self._last_progress = 0.0
        self._last_progress_write = 0
        self._last_telemetry_insert = 0
        self._marked_offline = False
        self._issue_clear_pending = True
        self._offline_written = False  # OFFLINE is in the row now (distinct from the heartbeat flag)
        self._gap_state = None
        self._status_lock = threading.RLock()
        self._retired = False

    def stop(self):
        with self._status_lock:
            self._retired = True
            self._running = False

    def run(self):
        need_identity = True
        while self._running:
            try:
                if need_identity:
                    need_identity = not self._read_identity()
                    if self._retired:
                        break
                status = self.client.get_status()
                # A later read in a partial poll can fail and return UNKNOWN.
                if self.client.last_failure:
                    with self._status_lock:
                        if not self._retired:
                            self._issue_clear_pending = True
                            connection_issue.on_failure(self.printer_id, self.client.last_failure)
                if status.state == Raise3DState.DISCONNECTED:
                    raise ConnectionError()
                self._process_status(status)
                self._consecutive_failures = 0
            except Exception as exc:
                self._start_witnessed = False
                self._consecutive_failures += 1
                if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    need_identity = True
                with self._status_lock:
                    self._gap_state = None
                    if (not self._retired and self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES
                            and not self._offline_written and self._persist_state("OFFLINE", "Offline")):
                        self._marked_offline = self._offline_written = True
                log.warning("Raise3D poll failed for printer %s (%s)", self.printer_id, type(exc).__name__)
            time.sleep(POLL_INTERVAL)

    def _read_identity(self):
        info = self.client.get_system()
        with self._status_lock:
            if not self._retired:
                firmware.reset(self)
                if info:
                    firmware.identity(self, info["firmware_version"])
                else:
                    self._issue_clear_pending = True
                    connection_issue.on_failure(self.printer_id, self.client.last_failure)
        return info is not None

    def _persist_state(self, gstate: str, stage: str) -> bool:
        """Record a non-reading state. Deliberately leaves last_seen alone."""
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE printers SET gcode_state=:gstate, print_stage=:stage WHERE id=:pid"),
                    {"gstate": gstate, "stage": stage, "pid": self.printer_id},
                )
            return True
        except Exception:
            log.warning("State persistence failed; retry on next observation")
            return False

    def _process_status(self, status):
        with self._status_lock:
            if self._retired:
                return
            self._process_status_locked(status)

    def _process_status_locked(self, status):
        """Process polled status: update DB, detect transitions, push events."""
        printer_events = monitor_events()
        from core import pending_print_ends
        starting = status.internal_state in _ACTIVE
        if not pending_print_ends.retry(self.printer_id, starting=starting) and starting:
            return
        if pending_print_ends.start_pending(self.printer_id):
            self._last_progress = self._last_progress_write = 0
            if pending_print_ends.poll_start(self.printer_id, starting,
                                             status.filename, f'raise3d_{status.job_id}' if status.job_id else None, cancel_replaced=True):
                self._last_state = None

        # ----------------------------------------------------------
        # 0. Not a reading: record it, change nothing else
        # ----------------------------------------------------------
        if status.state == Raise3DState.UNKNOWN:
            gstate = status.internal_state
            self._start_witnessed = False
            if self._gap_state != gstate:
                if self._persist_state(gstate, "Unknown"):
                    self._gap_state = gstate
                    self._marked_offline = True  # the next real reading writes its heartbeat at once
                    self._offline_written = False
            return
        if self._issue_clear_pending:
            self._issue_clear_pending = not connection_issue.clear(self.printer_id)
        self._gap_state = None

        # Reuse the shared physical-print identity across pauses, lost polls and restarts.
        from core.job_timeline import close_pause_episode
        from core.physical_print import continuing_print_limit

        state = status.internal_state
        previous = self._last_state
        first_look = previous is None
        witnessed = self._start_witnessed
        self._start_witnessed = state in ("IDLE", "ERROR")
        uid = f"raise3d_{status.job_id}" if status.job_id else None
        same_job = bool(self._job_id and uid == self._job_id)
        if state in _ACTIVE and previous in _ACTIVE and uid and self._job_id and not same_job:
            printer_events.on_print_cancelled(self.printer_id, self._last_filename or "Unknown")
            if pending_print_ends.pending(self.printer_id):
                self._last_state = None
                return
            previous = None

        if state != previous:
            if state != "PAUSED":
                close_pause_episode(self.printer_id)
            if state in _ACTIVE and previous not in _ACTIVE:
                self._last_progress = self._last_progress_write = 0
                self._job_id = uid
                self._last_filename = status.filename
                printer_events.on_print_start(
                    self.printer_id, status.filename or "Unknown", 0, None, status.remaining_minutes,
                    witnessed=witnessed and state == "PRINTING",
                    observed_elapsed=continuing_print_limit(status.time_printing, first_look=first_look),
                    physical_job_id=uid,
                )
            if state == "PAUSED":
                printer_events.on_print_paused(self.printer_id, status.filename)
            elif state == "PRINTING" and previous == "PAUSED":
                printer_events.on_print_resumed(self.printer_id)
            elif state == "IDLE" and (previous in _ACTIVE or first_look):
                # Never apply another job's terminal result to our running row.
                name = self._last_filename or status.filename or "Unknown"
                terminal = status.job_state in ("completed", "stopped")
                if first_look and terminal and uid:
                    # The shared reconciler rejects conflicting IDs, but allows a missing stored ID.
                    with engine.connect() as conn:
                        same_job = conn.execute(text(
                            "SELECT job_id FROM print_jobs WHERE printer_id=:pid AND status='running' LIMIT 2"
                        ), {"pid": self.printer_id}).scalars().all() == [uid]
                if not printer_events.reconcile_unconfirmed_end(self.printer_id, uid, unknown=not (terminal and same_job)):
                    if status.job_state == "completed":
                        printer_events.on_print_complete(self.printer_id, name, status.time_printing, None)
                    else:
                        printer_events.on_print_cancelled(self.printer_id, name)
                self._job_id = None
            elif state == "ERROR":
                message = "The printer reported an error."
                if previous in _ACTIVE:
                    printer_events.on_print_failed(self.printer_id, self._last_filename or "Unknown", message)
                elif first_look:
                    printer_events.reconcile_unconfirmed_end(self.printer_id, None, unknown=True)
                self._job_id = None
                printer_events.record_error(self.printer_id, error_code="RAISE3D_ERROR", error_message=message,
                                            source="raise3d", severity="error", history=True)
            self._last_state = state

        if state in _ACTIVE and status.filename:
            self._last_filename = status.filename
        if state in _ACTIVE and uid and not self._job_id:
            printer_events.remember_physical_job_id(self.printer_id, uid)
            self._job_id = uid

        # 2. Progress (while printing): at most one write per PROGRESS_DB_INTERVAL
        # ----------------------------------------------------------
        if status.state == Raise3DState.PRINTING and status.progress_percent:
            now = time.time()
            if (abs(status.progress_percent - self._last_progress) >= 0.1
                    and now - self._last_progress_write >= PROGRESS_DB_INTERVAL):
                printer_events.on_progress_update(
                    self.printer_id, status.progress_percent, None, None, status.remaining_minutes,
                )
                self._last_progress = status.progress_percent
                self._last_progress_write = now

        # ----------------------------------------------------------
        # 3. Telemetry + heartbeat (throttled). The first extruder is the nozzle: the existing row,
        #    telemetry table and websocket payload have no place for a second one.
        # ----------------------------------------------------------
        live_state_allowed = True
        if self._marked_offline or time.time() - self._last_heartbeat >= HEARTBEAT_INTERVAL:
            live_state_allowed = False
            try:
                with engine.begin() as conn:
                    bed_t = status.bed_temp
                    bed_tt = status.bed_target
                    noz_t = status.nozzle_temp
                    noz_tt = status.nozzle_target
                    gstate = status.internal_state
                    progress = status.progress_percent
                    fan_speed_val = None  # fan speed units are unconfirmed

                    if status.state == Raise3DState.PRINTING:
                        stage = "Printing"
                    elif status.state == Raise3DState.PAUSED:
                        stage = "Paused"
                    elif status.state == Raise3DState.ERROR:
                        stage = "Error"
                    elif status.finished:
                        stage = "Finished"
                    elif noz_tt and noz_tt > 0:
                        stage = "Heating hotend"
                    elif bed_tt and bed_tt > 0:
                        stage = "Heating bed"
                    else:
                        stage = "Idle"

                    conn.execute(
                        text(f"UPDATE printers SET last_seen={sql.now()},"  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
                        " bed_temp=:bed_t,bed_target_temp=:bed_tt,"
                        " nozzle_temp=:noz_t,nozzle_target_temp=:noz_tt,"
                        " gcode_state=COALESCE(:gstate,gcode_state),print_stage=COALESCE(:stage,print_stage),"
                        " fan_speed=COALESCE(:fan_speed,fan_speed) WHERE id=:pid"),
                        {"bed_t": bed_t, "bed_tt": bed_tt, "noz_t": noz_t, "noz_tt": noz_tt,
                         "gstate": gstate, "stage": stage, "fan_speed": fan_speed_val, "pid": self.printer_id}
                    )
                    record_online_heartbeat(conn, self.printer_id, bed=bed_reading(bed_t))
                    observed = firmware.heartbeat(conn, self)

                    if gstate in ('PRINTING', 'PAUSED') and time.time() - self._last_telemetry_insert >= 60:
                        self._last_telemetry_insert = time.time()
                        try:
                            conn.execute(
                                text("INSERT INTO printer_telemetry (printer_id, bed_temp, nozzle_temp, bed_target, nozzle_target, fan_speed) VALUES (:pid, :bed_t, :noz_t, :bed_tt, :noz_tt, :fan)"),
                                {"pid": self.printer_id, "bed_t": bed_t, "noz_t": noz_t, "bed_tt": bed_tt, "noz_tt": noz_tt, "fan": fan_speed_val}
                            )
                            conn.execute(text(f"DELETE FROM printer_telemetry WHERE recorded_at < {sql.now_offset('-90 days')}"))  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
                        except Exception as exc:
                            log.debug("Raise3D telemetry insert failed (%s)", type(exc).__name__)

                self._last_firmware = observed
                live_state_allowed = True
                self._last_heartbeat = time.time()
                self._marked_offline = False
                self._offline_written = False

                payload = {
                    'printer_id': self.printer_id, 'bed_temp': bed_t, 'bed_target': bed_tt,
                    'nozzle_temp': noz_t, 'nozzle_target': noz_tt, 'state': gstate,
                    'progress': progress, 'remaining_min': status.remaining_minutes,
                    'current_layer': None, 'total_layers': None,
                    'fan_speed': fan_speed_val,
                }
                try:
                    ws_push('printer_telemetry', payload)
                except Exception:
                    log.warning("Committed telemetry WebSocket delivery failed")
                try:
                    republish_telemetry(self.printer_id, self.name,
                                        {key: value for key, value in payload.items() if key != 'printer_id'})
                except Exception:
                    log.warning("Committed telemetry MQTT delivery failed")

            except Exception:
                log.warning("Telemetry persistence failed; retry on next observation")

        # Optional evidence stays separate and after a successful status commit.
        if live_state_allowed:
            from modules.printers.monitors.live_state import observe_status
            observe_status(engine, self.printer_id, status, 'raise3d', owner=self)


# ------------------------------------------------------------------
# Daemon wiring (license retirement, startup)
# ------------------------------------------------------------------
def _rows():
    with engine.connect() as conn:
        return conn.execute(
            text(RAISE3D.rows)
        ).mappings().fetchall()


def _inventory():
    from core.crypto import decrypt
    from core.license_monitor import connection_fingerprint
    inventory = {}
    for row in _rows():
        key = decrypt(row["api_key"]) or ""
        inventory[row["id"]] = (connection_fingerprint("raise3d", row["api_host"], key),
                                (row["name"], row["api_host"], key))
    return inventory


def _session(printer_id, name, host, api_key):
    return Raise3DMonitorThread(printer_id, name, host, api_key=api_key)


def start_raise3d_monitors():
    from core.monitor_bootstrap import bootstrap_monitor_authority
    bootstrap_monitor_authority()
    threads = []
    try:
        for pid, (_, args) in _inventory().items():
            thread = _session(pid, *args)
            thread.start()
            threads.append(thread)
    except Exception as exc:
        log.error("Raise3D startup failed (%s)", type(exc).__name__)
    return threads


if __name__ == "__main__":
    from core.schema.bootstrap import configure_orm
    configure_orm()
    from core.job_timeline import start
    start("raise3d_monitor")
    import signal

    from core.interfaces.filament_ownership import log_external_filament_accounting
    log_external_filament_accounting(log)

    shutdown = threading.Event()

    def _shutdown(signum, frame):
        log.info(f"Received signal {signum}, shutting down Raise3D monitors...")
        shutdown.set()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    # License fleet lock enabled: restart retirement (B2c, core.license_monitor).
    # Otherwise the monitors start once (retried every 60 s while none exist), as before.
    from core.license_monitor import run_monitor_process
    run_monitor_process(engine, _inventory, _session, start_raise3d_monitors, 'Raise3D', shutdown, log)
    log.info("Raise3D monitor daemon stopped.")
