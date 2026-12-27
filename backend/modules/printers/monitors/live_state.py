"""Publish fresh state with per-monitor throttling and MQTT connection fencing."""
import logging
import time

from core.license_monitor import connection_fingerprint
from core.monitor_observations import MAX_IDLE_REPORT_AGE, ObservationPublisher, fresh_report
from modules.printers.parsing.elegoo import elegoo_has_state

log = logging.getLogger(__name__)


def _mapping(value):
    return value if isinstance(value, dict) else {}


def elegoo_report(status):
    raw = _mapping(getattr(status, 'raw_data', None))
    return _mapping(raw.get('Status') or _mapping(raw.get('Data')).get('Status'))


def prusalink_bed(status):
    """The parser defaults an omitted temperature to zero."""
    raw = _mapping(status.raw_data)
    if 'printer' in raw:
        return _mapping(raw['printer']).get('temp_bed')
    return _mapping(_mapping(raw.get('temperature')).get('bed')).get('actual')


def publisher(owner, printer_id):
    publishers = getattr(owner, '_live_state_publishers', None)
    if publishers is None:
        publishers = owner._live_state_publishers = {}
    if printer_id not in publishers:
        publishers[printer_id] = ObservationPublisher()
    return publishers[printer_id]


def interrupt(owner):
    owner._idle_target = None
    for source in tuple(getattr(owner, '_live_state_publishers', {}).values()):
        source.interrupt()


def stage_idle(owner, status, protocol):
    """End a watch on an unusable or non-idle poll before lifecycle processing."""
    from modules.printers.dispatch_readiness import raw_status_is_idle
    raw = _mapping(getattr(status, 'raw_data', None))
    if protocol == 'moonraker':
        raw = {'result': {'status': raw}}
    client = owner if protocol == 'moonraker' else getattr(owner, 'client', None)
    if protocol == 'elegoo':
        report = elegoo_report(status)
        current = report.get('CurrentStatus')
        detail = _mapping(report.get('PrintInfo')).get('Status')
        idle = (current == [0] and type(current[0]) is int and type(detail) is int and detail == 0
                and getattr(client, 'mainboard_id', None) == raw.get('MainboardID')
                and bool(raw.get('MainboardID')))
    else:
        idle = raw_status_is_idle(protocol, raw)
    if not idle:
        interrupt(owner)
        return
    host, port = getattr(owner, 'host', None), getattr(client, 'port', None)
    if protocol == 'octoprint':
        from modules.printers.adapters.octoprint import octoprint_address
        address = octoprint_address(host, port)
        if not address:
            interrupt(owner)
            return
        host, port = address
    owner._idle_target = connection_fingerprint(protocol, host, port, getattr(client, 'mainboard_id', None))


def reset_mqtt(monitor, runtime, *, clear_attention=True):
    """Caller holds the monitor lock; merged telemetry is never a new seed."""
    from modules.printers import firmware
    firmware.reset(monitor)
    interrupt(monitor)
    monitor._ams_inputs = {}
    monitor._ams_zones = {}
    monitor._ams_plain = {}
    monitor._ams_present = None
    # Write the first reading after a reconnect at once, even if it has not changed.
    # Remember which stored states an 'off' still has to end.
    monitor._ams_dry_before_reset = getattr(monitor, '_ams_dry_before_reset', set()) | {
        index for index, status in getattr(monitor, '_ams_dry_status', {}).items() if status not in (None, 'off')}
    monitor._ams_dry_status = {}
    getattr(monitor, '_state', {}).pop('fun2', None)
    monitor._phantom_slot_evidence = None
    monitor._display_in_failed_state = False
    monitor._display_print_error = None
    monitor._feeding_slot = None
    monitor._display_session = None
    getattr(monitor, '_display_facts', {}).pop('feeding_slot', None)
    # The optional display cache must not interfere with OFFLINE or attention writes.
    from core.printer_display_facts import clear_stored_feeding
    try:
        with runtime.get_db() as conn:
            clear_stored_feeding(conn, monitor.printer_id)
            conn.commit()
    except Exception:
        runtime.log.warning('[%s] Feeding slot reset failed', monitor.name)
    monitor._live_mqtt_state = None
    monitor._start_witnessed = False
    monitor._pending_bed = None
    monitor._live_mqtt_generation = monitor._connection_generation
    if clear_attention:
        from core.printer_display_facts import remove_attention
        try:
            with runtime.get_db() as conn:
                remove_attention(conn, monitor.printer_id)
                conn.commit()
                # The row keeps its state, but a new connection must supply its own error.
                was_failed, _ = getattr(monitor, '_heartbeat_attention', (False, None))
                monitor._heartbeat_attention = (was_failed, None)
        except Exception:
            runtime.log.warning('[%s] Attention evidence reset failed', monitor.name)
    try:
        publisher(monitor, monitor.printer_id).publish(
            runtime.get_db, monitor.printer_id, 'UNKNOWN', dbapi=True)
    except Exception:
        runtime.log.warning('[%s] Live state invalidation failed', monitor.name)


def stage_mqtt(monitor, status, raw):
    """End invalid watches immediately. Stage fresh state for publication after persistence."""
    retained = getattr(status, 'mqtt_retained', None) is True
    age = getattr(status, 'report_age_seconds', None)
    fresh = fresh_report(retained, age)
    received = getattr(status, 'mqtt_received_at', None)
    report_age = time.time() - received if type(received) in (int, float) else None
    # A delta can sustain a fresh explicit seed on this connection only.
    if (getattr(status, 'mqtt_retained', None) is not False or not fresh
            or report_age is None or not 0 <= report_age <= MAX_IDLE_REPORT_AGE
            or (age or 0) > MAX_IDLE_REPORT_AGE
            or not isinstance(raw, dict) or not raw or ('print_error' in raw and
            (type(raw['print_error']) is not int or raw['print_error'] != 0))):
        interrupt(monitor)
    elif 'gcode_state' in raw:
        if raw['gcode_state'] not in ('IDLE', 'FINISH'):
            interrupt(monitor)
        elif type(raw.get('print_error')) is int:
            monitor._idle_target = connection_fingerprint('bambu', getattr(monitor, 'ip', None),
                                                          80, getattr(monitor, 'serial', None))
    if not isinstance(raw, dict):
        return False
    if not fresh or 'gcode_state' in raw:
        monitor._display_in_failed_state = fresh and raw.get('gcode_state') == 'FAILED'
    if not getattr(monitor, '_display_in_failed_state', False):
        monitor._display_print_error = None
    elif 'print_error' in raw:
        error = raw['print_error']
        monitor._display_print_error = error if type(error) is int else None
    if not fresh:
        monitor._feeding_slot = None
    if not raw or not fresh:
        return False
    explicit = raw.get('gcode_state')
    if isinstance(explicit, str) and explicit:
        monitor._live_mqtt_state = explicit
    if getattr(monitor, '_live_mqtt_state', None) not in ('RUNNING', 'PAUSE'):
        monitor._feeding_slot = None
    elif getattr(monitor, '_rack_layout', None) or getattr(monitor, '_identified_h3c', False):
        # A rack's tray_now does not name its source; the extruder's feeding source does.
        from modules.printers.monitors.mqtt_telemetry import rack_feeding_position
        feed = rack_feeding_position(raw, getattr(monitor, '_rack_layout', None))
        # As below: no source (unit 255) during a runout keeps the last feeder for the pause handler.
        if feed is not None and not feed.idle:
            monitor._feeding_slot = feed.position
    elif 'ams' in raw and 'tray_now' in _mapping(raw['ams']):
        from core.printer_display_facts import feeding_slot
        tray = raw['ams']['tray_now']
        # A runout can report no current tray before the pause handler consumes the last feeder.
        if tray not in (None, 255, '255'):
            monitor._feeding_slot = feeding_slot(tray)
    return True


def observe_mqtt(monitor, status, raw, runtime):
    if getattr(monitor, '_live_mqtt_generation', None) != monitor._connection_generation:
        reset_mqtt(monitor, runtime)
    if not stage_mqtt(monitor, status, raw):
        return
    state = getattr(monitor, '_live_mqtt_state', None)
    if state is None:
        return
    try:
        publisher(monitor, monitor.printer_id).publish(
            runtime.get_db, monitor.printer_id, state, dbapi=True,
            received_at=getattr(status, 'mqtt_received_at', None),
            report_age_seconds=getattr(status, 'report_age_seconds', None),
            idle_target=getattr(monitor, '_idle_target', None))
    except Exception:
        runtime.log.warning('[%s] Live state evidence persistence failed', monitor.name)


def observe_status(engine, printer_id, status, protocol, *, owner=None):
    raw = _mapping(getattr(status, 'raw_data', None))
    state = None
    if protocol == 'moonraker':
        state = _mapping(raw.get('print_stats')).get('state')
    elif protocol == 'prusalink':
        if _mapping(raw.get('printer')).get('state') or _mapping(raw.get('state')).get('flags'):
            state = status.internal_state
    elif protocol == 'octoprint':
        # Evidence only from a real reading: documented state.flags present and classified.
        if status.internal_state in ('IDLE', 'PRINTING', 'PAUSED', 'ERROR') and _mapping(_mapping(raw.get('state')).get('flags')):
            state = status.internal_state
    elif protocol == 'raise3d':
        if status.internal_state in ('IDLE', 'PRINTING', 'PAUSED', 'ERROR') and isinstance(raw.get('running_status'), str):
            state = status.internal_state
    elif protocol == 'ultimaker':
        # Evidence only from a real reading: a classified state from a body that carried a printer status.
        if status.internal_state in ('IDLE', 'PRINTING', 'PAUSED', 'ERROR') and isinstance(raw.get('status'), str):
            state = status.internal_state
    elif protocol == 'elegoo':
        if elegoo_has_state(elegoo_report(status)):
            state = status.internal_state
    if state is None:
        return
    try:
        publisher(owner if owner is not None else engine, printer_id).publish(
            engine.begin, printer_id, state, idle_target=getattr(owner, '_idle_target', None))
    except Exception:
        log.warning('Live state evidence persistence failed for printer %s', printer_id)
