#!/usr/bin/env python3
"""
Vision Monitor Daemon — Local AI detection for 3D print failures.

Captures frames from printer cameras during active prints, runs ONNX inference
for three failure types (spaghetti, first layer, detachment), and integrates
with the existing alert/event pipeline.

Architecture:
  - One thread per actively-printing printer with camera
  - Frame capture: GET <go2rtc API>/api/frame.jpeg?src=printer_{id} (loopback, or ODIN_GO2RTC_API_URL)
  - Preprocessing: cv2.imdecode -> resize 640x640 -> normalize -> NCHW
  - Inference: onnxruntime.InferenceSession.run()
  - Post-processing: NMS, confidence filter, alert dispatch

Managed by supervisord (priority 35, after go2rtc).
"""

import os
import sys
sys.path.insert(0, os.environ.get('BACKEND_PATH', '/app/backend'))

if __name__ == '__main__':
    from core.log_redaction import install_log_redaction
    install_log_redaction()
    from core.supervised_log import setup_logging
    setup_logging()

import json
import time
import signal
import logging
from typing import Dict, Optional

from sqlalchemy import text

try:
    import cv2
    import numpy as np
except ImportError:
    logging.getLogger('vision_monitor').warning(
        'Vision monitor disabled — cv2/numpy not available. '
        'This is normal if opencv is not installed in this environment.'
    )
    sys.exit(0)  # Exit cleanly so supervisor doesn't restart

# Resolved at use time: never a stale engine bound at import.
from core.db import live_engine as engine
from modules.vision.inference_engine import VisionInferenceEngine
from modules.vision.detection_thread import PrinterVisionThread, capture_interval, max_vision_threads
from modules.vision import frame_storage, training_capture

log = logging.getLogger('vision_monitor')

SCAN_INTERVAL = 15          # seconds between main loop scans
MODEL_RELOAD_INTERVAL = 60  # seconds between model reload checks
FRAME_CLEANUP_INTERVAL = 3600  # hourly frame cleanup
THREAD_JOIN_TIMEOUT = 5     # seconds to wait for a stopped thread to exit
DETECTION_STATUS_INTERVAL = 300  # seconds between writes for timing changes alone


class VisionMonitorDaemon:
    """Main daemon: manages per-printer vision threads."""

    def __init__(self):
        self._running = True
        self._engine = VisionInferenceEngine()
        self._models_needed = False
        self._threads: Dict[int, PrinterVisionThread] = {}
        # Stopped threads that outlived THREAD_JOIN_TIMEOUT; their printer gets no new thread
        # until they exit, so re-enabling never runs two threads for one camera.
        self._stopping: Dict[int, PrinterVisionThread] = {}
        self._last_model_reload = 0
        self._last_cleanup = 0

    def run(self):
        log.info("Vision Monitor starting...")

        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

        # Initial model load
        self._engine.reload_models(needed=False)

        while self._running:
            try:
                self._scan_printers()

                # Periodic model reload
                now = time.time()
                if now - self._last_model_reload > MODEL_RELOAD_INTERVAL:
                    self._engine.reload_models(needed=getattr(self, '_models_needed', False))
                    self._last_model_reload = now

                self._engine.publish_runtime_status()

                # Periodic frame cleanup
                if now - self._last_cleanup > FRAME_CLEANUP_INTERVAL:
                    frame_storage.cleanup_old_frames()
                    self._last_cleanup = now

            except Exception as e:
                log.error(f"Main loop error: {e}")

            time.sleep(SCAN_INTERVAL)

        # Shutdown
        log.info("Vision Monitor shutting down...")
        for pid, thread in self._threads.items():
            thread.stop()
        for thread in self._threads.values():
            thread.join(timeout=5)
        log.info("Vision Monitor stopped")

    def _signal_handler(self, signum, frame):
        log.info(f"Received signal {signum}, shutting down...")
        self._running = False

    @staticmethod
    def _has_effective_camera(row) -> bool:
        from modules.vision.camera_source import camera_source
        return camera_source(row) is not None

    def _global_settings(self) -> dict:
        """Global Vigil AI settings from system_config 'vision_settings' ({} when unset/unreadable)."""
        try:
            with engine.connect() as conn:
                row = conn.execute(
                    text("SELECT value FROM system_config WHERE key = 'vision_settings'")
                ).fetchone()
        except Exception as e:
            log.error(f"Failed to read global vision settings: {e}")
            return {}
        value = row[0] if row else None
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                log.error("Global vision settings are not valid JSON; using defaults")
                return {}
        return value if isinstance(value, dict) else {}

    def _globally_enabled(self) -> bool:
        """The global Vigil AI switch (default on)."""
        return self._global_settings().get('enabled', True) is not False

    def _max_threads(self) -> int:
        """Configured cap on concurrent vision threads (vision_settings.max_threads, default 16)."""
        return max_vision_threads(self._global_settings().get('max_threads'))

    def _publish_monitor_status(self, max_threads: int, waiting: list) -> None:
        """Publish the thread cap, frozen cameras and detection times on change."""
        frozen, slow, samples = [], [], []
        for pid, thread in self._threads.items():
            if not thread.is_alive():
                continue
            if thread.camera_frozen:
                frozen.append(pid)
            window = tuple(thread.detection_times_ms)
            samples.extend(window)
            if len(window) >= 10:
                interval = capture_interval(thread.settings.get('capture_interval_sec'))
                if np.percentile(window, 95) > interval * 500:
                    slow.append(pid)

        status = {'max_threads': max_threads, 'active_threads': len(self._threads),
                  'capped_printer_ids': waiting, 'frozen_printer_ids': sorted(frozen),
                  'slow_printer_ids': sorted(slow)}
        detection_ms = round(float(np.median(samples))) if len(samples) >= 5 else None
        last = getattr(self, '_last_status', None)
        if last is not None and all(last[key] == value for key, value in status.items()):
            if detection_ms == last['detection_ms'] or time.monotonic() - self._last_status_at < DETECTION_STATUS_INTERVAL:
                return
        status['detection_ms'] = detection_ms
        try:
            payload = json.dumps(status)
            with engine.begin() as conn:
                updated = conn.execute(text("UPDATE system_config SET value = :v WHERE key = 'vision_monitor_status'"),
                                       {'v': payload}).rowcount
                if not updated:
                    conn.execute(text("INSERT INTO system_config (key, value) VALUES ('vision_monitor_status', :v)"),
                                 {'v': payload})
            self._last_status = status
            self._last_status_at = time.monotonic()
        except Exception as e:
            log.error(f"Failed to publish vision monitor status: {e}")

    def _scan_printers(self):
        """Query DB for printers that should have vision monitoring."""
        try:
            from core.printer_utils import IDLE_STATES, PRINTING_STATES, state_sql_in
            # Protocol-neutral: Bambu RUNNING, Moonraker/PrusaLink/Elegoo PRINTING.
            printing, printing_params = state_sql_in("p.gcode_state", PRINTING_STATES, "printing")
            idle, idle_params = state_sql_in("p.gcode_state", IDLE_STATES, "idle")
            with engine.connect() as conn:
                rows = conn.execute(text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragment: state_sql_in() over the PRINTING_STATES/IDLE_STATES module constants; states are bound
                    f"""
                    SELECT p.id, p.name, p.nickname, p.gcode_state,
                           p.camera_url, p.api_type, p.api_key, p.api_host, p.model,
                           pj.id as print_job_id, pj.current_layer,
                           vs.enabled, vs.spaghetti_enabled, vs.spaghetti_threshold,
                           vs.first_layer_enabled, vs.first_layer_threshold,
                           vs.detachment_enabled, vs.detachment_threshold,
                           vs.build_plate_empty_enabled, vs.build_plate_empty_threshold,
                           vs.auto_pause, vs.capture_interval_sec,
                           vs.collect_training_data
                    FROM printers p
                    LEFT JOIN vision_settings vs ON vs.printer_id = p.id
                    LEFT JOIN print_jobs pj ON pj.printer_id = p.id
                        AND pj.status = 'running'
                    WHERE p.is_active IS TRUE
                      AND p.camera_enabled IS TRUE
                      AND ({printing}
                           OR ({idle}
                               AND COALESCE(vs.build_plate_empty_enabled, 0) = 1))
                """), {**printing_params, **idle_params}).mappings().fetchall()
        except Exception as e:
            log.error(f"Failed to scan printers: {e}")
            return

        # Global kill switch (PATCH /api/vision/settings {enabled: false}) stops all monitoring.
        if not self._globally_enabled():
            rows = []

        global_settings = self._global_settings()
        try:
            with engine.connect() as conn:
                printer_training = training_capture.load_printer_configs(conn)
        except Exception as e:
            log.error(f"Failed to read per-printer training capture settings: {e}")
            printer_training = None  # no training frame is saved until they can be read

        active_ids = set()
        wanted = []
        for row in sorted(rows, key=lambda item: item['id']):
            pid = row['id']

            # Effective camera: the stored URL, else the one derived from credentials
            # (auto-configured Bambu X1C/H2D RTSP); same resolution go2rtc sync uses.
            if not self._has_effective_camera(row):
                continue

            # Check if vision is enabled (default yes if no settings row); a disabled
            # printer is not active, so its running thread is stopped below.
            if row['enabled'] is not None and not row['enabled']:
                continue
            active_ids.add(pid)

            def flag(name, default, row=row):
                return row[name] if row[name] is not None else default

            # Explicit None checks: a stored 0 / 0.0 is a real setting, not "unset".
            settings = {
                'spaghetti_enabled': flag('spaghetti_enabled', 1),
                'spaghetti_threshold': flag('spaghetti_threshold', 0.65),
                'first_layer_enabled': flag('first_layer_enabled', 1),
                'first_layer_threshold': flag('first_layer_threshold', 0.60),
                'detachment_enabled': flag('detachment_enabled', 1),
                'detachment_threshold': flag('detachment_threshold', 0.70),
                'build_plate_empty_enabled': flag('build_plate_empty_enabled', 0),
                'build_plate_empty_threshold': flag('build_plate_empty_threshold', 0.70),
                'auto_pause': flag('auto_pause', 0),
                'capture_interval_sec': capture_interval(row['capture_interval_sec']),
                'collect_training_data': flag('collect_training_data', 0),
                'training_capture': training_capture.resolve_config(
                    global_settings, (printer_training or {}).get(pid), failed=printer_training is None),
            }
            wanted.append((pid, row, settings))

        # Stop threads for printers no longer active first (frees cap slots): signal every
        # thread, then join them all against one shared deadline so the loop never stalls
        # for THREAD_JOIN_TIMEOUT per printer.
        stopping = [(pid, self._threads.pop(pid)) for pid in list(self._threads) if pid not in active_ids]
        for _, thread in stopping:
            thread.stop()
        deadline = time.monotonic() + THREAD_JOIN_TIMEOUT
        for pid, thread in stopping:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                self._stopping[pid] = thread
                log.warning(f"Vision thread for printer {pid} did not exit within {THREAD_JOIN_TIMEOUT}s")
            log.info(f"Stopped vision thread for printer {pid}")

        # A timed-out thread can exit even if its printer is never wanted again.
        for pid, thread in list(self._stopping.items()):
            if not thread.is_alive():
                del self._stopping[pid]
        needed = bool(wanted) or bool(self._threads) or bool(self._stopping)
        if needed != getattr(self, '_models_needed', False):
            self._models_needed = needed
            self._engine.reload_models(needed=needed)
            self._last_model_reload = time.time()
            log.info("Vision models requested for detection" if needed else
                     "Vision models released; no printer needs detection")

        max_threads = self._max_threads()
        waiting = []
        for pid, row, settings in wanted:
            if pid in self._threads and not self._threads[pid].is_alive():
                log.warning(f"Vision thread for printer {pid} died; restarting it")
                del self._threads[pid]
            previous = self._stopping.get(pid)
            if previous is not None:
                if previous.is_alive():
                    log.warning(f"Previous vision thread for printer {pid} still exiting; not starting another")
                    continue
                del self._stopping[pid]

            if pid in self._threads:
                # Update layer info, gcode_state and the persisted settings on the existing
                # thread so sensitivity/auto-pause changes apply to a running print.
                self._threads[pid].update_layer(
                    row['current_layer'], row['print_job_id'], row['gcode_state']
                )
                self._threads[pid].update_settings(settings)
                continue
            if len(self._threads) >= max_threads:
                waiting.append(pid)
                continue
            printer_name = row['nickname'] or row['name']
            thread = PrinterVisionThread(
                printer_id=pid,
                printer_name=printer_name,
                engine=self._engine,
                settings=settings,
                current_layer=row['current_layer'],
                print_job_id=row['print_job_id'],
                gcode_state=row['gcode_state'],
            )
            thread.start()
            self._threads[pid] = thread
            log.info(f"Started vision thread for {printer_name} (id={pid})")

        if waiting and waiting != getattr(self, '_last_waiting', []):
            log.warning(f"Vision thread cap {max_threads} reached; not monitoring printers {waiting} "
                        "(raise vision_settings.max_threads)")
        self._last_waiting = waiting
        self._publish_monitor_status(max_threads, waiting)

if __name__ == '__main__':
    from core.audit_writer import declare_background_process
    declare_background_process()
    from core.schema.bootstrap import configure_orm
    configure_orm()
    from core.job_timeline import start
    start('vision_monitor')
    daemon = VisionMonitorDaemon()
    daemon.run()
