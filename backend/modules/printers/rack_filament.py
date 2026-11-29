"""Last reported printer-side filament on identified rack positions with an empty AMS tray."""

from core.base import FilamentType, slot_filament_value
from core.display_json import display_tray_state
from core.h3c_plate import RackMessage
from core.material_identity import canonical_reported_material
from modules.printers.printer_models import BAMBU_RACK_POSITIONS
from modules.printers.telemetry.bambu.ams_identity import hex_color, named_filament


def external_filament(position, stored_material, observation):
    """Call only for an identified rack. Missing AMS evidence is not an empty tray."""
    if position not in BAMBU_RACK_POSITIONS['H3C'] or stored_material != FilamentType.EMPTY:
        return None
    state = display_tray_state(observation)
    sources = state.get('rack_filament_sources')
    if not isinstance(sources, dict):
        return None
    # The inventory row incorporates tray_exist_bits. Cached AMS fields can
    # describe the previous spool even after the printer reports an empty tray.
    observed = state.get('observed')
    if not isinstance(sources.get('ams'), dict) and not (
            state.get('ams_unit') == 32 and isinstance(observed, dict) and observed.get('exists') is False):
        return None
    reading = sources.get('vir_slot')
    label = named_filament(reading.get('type')) if isinstance(reading, dict) else None
    if not label:
        return None
    material = slot_filament_value(canonical_reported_material(label) or 'unknown')
    preset = reading.get('preset')
    return dict(filament_type=material, color_hex=hex_color(reading.get('color')),
                preset_id=preset if isinstance(preset, str) and preset else None, externally_fed=True)


def external_feed_refusal(position):
    return RackMessage('external_feed', f'Position {position} is fed from outside the AMS. O.D.I.N. cannot send to it yet.')
