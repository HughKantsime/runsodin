"""Stock Anycubic monitor. Reuses Elegoo's common telemetry/lifecycle sink."""
from core.monitor_printers import ANYCUBIC_LAN, printer_inventories

if __name__ == '__main__':
    from core.log_redaction import install_log_redaction
    install_log_redaction()
    from core.supervised_log import setup_logging
    setup_logging()
    from core.monitor_wait import wait_for_printer
    wait_for_printer(ANYCUBIC_LAN)

from core.base import slot_filament_value
from core.printer_identity_audit import observe_printer_identity
import logging
import signal
import threading
import time

from sqlalchemy import column, func, table, text
from core.db import live_engine as engine
from core.base import FilamentType
from modules.printers.adapters.anycubic_lan import AnycubicLANPrinter
from modules.printers.parsing.anycubic_lan import MODELS, filament_slots
from modules.printers.monitors.elegoo_monitor import ElegooMonitorThread

log = logging.getLogger(__name__)
POLL_INTERVAL = 30
STALE_INTERVAL = 90


class AnycubicLANMonitorThread(ElegooMonitorThread):
    api_type = 'anycubic_lan'

    def __init__(self, printer_id, name, host):
        super().__init__(printer_id, name, host)
        self.client = AnycubicLANPrinter(host)
        self.client.on_status(self._on_status_update)
        self._wake = threading.Event()

    def stop(self):
        self._wake.set()
        super().stop()

    def _offline(self):
        with self._status_lock:
            if self._retired:
                return
            try:
                with engine.begin() as conn:
                    params = {'pid': self.printer_id}
                    state = conn.execute(text("SELECT gcode_state,print_stage FROM printers WHERE id=:pid"), params).first()
                    if state is not None and state != ('OFFLINE', 'Offline'):
                        conn.execute(text("UPDATE printers SET gcode_state='OFFLINE', print_stage='Offline' WHERE id=:pid"), params)
                self._marked_offline = True
            except Exception:
                log.warning('Anycubic offline persistence failed')

    def run(self):
        while self._running:
            if not self.client._connected:
                self._start_witnessed = False
                self._reset_firmware()
                if not self.client.connect():
                    self._offline()
                    self._wake.wait(POLL_INTERVAL)
                    continue
                if not self._running:
                    self.client.disconnect()
                    return
                self._discover_and_save_camera()
                try:
                    model = MODELS.get(self.client.model_id, self.client.model_id)
                    with engine.begin() as conn:
                        observe_printer_identity(conn, self.printer_id, 'model', model)
                except Exception:
                    log.warning('Anycubic model persistence failed')
                connected_at = time.monotonic()
            if not self.client.poll():
                self._offline()
                self.client.disconnect()
            elif time.monotonic() - max(self.client.last_info, connected_at) > STALE_INTERVAL:
                # Temperature pushes must not hide stale lifecycle information.
                self._offline()
                self.client.disconnect()
            self._wake.wait(POLL_INTERVAL)
        self.client.disconnect()

    def _process_status_locked(self, status):
        if status.internal_state == 'OFFLINE':
            return  # No live lifecycle report yet; do not feed OFFLINE into the Elegoo sink.
        super()._process_status_locked(status)
        sync_slots(self.printer_id, status.boxes)
        now = time.time()
        if status.boxes and now - getattr(self, '_last_ace_env', 0) >= 300:
            with engine.begin() as conn:
                for box in status.boxes:
                    humidity = box.get('humidity')
                    if box.get('model_id') == 40001 and humidity == 0 and not (box.get('drying_status') or {}).get('status'):
                        humidity = None
                    if box.get('temp') is not None or box.get('humidity') is not None:
                        conn.execute(text('INSERT INTO ams_telemetry (printer_id,ams_unit,humidity,temperature) VALUES (:pid,:unit,:hum,:temp)'),
                                     {'pid': self.printer_id, 'unit': box['id'], 'hum': humidity, 'temp': box.get('temp')})
            self._last_ace_env = now


def sync_slots(printer_id, boxes):
    """Preserve identity on color reports; explicit empty unloads through inventory."""
    with engine.begin() as conn:
        slots = filament_slots(boxes)
        from core.interfaces.inventory_moves import inventory_moves
        inventory_moves().observe_empty_slots(conn, printer_id,
            [s['slot_number'] for s in slots if s['material'] == 'EMPTY'])
        for slot in slots:
            label = slot['material']
            params = {'pid': printer_id, 'sn': slot['slot_number'], 'ft': slot_filament_value(label),
                      'color': label if label != 'EMPTY' else None, 'label': label, 'hex': slot['color_hex'],
                      'empty': int(label == 'EMPTY')}
            existing = conn.execute(text(
                'SELECT filament_type,color,color_hex,reported_type,reported_color_hex,edited_at FROM filament_slots '
                'WHERE printer_id=:pid AND slot_number=:sn'), params).first()
            if existing:
                if (existing.edited_at is not None and label != 'EMPTY'
                        and (existing.reported_type, existing.reported_color_hex) == (label, slot['color_hex'])):
                    continue
                if existing.edited_at is None:
                    # A missing colour preserves the stored one unless the slot is empty.
                    color_hex = params['hex'] if params['hex'] is not None else existing.color_hex
                    if params['empty']:
                        color_hex = None
                    if existing == (params['ft'], params['color'], color_hex, label, params['hex'], None):
                        continue
                conn.execute(text(
                    "UPDATE filament_slots SET filament_type=:ft, color=:color, "
                    "color_hex=CASE WHEN :empty=1 THEN NULL WHEN edited_at IS NOT NULL THEN :hex "
                    "ELSE COALESCE(:hex,color_hex) END, "
                    "reported_type=:label, reported_color_hex=:hex, edited_at=NULL "
                    "WHERE printer_id=:pid AND slot_number=:sn "
                    # Decided again inside the write: a hand save that commits between the read
                    # above and this statement is kept unless the report really changed.
                    "AND (edited_at IS NULL OR :empty=1 OR reported_type IS NULL OR reported_type<>:label "
                    "OR COALESCE(reported_color_hex,'')<>COALESCE(:hex,''))"), params)
            else:
                slot_table = table('filament_slots', *(column(name) for name in
                                   ('printer_id', 'slot_number', 'filament_type', 'color', 'color_hex',
                                    'reported_type', 'reported_color_hex', 'loaded_at')))
                conn.execute(slot_table.insert().values(
                    printer_id=params['pid'], slot_number=params['sn'], filament_type=params['ft'],
                    color=params['color'], color_hex=params['hex'], reported_type=label,
                    reported_color_hex=params['hex'], loaded_at=func.now()))
        if slots:
            count = max(s['slot_number'] for s in slots)
            row = conn.execute(text('SELECT slot_count FROM printers WHERE id=:pid'), {'pid': printer_id}).first()
            if row is not None and row.slot_count != count:
                conn.execute(text('UPDATE printers SET slot_count=:count WHERE id=:pid'), {'count': count, 'pid': printer_id})


def _rows():
    with engine.connect() as conn:
        return conn.execute(text(ANYCUBIC_LAN.rows)).mappings().all()


def _inventory():
    """{printer_id: (fingerprint, (name, host))} for license retirement (B2c)."""
    from core.license_monitor import connection_fingerprint
    return {r['id']: (connection_fingerprint('anycubic_lan', r['api_host']), (r['name'], r['api_host'])) for r in _rows()}


def _legacy_loop(shutdown):
    """License fleet lock off: refresh the printer set every 10 s, as before."""
    if shutdown.is_set():
        return
    threads = {}
    try:
        for rows in printer_inventories(_rows, shutdown, log):
            wanted = {r['id']: (r['name'], r['api_host']) for r in rows}
            for pid, (identity, thread) in list(threads.items()):
                if wanted.get(pid) != identity or not thread.is_alive():
                    thread.stop()
                    thread.join(timeout=25)
                    del threads[pid]
            for pid, identity in wanted.items():
                if pid not in threads:
                    thread = AnycubicLANMonitorThread(pid, *identity)
                    threads[pid] = (identity, thread)
                    thread.start()
    finally:
        for _, thread in threads.values():
            thread.stop()
        for _, thread in threads.values():
            thread.join(timeout=25)


def main():
    from core.monitor_bootstrap import bootstrap_monitor_authority
    from core.log_redaction import install_log_redaction
    install_log_redaction()
    from core.job_timeline import start
    start("anycubic_lan_monitor")
    from core.interfaces.filament_ownership import log_external_filament_accounting
    log_external_filament_accounting(log)
    bootstrap_monitor_authority()
    shutdown = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: shutdown.set())
    from core import license_lock
    if license_lock.enabled():
        # Restart retirement (B2c, core.license_monitor).
        from core.license_monitor import monitor_loop
        monitor_loop(engine, _inventory, AnycubicLANMonitorThread, 'Anycubic', shutdown, log)
    else:
        _legacy_loop(shutdown)
    from core import pending_print_ends
    pending_print_ends.flush()


if __name__ == '__main__':
    from core.audit_writer import declare_background_process
    declare_background_process()
    from core.schema.bootstrap import configure_orm
    configure_orm()
    main()
