"""
printer_models.py — Centralized printer model code mappings.

Maps raw API/protocol codes to friendly display names for Bambu, PrusaLink,
and Elegoo protocols. Used by test-connection endpoints to auto-detect model.

Usage:
    from printer_models import normalize_model_name

    name = normalize_model_name("bambu", "BL-P001")  # -> "X1C"
    name = normalize_model_name("bambu", "Bambu Lab H2D")  # -> "H2D"
    name = normalize_model_name("bambu", "UNKNOWN")   # -> "UNKNOWN" (passthrough)
    name = normalize_model_name("bambu", "")          # -> None
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Optional

# ---------------------------------------------------------------------------
# Bambu Lab: the single source of truth for Bambu model identity.
#
# Keys are Bambu machine model ids: the `model_id` of Bambu Studio's machine
# profiles (resources/profiles/BBL/machine/*.json; every model_id there as of
# Bambu Studio 02.05.00.66), which is also what sliced
# 3MF files carry as `printer_model_id` and what MQTT `printer_type` reports
# when present. The captured A1 3MF fixture carries N2S. The captured A1/H2D
# MQTT sessions carry no `printer_type` at all; their identity is the ota
# module's `product_name` ("Bambu Lab A1", "Bambu Lab H2D"), handled by
# BAMBU_PRODUCT_NAMES below.
#
# Hardware evidence: N2S (A1) and the product names "Bambu Lab A1" and
# "Bambu Lab H2D" are captured from real printers. The remaining ids follow
# Bambu Studio's machine profiles and are not yet confirmed on hardware.
# Codes that previously appeared here without a source (BL-P003, BL-P00401,
# BL-P00501, BL-A001, BL-A002, BL-A003, BL-H001) were removed; an
# unrecognised code passes through unchanged.
# ---------------------------------------------------------------------------
BAMBU_MODEL_IDS = {
    "BL-P001": "X1C",
    "BL-P002": "X1",
    "C13": "X1E",
    "C11": "P1P",
    "C12": "P1S",
    "N1": "A1 Mini",
    "N2S": "A1",
    "N7": "P2S",
    "N11": "P3C",
    "N11-V2": "P3C",
    "N10": "H3C",  # Firmware folder in the printer's calibration file path.
    "O1C2": "H2C",
    "O1D": "H2D",
    "O1E": "H2D Pro",
    "O1S": "H2S",
}

# Product names reported in info.module[name=ota].product_name, without the
# "Bambu Lab " prefix, upper-cased -> friendly name.
BAMBU_PRODUCT_NAMES = {
    "X1 CARBON": "X1C",
    "X1C": "X1C",
    "X1": "X1",
    "X1E": "X1E",
    "P1P": "P1P",
    "P1S": "P1S",
    "A1": "A1",
    "A1 MINI": "A1 Mini",
    "P2S": "P2S",
    "P3C": "P3C",
    "H2D": "H2D",
    "H2D PRO": "H2D Pro",
    "H2S": "H2S",
    "H2C": "H2C",
    "H3C": "H3C",
}


@dataclass(frozen=True)
class UNVERIFIED:
    """No model-specific evidence. Keep the stated ODIN fallback."""
    default: object


@dataclass(frozen=True)
class NOT_SUPPORTED:
    """A documented limitation of this model."""
    source: str


def _by_model(*groups):
    """Group identical cells without implicitly assigning future printers a default."""
    cells = {}
    for value, models in groups:
        for model in models:
            if model in cells:
                raise ValueError(f'Duplicate Bambu coverage entry for {model}')
            cells[model] = value
    return cells


# The identification tables above define the population independently. Every
# column below must explicitly account for that population. Groups are fixed
# tuples, never "all identified models minus the exceptions".
_BED_256 = ('X1C', 'X1', 'X1E', 'P1P', 'P1S', 'P2S', 'P3C', 'A1')
_FIXED_DUAL = ('H2D', 'H2D Pro')
_SINGLE = ('X1C', 'X1', 'X1E', 'P1P', 'P1S', 'P2S', 'A1 Mini', 'A1', 'H3C', 'P3C', 'H2S')
_STANDARD_SLICE = ('X1C', 'X1', 'X1E', 'P1P', 'P1S', 'P2S', 'A1 Mini', 'A1', 'H2S')
_CHAMBER = ('P1P', 'P1S', 'A1', 'A1 Mini')
_NONMEASURING = NOT_SUPPORTED(
    'B158 requirement 2 and test_spool_rfid_identity: A1 reported 100% on a roll measured at 22%.'
)

# RTSPS confirmed on P2S (2026-11-02) and H3C (2026-11-22). P1S and A1
# chamber streams confirmed 2026-10-26; P1P and A1 Mini use the documented
# OpenBambuAPI / ha-bambulab chamber protocol.
_CAMERAS = _by_model(('rtsps', ('X1C', 'X1E', 'H2D', 'P2S', 'H3C')), ('chamber', _CHAMBER),
                     (UNVERIFIED(None), ('X1', 'H2D Pro', 'H2S', 'H2C', 'P3C')))

_FILE_MODELS = ('X1C', 'X1', 'X1E', 'P1P', 'P1S', 'P2S', 'A1 Mini', 'A1', 'H2D', 'H2D Pro', 'H2S', 'H2C', 'H3C', 'P3C')

BAMBU_MODEL_COVERAGE = {
    # ID, OTA product spellings, canonical compatibility key, HMS serial prefix.
    'identity': {
        'X1C': ('BL-P001', ('X1 CARBON', 'X1C'), 'x1c', '00M'),
        'X1': ('BL-P002', ('X1',), 'x1', '00W'),
        'X1E': ('C13', ('X1E',), 'x1e', '03W'),
        'P1P': ('C11', ('P1P',), 'p1p', '01S'),
        'P1S': ('C12', ('P1S',), 'p1s', '01P'),
        'A1 Mini': ('N1', ('A1 MINI',), 'a1-mini', '030'),
        'A1': ('N2S', ('A1',), 'a1', '039'),
        'P2S': ('N7', ('P2S',), 'p2s', '22E'),
        'P3C': ('N11', ('P3C',), 'p3c', '331'),
        'H3C': ('N10', ('H3C',), 'h3c', '32X'),
        'H2C': ('O1C2', ('H2C',), 'h2c', '31B'),
        'H2D': ('O1D', ('H2D',), 'h2d', '094'),
        'H2D Pro': ('O1E', ('H2D PRO',), 'h2d-pro', '239'),
        'H2S': ('O1S', ('H2S',), 'h2s', '093'),
    },
    # Total XY areas and nozzle_diameter counts from Studio machine profiles
    # (docs/dispatch-capability.md). Rack positions are ODIN's one-based slots.
    'bed': _by_model(((256, 256), _BED_256), ((180, 180), ('A1 Mini',)),
                     ((350, 320), _FIXED_DUAL), ((330, 320), ('H2C', 'H3C')), ((340, 320), ('H2S',))),
    'nozzles': _by_model((1, _SINGLE), (2, ('H2D', 'H2D Pro', 'H2C'))),
    'rack_positions': _by_model((range(1, 10), ('H3C',)), (range(1, 8), ('P3C',)), (UNVERIFIED(None), ('H2C',)),
                                (None, _STANDARD_SLICE + _FIXED_DUAL)),
    'ams_weight': _by_model((True, ('X1C', 'X1', 'X1E', 'H2D', 'P2S')), (_NONMEASURING, ('A1',)),
                            (UNVERIFIED(False), ('P1P', 'P1S', 'A1 Mini', 'H3C', 'H2D Pro', 'H2S', 'H2C', 'P3C'))),
    'reports_tray_grams': _by_model((True, ('H3C',)),
                                   (UNVERIFIED(False), _STANDARD_SLICE + _FIXED_DUAL + ('H2C', 'P3C'))),
    # The serial family is known independently of a model-specific fault list.
    'hms_table': _by_model((True, _STANDARD_SLICE + _FIXED_DUAL + ('H2C', 'H3C')),
                           (UNVERIFIED(False), ('P3C',))),
    'camera': _CAMERAS,
    # Chamber models and H3C normalize machine IDs and OTA spellings. Other
    # RTSPS models require these exact stored strings (including the Combo).
    'camera_inputs': _by_model(('normalized', _CHAMBER + ('H3C',)),
                               (('X1C', 'X1 Carbon', 'X1 Carbon Combo'), ('X1C',)),
                               (('X1E',), ('X1E',)), (('H2D',), ('H2D',)), (('P2S',), ('P2S',)),
                               ((), ('X1', 'H2D Pro', 'H2S', 'H2C', 'P3C'))),
    'preview_front': _by_model(('bottom', ('P2S',)), (UNVERIFIED(None), (
        'X1C', 'X1', 'X1E', 'P1P', 'P1S', 'A1 Mini', 'A1', 'H3C', 'H2C', 'H2D', 'H2D Pro', 'H2S', 'P3C'))),
    # Distinct slicer layouts retain their original proof rules. Inputs with
    # additional slicer/telemetry evidence can take a more restrictive path.
    'slice_layout': _by_model(('fixed-dual', _FIXED_DUAL), ('switcher', ('H2C',)),
                              ('onboard-rack', ('H3C',)), ('standard', _STANDARD_SLICE),
                              (UNVERIFIED(None), ('P3C',))),
    'nozzle_reach': _by_model((((0, 325), (25, 350)), _FIXED_DUAL), (UNVERIFIED(None), ('H2C', 'P3C')),
                              (None, _STANDARD_SLICE + ('H3C',))),
    'correct_320_bed': _by_model((True, _FIXED_DUAL), (False, _SINGLE + ('H2C',))),
    'gcode_template': _by_model(('Bambu Lab P2S', ('P2S',)), (UNVERIFIED(None), ('P3C',)), (None, (
        'X1C', 'X1', 'X1E', 'P1P', 'P1S', 'A1 Mini', 'A1', 'H3C', 'H2C', 'H2D', 'H2D Pro', 'H2S'))),
    # Legacy import is a substring lookup, distinct from the dispatch bed.
    'file_bed': _by_model(((256, 256), ('X1C', 'X1', 'X1E', 'P1P', 'P1S', 'A1', 'P3C')),
                          ((180, 180), ('A1 Mini',)), ((320, 320), _FIXED_DUAL),
                          (UNVERIFIED(None), ('P2S', 'H3C', 'H2C', 'H2S'))),
    'file_api_exact': dict.fromkeys(_FILE_MODELS, True),
    'variant_suffix': dict.fromkeys(_FILE_MODELS, True),
    # Additional substring markers independent of exact canonical identity.
    # Three obsolete ids and the generic vendor marker have no identified model.
    'file_markers': {
        'X1C': ('x1 carbon', 'x1c', 'bl-p001'), 'X1': ('bl-p002',), 'X1E': ('x1e', 'c13'),
        'P1P': ('p1p', 'c11'), 'P1S': ('p1s', 'c12'), 'A1 Mini': ('a1 mini',), 'A1': (),
        'P2S': (), 'P3C': (), 'H3C': (), 'H2C': ('h2c',), 'H2D': ('h2d', 'o1d'), 'H2D Pro': (), 'H2S': ('h2s',),
    },
    # The two form menus share display order. Setup also supplies a label and
    # initial slot count before a connection reports actual slots.
    'menu': {
        'X1C': (0, 'X1 Carbon', 4), 'X1E': (1, 'X1E', 4), 'X1': (2, 'X1', 4),
        'P1S': (3, 'P1S', 4), 'P1P': (4, 'P1P', 1), 'P2S': (5, 'P2S', 4),
        'A1': (6, 'A1', 4), 'A1 Mini': (7, 'A1 Mini', 4), 'H2D': (8, 'H2D', 4),
        'H2D Pro': (9, 'H2D Pro', 4), 'H2S': (10, 'H2S', 4), 'H2C': (11, 'H2C', 4), 'H3C': (12, 'H3C', 9),
        'P3C': (13, 'P3C', 7),
    },
    'modal_bed': _by_model(((256, 256), _BED_256), ((180, 180), ('A1 Mini',)), ((350, 320), _FIXED_DUAL),
                           ((330, 320), ('H2C', 'H3C')), ((340, 320), ('H2S',))),
    'camera_hint': {model: {'rtsps': 'automatic', 'chamber': 'chamber'}.get(transport, 'manual')
                    for model, transport in _CAMERAS.items()},
    'maintenance_filter': _by_model(('X1', ('X1C', 'X1', 'X1E')), ('P1S', ('P1S',)), ('A1', ('A1', 'A1 Mini')),
                                    (None, ('P1P', 'P2S', 'H2D', 'H2D Pro', 'H2S', 'H2C', 'H3C')),
                                    (UNVERIFIED(None), ('P3C',))),
}

BAMBU_AMS_MEASURING_IDS = frozenset(
    "".join(c for c in identifier if c.isalnum())
    for table in (BAMBU_MODEL_IDS, BAMBU_PRODUCT_NAMES)
    for identifier, model in table.items()
    if BAMBU_MODEL_COVERAGE['ams_weight'].get(model) is True
)
BAMBU_CHAMBER_CAMERA_MODELS = frozenset(model for model, transport in BAMBU_MODEL_COVERAGE['camera'].items()
                                      if transport == 'chamber')
BAMBU_RTSPS_CAMERA_MODELS = frozenset(
    spelling for model, inputs in BAMBU_MODEL_COVERAGE['camera_inputs'].items()
    if BAMBU_MODEL_COVERAGE['camera'].get(model) == 'rtsps'
    for spelling in ((model,) if inputs == 'normalized' else inputs)
)
BOTTOM_FRONT_MODELS = frozenset(model for model, edge in BAMBU_MODEL_COVERAGE['preview_front'].items()
                                if edge == 'bottom')
BAMBU_BEDS = {model: bed for model, bed in BAMBU_MODEL_COVERAGE['bed'].items() if isinstance(bed, tuple)}
_BAMBU_FRIENDLY_NAMES = {name.upper(): name for name in BAMBU_PRODUCT_NAMES.values()}
BAMBU_RACK_POSITIONS = {model: slots for model, slots in BAMBU_MODEL_COVERAGE['rack_positions'].items()
                        if isinstance(slots, range)}
BAMBU_NOZZLE_COUNTS = {model: count for model, count in BAMBU_MODEL_COVERAGE['nozzles'].items() if isinstance(count, int) and count > 1}


@dataclass(frozen=True)
class RackLayout:
    model: str
    unit: int
    flat_base: int

    @property
    def positions(self):
        return BAMBU_RACK_POSITIONS[self.model]


# One live extruder on each carriage. Parked tools are counted by position.
RACK_LAYOUTS = {'H3C': RackLayout('H3C', 32, 28), 'P3C': RackLayout('P3C', 33, 37)}
P3C_MONITORING = 'ODIN can monitor the P3C but cannot send prints to it yet.'


def rack_unit_layout(unit_id):
    return next((layout for layout in RACK_LAYOUTS.values() if str(layout.unit) == str(unit_id)), None)


def p3c_serial(value):
    """A serial or its prefix. Text with spaces is a name somebody typed."""
    return (isinstance(value, str) and value.strip().isalnum()
            and value.strip().startswith(BAMBU_MODEL_COVERAGE['identity']['P3C'][3]))


def bambu_nozzle_count(machine_type: Optional[str]) -> int:
    """Nozzle count for a stored machine_type / model code; 1 when unknown."""
    return BAMBU_NOZZLE_COUNTS.get(bambu_model_name(machine_type) or "", 1)


def bambu_model_name(raw_value: Optional[str]) -> Optional[str]:
    """Friendly Bambu model for a model id, product name or friendly name.

    Unrecognised values pass through stripped; empty values return None.
    """
    if not isinstance(raw_value, str) or not raw_value.strip():
        return None
    value = raw_value.strip()
    if p3c_serial(value):
        return 'P3C'
    upper = value.upper()
    for code, name in BAMBU_MODEL_IDS.items():
        if code.upper() == upper:
            return name
    # Firmware spells the same product "X1 Carbon" or "X1-Carbon"; compare
    # with hyphens, underscores and repeated spaces folded to one space.
    folded = " ".join(upper.replace("-", " ").replace("_", " ").split())
    product = folded[len("BAMBU LAB "):].strip() if folded.startswith("BAMBU LAB ") else folded
    if product in BAMBU_PRODUCT_NAMES:
        return BAMBU_PRODUCT_NAMES[product]
    return _BAMBU_FRIENDLY_NAMES.get(upper, value)


def rack_nozzle_ids(rows):
    """Raw or persisted nozzle IDs are rack evidence only without fixed extruders."""
    if isinstance(rows, str):
        try:
            rows = json.loads(rows)
        except (ValueError, RecursionError):
            return set()
    ids = set()
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                return set()
            identifier = row.get('id', row.get('extruder', row.get('nozzle_id')))
            if type(identifier) is not int or identifier < 16:
                return set()
            ids.add(identifier)
    return ids if len(ids) >= 3 else set()


def rack_layout(*values):
    from core.printer_identity import canonical_machine
    models = {canonical_machine(value) for value in values}
    # A conflicting stored identity must never enable the H3C sender.
    for model in ('P3C', 'H3C'):
        if model.lower() in models:
            return RACK_LAYOUTS[model]
    return None


def rack_model_identity(*values):
    """True for a rack, False for another known model, None for unidentified."""
    from core.printer_identity import canonical_machine
    return bool(rack_layout(*values)) if any(canonical_machine(v) for v in values) else None


def bambu_slot_counts(model, machine_type):
    """Configured positions only. AMS HT trays are always reported separately."""
    layout = rack_layout(model, machine_type)
    return (len(layout.positions),) if layout else (1, 4, 8, 12, 16)


def printer_prefix(printer):
    """Reuse only the non-secret prefix across a printer and its nested slot responses."""
    from modules.printers.bambu_hms_bundle import credential_prefix
    if isinstance(printer, Mapping):
        return credential_prefix(printer['api_key']) if printer.get('api_key') else printer.get('hms_model_prefix', '')
    # Fleet status deliberately defers credentials. Do not trigger a lazy
    # SELECT per printer while serializing a monitor-only projection.
    from sqlalchemy import inspect
    state = inspect(printer, raiseerr=False)
    if (state is not None and 'api_key' in state.unloaded) or not hasattr(printer, 'api_key'):
        return getattr(printer, 'hms_model_prefix', '')
    credential = printer.api_key
    cached = getattr(printer, '_bambu_prefix', None)
    if cached and cached[0] == hash(credential):
        return cached[1]
    prefix = credential_prefix(credential)
    if hasattr(printer, '__dict__'):
        vars(printer)['_bambu_prefix'] = (hash(credential), prefix)
    return prefix


def printer_rack(printer, *reported_models, serial=None):
    """Resolve one Bambu row, including any identity supplied by the current report."""
    get = printer.get if isinstance(printer, Mapping) else lambda key: getattr(printer, key, None)
    if str(get('api_type') or '').strip().lower() not in ('', 'bambu'):
        return None
    layout = rack_layout(get('model'), get('machine_type'), get('reported_model'), get('printer_type'),
                         *reported_models, 'P3C' if p3c_serial(serial) or p3c_serial(get('serial')) else None)
    if layout == RACK_LAYOUTS['P3C'] or p3c_serial(printer_prefix(printer)):
        return RACK_LAYOUTS['P3C']
    return layout


def is_p3c(printer, *reported_models, serial=None):
    return printer_rack(printer, *reported_models, serial=serial) == RACK_LAYOUTS['P3C']


def is_rack_printer(printer):
    if printer_rack(printer):
        return True
    get = printer.get if isinstance(printer, Mapping) else lambda key: getattr(printer, key, None)
    return (str(get('api_type') or '').strip().lower() in ('', 'bambu')
            and rack_model_identity(get('model'), get('machine_type')) is None
            and bool(rack_nozzle_ids(get('installed_nozzles'))))


def is_h3c_printer(printer):
    return is_rack_printer(printer) and not is_p3c(printer)


def identified_h3c(printer):
    return printer_rack(printer) == RACK_LAYOUTS['H3C']


# Print controls and MQTT print commands use short names. Adapters require the full method name.
PRINT_SAFETY_METHODS = {'pause': 'pause_print', 'stop': 'stop_print'}


def is_print_safety_command(action, *, direct=False):
    """Only the generic command dispatcher understands the cancel alias."""
    return action in PRINT_SAFETY_METHODS.values() or (not direct and action == 'cancel_print')


def rack_printer_refusal(printer, action=None):
    if is_print_safety_command(action):
        return None
    flagged = printer.get('unidentified_rack') if isinstance(printer, Mapping) else getattr(printer, 'unidentified_rack', False)
    if flagged or (is_h3c_printer(printer) and not identified_h3c(printer)):
        return 'unsupported_rack_printer: Identify the rack printer model before sending jobs or controls.'
    return None


_CHECKED_START_REQUIRED = 'Send this job through the checked dispatch path.'
TAG_RACK_REFUSAL = 'ODIN cannot read spool tags on a rack printer.'


def stored_rack_refusal(printer_id, *, host=None, serial=None, payload=None, allow_print_start=False,
                        known_h3c=False, reported_model=None, tag_read_db=None):
    """Check the row ID or standalone host/serial pair. Tag reads match either identifier."""
    print_fields = payload.get('print') if isinstance(payload, dict) else None
    start = isinstance(print_fields, dict) and print_fields.get('command') == 'project_file'
    if start and is_p3c(dict(serial=serial, reported_model=reported_model)):
        return P3C_MONITORING
    direct_start = start and not allow_print_start
    if isinstance(payload, dict) and len(payload) == 1:
        section, fields = next(iter(payload.items()))
        if isinstance(fields, dict):
            command = (section, fields.get('command'))
            if (section == 'print' and fields.keys() <= {'command', 'sequence_id'}
                    and isinstance(command[1], str) and command[1] in PRINT_SAFETY_METHODS):
                return None
            if command in (('pushing', 'pushall'), ('info', 'get_version')):
                return None
            if allow_print_start and command == ('print', 'project_file') and not known_h3c:
                # Dispatch rechecks the stored identity immediately before publishing.
                from modules.printers.maintenance_gate import has_command_context
                if has_command_context():
                    return None
    if known_h3c and direct_start:
        return _CHECKED_START_REQUIRED
    if printer_id is not None or (host and serial):
        try:
            return _lookup_rack_refusal(printer_id, host, serial, direct_start, known_h3c, start, tag_read_db)
        except Exception:
            if tag_read_db is not None:
                return 'ODIN could not check the printer model. Try again.'
            return _CHECKED_START_REQUIRED if direct_start else None
    return _CHECKED_START_REQUIRED if direct_start else None


def _lookup_rack_refusal(printer_id, host, serial, direct_start, known_h3c, start, tag_read_db=None):
    from core.crypto import decrypt
    from core.db import engine
    from sqlalchemy import text

    def matches_serial(row):
        return serial and (decrypt(row['api_key']) or '').partition('|')[0] == serial

    if tag_read_db is not None:
        # Serials are encrypted with the access code. A rack may also be
        # registered at a different address, so a host filter would miss it.
        rows = tag_read_db.execute(text("SELECT id,api_type,model,machine_type,installed_nozzles,api_key,api_host "
                                        "FROM printers WHERE lower(trim(coalesce(api_type,''))) IN ('','bambu')"))
        for row in rows.mappings():
            same_host = host and (row['api_host'] or '').lower() == host.lower()
            if (row['id'] == printer_id or same_host or matches_serial(row)) and is_rack_printer(row):
                return TAG_RACK_REFUSAL
        return None

    def refusal(row):
        if start and is_p3c(row):
            return P3C_MONITORING
        if start and not direct_start and not known_h3c:
            return None
        if known_h3c and str(row['api_type'] or '').strip().lower() in ('', 'bambu'):
            row = {**row, 'model': 'H3C'}
        if direct_start and is_h3c_printer(row):
            return _CHECKED_START_REQUIRED
        return rack_printer_refusal(row)

    with engine.connect() as conn:
        if printer_id is not None:
            row = conn.execute(text('SELECT id,api_type,model,machine_type,installed_nozzles,api_key FROM printers WHERE id=:id'),
                               {'id': printer_id}).mappings().first()
            return refusal(row) if row else None
        rows = conn.execute(text('SELECT id,api_type,model,machine_type,installed_nozzles,api_key FROM printers '
                                 'WHERE lower(api_host)=lower(:host)'),
                            {'host': host}).mappings()
        for row in rows:
            reason = refusal(row)
            if reason and matches_serial(row):
                return reason
    return None


# ---------------------------------------------------------------------------
# PrusaLink: known hardware model codes -> friendly names.
# Do not feed GET /api/version's `printer` field into this map: the official
# PrusaLink schema defines that field as a printer software-version string,
# not hardware identity. Callers must already have a documented model code.
# ---------------------------------------------------------------------------
_PRUSALINK_MODELS = {
    "MK4S": "MK4S",
    "MK4": "MK4",
    "MK39": "MK3.9",
    "MK3.9": "MK3.9",
    "MK35": "MK3.5",
    "MK3.5": "MK3.5",
    "MINI": "MINI+",
    "MINI+": "MINI+",
    "XL": "XL",
    "CORE_ONE": "CORE One",
    "COREONE": "CORE One",
}

# ---------------------------------------------------------------------------
# Elegoo: `MachineName` from SDCP UDP discovery response -> friendly names
# These are generally already human-readable; the mapping normalizes casing
# and handles any variant spellings seen in firmware.
# ---------------------------------------------------------------------------
_ELEGOO_MODELS = {
    "Centauri Carbon": "Centauri Carbon",
    "centauri carbon": "Centauri Carbon",
    "Neptune 4 Pro": "Neptune 4 Pro",
    "Neptune 4 Plus": "Neptune 4 Plus",
    "Neptune 4 Max": "Neptune 4 Max",
    "Neptune 4": "Neptune 4",
    "Saturn 4 Ultra": "Saturn 4 Ultra",
    "Saturn 4": "Saturn 4",
}


def normalize_model_name(api_type: str, raw_value: Optional[str], *, serial=None) -> Optional[str]:
    """
    Map a raw protocol model code to a friendly display name.

    Args:
        api_type:  One of "bambu", "prusalink", "elegoo", "moonraker".
        raw_value: The raw model code/name from the printer's API.

    Returns:
        Friendly name string, or the raw_value as-is if unrecognized,
        or None if raw_value is empty/None.
        For "moonraker": always returns None (detection handled inline).
        Never raises an exception.
    """
    if (api_type or "").lower() == "bambu" and p3c_serial(serial):
        return "P3C"
    if not raw_value or not raw_value.strip():
        return None

    raw_stripped = raw_value.strip()
    api_type = (api_type or "").lower()

    try:
        if api_type == "bambu":
            return bambu_model_name(raw_stripped)

        if api_type == "prusalink":
            return _PRUSALINK_MODELS.get(raw_stripped, raw_stripped)

        if api_type == "anycubic_lan":
            from modules.printers.parsing.anycubic_lan import MODELS
            return MODELS.get(raw_stripped, raw_stripped)

        if api_type == "elegoo":
            # Try exact match first, then case-insensitive
            if raw_stripped in _ELEGOO_MODELS:
                return _ELEGOO_MODELS[raw_stripped]
            lower = raw_stripped.lower()
            for key, val in _ELEGOO_MODELS.items():
                if key.lower() == lower:
                    return val
            # Unknown Elegoo model — pass through as-is (already human-readable)
            return raw_stripped

        if api_type == "moonraker":
            # Moonraker detection is handled inline in the endpoint;
            # this function does not map Moonraker model codes.
            return None

    except Exception:
        # Safety net — detection must never raise
        pass

    # Unknown api_type — passthrough
    return raw_stripped
