"""Physical slot identity for Bambu AMS units.

Bambu numbers four-tray units (AMS, AMS 2 Pro, AMS Lite) 0-3 and single-tray
AMS HT units 128-135 (captured H2D: unit "128", module n3s/128). Slots 1-16
are the four-tray units; AMS HT unit 128+n is slot 17+n, matching the bit
position Bambu uses for it in ``tray_exist_bits`` (captured H2D: 0x100ff).

Job selections use physical slot minus one. Only the print command converts
an HT selection to its wire representation.
"""
import re

from core.tray_grams import tray_grams
from core.tray_identity import contradicts_rfid, rfid_fields, same_rfid_roll

from modules.printers.printer_models import RACK_LAYOUTS, rack_unit_layout
from modules.printers.telemetry.validators import coerce_int_or_raise

AMS_HT_FIRST_UNIT = 128
AMS_HT_UNIT_COUNT = 8
AMS_HT_FIRST_SLOT = 17


def ams_slot_number(unit_id, tray_id, *, h3c=False, layout=None):
    """No array-position fallback; unknown hardware IDs return None."""
    layout = RACK_LAYOUTS['H3C'] if h3c else layout
    try:
        unit = coerce_int_or_raise(unit_id)
        tray = coerce_int_or_raise(tray_id)
    except ValueError:
        return None
    if layout:
        return tray + 1 if unit == layout.unit and tray + 1 in layout.positions else None
    if 0 <= unit <= 3 and 0 <= tray <= 3:
        return unit * 4 + tray + 1
    if AMS_HT_FIRST_UNIT <= unit < AMS_HT_FIRST_UNIT + AMS_HT_UNIT_COUNT and tray == 0:
        return AMS_HT_FIRST_SLOT + unit - AMS_HT_FIRST_UNIT
    return None


def unit_and_tray(slot, *, h3c=False, layout=None):
    """Inverse of ams_slot_number for a validated physical slot."""
    layout = RACK_LAYOUTS['H3C'] if h3c else layout
    if layout:
        if slot in layout.positions:
            return layout.unit, slot - 1
        raise ValueError('Unknown rack position')
    if 1 <= slot < AMS_HT_FIRST_SLOT:
        return divmod(slot - 1, 4)
    if AMS_HT_FIRST_SLOT <= slot < AMS_HT_FIRST_SLOT + AMS_HT_UNIT_COUNT:
        return AMS_HT_FIRST_UNIT + slot - AMS_HT_FIRST_SLOT, 0
    raise ValueError('Unknown AMS slot')


def has_ht_target(mapping):
    return any(AMS_HT_FIRST_SLOT <= index + 1 < AMS_HT_FIRST_SLOT + AMS_HT_UNIT_COUNT for index in mapping)


def external_feed_id(value):
    """The id a rack printer reports for a position's own reading (vir_slot[].id), or None.

    Captured H3C (Bambu Studio send to position 8, Dec 8 2026): 248, in the start
    command and in the feeding source the printer reports while printing.
    """
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        value = int(value.strip())
    return value if type(value) is int and 240 <= value <= 255 else None


def rack_source_position(source, layout=None):
    """The rack position a feeding source (``unit << 8 | tray``) names, or None.

    A built-in unit's tray t is position t + 1. An external source (external_feed_id, tray 0) is the
    externally fed position itself, 256 - unit (captured H3C, Dec 8 2026: 248 is position 8).
    Unit 255 is no source.
    """
    layout = layout or RACK_LAYOUTS['H3C']
    unit, tray = source >> 8, source & 0xFF
    position = ams_slot_number(unit, tray, layout=layout)
    if position is None and tray == 0 and unit != 255 and external_feed_id(unit) is not None \
            and 256 - unit in layout.positions:
        position = 256 - unit
    return position


def print_mapping_fields(mapping, *, h3c=False, external_feed_ids=None):
    """Both senders share this translation at the wire boundary.

    external_feed_ids: rack position -> the id the printer reported for that
    position's own reading, for each mapped position the start gate accepted as
    externally fed. Such a position is sent as that id with slot 0. A rack mapping
    never names one position twice (the mapping checks refuse it before the send), so
    a second filament on an externally fed position is refused here, never re-encoded.
    """
    external = dict(external_feed_ids or {})
    used = set()
    if external and not h3c:
        raise ValueError('An external feed id applies to a rack printer only')
    if any(AMS_HT_FIRST_UNIT <= index < AMS_HT_FIRST_UNIT + AMS_HT_UNIT_COUNT for index in mapping):
        raise ValueError('Select an AMS HT tray by its physical slot')
    if h3c and (not mapping or any(type(i) is not int or not -1 <= i < 9 for i in mapping)):
        raise ValueError('Choose a position from 1 to 9 for each H3C filament.')
    if not h3c and not has_ht_target(mapping):
        return {'ams_mapping': mapping}
    flat = []
    pairs = []
    for index in mapping:
        if type(index) is int and index == -1:
            flat.append(-1)
            pairs.append({'ams_id': 255, 'slot_id': 255})
            continue
        if index + 1 in external:
            if index + 1 in used:
                raise ValueError(f'Two filaments are assigned to the external feed at position {index + 1}')
            used.add(index + 1)
            feed = external[index + 1]
            if external_feed_id(feed) is None or type(feed) is not int:
                raise ValueError(f'The printer did not report an id for the external feed at position {index + 1}')
            flat.append(feed)
            pairs.append({'ams_id': feed, 'slot_id': 0})
            continue
        unit, tray = unit_and_tray(index + 1, h3c=h3c)
        flat.append(RACK_LAYOUTS['H3C'].flat_base + tray if h3c else unit if unit >= AMS_HT_FIRST_UNIT else index)
        pairs.append({'ams_id': unit, 'slot_id': tray})
    if set(external) - used:
        raise ValueError('An external feed id was given for a position the job does not use')
    return {'ams_mapping': flat, 'ams_mapping2': pairs}


def named_filament(value):
    """The reported label, including unknown materials, or None for an unload."""
    label = value.strip() if isinstance(value, str) else ''
    return label if label and label.lower() != 'empty' else None


def is_rfid_tag(tag_uid):
    """Bambu reports non-RFID spools with an all-zero placeholder tag_uid."""
    return isinstance(tag_uid, str) and bool(tag_uid.strip()) and tag_uid.strip().strip('0') != ''


def ams_trays_by_slot(units, *, strict=False, h3c=False, layout=None):
    """Refuse invalid inventory batches; omit ambiguous display/cache entries."""
    layout = RACK_LAYOUTS['H3C'] if h3c else layout
    entries = []
    invalid = False
    seen = set()
    duplicate = set()
    if not isinstance(units, list):
        units = []
        invalid = True
    for unit in units:
        if not isinstance(unit, dict) or not isinstance(unit.get('tray', []), list):
            invalid = True
            continue
        if layout and str(unit.get('id')) != str(layout.unit):
            continue
        for tray in unit.get('tray', []):
            if not isinstance(tray, dict):
                invalid = True
                continue
            number = ams_slot_number(unit.get('id'), tray.get('id'), layout=layout)
            if number is None:
                invalid = True
                continue
            if number in seen:
                duplicate.add(number)
            seen.add(number)
            entries.append((number, tray))
    if strict and (invalid or duplicate):
        raise ValueError('AMS physical identity unavailable')
    return [(number, tray) for number, tray in entries if number not in duplicate]


def ams_connection_counts(units, slot_numbers, *, h3c=False, layout=None):
    layout = RACK_LAYOUTS['H3C'] if h3c else layout
    # A listed standard AMS has four slots even when its tray list is incomplete.
    if not isinstance(units, list):
        units = []
    if layout:
        connected = any(isinstance(unit, dict) and str(unit.get('id')) == str(layout.unit) for unit in units)
        return {'ams_slots': len(layout.positions) if connected else 0, 'ams_ht_slots': 0}
    first_slots = {ams_slot_number(unit.get('id'), 0) for unit in units if isinstance(unit, dict)}
    return {"ams_slots": 4 * sum(n is not None and n <= 16 for n in first_slots),
            "ams_ht_slots": sum(17 <= n <= 24 for n in slot_numbers)}


_HEX_COLOR = re.compile(r'#?([0-9A-Fa-f]{6})([0-9A-Fa-f]{2})?')


def hex_color(value):
    """RRGGBB from a 6- or 8-digit hex colour (optional '#'), or None.

    Alpha 00 is Bambu's no-colour placeholder (00000000 on loaded trays without
    a set colour), never a colour: it is None, not black.
    """
    match = _HEX_COLOR.fullmatch(value.strip()) if isinstance(value, str) else None
    if match is None or (match.group(2) or '').upper() == '00':
        return None
    return match.group(1).upper()


def reported_color(tray):
    """The tray's RRGGBB colour, or None when the report carries no colour.

    tray_color is RRGGBBAA; firmware that supports multi-colour trays repeats it
    in cols. An absent, malformed or placeholder tray_color falls back to cols[0].
    """
    cols = tray.get('cols')
    return hex_color(tray.get('tray_color')) or hex_color(cols[0] if isinstance(cols, list) and cols else None)


def _rfid(value):
    return value.strip().upper() if isinstance(value, str) and value.strip().strip('0') else None


def tray_swapped(tray, observation, destination, previous_spool):
    """Whether a different spool is in the tray than the slot last held.

    A tray resolved to a spool is a swap when that spool is not the slot's
    previous one. Otherwise the RFID identity is compared with the last
    observed one; an RFID spool replaced by a tagless one is a swap. A tagless
    tray after a tagless tray has unknown identity: not a swap (limitation:
    a different tagless spool of the same material keeps the known colour).
    """
    if destination is not None:
        return destination != previous_spool
    observed = (observation or {}).get('observed') or {}
    uuid, tag = _rfid(tray.get('tray_uuid')), _rfid(tray.get('tag_uid'))
    old_uuid, old_tag = _rfid(observed.get('uuid')), _rfid(observed.get('tag'))
    if uuid and old_uuid:
        return uuid != old_uuid
    if tag and old_tag:
        return tag != old_tag
    return bool(uuid or tag) != bool(old_uuid or old_tag)


def stored_observation(value):
    """A slot's stored tray observation, or {} when absent or unreadable."""
    import json
    try:
        result = json.loads(value) if value else {}
    except (TypeError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def slot_color(reported, filament_type, previous_type, previous_color, *, swapped=False, spool_color=None):
    """The slot colour for a loaded tray.

    A reported colour wins. Without one, a swapped spool takes that spool's own
    colour (or none); the same or an unknown spool keeps the known colour of
    the same loaded material.
    """
    if reported is not None:
        return reported
    if swapped:
        return hex_color(spool_color)
    return previous_color if filament_type == previous_type else None


def tray_exists(bits, slot_number, *, h3c=False, layout=None):
    layout = RACK_LAYOUTS['H3C'] if h3c else layout
    try:
        return bool(int(bits, 16) & (1 << (slot_number - 1 + (layout.flat_base if layout else 0)))) if isinstance(bits, str) else None
    except ValueError:
        return None


def _merge_tray_fields(held, tray):
    # Empty/replaced trays cannot inherit the previous spool's identity.
    if tray.get('_exists') is False or held.get('_exists') is False or (
            tray.get('state') == 0 and not tray.get('tray_type')) or any(
            tray[key] != held[key] for key in ('tag_uid', 'tray_uuid') if key in tray and key in held):
        return tray
    if 'tag_uid' not in tray and 'tray_uuid' not in tray and any(
            tray[key] != held[key] for key in ('tray_type', 'tray_color', 'tray_info_idx') if key in tray and key in held):
        return {**held, **tray, 'tag_uid': None, 'tray_uuid': None}
    merged = {**held, **tray}
    incoming_id = rfid_fields(tray)
    if any(incoming_id.values()) and not same_rfid_roll(rfid_fields(held), incoming_id):
        # An identifier first seen in this delta cannot attest to cached grams.
        for key in ('remain_g', 'tray_weight', '_grams_at'):
            if key not in tray:
                merged.pop(key, None)
    return merged


def merge_rack_trays(previous, incoming, *, received_at=None, fits_stored_roll=None):
    """A zone or a single tray may arrive between the full report and the next sync."""
    if not isinstance(previous, list) or not isinstance(incoming, list):
        return incoming
    if len(incoming) != 1 or not isinstance(incoming[0], dict):
        return incoming
    unit = str(incoming[0].get('id'))
    layout = rack_unit_layout(unit)
    old = [u for u in previous if isinstance(u, dict) and str(u.get('id')) == unit]
    new = incoming
    if not layout or len(old) > 1:
        return incoming
    if not old and (received_at is None or not isinstance(new[0].get('tray'), list)
                    or not any(isinstance(t, dict) and 'remain_g' in t for t in new[0]['tray'])):
        return incoming
    try:
        held = dict(ams_trays_by_slot(old, strict=True, layout=layout))
        for number, tray in ams_trays_by_slot(incoming, strict=True, layout=layout):
            previous_tray = held.get(number, {})
            held[number] = _merge_tray_fields(previous_tray, tray)
            if received_at is not None:
                # Before get_version identifies a rack, this cache owns its receipt times.
                _queue_gram_sample(number, held[number], tray, previous_tray, received_at, fits_stored_roll, rack=True)
            if previous_tray.get('_removed'):
                held[number] = {**held[number], '_removed': True}
    except ValueError:
        return incoming  # Let the normal writer validate the newer batch.
    return [{**(old[0] if old else {}), **new[0], 'tray': list(held.values())}]


def continues_gram_sample(old, sample):
    """Use the queued nominal for a delta unless the packet identifies a different roll."""
    prior = rfid_fields(old)
    if contradicts_rfid(prior, sample):
        return False
    incoming = rfid_fields(sample)
    if any(incoming.values()):
        return same_rfid_roll(prior, incoming)
    return not any(sample[k] != old[k] for k in ('tray_type', 'tray_color', 'tray_info_idx')
                   if k in old and k in sample)


def _queue_gram_sample(number, tray, sample, old, received_at, fits_stored_roll, *, rack):
    if 'remain_g' not in sample and 'remain_g' not in old:
        return
    # Validate the actual packet before replacing the queued sample. A
    # merged rack tray may still contain the previous packet's count.
    old_rfid = old if rack else {**old.get('_grams_rfid', {}), **old}
    same_roll = (not tray.get('_removed') and tray.get('_exists') is not False
                 and continues_gram_sample(old_rfid, sample))
    old_grams, old_nominal = tray_grams(old) if same_roll else (None, None)
    grams, nominal = tray_grams(sample, old_nominal)
    # A changed rack tag without material invalidated the cached loaded roll.
    # A subsequent, anonymous count cannot retroactively identify its roll.
    if (not tray.get('tray_type') and not any(rfid_fields(sample).values())
            and not (same_roll and old.get('_grams_at'))):
        grams = None
    missing_ids = {key: old_rfid[key] for key in ('tag_uid', 'tray_uuid')
                   if same_roll and key not in sample and old_rfid.get(key)}
    if (grams is not None and nominal is None and (old_grams is None or grams > old_grams)
            and fits_stored_roll and not fits_stored_roll(number, {**missing_ids, **tray})):
        grams = None
    if not rack and missing_ids and (grams is not None or old_grams is not None):
        # Generic inventory must see exactly the RFID fields from the packet.
        tray['_grams_rfid'] = missing_ids
    if grams is not None:
        tray['_grams_at'] = received_at
        if nominal is not None:
            tray['tray_weight'] = nominal
    elif old_grams is not None and old.get('_grams_at'):
        tray.update(remain_g=old_grams, tray_weight=old_nominal, _grams_at=old['_grams_at'])
    else:
        tray.pop('_grams_at', None)
        if 'remain_g' in tray:
            tray['remain_g'] = None


def inventory_report(units, bits=None, previous=(), *, h3c=False, layout=None, bit_only=False, received_at=None, fits_stored_roll=None):
    """Keep a removal seen between heartbeat writes, including bit-only reports."""
    layout = RACK_LAYOUTS['H3C'] if h3c else layout
    import copy
    result = copy.deepcopy(units)
    # A malformed earlier report is no prior state, and must not refuse every later packet.
    prior = dict(ams_trays_by_slot(list(previous) if isinstance(previous, (list, tuple)) else [], layout=layout))
    trays = ams_trays_by_slot(result, layout=layout)
    for number, tray in trays:
        if not bit_only:
            tray.pop('_grams_rfid', None)  # Internal evidence belongs only to a validated queued sample.
        exists = tray_exists(bits, number, layout=layout)
        if layout and not bit_only:
            if type(tray.get('state')) is int and tray['state'] == 0 and not tray.get('tray_type'):
                exists = False
            elif exists is None and tray.get('tray_type'):
                exists = True
        old = prior.get(number, {})
        tray['_exists'] = exists if exists is not None else old.get('_exists')
        tray['_removed'] = bool(old.get('_removed') or old.get('_exists') is False)
        sample = dict(tray)
        if layout:
            tray.update(_merge_tray_fields(old, tray))
        if layout and layout.model == 'P3C':
            # Neither percentage nor gram readings have been verified on AMS 3P.
            for key in ('remain', 'remain_g', 'tray_weight', '_grams_at', '_grams_rfid'):
                tray.pop(key, None)
        elif received_at is not None and not bit_only:
            _queue_gram_sample(number, tray, sample, old, received_at, fits_stored_roll, rack=bool(layout))
    return result
