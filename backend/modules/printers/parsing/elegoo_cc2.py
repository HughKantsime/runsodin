"""Centauri Carbon 2 LAN status. The SDK and captures describe deltas, not snapshots."""
import math
import re
from copy import deepcopy

BUSY = {0, *range(3, 14), 15}
PREPARING = {1041, 1045, 1096, 1405, 1906, 1081, 1082, 1086, 2801, 2802, 2901, 2902,
             1066, *range(1150, 1159), *range(1160, 1167)}
PRINT_STATES = ('', 'standby', 'printing', 'paused', 'complete', 'cancelled', 'error')
FAULTS = {
    101: 'Bed heating failed', 102: 'Bed sensor open', 106: 'Bed sensor short',
    103: 'Nozzle heating failed', 104: 'Nozzle sensor open', 105: 'Nozzle sensor short',
    107: 'Toolhead overheated', 108: 'Bed overheated', 109: 'Filament ran out',
    205: 'Chamber sensor fault', 206: 'Chamber sensor fault', 304: 'Z homing failed',
    401: 'Accelerometer fault', 605: 'Pressure sensor fault',
    **dict.fromkeys(range(701, 708), 'Fan or cover fault'), 704: 'Bed levelling failed',
    801: 'Communication fault', 802: 'Communication fault', 803: 'Critical system error',
    **dict.fromkeys(range(901, 904), 'Temperature too high'), 904: 'USB drive fault',
    905: 'USB drive fault', 906: 'Update failed', 1026: 'Bed levelling data missing',
    1101: 'Exhaust vent fault', 1102: 'Exhaust vent fault', 1210: 'Canvas communication fault',
    1211: 'Canvas filament ran out', 1220: 'Extruder fault', 1231: 'Cutter fault',
    1232: 'Cutter fault', **dict.fromkeys(range(1241, 1265), 'Filament feed or extrusion fault'),
}


def obj(value):
    return value if isinstance(value, dict) else {}


def number(value):
    if type(value) in (int, float) and abs(value) < 1e12 and math.isfinite(value):
        return value


def merge(base, delta):
    for key, value in delta.items():
        if key != 'exception_code' and isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value)
        else:
            base[key] = deepcopy(value)


def normalize(delta):
    delta = dict(delta)
    for alias, key in [('gcode_move', 'gcode_move_inf'), ('tool_head', 'toolhead')]:
        if alias in delta:
            delta.setdefault(key, delta.pop(alias))
    move = obj(delta.get('gcode_move_inf'))
    if 'extruder' in move:
        move.setdefault('e', move.pop('extruder'))
    return delta


def classify(raw):
    machine = obj(raw.get('machine_status'))
    main = machine.get('status')
    state = obj(raw.get('print_status')).get('state', '')
    faults = machine.get('exception_status')
    if type(main) != int or main not in range(16) or (faults is not None and not isinstance(faults, list)):
        return 'UNKNOWN'
    if faults or main == 14 or state == 'error':
        return 'ERROR'
    if state not in PRINT_STATES:
        return 'UNKNOWN'
    if main in BUSY:
        return 'BUSY'
    sub = machine.get('sub_status', 0 if main == 1 else None)
    if type(sub) != int or sub not in PREPARING | {0, 2501, 2502, 2505, 2401, 2402, 2075, 2077, 2503, 2504}:
        return 'UNKNOWN'
    if main == 1:
        return {'standby': 'IDLE', '': 'IDLE', 'complete': 'FINISHED',
                'cancelled': 'CANCELLED'}.get(state, 'UNKNOWN')
    if state == 'cancelled' or sub == 2504:
        return 'CANCELLED'
    if sub == 2077 or state == 'complete':
        return 'FINISHED'
    if sub == 2503:
        return 'STOPPING'
    if sub in (2401, 2402):
        return 'RESUMING'
    if sub in (2501, 2502, 2505) or state == 'paused':
        return 'PAUSED'
    return 'PRINTING'


def telemetry(raw):
    machine, job = obj(raw.get('machine_status')), obj(raw.get('print_status'))
    progress = number(machine.get('progress'))
    values = {'state': classify(raw), 'progress': progress if progress is not None and 0 <= progress <= 100 else None}
    for source, name in [('extruder', 'nozzle'), ('heater_bed', 'bed'), ('ztemperature_sensor', 'chamber')]:
        device = obj(raw.get(source))
        values[name + '_temp'] = number(device.get('temperature'))
        if name != 'chamber':
            values[name + '_target'] = number(device.get('target'))
    for source, key in [('remaining_time_sec', 'remaining_seconds'), ('print_duration', 'elapsed_seconds'),
                        ('current_layer', 'current_layer'), ('total_layer', 'total_layers')]:
        value = number(job.get(source))
        values[key] = value if value is not None and value >= 0 else None
    values['remaining_min'] = None if values['remaining_seconds'] is None else values['remaining_seconds'] // 60
    return values


def fault_list(raw):
    codes = obj(raw.get('machine_status')).get('exception_status')
    return [{'code': str(c), 'message': FAULTS.get(c, str(c)), 'severity': 'error'}
            for c in codes if type(c) == int] if isinstance(codes, list) else []


def trays(raw):
    boxes = obj(raw.get('canvas_info')).get('canvas_list')
    for box in boxes if isinstance(boxes, list) else ():
        unit, slots = obj(box).get('canvas_id'), obj(box).get('tray_list')
        if type(unit) != int or not 0 <= unit < 16 or not isinstance(slots, list):
            continue
        for tray in slots:
            tray = obj(tray)
            index = tray.get('tray_id')
            if type(index) == int and 0 <= index < 4 and tray.get('status') in (0, 1, 2):
                yield unit * 4 + index + 1, tray


def diagnostics(raw):
    """Export only documented numeric observations and bounded enums. Unknown keys can contain identifiers."""
    fields = {'machine_status': ('status', 'sub_status', 'progress'),
              'print_status': ('current_layer', 'total_layer', 'print_duration', 'total_duration', 'remaining_time_sec'),
              'extruder': ('target', 'temperature'), 'heater_bed': ('target', 'temperature'),
              'ztemperature_sensor': ('temperature',), 'gcode_move_inf': ('x', 'y', 'z', 'e', 'speed', 'speed_mode'),
              'led': ('status',), 'canvas_info': ('active_canvas_id', 'active_tray_id')}
    safe = {key: {k: v for k, v in obj(raw[key]).items() if k in names and number(v) is not None}
            for key, names in fields.items() if key in raw}
    state = obj(raw.get('print_status')).get('state')
    if state in PRINT_STATES:
        safe.setdefault('print_status', {})['state'] = state
    if 'machine_status' in safe:
        safe['machine_status']['exception_status'] = [int(f['code']) for f in fault_list(raw)]
    axes = obj(raw.get('toolhead')).get('homed_axes')
    if isinstance(axes, str) and re.fullmatch('[xyz]{0,3}', axes):
        safe['toolhead'] = {'homed_axes': axes}
    codes = obj(obj(raw.get('exception')).get('exception_code'))
    if 'exception_code' in obj(raw.get('exception')):
        safe['exception'] = {'exception_code': {k: {'time': t} for k, v in codes.items()
                             if re.fullmatch(r'[0-9]{1,5}', k) and (t := number(obj(v).get('time'))) is not None}}
    fans = obj(raw.get('fans'))
    if fans:
        safe['fans'] = {key: {'speed': speed} for key in ('fan', 'aux_fan', 'box_fan', 'heater_fan', 'controller_fan')
                        if (speed := number(obj(fans.get(key)).get('speed'))) is not None}
    if 'canvas_info' in safe:
        # Tray names and brands are user-editable text. Only export the positions and states.
        safe['canvas_info']['trays'] = [{'slot': index, 'status': tray['status']} for index, tray in trays(raw)]
    return safe


def slot_map(canvas):
    """Accept only the active Canvas position, never guess a tray."""
    canvas = obj(canvas)
    if not canvas or canvas.get('canvas_list') == []:
        return []
    unit, tray = canvas.get('active_canvas_id'), canvas.get('active_tray_id')
    if type(unit) != int or unit not in range(16) or type(tray) != int or tray not in range(4):
        return None
    return [{'t': 0, 'canvas_id': unit, 'tray_id': tray}]
