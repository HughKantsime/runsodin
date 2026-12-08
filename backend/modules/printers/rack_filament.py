"""Last reported printer-side filament on identified rack positions with an empty AMS tray."""

from sqlalchemy import text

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


# B163 part 2, stage 2: the start command for an externally fed position is not
# encoded yet (the payload is read from a captured send). Every check before the
# command accepts such a position; this flag alone keeps the send refused. Stage 2
# adds the payload and removes this flag with external_feed_send_refusal.
EXTERNAL_FEED_SEND_AVAILABLE = False


def external_feed_send_refusal(positions):
    """The one stop for a send to externally fed positions. Called once, by the
    start gate, after every other check has accepted the mapped trays."""
    if EXTERNAL_FEED_SEND_AVAILABLE or not positions:
        return None
    return RackMessage('external_feed', 'Sending to an externally fed position is not available yet')


_READINGS_SQL = text(
    "SELECT fs.slot_number, fs.filament_type, fs.tray_observation, p.api_type, p.model, p.machine_type "
    "FROM filament_slots fs JOIN printers p ON p.id=fs.printer_id "
    "WHERE fs.printer_id=:id AND fs.slot_number BETWEEN 1 AND 9 ORDER BY fs.slot_number")


def external_readings(db, printer_id):
    """Position -> the printer's own reading, for each externally fed position of an identified rack."""
    from modules.printers.printer_models import identified_h3c
    found = {}
    for row in db.execute(_READINGS_SQL, {'id': printer_id}).mappings():
        if not identified_h3c(row):
            return {}
        reading = external_filament(row['slot_number'], row['filament_type'], row['tray_observation'])
        if reading:
            found[row['slot_number']] = reading
    return found


def with_external_readings(db, printer_id, trays):
    """Tray rows (slot, material, color_hex) as the mapping checks see them: an
    externally fed position holds what the printer reads there."""
    readings = external_readings(db, printer_id)
    result = []
    for tray in trays:
        reading = readings.get(tray['slot'])
        if not reading:
            result.append({**tray, 'externally_fed': False})
            continue
        fed = {**tray, 'material': reading['filament_type'], 'color_hex': reading['color_hex'], 'externally_fed': True}
        if 'color' in fed:
            fed['color'] = None  # The row's colour name described the spool that left the AMS tray.
        result.append(fed)
    return result
