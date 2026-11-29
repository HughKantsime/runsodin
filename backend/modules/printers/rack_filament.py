"""Fresh printer-side filament on identified rack positions with an empty AMS tray."""
from datetime import datetime, timezone

from core.base import FilamentType, slot_filament_value
from core.display_json import display_tray_state
from core.h3c_plate import RackMessage
from core.material_identity import canonical_reported_material
from core.monitor_observations import fresh_report
from modules.printers.telemetry.bambu.ams_identity import hex_color


def external_filament(position, stored_material, observation, *, live_tray_empty=False):
    """Call only for an identified rack. Missing AMS evidence is not an empty tray."""
    if not 1 <= position <= 9 or (not live_tray_empty and stored_material != FilamentType.EMPTY):
        return None
    state = display_tray_state(observation)
    sources = state.get('rack_filament_sources')
    if not isinstance(sources, dict):
        return None
    if not live_tray_empty and not _empty_ams(sources, state):
        return None
    reading = sources.get('vir_slot')
    if not isinstance(reading, dict) or not isinstance(reading.get('type'), str):
        return None
    label = reading['type'].strip()
    if not label or label.lower() == 'empty':
        return None
    try:
        stamp = datetime.fromisoformat(reading['observed_at'])
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not fresh_report(report_age_seconds=age):
        return None
    material = slot_filament_value(canonical_reported_material(label) or 'unknown')
    preset = reading.get('preset')
    return dict(filament_type=material, color_hex=hex_color(reading.get('color')),
                preset_id=preset if isinstance(preset, str) and preset else None, externally_fed=True)


def _empty_ams(sources, state):
    ams = sources.get('ams')
    observed = state.get('observed')
    if isinstance(ams, dict):
        return not (ams.get('type') or ams.get('preset') or ams.get('color') not in (None, '', '00000000'))
    return state.get('ams_unit') == 32 and isinstance(observed, dict) and observed.get('exists') is False


def external_feed_refusal(position):
    return RackMessage('external_feed', f'Position {position} is fed from outside the AMS. O.D.I.N. cannot send to it yet.')
