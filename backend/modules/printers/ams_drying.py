"""Bambu Studio idle drying profiles and live report checks for non-rack AMS units."""
import re
from dataclasses import dataclass

from core.material_identity import canonical_reported_material
from core.printer_utils import is_idle_state
from modules.printers.printer_models import rack_layout, rack_unit_layout
from modules.printers.telemetry.bambu.ams_identity import ams_slot_number, tray_exists

# Bambu Studio idle profiles (DevDryer.cpp): AMS 2 Pro (°C, hours), HT, cooling °C.
_PROFILES = {
    'PLA':  ((45, 12), (45, 12), 45),
    'PETG': ((65, 12), (65, 12), 55),
    'TPU':  ((65, 12), (75, 18), 40),
    'ABS':  ((65, 12), (80, 8), 75),
    'ASA':  ((65, 12), (80, 8), 85),
    'PC':   ((65, 12), (80, 8), 90),
    'PA':   ((65, 12), (85, 12), 150),
    'PVA':  ((65, 12), (85, 18), 40),
}
_ADAPTER = 'Connect the AMS to its own power adapter.'
_OUTLET = 'Remove the filament from the AMS outlet first.'
_REASONS = (
    'A print is using this AMS.', _ADAPTER, 'The AMS is busy.', _OUTLET,
    'The AMS is starting.', 'Switch the printer to 2D mode first.',
    'The AMS is already drying.', 'The AMS is updating.', _ADAPTER,
    'The AMS is stopping.', _OUTLET,
)
UNKNOWN = 'The printer did not confirm that this AMS is ready to dry.'
MISMATCH = 'ODIN could not match this AMS to the printer report. Check the AMS.'
EMPTY = 'Set the filament for this AMS first.'
RACK = 'Use the printer to control drying on a rack printer.'
BUSY = 'Wait until the printer is idle before starting drying.'


def refusal(code):
    if isinstance(code, list) and code:
        code = code[0]
    if isinstance(code, str) and re.fullmatch('[0-9]{1,2}', code):
        code = int(code)
    if type(code) is int and 0 <= code < len(_REASONS):
        return _REASONS[code]
    return 'The printer refused the drying request. Check the AMS.'


def _family(value):
    label = value.strip().upper().replace(' ', '-') if isinstance(value, str) else ''
    if label in ('NYLON_CF', 'NYLON_GF'):
        return 'PA'
    if label in ('PET', 'PCTG'):
        return 'PETG'
    name = (canonical_reported_material(label) or '').split('-')[0]
    name = {'PA6': 'PA', 'PA12': 'PA', 'PET': 'PETG'}.get(name, name)
    return name if name in _PROFILES else 'PLA'


@dataclass(frozen=True)
class Limits:
    filament: str
    temp_c: int
    hours: int
    max_hours: int
    cooling_temp: int

    def check(self, temp_c, hours):
        if type(temp_c) is not int or not 45 <= temp_c <= self.temp_c:
            return f'Choose a temperature from 45 to {self.temp_c} °C.'
        if type(hours) is not int or not 1 <= hours <= self.max_hours:
            return f'Choose a drying time from 1 to {self.max_hours} hours.'


def limits(kind, materials):
    """A known load with an unrecognised label uses the PLA profile."""
    families = [_family(m) for m in materials if m and m.strip().lower() not in ('', 'empty')]
    if not families or kind not in (3, 4):
        return None
    profiles = {f: _PROFILES[f][kind - 3] for f in families}
    limiting = min(profiles, key=lambda f: profiles[f][0])
    cap, hours = profiles[limiting]
    return Limits(limiting, cap, hours, min(24, max(h for _, h in profiles.values())),
                  min(60, min(_PROFILES[f][2] for f in families)))


def stored_limits(kind, materials):
    """Someone must have set at least one filament; only then do unnamed loads count as PLA."""
    if all(not m or m.strip().lower() in ('', 'empty', 'unknown') for m in materials):
        return None
    return limits(kind, materials)


def combined_limits(stored, live):
    limiting = min(stored, live, key=lambda profile: profile.temp_c)
    maximum = min(stored.max_hours, live.max_hours)
    return Limits(limiting.filament, limiting.temp_c, min(limiting.hours, maximum), maximum,
                  min(stored.cooling_temp, live.cooling_temp))


def limit_refusal(stored, combined, temp_c, hours):
    reason = combined.check(temp_c, hours)
    if reason and not stored.check(temp_c, hours):
        return 'The printer reports a different or unknown filament in this AMS. ' + reason
    return reason


def dryer_info(hardware, fields, fun2):
    """Shared by the monitor's form hints and the independent command check."""
    from modules.printers.monitors.mqtt_telemetry import _hex
    info = _hex(fields.get('info'))
    if info is None or ams_slot_number(hardware, 0) is None or info & 15 != (4 if hardware >= 128 else 3):
        return None
    reason = None
    reasons = fields.get('dry_sf_reason')
    if not (_hex(fun2) or 0) & 32:
        reason = 'The printer did not confirm support for remote drying.'
    elif not isinstance(reasons, list):
        reason = UNKNOWN
    elif reasons:
        reason = refusal(reasons[0])
    elif info >> 4:
        reason = 'The AMS is not off. Check the AMS before starting drying.'
    return {'id': hardware, 'kind': info & 15, 'reason': reason, 'active': bool(info >> 4)}


def _rack_model(packet):
    return rack_layout(packet.get('printer_type'), packet.get('machine_type'), packet.get('model'),
                       packet.get('reported_model'))


def resolve_unit(packet, number, starting, hardware_id=None):
    """A known stop target is independent of its rank in a partial report."""
    from modules.printers.monitors.ams_environment import _present_units
    root = packet.get('ams')
    units = root.get('ams') if isinstance(root, dict) else None
    if _rack_model(packet):
        return None, RACK
    if not isinstance(units, list) or not 1 <= number <= 12:
        return None, MISMATCH
    by_id = {}
    for unit in units:
        if not isinstance(unit, dict) or not re.fullmatch('[0-9]{1,3}', str(unit.get('id'))):
            return None, MISMATCH
        hardware = int(unit['id'])
        if rack_unit_layout(hardware) or unit.get('zone_info'):
            return None, RACK
        if ams_slot_number(hardware, 0) is None or hardware in by_id:
            return None, MISMATCH
        by_id[hardware] = unit
    if not starting:
        if hardware_id is not None:
            return (by_id[hardware_id], None) if hardware_id in by_id else (None, MISMATCH)
        if 'ams_exist_bits' not in root:
            return None, MISMATCH
    present = set(by_id)
    if 'ams_exist_bits' in root:
        present = _present_units(root)
        if not present or int(root['ams_exist_bits'], 16) >> 12 or not present.issuperset(by_id):
            return None, MISMATCH
        # A stop may use a partial report when the live mask confirms its rank.
        if starting and present != set(by_id):
            return None, MISMATCH
    if number > len(present) or sorted(present)[number - 1] not in by_id:
        return None, MISMATCH
    return by_id[sorted(present)[number - 1]], None


def live_unit(packet, number, starting, hardware_id=None):
    from modules.printers.monitors.mqtt_telemetry import _hex
    unit, reason = resolve_unit(packet, number, starting, hardware_id)
    if reason:
        return None, reason
    hardware = int(unit['id'])
    if hardware_id is not None and hardware_id != hardware:
        return None, MISMATCH
    info = dryer_info(hardware, unit, packet.get('fun2'))
    if not info or not (_hex(packet.get('fun2')) or 0) & 32:
        return None, 'The printer did not confirm remote drying for this AMS.'
    if starting:
        state = packet.get('gcode_state')
        if not isinstance(state, str) or not is_idle_state(state):
            return None, BUSY
        if info['reason']:
            return None, info['reason']
    return unit, None


def _safety_facts(packet):
    from modules.printers.monitors.mqtt_telemetry import _hex
    root = packet.get('ams', {})
    if not isinstance(root, dict) or _rack_model(packet):
        raise ValueError
    facts = {}
    if 'fun2' in packet:
        facts['fun2'] = (_hex(packet['fun2']) or 0) & 32
    for key in ('ams_exist_bits', 'tray_exist_bits'):
        if key in root:
            facts[key] = str(root[key]).lower()
    units = root.get('ams')
    if 'ams' in root:
        # A full report that no longer lists a unit must count as a change.
        if 'gcode_state' in packet or not units:
            facts['units'] = sorted(str(u.get('id')) for u in units)
        for unit in units:
            name = str(unit.get('id'))
            if rack_unit_layout(int(name)) or unit.get('zone_info'):
                raise ValueError
            if 'info' in unit:
                facts[name, 'info'] = _hex(unit['info'])
            if 'dry_sf_reason' in unit:
                facts[name, 'reason'] = str(unit['dry_sf_reason'])
            trays = unit.get('tray', [])
            if 'tray' in unit and ('gcode_state' in packet or not trays):
                facts[name, 'trays'] = sorted(str(t['id']) for t in trays)
            for tray in trays:
                for key in ('tray_type', 'tag_uid', 'tray_uuid', 'tray_info_idx'):
                    if key in tray or 'gcode_state' in packet:
                        facts[name, 'tray', str(tray['id']), key] = tray.get(key)
    return facts


def safety_changed(checked, newer):
    """Whether a later report differs in anything a start relied on. Unreadable counts as changed."""
    try:
        if 'gcode_state' in newer and not isinstance(newer['gcode_state'], str):
            return True
        before = _safety_facts(checked)
        return any(key not in before or before[key] != value for key, value in _safety_facts(newer).items())
    except (AttributeError, KeyError, TypeError, ValueError):
        return True


def live_materials(unit, root):
    """A changed load in pushall can lower the stored limit, never raise it."""
    hardware = int(unit['id'])
    trays = unit.get('tray', [])
    bits = root.get('tray_exist_bits')
    if not isinstance(trays, list) or (bits is not None and
            (not isinstance(bits, str) or not re.fullmatch('[0-9a-fA-F]{1,8}', bits))):
        raise ValueError
    labels = {}
    for tray in trays:
        if not isinstance(tray, dict):
            raise ValueError
        slot = ams_slot_number(hardware, tray.get('id'))
        if slot is None or slot in labels:
            raise ValueError
        raw = tray.get('tray_type')
        label = raw.strip() if isinstance(raw, str) else ''
        labels[slot] = label if label.lower() != 'empty' else ''
    slots = [ams_slot_number(hardware, i) for i in range(1 if hardware >= 128 else 4)]
    if bits is not None:
        return [labels.get(slot) or 'Unknown' for slot in slots if tray_exists(bits, slot)] or None
    if not any(labels.values()):
        return None
    return [labels.get(slot) or 'Unknown' for slot in slots]
