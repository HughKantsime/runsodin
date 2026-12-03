"""Validate archived plate selection against actual stored print members."""
import re
import zipfile
from fastapi import HTTPException


_MAX_SLOT_TO_DISPLAY = 1_000_000


class PlateSelectionError(HTTPException):
    """The selected plate cannot be scheduled."""


class MappingMaterialMismatch(HTTPException):
    """Keep the API detail stable while retaining the tray for dispatch diagnostics."""

    def __init__(self, target_slot, *, confirmed=True):
        super().__init__(400, 'Selected tray material does not match the source filament')
        self.target_slot = target_slot
        self.confirmed = confirmed


class MappingSlotUnavailable(HTTPException):
    def __init__(self, target_slot):
        super().__init__(400, f'AMS slot {target_slot} is not available on this printer')
        self.target_slot = target_slot


def bambu_plate_numbers(path: str) -> list:
    """The stored package's Metadata/plate_N.gcode numbers, from one bounded open.

    The member count is checked from the end-of-central-directory record before
    zipfile lists the directory, so an absurd stored package is refused cheaply."""
    from core.zip_bounds import open_bounded
    try:
        with open_bounded(path) as package:
            numbers = []
            for member in package.infolist():
                match = re.fullmatch(r"Metadata/plate_([1-9][0-9]*)\.gcode", member.filename)
                if match:
                    if member.is_dir() or member.file_size == 0:
                        raise HTTPException(400, "Selected archive contains an empty print plate")
                    numbers.append(int(match.group(1)))
    except (OSError, zipfile.BadZipFile, UnicodeDecodeError):
        raise HTTPException(400, "Original file is not a readable sliced Bambu 3MF") from None
    if len(numbers) != len(set(numbers)):
        raise HTTPException(400, "Archive contains ambiguous duplicate print plates")
    return sorted(numbers)


def validate_plate(path: str, plate_index: int, api_type: str, *, plate_numbers=None) -> int:
    """Return the one-based Bambu member number, never trust cached plate_count.
    Pass ``plate_numbers`` (from bambu_plate_numbers) to validate several plates of one
    package without reopening it."""
    if type(plate_index) is not int or plate_index < 0:
        raise HTTPException(400, "Plate index must be a nonnegative integer")
    if api_type != "bambu":
        if plate_index != 0:
            raise PlateSelectionError(400, "Plate selection is supported only for Bambu printers")
        return 1
    numbers = bambu_plate_numbers(path) if plate_numbers is None else plate_numbers
    # UI index N maps to protocol member N+1, never select by ZIP order.
    if plate_index + 1 not in numbers:
        raise PlateSelectionError(400, "Selected print plate is not present in the stored file")
    return plate_index + 1


def source_filaments(filaments_json):
    """Read file IDs, assigning positional IDs only to wholly legacy metadata."""
    import json
    try:
        filaments = json.loads(filaments_json or '[]')
        if not isinstance(filaments, list) or not 1 <= len(filaments) <= 16:
            raise ValueError()
        if any(not isinstance(f, dict) for f in filaments):
            raise ValueError()
        # Older installs stored no IDs. Never fill gaps in explicitly identified
        # metadata: mixed lists are ambiguous and must still fail closed.
        if all('slot' not in f for f in filaments):
            filaments = [{**f, 'slot': i + 1} for i, f in enumerate(filaments)]
        ids = [f['slot'] for f in filaments]
        if any(type(slot) is not int or not 1 <= slot <= 16 for slot in ids) or len(set(ids)) != len(ids):
            raise ValueError()
    except (TypeError, ValueError, KeyError):
        raise HTTPException(400, 'Original filament metadata is invalid') from None
    return filaments


def canonical_material(value):
    """The gate's canonical label for a material, or None when it is not recognised."""
    from core.material_identity import canonical_reported_material
    return canonical_reported_material(value)


def canonical_loaded_material(value):
    """Canonical label for a loaded inventory slot.

    The inventory enum stores Bambu's PLA-S as PLA_SUPPORT (core/base.py FilamentType).
    """
    if isinstance(value, str) and value.strip().upper() == 'PLA_SUPPORT':
        return 'PLA-S'
    return canonical_material(value)


def material_match(source, target):
    """The single material-equivalence rule (AMS gate and scheduler).

    True when both labels are recognised and equal, False when both are recognised and
    differ, None when either is unrecognised. The gate treats None as a mismatch; the
    scheduler treats it as unknown and never excludes on it."""
    source_material, target_material = canonical_material(source), canonical_material(target)
    if source_material is None or target_material is None:
        return None
    return source_material == target_material


def validate_mapping(mapping, filaments_json, slots, api_type, *, check_material=True):
    """Map one-based file IDs to a protocol vector indexed by ID minus one.

    Only held-job planning callers may defer the material check. Structural
    validation always applies; release and dispatch use the strict default.
    Legacy zero-based positions are accepted only as a complete mapping for a
    file whose positions agree with its IDs. Never mix numbering conventions.
    """
    if mapping is None:
        return None
    if api_type != 'bambu':
        raise HTTPException(400, 'AMS mapping is supported only for Bambu printers')
    filaments = source_filaments(filaments_json)
    if not isinstance(mapping, list) or len(mapping) != len(filaments):
        raise HTTPException(400, 'AMS mapping must cover every source filament')
    if not isinstance(slots, dict):
        raise HTTPException(400, 'Selected tray material facts are unavailable')
    for item in mapping:
        if not isinstance(item, dict) or set(item) != {'source_slot', 'target_slot'}:
            raise HTTPException(400, 'Invalid AMS mapping entry')
        if type(item['source_slot']) is not int or type(item['target_slot']) is not int:
            raise HTTPException(400, 'AMS mapping source_slot and target_slot must be whole numbers')
    raw_sources = [item['source_slot'] for item in mapping]
    sources = set(raw_sources)
    by_id = {f['slot']: f for f in filaments}
    legacy = (sources == set(range(len(filaments)))
              and all(f['slot'] == i + 1 for i, f in enumerate(filaments)))
    if sources != set(by_id) and not legacy:
        if len(sources) < len(raw_sources):
            seen = set()
            repeated = next(s for s in raw_sources if s in seen or seen.add(s))
            if abs(repeated) > _MAX_SLOT_TO_DISPLAY:
                raise HTTPException(400, 'The same source_slot appears more than once in the AMS mapping.')
            raise HTTPException(400, f'AMS mapping source_slot {repeated} appears more than once.')
        if any(abs(source) > _MAX_SLOT_TO_DISPLAY for source in sources):
            raise HTTPException(400, "AMS mapping source_slot must be the file's filament ID.")
        expected = ', '.join(str(n) for n in sorted(by_id)[:24])
        sent = ', '.join(str(n) for n in sorted(sources)[:24])
        label = 'filament ID' if len(by_id) == 1 else 'filament IDs'
        raise HTTPException(
            400,
            f"AMS mapping source_slot must be the file's filament ID. "
            f"This file uses {label} {expected}; the mapping sent {sent}.",
        )
    result = [-1] * max(by_id)
    for item in mapping:
        source = item['source_slot'] + (1 if legacy else 0)
        target = item['target_slot']
        if not 1 <= target <= 24:
            if abs(target) > _MAX_SLOT_TO_DISPLAY:
                raise HTTPException(400, 'AMS mapping target_slot must be 1 to 24')
            raise HTTPException(400, f'AMS mapping target_slot must be 1 to 24; got {target}')
        if target not in slots:
            raise MappingSlotUnavailable(target)
        if result[source - 1] != -1:
            raise HTTPException(400, f"AMS mapping source_slot {item['source_slot']} appears more than once.")
        if check_material:
            match = material_match(by_id[source].get('type'), canonical_loaded_material(slots[target]))
            if match is not True:
                raise MappingMaterialMismatch(target, confirmed=match is False or slots[target] == 'empty')
        result[source - 1] = target - 1
    return result
