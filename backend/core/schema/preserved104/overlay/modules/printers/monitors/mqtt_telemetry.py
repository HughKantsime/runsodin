"""
Telemetry parsing helpers for Bambu MQTT monitor.

Pure functions — no class state dependencies. Extracted from PrinterMonitor._on_status()
to keep that method focused on state management.
"""

import math
import re
from typing import NamedTuple, Optional


# Bambu Studio get_stage_string (read 2026-12-21), plus code 82 from the community
# Home Assistant integration (reported on an H3C). Keep labels at most 40 characters.
STAGE_MAP = {
    0: 'Idle', -1: 'Idle', 255: 'Idle',
    1: 'Auto bed leveling', 2: 'Heatbed preheating', 3: 'Vibration compensation', 4: 'Changing filament',
    5: 'Paused (M400)', 6: 'Paused (filament ran out)', 7: 'Heating nozzle', 8: 'Calibrating dynamic flow',
    9: 'Scanning bed surface', 10: 'Inspecting first layer', 11: 'Identifying build plate',
    12: 'Calibrating Micro Lidar', 13: 'Homing toolhead', 14: 'Cleaning nozzle tip',
    15: 'Checking extruder temperature', 16: 'Paused by the user', 17: 'Paused (front cover fell off)',
    18: 'Calibrating Micro Lidar', 19: 'Calibrating flow ratio', 20: 'Paused (nozzle temperature fault)',
    21: 'Paused (heatbed temperature fault)', 22: 'Unloading filament', 23: 'Paused (step loss)',
    24: 'Loading filament', 25: 'Motor noise cancellation', 26: 'Paused (AMS offline)',
    27: 'Paused (heatbreak fan too slow)', 28: 'Paused (chamber temperature fault)', 29: 'Cooling chamber',
    30: 'Paused (G-code pause)', 31: 'Motor noise showoff', 32: 'Paused (nozzle clumping)',
    33: 'Paused (cutter error)', 34: 'Paused (first layer error)', 35: 'Paused (nozzle clog)',
    36: 'Measuring motion precision', 37: 'Enhancing motion precision', 38: 'Measuring motion accuracy',
    39: 'Nozzle offset calibration', 40: 'High-temperature bed leveling', 41: 'Checking quick release lever',
    42: 'Checking door and top cover', 43: 'Laser calibration', 44: 'Checking platform',
    45: 'Checking BirdsEye camera position', 46: 'Calibrating BirdsEye camera',
    47: 'Auto bed leveling (phase 1)', 48: 'Auto bed leveling (phase 2)', 49: 'Heating chamber',
    50: 'Adjusting heatbed temperature', 51: 'Printing calibration lines', 52: 'Checking material',
    53: 'Calibrating live view camera', 54: 'Waiting for heatbed temperature', 55: 'Checking material position',
    56: 'Calibrating cutting module offset', 57: 'Measuring surface', 58: 'Thermal preconditioning',
    59: 'Homing blade holder', 60: 'Calibrating camera offset', 61: 'Calibrating blade holder position',
    62: 'Hotend pick and place test', 63: 'Waiting for chamber temperature', 64: 'Preparing hotend',
    65: 'Calibrating clumping detection', 66: 'Purifying chamber air', 67: 'Measuring rotary attachment',
    68: 'Moving toolhead to purge chute', 69: 'Cooling nozzle', 70: 'Moving toolhead to bed center',
    71: 'Active arc fitting', 72: 'Detecting hotend type', 73: 'Checking build plate alignment',
    74: 'Checking heatbed surface for objects', 75: 'Checking under the heatbed for objects',
    76: 'Pre-extrusion before printing', 77: 'Preparing AMS',
    82: 'Heatbed stabilizing',
}

ACTIVE_STAGE_LABELS = {'RUNNING': 'Printing', 'PREPARE': 'Preparing', 'PAUSE': 'Paused'}
ACTIVE_STATES = tuple(ACTIVE_STAGE_LABELS)


def parse_bambu_speed(state: dict) -> dict:
    """Report protocol mode and measured percentage without guessing either."""
    from modules.printers.telemetry.validators import coerce_int_or_raise
    result = {'speed_level': None, 'speed_percent': None}
    for raw_key, output_key in (('spd_lvl', 'speed_level'), ('spd_mag', 'speed_percent')):
        value = state.get(raw_key)
        if value is None:
            continue
        try:
            value = coerce_int_or_raise(value)
        except ValueError:
            continue
        if output_key == 'speed_level' and value in (1, 2, 3, 4):
            result[output_key] = value
        elif output_key == 'speed_percent' and 0 <= value <= 9007199254740991:
            # JSON consumers must be able to represent the integer exactly.
            result[output_key] = value
    return result


def resolve_stage_label(stg_cur: int, gcode_state: Optional[str]) -> str:
    """Convert numeric stage code to human-readable label.

    Use the active print state when the printer reports an idle stage.
    """
    stage = STAGE_MAP.get(stg_cur, f'Stage {stg_cur}')
    if gcode_state not in ACTIVE_STATES:
        stage = 'Idle'
    elif stage == 'Idle':
        stage = ACTIVE_STAGE_LABELS[gcode_state]
    return stage


def parse_lights(lights_report: list) -> Optional[bool]:
    """Extract lights_on bool from MQTT lights_report list.

    Returns None if lights_report is empty/missing.
    """
    if not lights_report:
        return None
    return any(l.get('mode') == 'on' for l in lights_report)


DRY_STATUSES = ('off', 'checking', 'drying', 'cooling', 'stopping', 'error', 'heat_out_of_control')


def _dry_number(value, low, high):
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,6}', value.strip()):
        value = int(value)
    return value if type(value) is int and low <= value <= high else None


def _hex(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9a-fA-F]+', value):
        return int(value[-2:], 16)  # Only the low byte is needed.


def parse_ams_drying(unit, fun2=None):
    """Decode only the AMS unit or zone itself, never a device or nozzle info field."""
    unit = unit if isinstance(unit, dict) else {}
    minutes = _dry_number(unit.get('dry_time'), 0, 100000)
    status = None
    info = _hex(unit.get('info'))
    if (_hex(fun2) or 0) & 0x20 and info is not None:
        code = info >> 4
        if code < len(DRY_STATUSES):
            status = DRY_STATUSES[code]
    elif minutes is not None:
        status = 'drying' if minutes else 'off'
    setting = unit.get('dry_setting')
    setting = setting if isinstance(setting, dict) else {}
    filament = setting.get('dry_filament')
    filament = filament.strip()[:64] if isinstance(filament, str) else ''
    return {'status': status, 'minutes_left': minutes,
            'target_temp': _dry_number(setting.get('dry_temperature'), 1, 120),
            'filament': filament if filament and filament != '-1' and filament.isprintable() else None}


def ams_sensors(ams_raw, *, rack=False, layout=None):
    ams_units = ams_raw.get('ams', []) if isinstance(ams_raw, dict) else []
    if not isinstance(ams_units, list):
        return []
    from modules.printers.printer_models import RACK_LAYOUTS
    sensors = []
    for index, unit in enumerate(ams_units):
        if not isinstance(unit, dict):
            continue
        if layout:
            if str(unit.get('id')) != str(layout.unit):
                continue
            zones = unit.get('zone_info')
            if isinstance(zones, list) and zones:
                for zone in zones:
                    if isinstance(zone, dict) and type(zone.get('zone_id')) is int and zone['zone_id'] + 1 in layout.positions:
                        sensors.append((zone['zone_id'], zone))
            elif layout.model == 'P3C':
                sensors.append((0, unit))
        elif not (rack and any(str(unit.get('id')) == str(r.unit) for r in RACK_LAYOUTS.values())):
            sensors.append((index, unit))
    return sensors


def parse_ams_env(ams_raw: dict, *, rack=False, h3c=False, layout=None, fun2=None) -> list:
    """Read humidity, temperature and drying from plain AMS units or individual zones."""
    if h3c:
        from modules.printers.printer_models import RACK_LAYOUTS
        layout = RACK_LAYOUTS['H3C']
    sensors = ams_sensors(ams_raw, rack=rack, layout=layout)
    return parse_ams_sensors(sensors, layout, fun2)


def parse_ams_sensors(sensors, layout, fun2):
    results = []
    for unit_idx, unit in sensors:
        humidity = unit.get('humidity')
        temperature = unit.get('temp')
        # Bambu reports humidity as string "1"-"5" or int
        if humidity is not None:
            try:
                if isinstance(humidity, bool):
                    raise ValueError('Boolean humidity is not a reading')
                parsed_humidity = int(humidity)
                if isinstance(humidity, float) and humidity != parsed_humidity:
                    raise ValueError('Humidity level must be an integer')
                humidity = parsed_humidity if 1 <= parsed_humidity <= 5 else None
            except (ValueError, TypeError, OverflowError):
                humidity = None
        if temperature is not None:
            try:
                if isinstance(temperature, bool):
                    raise ValueError('Boolean temperature is not a reading')
                temperature = float(temperature)
                if not math.isfinite(temperature):
                    temperature = None
            except (ValueError, TypeError, OverflowError):
                temperature = None
        # A unit with no humidity sensor (AMS lite) still reports a level ("5") next to a raw
        # reading of 0 and a temperature of 0: that is "no sensor", not "dry at 0 degrees".
        # Only a live temperature shows a sensor: a real AMS can report a raw reading of 0 with
        # one (captured X1C unit: level 5, raw 0, 23.7 C), and then its level is a reading.
        # With a raw 0 and a temperature that is 0, absent or unreadable, the level stays unknown.
        raw = unit.get('humidity_raw')
        try:
            percent = float(raw)
        except (ValueError, TypeError, OverflowError):
            percent = None
        drying = parse_ams_drying(unit, fun2)
        if percent == 0 and not temperature:
            if drying['status'] in (None, 'off'):
                continue
            humidity = temperature = percent = None
        humidity_percent = (percent if percent is not None and not isinstance(raw, bool)
                            and 0 <= percent <= 100 else None)
        if any(v is not None for v in (humidity, humidity_percent, temperature, drying['status'])):
            results.append({'unit_idx': unit_idx, 'humidity': humidity, 'temperature': temperature,
                            'humidity_percent': humidity_percent})
            if any(key in unit for key in ('dry_time', 'dry_setting', 'info')):
                results[-1]['drying'] = drying
            if layout:
                from modules.printers.ams_humidity import zone_label
                results[-1]['label'] = zone_label(unit)
    return results


def finite_nozzle_measurement(value) -> Optional[float]:
    """Keep unknown or malformed sensor values distinct from measured zero."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        measured = float(value)
    except (ValueError, OverflowError):
        return None
    return measured if math.isfinite(measured) else None


def _extruder_info(print_section, field, limit) -> dict:
    """print.device.extruder.info[] as {extruder_id: field}, for unsigned integers up to limit."""
    device = print_section.get('device') if isinstance(print_section, dict) else None
    extruder = device.get('extruder') if isinstance(device, dict) else None
    info = extruder.get('info') if isinstance(extruder, dict) else None
    result = {}
    if not isinstance(info, list):
        return result
    for entry in info:
        if not isinstance(entry, dict):
            continue
        ident, value = entry.get('id'), entry.get(field)
        if (isinstance(ident, bool) or not isinstance(ident, int)
                or isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit):
            continue
        result[ident] = value
    return result


def h2d_extruder_temperatures(print_section: dict) -> dict:
    """Decode print.device.extruder.info[] into {extruder_id: (current, target)}.

    Real H2D frames report per-extruder temperatures only here, packed as
    ``current | target << 16``; they never send ``nozzle_temper_1``.
    """
    return {ident: (float(packed & 0xFFFF), float(packed >> 16))
            for ident, packed in _extruder_info(print_section, 'temp', 0xFFFFFFFF).items()}


def p3c_temperatures(packet):
    """Use the live tool in this report. The extruder may still describe the parked tool."""
    device = packet.get('device')
    nozzle = device.get('nozzle') if isinstance(device, dict) else None
    rows = nozzle.get('info') if isinstance(nozzle, dict) else None
    mounted = [r for r in rows if isinstance(r, dict) and type(r.get('id')) is int
               and r['id'] == 0] if isinstance(rows, list) else []
    if len(mounted) == 1:
        value = mounted[0].get('temp')
        if type(value) is int and 0 <= value <= 0xFFFFFFFF:
            return value & 0xFFFF, value >> 16
        if type(value) is float and 0 <= value <= 300:
            return value, packet.get('nozzle_target_temper')
    return h2d_extruder_temperatures(packet).get(0)


def feed_sources(print_section) -> dict:
    """Decode print.device.extruder.info[].snow into {extruder_id: source}.

    The source an extruder feeds from now, packed as ``unit << 8 | tray``. Captured
    H3C (Dec 8 2026): 0x2002 is rack unit 32 tray 2, 0xF800 is the external feed the
    printer reports with id 248, and unit 255 is no source. ``print.ams.tray_now``
    does not name a rack source (it read "255" then "0" in the same capture).
    """
    return _extruder_info(print_section, 'snow', 0xFFFF)


class RackFeed(NamedTuple):
    position: Optional[int]   # the rack position mounted now, or None
    idle: bool                # every reported source is unit 255 (no source)


def rack_feeding_position(print_section, layout=None) -> Optional[RackFeed]:
    """What an identified rack printer feeds from now; None when no extruder reports a source.

    Read from print.device.extruder.info[].snow, never print.ams.tray_now (which does not
    name a rack source). An unreadable source names no position. The captured H3C reports
    one extruder; with several, one position only when every extruder that names a source
    names the same one.
    """
    # Only H3C has verified source evidence. Explicitly clear a previous feeder.
    if layout and layout.model == 'P3C':
        return RackFeed(None, False)
    from modules.printers.telemetry.bambu.ams_identity import rack_source_position
    device = print_section.get('device') if isinstance(print_section, dict) else None
    extruder = device.get('extruder') if isinstance(device, dict) else None
    info = extruder.get('info') if isinstance(extruder, dict) else None
    reported = [entry for entry in info if isinstance(entry, dict) and 'snow' in entry] if isinstance(info, list) else []
    if not reported:
        return None
    sources = feed_sources(print_section)
    if len(sources) != len(reported):
        return RackFeed(None, False)
    named = [source for source in sources.values() if source >> 8 != 255]
    if not named:
        return RackFeed(None, True)
    positions = {rack_source_position(source, layout) for source in named}
    return RackFeed(positions.pop() if len(positions) == 1 else None, False)


def parse_h2d_nozzles(state: dict) -> Optional[dict]:
    """
    Extract dual-nozzle temperature data for H2D printers.
    Returns dict with nozzle_0 and nozzle_1 data, or None if no second nozzle data present.

    nozzle_0/nozzle_1 are Bambu extruder ids 0/1 from device.extruder.info
    when reported (real H2D firmware); legacy nozzle_temper(_1) otherwise.
    """
    extruders = h2d_extruder_temperatures(state)
    if 1 in extruders:
        first = extruders.get(0, (finite_nozzle_measurement(state.get('nozzle_temper')),
                                  finite_nozzle_measurement(state.get('nozzle_target_temper'))))
        return {
            'nozzle_0': {'temp': first[0], 'target': first[1]},
            'nozzle_1': {'temp': extruders[1][0], 'target': extruders[1][1]},
        }
    noz_t = finite_nozzle_measurement(state.get('nozzle_temper'))
    noz_tt = finite_nozzle_measurement(state.get('nozzle_target_temper'))
    noz1_t = finite_nozzle_measurement(state.get('nozzle_temper_1'))
    noz1_tt = finite_nozzle_measurement(state.get('nozzle_target_temper_1'))
    if noz1_t is None and noz1_tt is None:
        return None
    return {
        'nozzle_0': {'temp': noz_t, 'target': noz_tt},
        'nozzle_1': {'temp': noz1_t, 'target': noz1_tt},
    }


def _external_spool(ext) -> Optional[dict]:
    if not isinstance(ext, dict) or not ext.get('tray_type'):
        return None
    color_raw = ext.get('tray_color', '')
    if not isinstance(color_raw, str):
        color_raw = ''
    remaining = None
    if ext.get('remain') is not None:
        from modules.printers.telemetry.validators import coerce_int_or_raise
        try:
            remaining = coerce_int_or_raise(ext['remain'])
        except ValueError:
            pass
    return {
        'material': ext.get('tray_type', ''),
        'color': f"#{color_raw}" if color_raw and not color_raw.startswith('#') else color_raw,
        'remain_percent': remaining,
    }


# Bambu virtual tray ids for the external spool holders on dual-extruder
# printers: 254 = deputy (left) extruder, 255 = main (right) extruder.
_VIR_SLOT_SIDES = {'254': 'left', '255': 'right'}


def parse_h2d_external_spools(state: dict) -> Optional[dict]:
    """
    Extract H2D external spool data (Ext-L / Ext-R).

    Real H2D frames report them as print.vir_slot (ids 254/255). The legacy
    print.ams.vt_tray shape is still accepted. ``state`` is the merged print
    section; a bare AMS dict (legacy callers) is accepted too.
    Returns dict of {left: {...}, right: {...}} or None if no external spool data.
    """
    if not isinstance(state, dict):
        return None
    external_spools = {}
    vir_slot = state.get('vir_slot')
    if isinstance(vir_slot, list):
        for idx, ext in enumerate(vir_slot[:2]):
            side = _VIR_SLOT_SIDES.get(str(ext.get('id')) if isinstance(ext, dict) else None,
                                       'left' if idx == 0 else 'right')
            spool = _external_spool(ext)
            if spool:
                external_spools[side] = spool
        return external_spools or None
    ams_raw = state.get('ams') if isinstance(state.get('ams'), dict) else {}
    vt_tray = state.get('vt_tray') or ams_raw.get('vt_tray')
    if not vt_tray:
        return None
    ext_spools_raw = vt_tray if isinstance(vt_tray, list) else [vt_tray]
    for idx, ext in enumerate(ext_spools_raw[:2]):
        spool = _external_spool(ext)
        if spool:
            external_spools['left' if idx == 0 else 'right'] = spool
    return external_spools if external_spools else None


def ota_product_name(info_section) -> Optional[str]:
    """Printer model reported in a get_version reply: info.module[name=ota].product_name."""
    modules = info_section.get('module') if isinstance(info_section, dict) else None
    if not isinstance(modules, list):
        return None
    for module in modules:
        if isinstance(module, dict) and module.get('name') == 'ota':
            product = module.get('product_name')
            if isinstance(product, str) and product.strip():
                return product.strip()
    return None
