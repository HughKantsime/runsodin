"""Raw-only AMS facts. These facts do not prove mechanical feed readiness."""
from dataclasses import dataclass, field
import re
from typing import Literal

from core.filament_color import hex_color
from core.material_identity import canonical_reported_material
from modules.printers.nozzle_capability import rack_slot_id

from modules.printers.telemetry.bambu.ams_identity import (
    AMS_HT_FIRST_SLOT, AMS_HT_UNIT_COUNT, ams_trays_by_slot, ams_slot_number, external_feed_id, named_filament, tray_exists, unit_and_tray,
)

@dataclass(frozen=True)
class RawTrayFact:
    slot_number: int
    unit_id: int
    tray_id: int
    material: str | None
    material_state: Literal['reported', 'explicit_empty', 'unknown', 'invalid']
    # Firmware material labels cannot establish actual filament occupancy.
    mechanically_ready: None = None
    extruder: int | None = None
    color_hex: str | None = None
    externally_fed: bool = False
    # The printer's own reading for an externally fed rack position (empty AMS tray).
    external_material: str | None = None
    external_color_hex: str | None = None
    # The id the printer gave that reading (vir_slot[].id); the start command carries it.
    external_id: int | None = None
    # Ephemeral Education error detail only. Never use as evidence or log it.
    unknown_label: str | None = field(default=None, repr=False, compare=False)


def display_reported_label(value):
    if type(value) is str and len(value) <= 32 and value.isprintable() and value.strip():
        return value.strip()
    return None


def _real_id(value) -> bool:
    """A printer slot id: an integer, or a string of digits. A missing id never matches."""
    if type(value) is int:
        return True
    return isinstance(value, str) and value.strip().isdigit()


def parse_raw_ams_facts(print_packet, *, h3c=False, layout=None, education=False) -> tuple[RawTrayFact, ...]:
    """Parse only explicitly reported tray fields; no cache or snapshot claims.

    Missing AMS data produces no facts. Invalid batch identity is refused as a
    whole. Explicitly addressed trays with missing/bad material produce an
    ineligible fact, allowing downstream latest-observation fencing.
    """
    if not isinstance(print_packet, dict):
        raise ValueError('AMS packet shape unavailable')
    from modules.printers.printer_models import RACK_LAYOUTS
    layout = RACK_LAYOUTS['H3C'] if h3c else layout
    if 'ams' not in print_packet:
        return ()
    root = print_packet['ams']
    if not isinstance(root, dict) or not isinstance(root.get('ams'), list):
        raise ValueError('AMS packet shape unavailable')
    if len(root['ams']) > 4 + AMS_HT_UNIT_COUNT:
        raise ValueError('AMS packet identity unavailable')
    if any(not isinstance(unit, dict) or not isinstance(unit.get('tray'), list)
           or len(unit['tray']) > (len(layout.positions) if layout else 4) for unit in root['ams']):
        raise ValueError('AMS packet identity unavailable')
    unit_ids = []
    for unit in root['ams']:
        identity = ams_slot_number(unit.get('id'), 0, layout=layout)
        # Four-tray units 0-3 and AMS HT units 128-135 are both known hardware;
        # an H2D reports its AMS HT in every AMS packet. Unknown ids refuse.
        if identity is None or identity in unit_ids:
            raise ValueError('AMS packet identity unavailable')
        unit_ids.append(identity)
    try:
        entries = ams_trays_by_slot(root['ams'], strict=True, layout=layout)
    except ValueError:
        raise ValueError('AMS packet identity unavailable') from None
    # BambuStudio DevFilaSystemParser::ParseAmsInfo: info bits 8-11 are
    # the bound physical extruder. Missing info and switcher bindings are unknown.
    bindings = {}
    for unit in root['ams']:
        info = None if layout else unit.get('info')  # A rack position is not a dual-nozzle binding.
        extruder = (int(info, 16) >> 8) & 0xf if type(info) is str and re.fullmatch('[0-9a-fA-F]{1,8}', info) else None
        bindings[int(unit['id'])] = extruder if extruder in (0, 1) else None
    virtual = print_packet.get('vir_slot')
    external = {}
    if layout and isinstance(virtual, list):
        # A reading is tied to a rack position by its id alone (256 - position). One without
        # a usable id belongs to no position: it is dropped here and the position stays empty.
        external = {str(reading['id']).strip(): reading for reading in virtual
                    if isinstance(reading, dict) and _real_id(reading.get('id'))
                    and named_filament(reading.get('tray_type'))}
    result = []
    for slot, tray in entries:
        unit, tray_id = unit_and_tray(slot, layout=layout)
        value = tray.get('tray_type')
        material = canonical_reported_material(value)
        rack_empty = bool(layout) and type(tray.get('state')) is int and tray['state'] == 0 and not value
        has_mask = bool(layout) or slot >= AMS_HT_FIRST_SLOT
        if rack_empty or (has_mask and tray_exists(root.get('tray_exist_bits'), slot, layout=layout) is False):
            material, state = None, 'explicit_empty'
        elif 'tray_type' not in tray:
            state = 'unknown'
        elif not isinstance(value, str) or len(value) > 32 or any(ord(c) < 32 for c in value):
            state = 'invalid'
        elif not value.strip():
            state = 'explicit_empty'
        elif material is not None:
            state = 'reported'
        elif isinstance(value, str) and len(value) <= 32 and not any(ord(c) < 32 for c in value):
            state = 'unknown'
        else:
            state = 'invalid'
        # An invalid label still refuses the whole Education read. Carry the
        # addressed slot as unknown so the teacher can identify it safely.
        if education and state == 'invalid':
            state = 'unknown'
        raw_id = rack_slot_id(slot) if layout and state == 'explicit_empty' else None
        reading = external.get(str(raw_id)) if _real_id(raw_id) else None
        result.append(RawTrayFact(slot, unit, tray_id, material, state, extruder=bindings.get(unit),
                                  unknown_label=display_reported_label(value) if education and state == 'unknown' else None,
                                  color_hex=hex_color(tray.get('tray_color')) if layout else None,
                                  externally_fed=reading is not None,
                                  external_material=named_filament(reading.get('tray_type')) if reading else None,
                                  external_color_hex=hex_color(reading.get('tray_color')) if reading else None,
                                  external_id=external_feed_id(reading.get('id')) if reading else None))
    return tuple(sorted(result, key=lambda fact: fact.slot_number))
