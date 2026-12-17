"""AMS environmental samples, called under the existing MQTT monitor lock."""
from contextlib import nullcontext
from dataclasses import dataclass
import re

from modules.printers.ams_drying import dryer_info
from modules.printers.monitors.mqtt_telemetry import ams_sensors, parse_ams_drying, parse_ams_sensors
from modules.printers.printer_models import RACK_LAYOUTS

AMS_ENV_INTERVAL = 300
CHANGE_INTERVAL = 30
RETRY_INTERVAL = 10
SENSOR_FIELDS = {'humidity', 'humidity_raw', 'temp', 'zone_slots', 'info', 'dry_time', 'dry_setting', 'dry_sf_reason'}


@dataclass
class _Sensor:
    position: int
    seen: float
    status_seen: float
    fields: dict


def _present_units(report):
    """Plain unit ids named by `ams_exist_bits` (0-3, then 128 and up for AMS HT), or None."""
    bits = report.get('ams_exist_bits') if isinstance(report, dict) else None
    if not isinstance(bits, str) or not re.fullmatch('[0-9a-fA-F]{1,8}', bits):
        return None
    value = int(bits, 16)
    return {bit if bit < 4 else 124 + bit for bit in range(12) if value >> bit & 1}


def _unit_id(unit, index):
    value = str(unit.get('id', index))
    return int(value) if re.fullmatch('[0-9]{1,3}', value) else index


def observe(monitor, report, now):
    """Merge sensor deltas only. Never feed cached trays back into inventory.

    Some models (A1) report the AMS only when it changes, so silence is not age, and a
    report may name one unit. A plain unit is numbered by the rank of its id among the
    units that exist, which is its place in every full report.
    """
    inputs = dict(getattr(monitor, '_ams_inputs', {}))
    present = _present_units(report)
    if isinstance(report, dict) and report.get('ams') == []:
        inputs = {}  # The printer says no AMS is attached.
    elif present is None:
        present = getattr(monitor, '_ams_present', None)
    monitor._ams_present = present
    # Rack identity can arrive later in get_version.
    reported = set()
    for layout in (None, *RACK_LAYOUTS.values()):
        for index, unit in ams_sensors(report, rack=True, layout=layout):
            identity = index if layout else _unit_id(unit, index)
            if not layout:
                reported.add(identity)
            update = {k: unit[k] for k in SENSOR_FIELDS.intersection(unit)}
            if not update:
                continue
            sensor = inputs.setdefault((layout, identity), _Sensor(index, now, now, {}))
            sensor.seen = now
            if 'info' in update or 'dry_time' in update:
                sensor.status_seen = now
            setting = sensor.fields.get('dry_setting')
            if isinstance(update.get('dry_setting'), dict) and isinstance(setting, dict):
                update['dry_setting'] = {**setting, **update['dry_setting']}
            sensor.fields.update(update)
    if present is not None:
        inputs = {k: v for k, v in inputs.items() if k[0] or k[1] in present or k[1] in reported}
    existing = sorted((present or set()) | {unit for layout, unit in inputs if not layout})
    # A position whose unit changed must not keep the previous unit's reading.
    moved = {index for index, pair in enumerate(zip(getattr(monitor, '_ams_order', []), existing)) if pair[0] != pair[1]}
    monitor._ams_moved = getattr(monitor, '_ams_moved', set()) | moved
    monitor._ams_order = existing
    monitor._ams_inputs = inputs
    monitor._ams_plain = {}
    monitor._dryer_hints = {}
    monitor._ams_zones = {}
    fun2 = monitor._state.get('fun2')
    for (layout, unit), sensor in inputs.items():
        if not layout:
            sensor.position = existing.index(unit)
            # Advisory only. A command must independently confirm every fact after pushall.
            if hint := dryer_info(unit, sensor.fields, fun2):
                monitor._dryer_hints[str(sensor.position)] = hint
        samples = parse_ams_sensors([(sensor.position, sensor.fields)], layout, fun2)
        if not samples and (drying := parse_ams_drying(sensor.fields, fun2))['status'] == 'off':
            # No climate reading. Kept only to end a status that was stored before.
            samples = [{'humidity': None, 'temperature': None, 'humidity_percent': None, 'drying': drying, 'ends_only': True}]
        for sample in samples:
            target = monitor._ams_zones if layout else monitor._ams_plain
            target[sensor.position] = (sensor.seen, sample, sensor.status_seen)


def capture(monitor, runtime, rack, connection=None):
    """Write a scheduled batch or just the units whose drying status changed."""
    now = runtime.time.time()
    regular = connection is not None and now - getattr(monitor, '_last_ams_env', 0) >= AMS_ENV_INTERVAL
    samples = getattr(monitor, '_ams_zones' if rack else '_ams_plain', {})
    committed = getattr(monitor, '_ams_dry_status', {})
    changes = getattr(monitor, '_ams_dry_changes', {})
    before_reset = getattr(monitor, '_ams_dry_before_reset', set())
    # A unit that is gone must not leave its last warning as the newest reading.
    gone = [(index, dict.fromkeys(('humidity', 'temperature', 'humidity_percent')), {})
            for index, status in committed.items() if index not in samples and status not in (None, 'off')]
    moved = set() if rack else getattr(monitor, '_ams_moved', set())
    if not rack and (present := getattr(monitor, '_ams_present', None)) is not None:
        # Removed while disconnected: the first report that counts the units ends its stored warning.
        gone += [(index, dict.fromkeys(('humidity', 'temperature', 'humidity_percent')), {})
                 for index in before_reset if index not in samples and index not in committed and index >= len(present)]
    entries = gone
    for index, (seen, sample, status_seen) in samples.items():
        drying = sample.get('drying', {})
        if rack and now - seen > 2 * AMS_ENV_INTERVAL and drying.get('status') not in ('error', 'heat_out_of_control'):
            continue
        if sample.get('ends_only') and committed.get(index) in (None, 'off') and index not in before_reset | moved:
            continue
        # The minutes count down while drying, so a silent countdown is not current.
        # Other states, above all a fault, stay until the printer reports a change or disconnects.
        if drying.get('status') == 'drying' and now - status_seen > 2 * AMS_ENV_INTERVAL:
            drying = {}
        if regular or index in moved or (drying.get('status') != committed.get(index)
                       and (index not in changes or now - changes[index] >= CHANGE_INTERVAL)):
            entries.append((index, sample, drying))
    hints = getattr(monitor, '_dryer_hints', {})
    changed = not rack and hints != getattr(monitor, '_saved_dryer_hints', {})
    if not changed and not entries and (not regular or rack):
        return
    if connection is None and now < getattr(monitor, '_ams_retry_at', 0):
        return
    try:
        with nullcontext(connection) if connection is not None else runtime.get_db() as conn:
            try:
                if changed:
                    conn.execute("INSERT INTO system_config(key,value) SELECT 'ams.dryer.' || CAST(id AS TEXT) "
                                 "|| '.' || CAST(created_at AS TEXT), ? FROM printers WHERE id=? "
                                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                 (runtime.json.dumps(hints), monitor.printer_id))
                for index, sample, drying in entries:
                    conn.execute(
                        "INSERT INTO ams_telemetry (printer_id, ams_unit, humidity, temperature, humidity_percent, "
                        "dry_status, dry_minutes_left, dry_target_temp, dry_filament) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (monitor.printer_id, index, sample['humidity'], sample['temperature'], sample['humidity_percent'],
                         drying.get('status'), drying.get('minutes_left'), drying.get('target_temp'), drying.get('filament')))
                    if sample.get('label'):
                        label = {str(index): sample['label']}
                        conn.execute("INSERT INTO system_config(key,value) SELECT 'ams.zone.' || CAST(id AS TEXT) "
                                     "|| '.' || CAST(created_at AS TEXT) || '.' || ?, ? FROM printers WHERE id=? "
                                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                     (str(index), runtime.json.dumps(label), monitor.printer_id))
                if regular:
                    conn.execute(  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- constant retention interval
                        f"DELETE FROM ams_telemetry WHERE recorded_at < {runtime.sql.now_offset('-90 days')}")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    except Exception as exc:
        runtime.log.debug(f"[{monitor.name}] AMS env capture: {exc}")
        monitor._ams_retry_at = now + RETRY_INTERVAL  # Do not wait on a busy database at every message.
        return
    # Neither a failed insert nor a failed commit consumes the change or its throttle.
    if changed:
        monitor._saved_dryer_hints = hints
    for index, _, drying in entries:
        status = drying.get('status')
        if index in moved or index in before_reset or (
                committed.get(index) != status and (index in committed or status not in (None, 'off'))):
            monitor._ams_drying_changed = True
        committed[index] = status
        before_reset.discard(index)
        moved.discard(index)
        if not regular:
            changes[index] = now
    monitor._ams_dry_status = committed
    monitor._ams_dry_changes = changes
    if regular:
        monitor._last_ams_env = now
