"""Supervised Experimental CC2 monitor. Each printer thread owns one MQTT session."""
from core.monitor_printers import ELEGOO_CC2, printer_inventories

if __name__ == '__main__':
    from core.log_redaction import install_log_redaction
    install_log_redaction()
    from core.supervised_log import setup_logging
    setup_logging()
    from core.monitor_wait import wait_for_printer
    wait_for_printer(ELEGOO_CC2)

import json
import logging
import re
import signal
import threading
import time

from sqlalchemy import text

from core import crypto
from modules.printers import firmware
from core.printer_presence import record_online_heartbeat
from core.base import slot_filament_value
from core.db import live_engine as engine
from core.license_monitor import connection_fingerprint, monitor_loop
from core.monitor_observations import ObservationPublisher
from core.webhook_utils import split_device_host
from core.ws_hub import push_event
from modules.notifications.services import monitor_events
from modules.printers import elegoo_cc2_controls as controls
from modules.printers.adapters.elegoo_cc2 import NO_ANSWER, NO_SLOT, Refusal, Session
from modules.printers.connection_reasons import ACTIONABLE_ISSUES, reason_for_exception
from modules.printers.monitors import connection_issue
from modules.printers.parsing.elegoo_cc2 import diagnostics, fault_list, obj, telemetry, trays, slot_map

log = logging.getLogger(__name__)
ACTIVE = ('PRINTING', 'PAUSED', 'RESUMING', 'STOPPING')
TERMINAL = ('FINISHED', 'CANCELLED', 'ERROR')
DISPLAY_STATE = {'RESUMING': 'RUNNING', 'PRINTING': 'RUNNING', 'PAUSED': 'PAUSE',
                 'FINISHED': 'FINISH', 'ERROR': 'FAILED'}


def sync_slots(conn, pid, raw, known):
    from core.interfaces.inventory_moves import inventory_moves
    slots = list(trays(raw))
    detached = obj(raw.get('canvas_info')).get('canvas_list') == []
    if detached:
        slots = [(index, {'status': 0}) for index in known]
    empty = [index for index, tray in slots if tray['status'] == 0]
    if empty:
        inventory_moves().observe_empty_slots(conn, pid, empty)
    for index, tray in slots:
        loaded = tray['status'] != 0
        name, color = tray.get('filament_name'), tray.get('filament_color')
        data = {'pid': pid, 'slot': index, 'material': slot_filament_value(
            (tray.get('filament_type') or 'UNKNOWN') if loaded else 'EMPTY'),
            'name': name[:50] if loaded and isinstance(name, str) else None,
            'color': color if loaded and isinstance(color, str) and re.fullmatch('#[a-fA-F0-9]{6}', color) else None}
        changed = conn.execute(text('UPDATE filament_slots SET filament_type=:material,color=:name,color_hex=:color '
                                    'WHERE printer_id=:pid AND slot_number=:slot'), data)
        if not changed.rowcount and not detached:
            conn.execute(text('INSERT INTO filament_slots (printer_id,slot_number,filament_type,color,color_hex) '
                              'VALUES (:pid,:slot,:material,:name,:color)'), data)
    if slots and not detached:
        conn.execute(text('UPDATE printers SET slot_count=:n WHERE id=:pid'),
                     {'pid': pid, 'n': max(index for index, _ in slots)})
    return [] if detached else sorted(set(known).union(index for index, _ in slots))


class Monitor(threading.Thread):
    def __init__(self, pid, host, encrypted_key):
        super().__init__(daemon=True)
        self.pid, self.host, self.key = pid, host, encrypted_key
        self.fingerprint = connection_fingerprint(host, encrypted_key)
        self.shutdown = threading.Event()
        self.previous = self.job = self.filename = self.last_canvas = None
        self.provisional_name = None
        self.observed_session = self.canvas_slots = None
        self._confirmed_session = None
        self.displayed = self.printing = None
        self.last_write = self.last_sample = float('-inf')
        self.observations = ObservationPublisher()
        self.fault_codes = set()

    def stop(self):
        self.shutdown.set()

    def lifecycle(self, state, job, data, faults):
        from core.job_timeline import close_pause_episode
        from core.physical_print import continuing_print_limit
        from core import pending_print_ends
        starting = state in ACTIVE
        pending_print_ends.retry(self.pid, starting=starting)
        events = monitor_events()
        raw_name = job.get('filename')
        name = raw_name.strip() or None if isinstance(raw_name, str) else None
        raw_uid = job.get('uuid')
        uid = raw_uid.strip() or None if isinstance(raw_uid, str) else None
        witnessed = self.previous == 'IDLE' or self.previous in TERMINAL
        previous_print_name = None
        if pending_print_ends.poll_start(self.pid, starting, name, f'cc2_{uid}' if uid else None,
                                         resumed=state in ('PRINTING', 'RESUMING') and self.previous == 'PAUSED'):
            previous_print_name = self.filename
            self.previous = self.filename = self.job = None
        if state == 'UNKNOWN':
            return
        first_look = self.observed_session != self.session.client_id
        if state in ACTIVE or state in TERMINAL or state == 'IDLE':
            self.observed_session = self.session.client_id
        recover_idle = state == 'IDLE' and (first_look or self.previous in ACTIVE or self.job is not None)
        if state in ACTIVE and self.job and uid and uid != self.job:
            events.reconcile_unconfirmed_end(self.pid, f'cc2_{self.job}', unknown=True)
            previous_print_name = self.filename
            self.previous = self.filename = self.job = None
        started_now = False
        if state != self.previous or recover_idle:
            if state != 'PAUSED':
                close_pause_episode(self.pid)
            if state in ACTIVE and self.previous not in ACTIVE:
                events.on_print_start(self.pid, name or 'Unknown', data['total_layers'],
                                      witnessed=not first_look and witnessed,
                                      observed_elapsed=continuing_print_limit(data['elapsed_seconds'], first_look=self.previous is None),
                                      physical_job_id=f'cc2_{uid}' if uid else None)
                # A UUID delta can retain the previous print's cached filename.
                self.provisional_name = name if name == previous_print_name else None
                started_now = True
            different_job = self.job and uid and self.job != uid
            if (recover_idle or (state in TERMINAL and uid)) and events.reconcile_unconfirmed_end(
                    self.pid, f'cc2_{uid}' if uid else None, unknown=recover_idle or different_job):
                self.previous = state
                self.filename = self.job = None
                return
            if state == 'PAUSED':
                events.on_print_paused(self.pid, name)
            elif state in ('PRINTING', 'RESUMING') and self.previous == 'PAUSED':
                events.on_print_resumed(self.pid)
            elif state == 'FINISHED':
                events.on_print_complete(self.pid, self.filename or name, data['elapsed_seconds'])
            elif state == 'CANCELLED':
                events.on_print_cancelled(self.pid, self.filename or name)
            elif state == 'ERROR':
                events.on_print_failed(self.pid, self.filename or name, ', '.join(f['message'] for f in faults) or 'Printer error')
            self.previous = state
        if state in ACTIVE:
            if not started_now and pending_print_ends.start_pending(self.pid):
                # Keep late name and UUID changes eligible for the first successful poll.
                return
            if uid and not self.job:
                events.remember_physical_job_id(self.pid, f'cc2_{uid}')
            if (not started_now and name and name != self.filename
                    and (not self.filename or self.provisional_name)):
                current_uid = uid or self.job
                try:
                    events.on_print_name_learned(self.pid, f'cc2_{current_uid}' if current_uid else None,
                                                 name, replace=self.provisional_name)
                except Exception:
                    log.warning('CC2 monitor could not save the print name for printer %s', self.pid)
                self.filename = name
                self.provisional_name = None
            self.filename, self.job = self.filename or name, uid or self.job
        elif state in TERMINAL:
            self.filename = self.job = None

    def observe(self, raw):
        data = telemetry(raw)
        state, faults = data['state'], fault_list(raw)
        changed = self.displayed != state or raw.get('canvas_info') != self.last_canvas
        job = obj(raw.get('print_status'))
        printing = connection_fingerprint(job.get('filename')) if state == 'PRINTING' else None
        changed |= printing != self.printing
        self.lifecycle(state, job, data, faults)
        codes = {fault['code'] for fault in faults}
        for fault in faults:
            if fault['code'] not in self.fault_codes:
                monitor_events().record_error(self.pid, fault['code'], fault['message'], source='elegoo_cc2',
                                              severity='error', history=True)
        changed |= codes != self.fault_codes
        self.fault_codes = codes
        now = time.monotonic()
        if not changed and now - self.last_write < 10:
            self._confirm_session(state)
            return
        self.persist(raw, data, faults, now, printing)
        self.printing = printing

    def _confirm_session(self, state):
        if state != 'UNKNOWN' and self._confirmed_session != self.session.client_id:
            if connection_issue.clear(self.pid):
                self._confirmed_session = self.session.client_id

    def persist(self, raw, data, faults, now, printing=None):
        state = data['state']
        display = DISPLAY_STATE.get(state, state)
        payload = dict(data, state=display, printer_id=self.pid)
        reading = dict(payload, stage=state.title(), faults=json.dumps(faults))
        sample = state in ACTIVE and now - self.last_sample >= 60
        canvas = raw.get('canvas_info')
        with engine.begin() as conn:
            conn.execute(text('UPDATE printers SET gcode_state=:state, print_stage=:stage,last_seen=CURRENT_TIMESTAMP,'
                              'bed_temp=:bed_temp,bed_target_temp=:bed_target,nozzle_temp=:nozzle_temp,'
                              'nozzle_target_temp=:nozzle_target,hms_errors=:faults WHERE id=:printer_id'), reading)
            record_online_heartbeat(conn, self.pid, bed=self.session.bed_reading)
            version = self.session.identity()[1]
            observed = firmware.observe(conn, self.pid, version,
                                        previous=getattr(self, "_last_firmware", None))
            if sample:
                conn.execute(text('INSERT INTO printer_telemetry (printer_id,bed_temp,bed_target,nozzle_temp,nozzle_target) '
                                  'VALUES (:printer_id,:bed_temp,:bed_target,:nozzle_temp,:nozzle_target)'), reading)
            positions = self.canvas_slots
            if positions is None:
                previous = controls.get(conn, f'cc2_live:{self.pid}')
                positions = previous.get('canvas_slots')
                if 'canvas_slots' not in previous:
                    # Older snapshots identify previously observed positions in diagnostics.
                    old_canvas = obj(previous.get('status')).get('canvas_info')
                    old_trays = obj(old_canvas).get('trays')
                    positions = [obj(tray).get('slot') for tray in old_trays] if isinstance(old_trays, list) else []
                if not isinstance(positions, list) or any(type(slot) != int for slot in positions):
                    positions = []
            if canvas and canvas != self.last_canvas:
                positions = sync_slots(conn, self.pid, raw, positions)
            from core.printer_display_facts import cache_key
            created = conn.execute(text('SELECT created_at FROM printers WHERE id=:id'), {'id': self.pid}).scalar()
            controls.put(conn, cache_key(self.pid), {
                'printer_created_at': str(created), 'protocol': 'elegoo_cc2',
                'facts': {'chamber_temp': {'value': data['chamber_temp'], 'at': time.time()}}})
            controls.put(conn, f'cc2_live:{self.pid}', {
                'session': self.session.client_id, 'at': time.time(), 'fingerprint': self.fingerprint,
                'address': connection_fingerprint(self.session.ip), 'printing': printing,
                'slot_map': slot_map(canvas),
                'canvas_slots': positions, 'state': display, 'firmware': version, 'status': diagnostics(raw)})
        self._confirm_session(state)
        self._last_firmware = observed
        self.last_canvas, self.canvas_slots = canvas, positions
        if sample:
            self.last_sample = now
        self.last_write = now
        self.displayed = state
        self.observations.publish(engine.begin, self.pid, display)
        if state in ACTIVE:
            monitor_events().on_progress_update(self.pid, data['progress'], data['current_layer'],
                                                data['total_layers'], data['remaining_min'])
        push_event('printer_telemetry', payload)

    def disconnected(self, message, offline):
        with engine.begin() as conn:
            key = f'cc2_live:{self.pid}'
            previous = controls.get(conn, key)
            if previous.get('fingerprint') != self.fingerprint:
                previous = {}
            controls.put(conn, key, dict(previous, session=None, fingerprint=self.fingerprint,
                                         state='OFFLINE' if offline else 'Connecting'))
            controls.put(conn, f'cc2_refusal:{self.pid}', {'message': message})
            if offline:
                stage = 'No free connection slot' if message == NO_SLOT else 'Offline'
                conn.execute(text("UPDATE printers SET gcode_state='OFFLINE',print_stage=:stage WHERE id=:id"),
                             {'stage': stage, 'id': self.pid})

    def _session_failed(self, session, reason):
        self._confirmed_session = None
        if self.shutdown.is_set():
            return
        if session is not None and session.refresh_failure in ACTIONABLE_ISSUES:
            reason = session.refresh_failure
        connection_issue.on_failure(self.pid, reason)

    def run(self):
        down_since = time.monotonic()
        while not self.shutdown.is_set():
            session = None
            message = NO_ANSWER
            try:
                serial, separator, code = (crypto.decrypt(self.key) or '').partition('|')
                if not separator:
                    raise Refusal('Enter the serial number and save the printer again.')
                session = self.session = Session(self.host, serial, code, observe=self.observe)
                self._last_firmware = None
                self.last_write = float('-inf')
                session.open()
                down_since = None
                host, _ = split_device_host(self.host)
                authority = f'[{host}]' if ':' in host else host
                monitor_events().discover_camera(self.pid, f'http://{authority}:8080/?action=stream')
                next_control = 0
                while not self.shutdown.is_set():
                    session.poll()
                    if session.refresh_failure and not self.shutdown.is_set():
                        connection_issue.on_failure(self.pid, session.refresh_failure)
                        self._confirmed_session = None
                    now = time.monotonic()
                    if now >= next_control:
                        controls.deliver(self.pid, session, self.fingerprint)
                        next_control = now + .5
            except Refusal as exc:
                message = str(exc)
                self._session_failed(session, exc.reason)
            except Exception as exc:
                self._session_failed(session, reason_for_exception(exc))
                log.warning('CC2 monitor could not read printer %s', self.pid)
            finally:
                if session:
                    session.close()
            if self.shutdown.is_set():
                break
            now = time.monotonic()
            if down_since is None:
                down_since = now
            self.disconnected(message, now - down_since >= 30)
            retry = 30 if message == NO_SLOT else 5
            if now - down_since < 30 <= now - down_since + retry:
                delay = max(0, 30 - (now - down_since))
                if self.shutdown.wait(delay):
                    break
                self.disconnected(message, True)
                retry -= delay
            self.shutdown.wait(retry)


def inventory():
    with engine.connect() as conn:
        rows = conn.execute(text(ELEGOO_CC2.rows)).all()
    return {pid: (connection_fingerprint(host, key), (host, key)) for pid, host, key in rows}


def supervise(shutdown):
    from core import license_lock
    from core.monitor_bootstrap import bootstrap_monitor_authority
    bootstrap_monitor_authority()
    if license_lock.enabled():
        return monitor_loop(engine, inventory, Monitor, 'CC2', shutdown, log)

    # A change returns to supervisord, which closes every old session before
    # starting the new inventory. This also fences a thread waiting for resume.
    inventories = printer_inventories(inventory, shutdown, log)
    current = next(inventories)
    threads = [Monitor(pid, *args) for pid, (_, args) in current.items()]
    for thread in threads:
        thread.start()
    try:
        for updated in inventories:
            if current != updated or any(not thread.is_alive() for thread in threads):
                return
    finally:
        for thread in threads:
            thread.stop()


if __name__ == '__main__':
    from core.audit_writer import declare_background_process
    declare_background_process()
    from core.schema.bootstrap import configure_orm
    from core.job_timeline import start
    configure_orm()
    start('elegoo_cc2_monitor')
    shutdown = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: shutdown.set())
    supervise(shutdown)
    from core import pending_print_ends
    pending_print_ends.flush()
