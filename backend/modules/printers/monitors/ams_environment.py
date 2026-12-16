"""AMS environmental samples, called under the existing MQTT monitor lock."""
from contextlib import nullcontext
from dataclasses import dataclass

from modules.printers.monitors.mqtt_telemetry import ams_sensors, parse_ams_sensors
from modules.printers.printer_models import RACK_LAYOUTS

AMS_ENV_INTERVAL = 300
CHANGE_INTERVAL = 30
RETRY_INTERVAL = 10
SENSOR_FIELDS = {'humidity', 'humidity_raw', 'temp', 'zone_slots', 'info', 'dry_time', 'dry_setting'}


@dataclass
class _Sensor:
    position: int
    seen: float
    status_seen: float
    fields: dict


def observe(monitor, report, now):
    """Merge sensor deltas only. Never feed cached trays back into inventory."""
    inputs = getattr(monitor, '_ams_inputs', {})
    plain = {str(unit.get('id', index)): index for index, unit in ams_sensors(report, rack=True)}
    known = {identity for (layout, identity) in inputs if layout is None}
    if plain and len(plain) >= len(known):
        # A full list sets the order and drops a unit that is gone.
        inputs = {k: v for k, v in inputs.items() if k[0] is not None or k[1] in plain}
        for (layout, identity), sensor in inputs.items():
            if layout is None:
                sensor.position = plain[identity]
    # Some models (A1) report the AMS only when it changes, so silence is not age:
    # a plain unit is dropped when the others kept reporting without it.
    newest = now if plain else max((v.seen for (layout, _), v in inputs.items() if layout is None), default=now)
    inputs = {k: v for k, v in inputs.items()
              if (newest if k[0] is None else now) - v.seen <= 2 * AMS_ENV_INTERVAL or (k[0] is None and k[1] in plain)}
    # Rack identity can arrive later in get_version.
    for layout in (None, *RACK_LAYOUTS.values()):
        for index, unit in ams_sensors(report, rack=True, layout=layout):
            update = {k: unit[k] for k in SENSOR_FIELDS.intersection(unit)}
            if not update:
                continue
            # Plain telemetry uses the position in the unit list, even for HT
            # (hardware id 128). A delta may contain just the second unit.
            identity = str(unit.get('id', index)) if not layout else str(index)
            key = (layout, identity)
            if key not in inputs:
                # A newly attached unit can arrive on its own at list offset 0.
                occupied = {v.position for (kind, _), v in inputs.items() if kind == layout}
                while index in occupied:
                    index += 1
                inputs[key] = _Sensor(index, now, now, {})
            sensor = inputs[key]
            sensor.seen = now
            if 'info' in update or 'dry_time' in update:
                sensor.status_seen = now
            setting = sensor.fields.get('dry_setting')
            if isinstance(update.get('dry_setting'), dict) and isinstance(setting, dict):
                update['dry_setting'] = {**setting, **update['dry_setting']}
            sensor.fields.update(update)
    monitor._ams_inputs = inputs
    monitor._ams_plain = {}
    monitor._ams_zones = {}
    for (layout, _), sensor in inputs.items():
        for sample in parse_ams_sensors([(sensor.position, sensor.fields)], layout, monitor._state.get('fun2')):
            target = monitor._ams_zones if layout else monitor._ams_plain
            target[sensor.position] = (sensor.seen, sample, sensor.status_seen)


def capture(monitor, runtime, rack, connection=None):
    """Write a scheduled batch or just the units whose drying status changed."""
    now = runtime.time.time()
    regular = connection is not None and now - getattr(monitor, '_last_ams_env', 0) >= AMS_ENV_INTERVAL
    samples = getattr(monitor, '_ams_zones' if rack else '_ams_plain', {})
    committed = getattr(monitor, '_ams_dry_status', {})
    changes = getattr(monitor, '_ams_dry_changes', {})
    entries = []
    for index, (seen, sample, status_seen) in samples.items():
        if rack and now - seen > 2 * AMS_ENV_INTERVAL:
            continue
        drying = sample.get('drying', {})
        # The minutes count down while drying, so a silent countdown is not current.
        # Other states, above all a fault, stay until the printer reports a change or disconnects.
        if drying.get('status') == 'drying' and now - status_seen > 2 * AMS_ENV_INTERVAL:
            drying = {}
        if regular or (drying.get('status') != committed.get(index)
                       and (index not in changes or now - changes[index] >= CHANGE_INTERVAL)):
            entries.append((index, sample, drying))
    if not entries and (not regular or rack):
        return
    if connection is None and now < getattr(monitor, '_ams_retry_at', 0):
        return
    try:
        with nullcontext(connection) if connection is not None else runtime.get_db() as conn:
            try:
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
    for index, _, drying in entries:
        status = drying.get('status')
        if committed.get(index) != status and (index in committed or status not in (None, 'off')):
            monitor._ams_drying_changed = True
        committed[index] = status
        if not regular:
            changes[index] = now
    monitor._ams_dry_status = committed
    monitor._ams_dry_changes = changes
    if regular:
        monitor._last_ams_env = now
