"""
PrinterMonitor — single-printer MQTT connection manager.

Handles connect/disconnect, MQTT state merging, telemetry DB writes,
progress tracking, spool level checks, and state-transition dispatch.
Job lifecycle and telemetry parsing helpers are in mqtt_job_lifecycle.py
and mqtt_telemetry.py respectively.
"""

from core import pending_print_ends
from core.ports import CONTAINER_API_PORT
from core.base import AlertType, AlertSeverity

import os
import sys
sys.path.insert(0, os.environ.get('BACKEND_PATH', '/app/backend'))

import json
import logging
import time
from time import monotonic
from urllib.parse import quote as urlquote
from datetime import datetime, timezone
from threading import Thread, Lock, Event
from typing import Dict, Optional, Any

import core.crypto as crypto
from modules.printers.adapters.bambu import BambuPrinter
from modules.printers.bambu_hms_bundle import prefix_from_serial
from modules.printers.connection_reasons import reason_for_mqtt_refusal
from modules.printers.monitors import connection_issue
# Resolved at call time: never a stale get_db bound at import.
from core.db_live import live_get_db as get_db
from core.db_compat import sql
from modules.printers.monitors.mqtt_telemetry import (
    resolve_stage_label,
    parse_lights,
    parse_ams_env,
    parse_h2d_nozzles,
    h2d_extruder_temperatures,
    finite_nozzle_measurement,
    parse_bambu_speed,
    parse_h2d_external_spools,
    ota_product_name,
)
from modules.printers.monitors.mqtt_job_lifecycle import (
    record_job_started,
    record_job_ended,
)

try:
    import modules.notifications.mqtt_republish as mqtt_republish
except ImportError:
    mqtt_republish = None
try:
    from core.ws_hub import push_event as ws_push
except ImportError:
    def ws_push(*a, **kw): pass

log = logging.getLogger('mqtt_monitor')


# Failed AMS inventory syncs retry on later heartbeats with exponential backoff.
AMS_SYNC_MAX_ATTEMPTS = 5
AMS_SYNC_RETRY_BASE_SECONDS = 10
AMS_SYNC_RETRY_MAX_SECONDS = 300

MONITOR_STARTED_AT = datetime.now(timezone.utc)

# A failed reconciliation retries on later reports, backing off because each attempt
# opens a connection under self._lock and can wait out the database busy timeout.
RECOVERY_RETRY_BASE_SECONDS = 10
RECOVERY_RETRY_MAX_SECONDS = 300


def _ams_report_digest(report) -> str:
    """Content hash of a reported AMS list (key order independent)."""
    import hashlib
    # Repeated equal readings keep their retry budget regardless of receipt time.
    return hashlib.sha256(json.dumps(report, sort_keys=True, default=lambda v: 'receipt' if isinstance(v, datetime) else str(v)).encode()).hexdigest()


class PrinterMonitor:
    """Monitors a single printer's MQTT stream."""

    def __init__(self, printer_id: int, name: str, ip: str, serial: str, access_code: str, *, configured_h3c=False, configured_p3c=False, stored_rack=False):
        self._monitor_started_at = MONITOR_STARTED_AT
        self._configured_h3c = configured_h3c
        self._configured_p3c = configured_p3c
        self._rack_rows_stored = stored_rack
        self.printer_id = printer_id
        self.name = name
        self.ip = ip
        self.serial = serial
        self.access_code = access_code

        self._bambu: Optional[BambuPrinter] = None
        self._state: Dict[str, Any] = {}
        self._last_gcode_state: Optional[str] = None
        self._start_witnessed = False
        self._current_job_id: Optional[int] = None
        self._linked_job_id: Optional[int] = None  # Linked scheduled job from jobs table
        self._last_progress_update: float = 0
        self._last_committed_progress = None
        self._camera_discovered: bool = False
        self._lock = Lock()
        self._status_received = Event()
        self._state_retained = False
        self._reconciled_row = None
        self._recovery_pending = False
        self._recovery_failures = 0
        self._recovery_retry_at = 0.0
        self._pending_running_state = None
        self._pending_hms_terminal = None
        self._connection_generation = 0
        self._live_mqtt_generation = 0
        self._live_mqtt_state = None
        self._connection_retired = False
        self._transport_offline = False
        from modules.printers.monitors.restart_question import initialize
        initialize(self, sys.modules[__name__])

    def connect(self) -> bool:
        """Connect to printer MQTT.

        Behind `ODIN_TELEMETRY_V2=1`, the monitor uses V2's
        BambuTelemetryAdapter but dumps the parsed section back to a
        dict so the existing _on_status() domain logic — which reads
        `status.raw_data['print']` — continues to work unchanged.
        """
        from modules.printers.telemetry.feature_flag import is_v2_enabled

        self._status_received.clear()
        try:
            if is_v2_enabled():
                return self._connect_v2()
            generation = self._begin_connection()
            self._bambu = BambuPrinter(
                h3c=self._configured_h3c,
                printer_id=self.printer_id,
                ip=self.ip,
                serial=self.serial,
                access_code=self.access_code,
                on_status_update=lambda status: self._on_status(status, generation),
                on_connection_change=lambda: self._reset_live_connection(generation),
                on_firmware=lambda info, retained: self._on_firmware(info, generation, retained),
                on_product_name=lambda product, retained: self._on_product_name(product, generation, retained),
                client_id=f"odin_{self.printer_id}_{int(time.time())}"
            )
            if self._bambu.connect():
                connection_issue.clear(self.printer_id)
                log.info(f"[{self.name}] Connected")
                try:
                    self._recover_orphaned_jobs()
                except Exception:
                    # A connected session the caller discards must not keep running.
                    self._bambu.disconnect()
                    self._bambu = None
                    raise
                return True
            else:
                connection_issue.record(self.printer_id, getattr(self._bambu, "connect_failure", None))
                log.error(f"[{self.name}] Connection failed")
                return False
        except Exception as e:
            connection_issue.clear(self.printer_id)
            log.error(f"[{self.name}] Connection error: {type(e).__name__}")
            return False

    def _on_firmware(self, info, generation, retained):
        from modules.printers.firmware import identity
        modules = info.get('module') if isinstance(info, dict) else None
        if retained or not isinstance(modules, list) or info.get("command") != "get_version":
            return
        with self._lock:
            if generation != self._connection_generation or self._connection_retired:
                return
            for module in modules:
                if isinstance(module, dict) and module.get('name') == 'ota':
                    identity(self, module.get('sw_ver'), module.get('new_ver'))
                    break

    def _on_product_name(self, product, generation, retained=False):
        from modules.printers.monitors.nozzle_observations import p3c_identity
        from modules.printers.printer_models import RACK_LAYOUTS, bambu_model_name, rack_layout, rack_model_identity
        if not product:
            return
        with self._lock:
            if generation != self._connection_generation or self._connection_retired:
                return
            override = p3c_identity(self, fresh_name=product if retained is False else None)
            if retained is not False and (override or rack_layout(product) == RACK_LAYOUTS['P3C']):
                return
            if override and not getattr(self, '_fresh_model', None):
                return
            newly_identified = not getattr(self, '_identified_h3c', False)
            layout = rack_layout(override or product)
            if override:
                product = override
                newly_identified = layout != getattr(self, '_rack_layout', None)
                self._rack_layout = layout
                self._identified_h3c = False
                self._state.pop('printer_type', None)
                if product == 'P3C':
                    self._feeding_slot = None
                    getattr(self, '_display_facts', {}).pop('feeding_slot', None)
            # A P3C name belongs only to this connection's fresh evidence.
            self._reported_model = None if product == 'P3C' else product
            rack = rack_model_identity(product)
            if rack and newly_identified and getattr(self, '_inventory_ams_units', None):
                from modules.printers.telemetry.bambu.ams_identity import inventory_report
                ams = self._state.get('ams', {})
                self._note_ams_report(inventory_report(self._inventory_ams_units, ams.get('tray_exist_bits'), layout=layout))
            if rack:
                self._rack_layout = layout
                self._identified_h3c = layout.model == 'H3C'
            elif rack is False:
                self._unconfirmed_nozzle_report = None
            if override or rack or (rack is False and (self._rack_rows_stored or getattr(self, '_pending_rack_ids', None))):
                # The rack can arrive before get_version, with no further status delta.
                from core.printer_identity_audit import lock_printer_identity, observe_printer_identity
                from modules.printers.monitors.nozzle_observations import observe, persist
                try:
                    held = getattr(self, '_unconfirmed_nozzle_report', None)
                    if rack and held:
                        from types import SimpleNamespace
                        packet, received = held
                        observe(self, packet, SimpleNamespace(mqtt_received_at=received), sys.modules[__name__])
                        if layout.model == 'P3C':
                            from modules.printers.monitors.mqtt_telemetry import p3c_temperatures
                            temperatures = p3c_temperatures(packet)
                            if temperatures:
                                self._state['nozzle_temper'] = temperatures[0]
                                if temperatures[1] is not None:
                                    self._state['nozzle_target_temper'] = temperatures[1]
                    with get_db() as conn:
                        locked = observe_printer_identity(conn, self.printer_id, 'machine_type', bambu_model_name(product))
                        if override and override != 'P3C':
                            from modules.printers.monitors.mqtt_status import replace_p3c_model
                            locked = replace_p3c_model(conn, self.printer_id, override) or locked
                        if not locked and (not rack or getattr(self, '_pending_installed_nozzles', None)
                                           or getattr(self, '_pending_rack_filaments', None)):
                            # persist merges pending observations with stored nozzles and rack slots.
                            lock_printer_identity(conn, self.printer_id)
                        unconfirmed_filaments = persist(conn, self, first_rack=None if rack else set())
                        conn.commit()
                        if override:  # A reconnect can come before the next heartbeat reads the record again.
                            self._stored_models = (override,)
                    self._unconfirmed_nozzle_report = None
                    if not rack:
                        self._rack_rows_stored = False
                        self._pending_rack_ids = None
                    self._pending_installed_nozzles = {}
                    self._pending_rack_filaments = unconfirmed_filaments
                except Exception:
                    log.warning('[%s] Rack identification will retry on heartbeat', self.name)

    def _connect_v2(self) -> bool:
        """V2 path — BambuTelemetryAdapter with a shim that mimics the
        legacy PrinterStatus just enough for _on_status to read
        raw_data['print']."""
        from modules.printers.telemetry.bambu.adapter import (
            BambuAdapterConfig,
            BambuTelemetryAdapter,
        )
        from modules.printers.telemetry.bambu.broker_policy import (
            resolve_bambu_broker_config,
        )
        from modules.printers.telemetry.events import BambuInfoEvent, BambuReportEvent, ConnectionEvent
        generation = self._begin_connection()

        class _LegacyStatusShim:
            """Minimal legacy-PrinterStatus shape. Only raw_data is read."""
            def __init__(self, section_dict, mqtt_retained, received_at):
                self.mqtt_received_at = received_at
                self.raw_data = {"print": section_dict}
                self.mqtt_retained = mqtt_retained

        on_status = self._on_status

        def emit(item):
            if isinstance(item, BambuReportEvent):
                # model_dump() preserves the same keys legacy saw
                section_dict = item.section.model_dump(exclude_unset=True)
                on_status(_LegacyStatusShim(section_dict, item.mqtt_retained, item.ts), generation)
            elif isinstance(item, BambuInfoEvent):
                info = item.section.model_dump()
                self._on_firmware(info, generation, item.mqtt_retained)
                self._on_product_name(ota_product_name(info), generation, item.mqtt_retained)
            elif isinstance(item, ConnectionEvent) and item.kind == "connected":
                if not self._reset_live_connection(generation):
                    return
                adapter = getattr(self, '_v2_adapter', None)
                if adapter is not None and hasattr(adapter, 'request_full_status'):
                    adapter.request_full_status()
                if adapter is not None and hasattr(adapter, 'request_version'):
                    adapter.request_version()
            elif isinstance(item, ConnectionEvent) and item.kind in ("disconnected", "error"):
                with self._lock:
                    if generation != self._connection_generation or self._connection_retired:
                        return
                    from modules.printers.monitors.live_state import invalidate_mqtt
                    # A refusal is followed by a disconnect. Only the refusal carries a reason.
                    if item.kind == "error":
                        code = getattr(self._v2_adapter, "connect_refusal", None)
                        connection_issue.record(self.printer_id, reason_for_mqtt_refusal(code))
                    # Clear attention with the OFFLINE row below.
                    invalidate_mqtt(self, sys.modules[__name__], clear_attention=False)
                    self._transport_offline = True
                    try:
                        with get_db() as conn:
                            conn.execute("UPDATE printers SET gcode_state='OFFLINE',print_stage='Offline' WHERE id=?", (self.printer_id,))
                            from core.printer_display_facts import remove_attention
                            remove_attention(conn, self.printer_id)
                            conn.commit()
                    except Exception:
                        log.warning("Offline state persistence failed; retry on next connection check")

        endpoint = resolve_bambu_broker_config(
            self.ip, printer_id=f"monitor-{self.printer_id}",
        )
        config = BambuAdapterConfig(
            printer_id=f"monitor-{self.printer_id}",
            serial=self.serial,
            host=endpoint.host,
            port=endpoint.port,
            use_tls=endpoint.use_tls,
            access_code=self.access_code,
        )
        self._v2_adapter = BambuTelemetryAdapter(config, emitter=emit)
        started = False
        try:
            self._v2_adapter.start()
            started = True
            log.info(f"[{self.name}] Monitor started (V2)")
            self._recover_orphaned_jobs()
            return True
        except Exception as e:
            if not started:
                connection_issue.clear(self.printer_id)
            log.error(f"[{self.name}] V2 connection error: {type(e).__name__}")
            # The caller discards this monitor; a started session must not keep
            # holding one of the printer's MQTT slots (same as the legacy path).
            adapter, self._v2_adapter = self._v2_adapter, None
            try:
                adapter.stop()
            except Exception:
                log.warning(f"[{self.name}] V2 session stop after a failed connect was not confirmed")
            return False

    def _recover_orphaned_jobs(self):
        """Close any 'running' jobs in the DB if the printer is not actually printing."""
        # Wait before taking a lock or opening a transaction needed by callbacks.
        self._status_received.wait(3)
        with self._lock:
            self._reconcile_running_rows()

    def _reconcile_running_rows(self):
        """Caller holds self._lock (not reentrant; the status callback holds it too)."""
        if pending_print_ends.pending(self.printer_id):
            return
        # No report yet says nothing about the printer, and a retained one can predate this
        # print, so neither proves an end: every row stays until a live report arrives.
        state = self._state.get('gcode_state')
        if not state or (self._state_retained and state in ('FINISH', 'FAILED', 'IDLE')) or time.time() < self._recovery_retry_at:
            self._recovery_pending = True
            return
        self._recovery_pending = False
        from modules.printers.monitors.restart_question import handle
        if handle(self, sys.modules[__name__]):
            return
        ended_state = self._recover_rows()
        if ended_state is None:
            if not self._recovery_pending:
                self._recovery_failures = 0
            return
        # Past the recovery transaction: record_job_ended opens its own. The live
        # mapping decides completed/failed/cancelled, exactly as for a watched end.
        identifier = self._reconciled_row = self._current_job_id
        try:
            self._on_state_change('RUNNING', ended_state)
        except Exception as e:
            log.error(f"[{self.name}] Recovered print end failed: {e}")
            self._current_job_id = None
            self._linked_job_id = None
            if self._row_still_running(identifier):
                self._retry_recovery_later()
                return
        # A recorded observation owns the result even if the next packet is IDLE.
        # A policy refusal, on the other hand, may intentionally leave a row open.
        delay = pending_print_ends.retry_delay(self.printer_id)
        if delay is not None:
            self._recovery_pending = True
            self._recovery_failures += 1
            self._recovery_retry_at = time.time() + delay
        else:
            self._recovery_failures = 0

    def _retry_recovery_later(self):
        self._recovery_pending = True
        self._recovery_failures += 1
        self._recovery_retry_at = time.time() + min(
            RECOVERY_RETRY_BASE_SECONDS * 2 ** (self._recovery_failures - 1), RECOVERY_RETRY_MAX_SECONDS)

    def _row_still_running(self, identifier):
        try:
            with get_db() as conn:
                row = conn.execute('SELECT status FROM print_jobs WHERE id=?', (identifier,)).fetchone()
            return row is not None and row[0] == 'running'
        except Exception:
            return True  # Unreadable is not closed; the retry reads it again.

    def _recover_rows(self):
        """Reconcile running rows with the known state; a returned state is a print to end."""
        ended_state = None
        try:
            with get_db() as conn:
                cur = conn.cursor()
                rows = cur.execute(
                    "SELECT id, job_name, started_at, filename, scheduled_job_id FROM print_jobs "
                    "WHERE printer_id = ? AND status = 'running' ORDER BY id",
                    (self.printer_id,)
                ).fetchall()
                if not rows:
                    return None
                gcode_state = self._state.get('gcode_state', '')
                from core.registry import registry

                policy = registry.get_provider("EducationPolicyProvider")
                from core.dispatch_observations import generic_observation_reserved,prepare_generic_observation
                incoming_name=self._state.get('subtask_name')
                incoming=policy.classify_monitor_observation(conn,printer_id=self.printer_id,observed_filename=incoming_name) if policy else None
                education_sensitive=bool(incoming and (incoming.get('education_owned') or incoming.get('education_reserved')))
                if generic_observation_reserved(conn,printer_id=self.printer_id,observed_filename=incoming_name):
                    # Unresolved physical attempts cannot be closed from idle or an unrelated task.
                    resumed=None
                    if not education_sensitive and gcode_state in ('RUNNING','PAUSE','FINISH','FAILED'):
                        identifier=prepare_generic_observation(conn,printer_id=self.printer_id,observed_filename=incoming_name)
                        if identifier is not None:
                            from modules.printers.monitors.mqtt_job_lifecycle import load_mqtt_start_weights
                            resumed=(identifier,conn.execute('SELECT scheduled_job_id FROM print_jobs WHERE id=?',(identifier,)).fetchone()[0],
                                     load_mqtt_start_weights(conn,identifier))
                    conn.commit()
                    log.info('[%s] Retained dispatch evidence protected during recovery',self.name)
                    if resumed is None:
                        return None
                    self._current_job_id,self._linked_job_id,self._start_spool_weights=resumed
                    return gcode_state if gcode_state in ('FINISH','FAILED') else None
                # A first-seen end naming the latest row is that print ending, so the live
                # path can map its outcome. Anything less proven keeps the idle outcome below.
                if (gcode_state in ('FINISH', 'FAILED') and not education_sensitive
                        and incoming_name and incoming_name == rows[-1][1]):
                    classification = (
                        policy.classify_monitor_observation(
                            conn,
                            printer_id=self.printer_id,
                            print_job_id=rows[-1][0],
                            observed_filename=rows[-1][1] or rows[-1][3],
                        )
                        if policy
                        else None
                    )
                    if not (classification and (
                        classification.get("education_owned")
                        or classification.get("education_reserved")
                    )):
                        ended_state = gcode_state
                if gcode_state in ('RUNNING', 'PAUSE') or ended_state:
                    # Printer is actually printing — resume tracking the most recent job
                    latest = rows[-1]
                    classification = (
                        policy.classify_monitor_observation(
                            conn,
                            printer_id=self.printer_id,
                            print_job_id=latest[0],
                            observed_filename=latest[1] or latest[3],
                        )
                        if policy
                        else None
                    )
                    if classification and (
                        classification.get("education_owned")
                        or classification.get("education_reserved")
                    ):
                        claimed = policy.claim_monitor_observation(
                            conn,
                            print_job_id=latest[0],
                            printer_id=self.printer_id,
                            observed_filename=latest[1] or latest[3],
                        )
                        if claimed.get("authorized") or (
                            claimed.get("education_reserved")
                            and not claimed.get("education_owned")
                        ):
                            self._current_job_id = latest[0]
                            self._linked_job_id = claimed.get("job_id")
                            log.info(
                                "[%s] Resumed Education/quarantined observation %s",
                                self.name,
                                latest[0],
                            )
                    else:
                        self._current_job_id = latest[0]
                        self._linked_job_id = latest[4]
                        if ended_state:
                            from modules.printers.monitors.mqtt_job_lifecycle import load_mqtt_start_weights
                            self._start_spool_weights = load_mqtt_start_weights(conn, latest[0])
                        log.info(f"[{self.name}] Resumed tracking job {latest[0]} ({latest[1]})")
                    # Close any older orphaned jobs
                    for row in rows[:-1]:
                        classification = (
                            policy.classify_monitor_observation(
                                conn,
                                printer_id=self.printer_id,
                                print_job_id=row[0],
                                observed_filename=row[1] or row[3],
                            )
                            if policy
                            else None
                        )
                        if classification and (
                            classification.get("education_owned")
                            or classification.get("education_reserved")
                        ):
                            log.error(
                                "[%s] Refusing ambiguous Education orphan closure for %s",
                                self.name,
                                row[0],
                            )
                            continue
                        cur.execute(  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- verified safe — params bound via ?, f-string interpolates only sql.* dialect helpers or allowlisted symbols
                            f"UPDATE print_jobs SET status = 'cancelled', ended_at = {sql.now()} WHERE id = ?",
                            (row[0],))
                        log.info(f"[{self.name}] Closed stale duplicate job {row[0]} ({row[1]})")
                else:
                    # Printer is idle — close all orphaned jobs
                    for row in rows:
                        classification = (
                            policy.classify_monitor_observation(
                                conn,
                                printer_id=self.printer_id,
                                print_job_id=row[0],
                                observed_filename=row[1] or row[3],
                            )
                            if policy
                            else None
                        )
                        if classification and (
                            classification.get("education_owned")
                            or classification.get("education_reserved")
                        ):
                            terminal_status = {
                                "FINISH": "completed",
                                "FAILED": "failed",
                            }.get(gcode_state)
                            if terminal_status:
                                result = policy.terminal_monitor_observation(
                                    conn,
                                    print_job_id=row[0],
                                    printer_id=self.printer_id,
                                    terminal_status=terminal_status,
                                )
                                log.info(
                                    "[%s] Education orphan terminal result for %s: %s",
                                    self.name,
                                    row[0],
                                    result,
                                )
                            else:
                                log.error(
                                    "[%s] Ambiguous state %s; Education orphan %s left unchanged",
                                    self.name,
                                    gcode_state or "IDLE",
                                    row[0],
                                )
                            continue
                        cur.execute(  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- verified safe — params bound via ?, f-string interpolates only sql.* dialect helpers or allowlisted symbols
                            f"UPDATE print_jobs SET status = ?, ended_at = {sql.now()} WHERE id = ?",
                            ("completed",row[0]))
                        log.info(f"[{self.name}] Closed orphaned job {row[0]} ({row[1]}) — printer is {gcode_state or 'idle'}")
                from core.job_terminal_observations import claim_terminal, terminal_event
                recovered_events=[]
                for row in rows:
                    claim_terminal(conn,row[0])
                    item=terminal_event(conn,row[0])
                    if item is not None:recovered_events.append(item)
                conn.commit()
                from core.job_timeline import enqueue
                for item in recovered_events:enqueue(item)
                return ended_state
        except Exception as e:
            log.error(f"[{self.name}] Orphaned job recovery failed: {e}")
            # Rows are unchanged, and recovery would not otherwise run again this connect.
            self._retry_recovery_later()
            if ended_state:
                self._current_job_id = None
                self._linked_job_id = None
        return None

    def _begin_connection(self):
        with self._lock:
            self._connection_generation += 1
            self._connection_retired = False
            self._fresh_model = None
            from modules.printers.monitors.live_state import invalidate_mqtt
            invalidate_mqtt(self, sys.modules[__name__])
            # A held AMS list belongs to the previous connection; the printer
            # re-reports it after pushall.
            self._reset_pending_ams()
            if getattr(self, '_identified_h3c', False) or getattr(self, '_rack_layout', None):
                self._inventory_ams_units = []
            return self._connection_generation

    def _reset_live_connection(self, generation):
        """Paho can reconnect the same adapter without replacing its generation."""
        with self._lock:
            if generation != self._connection_generation or self._connection_retired:
                return False
            # V2 only calls here on success. Legacy also calls on disconnect
            # and refusal, including Paho retries after connect() has returned.
            connected = self._bambu is None or self._bambu._connected
            if connected:
                connection_issue.clear(self.printer_id)
            elif self._bambu.connect_failure:
                connection_issue.record(self.printer_id, self._bambu.connect_failure)
            self._fresh_model = None
            from modules.printers.monitors.live_state import invalidate_mqtt
            invalidate_mqtt(self, sys.modules[__name__])
            if connected:
                from uuid import uuid4
                self._display_session = uuid4().hex
            return True

    def _ams_sync_warning_due(self, reason, now):
        # Preserve per-reason throttles across reports/reconnects. Expire old
        # entries so changing association IDs cannot grow this state forever.
        recent = {key: stamp for key, stamp in getattr(self, '_ams_warning_times', {}).items()
                  if now - stamp < 60}
        self._ams_warning_times = recent
        if reason in recent:
            return False
        recent[reason] = now
        return True

    def _reset_pending_ams(self, report=None):
        """Clear the held AMS list and all retry state (new connection or committed sync)."""
        self._pending_ams_report = report
        self._pending_ams_digest = None if report is None else _ams_report_digest(report)
        self._ams_dropped_digest = None
        self._ams_sync_failures = 0
        self._ams_sync_retry_at = 0.0

    def _note_ams_report(self, report):
        """Hold a reported AMS list for the next heartbeat sync.

        Identical contents (by hash) keep the current backoff state, so a
        printer re-sending the same list cannot reset the attempt counter; a
        list dropped after AMS_SYNC_MAX_ATTEMPTS is not retried until its
        contents change or the connection is replaced.
        """
        digest = _ams_report_digest(report)
        if digest == getattr(self, '_ams_dropped_digest', None):
            return
        if getattr(self, '_pending_ams_report', None) is not None and digest == getattr(self, '_pending_ams_digest', None):
            self._pending_ams_report = report
            return
        self._pending_ams_report = report
        self._pending_ams_digest = digest
        self._ams_dropped_digest = None
        self._ams_sync_failures = 0
        self._ams_sync_retry_at = 0.0

    def disconnect(self):
        """Disconnect from printer."""
        with self._lock:
            self._connection_retired = True
            self._connection_generation += 1
            from modules.printers.monitors.live_state import invalidate_mqtt
            invalidate_mqtt(self, sys.modules[__name__])
        if self._bambu:
            self._bambu.disconnect()
            self._bambu = None
            log.info(f"[{self.name}] Disconnected")
        # V2 path
        v2 = getattr(self, "_v2_adapter", None)
        if v2 is not None:
            v2.stop()
            self._v2_adapter = None
            log.info(f"[{self.name}] Disconnected (V2)")

    def _trigger_reschedule(self):
        """Fire-and-forget POST to /api/scheduler/run so bumped jobs get reassigned."""
        def _do():
            try:
                import urllib.request
                api_key = os.environ.get('API_KEY', '')
                req = urllib.request.Request(  # nosemgrep: python.lang.security.audit.insecure-transport.urllib.insecure-request-object.insecure-request-object -- by design — MQTT printer adapter, local LAN only
                    f'http://localhost:{CONTAINER_API_PORT}/api/scheduler/run',
                    data=b'{}',
                    headers={'Content-Type': 'application/json', 'X-API-Key': api_key},
                    method='POST'
                )
                from core.itar import is_itar_mode
                if is_itar_mode():
                    # ODIN's own API on this machine: never through a proxy. urlopen reads
                    # HTTP_PROXY and does not exempt localhost, so the request and its
                    # X-API-Key header would go to the proxy.
                    urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5)
                else:
                    urllib.request.urlopen(req, timeout=5)  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- verified safe — connects to admin-configured printer URLs, SSRF-checked at config time
                log.info(f"[{self.name}] Triggered scheduler re-run after bump")
            except Exception as e:
                log.debug(f"[{self.name}] Scheduler trigger failed (non-critical): {e}")
        Thread(target=_do, daemon=True).start()

    def _dispatch_alert(self, alert_type: AlertType, severity: AlertSeverity, title: str,
                        message: str = "", job_id: int = None, spool_id: int = None,
                        metadata: dict = None):
        """Use the shared scoped alert policy in monitor processes too."""
        from modules.notifications.alert_dispatch import dispatch_alert
        return dispatch_alert(alert_type, severity, title, message,
            printer_id=self.printer_id, job_id=job_id, spool_id=spool_id, metadata=metadata)

    def _on_status(self, status, generation=None):
        from modules.printers.monitors.mqtt_status import handle_status
        return handle_status(self, status, generation, sys.modules[__name__])

    def _on_state_change(self, old_state: Optional[str], new_state: str):
        """Handle print state transitions."""
        log.info(f"[{self.name}] State: {old_state} -> {new_state}")

        from core.job_timeline import for_printer
        if not getattr(self, '_restart_blocks_rows', False):
            # Entering RUNNING or PAUSE without a tracked job = new job
            if new_state in ('RUNNING', 'PAUSE') and (
                    not self._current_job_id or pending_print_ends.pending(self.printer_id)):
                if old_state in (None, 'IDLE', 'FINISH', 'FAILED', 'PREPARE', 'PAUSE'):
                    self._job_started(witnessed=old_state not in (None, 'PAUSE') and self._start_witnessed)

            # First-seen FINISH/FAILED, nothing tracked: the print may have ended unwatched.
            # Recovery runs only once per connect and a status can arrive after its wait.
            elif new_state in ('FINISH', 'FAILED') and old_state is None and not self._current_job_id:
                self._reconcile_running_rows()

            # RUNNING/PAUSE -> FINISH = Job completed
            elif new_state == 'FINISH' and old_state in ('RUNNING', 'PAUSE'):
                self._job_ended('completed')

            # RUNNING/PAUSE -> FAILED = Job failed
            elif new_state == 'FAILED' and old_state in ('RUNNING', 'PAUSE'):
                # Bambu also reports an explicit user cancellation as FAILED.
                error = self._state.get('print_error')
                cancelled = error in (0x0300400C, 0x0500400E, str(0x0300400C), str(0x0500400E))
                self._job_ended('cancelled' if cancelled else 'failed')

            # RUNNING/PAUSE -> IDLE = Job cancelled
            elif new_state == 'IDLE' and old_state in ('RUNNING', 'PAUSE'):
                self._job_ended('cancelled')

        # FINISH/FAILED -> IDLE = printer fully settled, attempt next queued job
        if new_state == 'IDLE' and old_state in ('FINISH', 'FAILED'):
            Thread(target=self._try_dispatch, daemon=True).start()

        if pending_print_ends.pending(self.printer_id):
            return
        if new_state == 'PAUSE' and old_state != 'PAUSE':
            from modules.notifications.event_dispatcher import parse_hms_errors
            prefix = prefix_from_serial(getattr(self, 'serial', ''))
            errors = parse_hms_errors(self._state.get('hms') or [], prefix)
            worst = max(errors, key=lambda e: {'critical': 3, 'error': 2, 'warning': 1}.get(e['severity'], 0)) if errors else None
            code = self._state.get('print_error') or (worst['code'] if worst else None)
            # Record runout before the pause so both lanes agree on its cause.
            slot = None
            if self._state.get('stg_cur') == 6:
                slot = getattr(self, '_feeding_slot', None)
                for_printer(self.printer_id, 'runout')
            for_printer(self.printer_id, 'paused', code=str(code).upper() if code else None,
                        context={'before_printing': not self._state.get('layer_num', 0),
                                 'hms_codes': [error['code'] for error in errors],
                                 'print_error': self._state.get('print_error'),
                                 'filename': self._state.get('gcode_file') or self._state.get('subtask_name')})
            if slot is not None:
                try:
                    Thread(target=self._record_runout, args=(slot,), daemon=True).start()
                except RuntimeError:
                    log.warning("Could not start runout history writer for printer %s", self.printer_id, exc_info=True)
        elif new_state != 'PAUSE':
            if old_state == 'PAUSE' and new_state == 'RUNNING':
                for_printer(self.printer_id, 'resumed')
            else:
                from core.job_timeline import close_pause_episode
                close_pause_episode(self.printer_id)

    def _record_runout(self, slot):
        try:
            from core.spool_weight_history import record_bound_runout
            with get_db() as conn:
                record_bound_runout(conn, self.printer_id, slot)
                conn.commit()
        except Exception:
            log.warning("Could not record spool runout for printer %s, slot %s", self.printer_id, slot,
                        exc_info=True)

    def _job_started(self, *, witnessed=False):
        """Thin wrapper: delegate to mqtt_job_lifecycle.record_job_started()."""
        if not pending_print_ends.retry(self.printer_id, starting=True):
            return False
        # Guard: already tracking a job — skip duplicate start
        if self._current_job_id:
            log.debug(f"[{self.name}] _job_started called but already tracking job {self._current_job_id}")
            return True

        from modules.printers.monitors.restart_question import handle
        if handle(self, sys.modules[__name__]):
            return False
        if self._current_job_id:
            return True

        from modules.notifications.services import cancel_bed_cooled_monitor
        cancel_bed_cooled_monitor(self.printer_id)
        # Check for existing running job in DB (e.g. after reconnect)
        try:
            with get_db() as conn:
                row = conn.execute(
                    "SELECT id, job_name, scheduled_job_id, filename FROM print_jobs "
                    "WHERE printer_id = ? AND status = 'running' ORDER BY id DESC LIMIT 1",
                    (self.printer_id,)).fetchone()
                if row:
                    from core.registry import registry

                    policy = registry.get_provider("EducationPolicyProvider")
                    incoming_name = self._state.get('subtask_name') or self._state.get('gcode_file')
                    classification = (
                        policy.classify_monitor_observation(
                            conn,
                            printer_id=self.printer_id,
                            observed_filename=incoming_name,
                        )
                        if policy
                        else None
                    )
                    education_owned = bool(classification and (
                        classification.get("education_owned")
                        or classification.get("education_reserved")
                    ))
                    if education_owned:
                        claimed = policy.claim_monitor_observation(
                            conn,
                            print_job_id=row[0],
                            printer_id=self.printer_id,
                            observed_filename=incoming_name,
                        )
                        if not claimed.get("authorized"):
                            row = None
                        else:
                            conn.commit()
                            self._linked_job_id = claimed.get("job_id")
                    else:
                        from core.dispatch_observations import generic_observation_reserved
                        if generic_observation_reserved(conn,printer_id=self.printer_id,observed_filename=self._state.get('subtask_name')):
                            # Exact persisted identity/resume is owned by the transactional lifecycle helper.
                            row=None
                    if not row:
                        log.info(
                            "[%s] Existing running observation requires authoritative correlation",
                            self.name,
                        )
                    else:
                        self._current_job_id = row[0]
                        if self._linked_job_id is None:
                            self._linked_job_id = row[2]
                    # Restore spool weight snapshot (best-effort)
                        self._start_spool_weights = {}
                        try:
                            spool_rows = conn.execute("""
                                SELECT s.id, s.remaining_weight_g
                                FROM filament_slots fs
                                JOIN spools s ON fs.assigned_spool_id = s.id
                                WHERE fs.printer_id = ? AND fs.assigned_spool_id IS NOT NULL
                            """, (self.printer_id,)).fetchall()
                            for spool_id, weight in spool_rows:
                                if weight is not None:
                                    self._start_spool_weights[spool_id] = weight
                        except Exception as e:
                            log.debug(f"Failed to load spool weights for job resume: {e}")
                        log.info("[%s] Resumed tracking existing job %s", self.name, row[0])
                        from core.interfaces.education_policy import education_sensitive_start
                        if (witnessed and incoming_name and incoming_name in (row[1], row[3])
                                and not education_sensitive_start(
                                    incoming_name, self._state.get('gcode_file'), row[1], row[3],
                                    education_owned=education_owned)):
                            from modules.notifications.services import notify_start
                            notify_start(self.printer_id, row[0])
                        return True
        except Exception as e:
            log.warning(f"[{self.name}] DB check for running job failed: {e}")
            return False

        new_job_id, linked_job_id, start_weights = record_job_started(
            witnessed=witnessed,
            printer_id=self.printer_id,
            printer_name=self.name,
            state=self._state,
            dispatch_alert_fn=self._dispatch_alert,
            trigger_reschedule_fn=self._trigger_reschedule,
        )
        if new_job_id is not None:
            self._current_job_id = new_job_id
            self._linked_job_id = linked_job_id
            self._start_spool_weights = start_weights
        return new_job_id is not None

    def _update_progress(self):
        """Update progress data for current job."""
        if pending_print_ends.pending(self.printer_id):
            return
        progress = self._state.get('mc_percent')
        remaining = self._state.get('mc_remaining_time')
        current_layer = self._state.get('layer_num')

        # Only update if we have meaningful data
        if progress is None and remaining is None and current_layer is None:
            return

        values = (progress, remaining, current_layer, self._current_job_id)
        # Skips advance the throttle, but only a commit renews the cache.
        cached = self._last_committed_progress
        if cached and cached[0] == values and monotonic() - cached[1] < 60:
            self._last_progress_update = time.time()
            return

        try:
            with get_db() as conn:
                cur = conn.cursor()
                cur.execute(
                    "UPDATE print_jobs SET progress_percent = COALESCE(?, progress_percent), "
                    "remaining_minutes = COALESCE(?, remaining_minutes), "
                    "current_layer = COALESCE(?, current_layer) WHERE id = ?",
                    values
                )
                conn.commit()
                self._last_committed_progress = (values, monotonic())
            self._last_progress_update = time.time()
        except Exception:
            log.error("Printer progress persistence failed; will retry")

    def _job_ended(self, status: str):
        """Thin wrapper: delegate to mqtt_job_lifecycle.record_job_ended()."""
        if not self._current_job_id:
            log.warning(f"[{self.name}] Job ended but no current job tracked")
            return

        from copy import deepcopy
        from modules.printers.rack_feed_check import job_ended as rack_feed_job_ended
        printer_id, print_id, linked = self.printer_id, self._current_job_id, self._linked_job_id
        fields = ('subtask_name', 'mc_percent', 'print_error', '_ams_remain', '_ams_identity')
        state = deepcopy({key: self._state[key] for key in fields if key in self._state})
        weights = deepcopy(getattr(self, '_start_spool_weights', {}))
        incomplete = (print_id == getattr(self, '_reconciled_row', None)
                      or (getattr(self, '_tray_attempt_id', None) == print_id
                          and bool(getattr(self, '_pending_attempt_trays', ()))))

        def write(observed_end):
            final_linked_id = record_job_ended(
                printer_id=printer_id, printer_name=self.name, current_job_id=print_id,
                linked_job_id=linked, status=status, state=state, start_spool_weights=weights,
                dispatch_alert_fn=self._dispatch_alert, tray_evidence_incomplete=incomplete,
                observed_end=observed_end)
            rack_feed_job_ended(printer_id, final_linked_id)

        self._current_job_id = None
        self._linked_job_id = None
        pending_print_ends.observe(printer_id, print_id, write, lambda: get_db())

    def _try_dispatch(self):
        """Background thread: attempt to dispatch the next queued job after printer goes idle."""
        if pending_print_ends.defer_dispatch(self.printer_id, self._try_dispatch):
            return
        try:
            # Brief settle delay so the printer is fully in IDLE before we upload
            time.sleep(5)
            from modules.printers.quiet_dispatch import dispatch_after_idle
            dispatch_after_idle(self.printer_id)
        except Exception as e:
            log.warning(f"[{self.name}] Dispatch attempt error: {e}")
