"""Model coverage, including deliberate differences between import, dispatch and the UI."""
import ast
import inspect
import re
from textwrap import dedent
from types import SimpleNamespace

import pytest

from modules.printers.printer_models import (
    BAMBU_AMS_MEASURING_IDS, BAMBU_BEDS, BAMBU_MODEL_COVERAGE as COVERAGE,
    BAMBU_MODEL_IDS, BAMBU_NOZZLE_COUNTS, BAMBU_PRODUCT_NAMES, BAMBU_RACK_POSITIONS,
    NOT_SUPPORTED, UNVERIFIED, bambu_slot_counts,
)
from tests.test_contracts.cert_D_capture import publish


CAPABILITIES = (
    'identity', 'bed', 'nozzles', 'rack_positions', 'ams_weight', 'reports_tray_grams', 'hms_table', 'camera', 'camera_inputs',
    'preview_front', 'slice_layout', 'nozzle_reach', 'correct_320_bed', 'gcode_template',
    'file_bed', 'file_api_exact', 'file_markers', 'variant_suffix', 'menu', 'modal_bed', 'camera_hint', 'maintenance_filter',
)


def check_coverage(ids, products, coverage):
    identified = set(ids.values()) | set(products.values())
    assert set(coverage) == set(CAPABILITIES)
    for capability in CAPABILITIES:
        cells = coverage[capability]
        for model in sorted(identified):
            assert model in cells, f'{model}: missing {capability}'
            if isinstance(cells[model], NOT_SUPPORTED):
                assert cells[model].source.strip(), f'{model}: missing {capability} source'
        assert set(cells) == identified, f'{capability}: unrecognized models {set(cells) - identified}'


def effective(value):
    return value.default if isinstance(value, UNVERIFIED) else value


def models_with(capability, *values):
    return {model for model, cell in COVERAGE[capability].items() if effective(cell) in values}


def test_every_identified_model_has_every_capability():
    check_coverage(BAMBU_MODEL_IDS, BAMBU_PRODUCT_NAMES, COVERAGE)


def test_p3c_unverified_capabilities_have_safe_defaults():
    for name in ('camera', 'slice_layout', 'nozzle_reach', 'preview_front', 'gcode_template', 'maintenance_filter'):
        assert COVERAGE[name]['P3C'] == UNVERIFIED(None), name
    for name in ('ams_weight', 'reports_tray_grams', 'hms_table'):
        assert COVERAGE[name]['P3C'] == UNVERIFIED(False), name


def test_only_fixture_verified_models_claim_tray_grams():
    for model, cell in COVERAGE['reports_tray_grams'].items():
        assert cell == (True if model == 'H3C' else UNVERIFIED(False))


def test_missing_camera_cell_names_model_and_capability():
    cameras = COVERAGE['camera'].copy()
    del cameras['H3C']
    with pytest.raises(AssertionError, match='H3C: missing camera'):
        check_coverage(BAMBU_MODEL_IDS, BAMBU_PRODUCT_NAMES, {**COVERAGE, 'camera': cameras})


@pytest.mark.parametrize('new_id,new_product', [(True, False), (False, True)])
def test_new_identity_requires_coverage(new_id, new_product):
    with pytest.raises(AssertionError, match='New printer: missing identity'):
        check_coverage({**BAMBU_MODEL_IDS, **({'NEW': 'New printer'} if new_id else {})},
                       {**BAMBU_PRODUCT_NAMES, **({'NEW': 'New printer'} if new_product else {})}, COVERAGE)


def test_pre_guard_literals():
    """Independent snapshots, including aliases and sparse-map membership."""
    from modules.printers.bambu_chamber_camera import BAMBU_CHAMBER_CAMERA_MODELS
    from modules.printers.camera_urls import BAMBU_RTSPS_CAMERA_MODELS
    from modules.printers.print_objects import BOTTOM_FRONT_MODELS
    from ops.fetch_bambu_hms import MODEL_PREFIXES

    assert BAMBU_MODEL_IDS == {
        'BL-P001': 'X1C', 'BL-P002': 'X1', 'C13': 'X1E', 'C11': 'P1P', 'C12': 'P1S',
        'N1': 'A1 Mini', 'N2S': 'A1', 'N7': 'P2S', 'N11': 'P3C', 'N11-V2': 'P3C', 'N10': 'H3C', 'O1C2': 'H2C',
        'O1D': 'H2D', 'O1E': 'H2D Pro', 'O1S': 'H2S',
    }
    assert BAMBU_PRODUCT_NAMES == {
        'X1 CARBON': 'X1C', 'X1C': 'X1C', 'X1': 'X1', 'X1E': 'X1E', 'P1P': 'P1P', 'P1S': 'P1S',
        'A1': 'A1', 'A1 MINI': 'A1 Mini', 'P2S': 'P2S', 'H2D': 'H2D', 'H2D PRO': 'H2D Pro',
        'H2S': 'H2S', 'H2C': 'H2C', 'H3C': 'H3C', 'P3C': 'P3C',
    }
    assert BAMBU_AMS_MEASURING_IDS == {
        'BLP001', 'BLP002', 'C13', 'O1D', 'N7', 'X1CARBON', 'X1C', 'X1', 'X1E', 'H2D', 'P2S',
    }
    assert BAMBU_BEDS == {
        'X1C': (256, 256), 'X1': (256, 256), 'X1E': (256, 256), 'P1P': (256, 256), 'P1S': (256, 256),
        'P2S': (256, 256), 'P3C': (256, 256), 'A1': (256, 256), 'A1 Mini': (180, 180), 'H2D': (350, 320),
        'H2D Pro': (350, 320), 'H2C': (330, 320), 'H3C': (330, 320), 'H2S': (340, 320),
    }
    assert BAMBU_NOZZLE_COUNTS == {'H2D': 2, 'H2D Pro': 2, 'H2C': 2}
    assert BAMBU_RACK_POSITIONS == {'H3C': range(1, 10), 'P3C': range(1, 8)}
    assert BAMBU_CHAMBER_CAMERA_MODELS == {'P1P', 'P1S', 'A1', 'A1 Mini'}
    assert BAMBU_RTSPS_CAMERA_MODELS == {'X1C', 'X1 Carbon', 'X1E', 'X1 Carbon Combo', 'H2D', 'P2S', 'H3C'}
    assert BOTTOM_FRONT_MODELS == {'P2S'}
    assert MODEL_PREFIXES == {
        'X1C': ('00M',), 'X1': ('00W',), 'X1E': ('03W',), 'P1P': ('01S',), 'P1S': ('01P',),
        'P2S': ('22E',), 'A1 Mini': ('030',), 'A1': ('039',), 'H2D': ('094',), 'H2D Pro': ('239',),
        'H2S': ('093',), 'H2C': ('31B',), 'H3C': ('32X',), 'P3C': ('331',),
    }


def test_identity_and_fault_tables():
    from core.printer_identity import _MACHINE_ALIASES
    from ops.fetch_bambu_hms import MODEL_PREFIXES, PREFIXES

    ids, products, aliases, prefixes = {}, {}, {}, {}
    for model, (code, names, canonical, prefix) in COVERAGE['identity'].items():
        ids[code] = model
        prefixes[model] = (prefix,)
        aliases[re.sub('[^a-z0-9]', '', code.lower())] = canonical
        for name in names:
            products[name] = model
            folded = name.lower().replace(' ', '')
            aliases[folded] = aliases['bambulab' + folded] = canonical
    ids['N11-V2'] = 'P3C'
    aliases['n11v2'] = 'p3c'
    assert ids == BAMBU_MODEL_IDS
    assert products == BAMBU_PRODUCT_NAMES
    assert _MACHINE_ALIASES == {**aliases, 'k1': 'k1', 'crealityk1': 'k1'}
    assert _MACHINE_ALIASES == {
        'x1c': 'x1c', 'x1carbon': 'x1c', 'bambulabx1c': 'x1c', 'bambulabx1carbon': 'x1c',
        'p1s': 'p1s', 'bambulabp1s': 'p1s', 'p1p': 'p1p', 'bambulabp1p': 'p1p',
        'h2d': 'h2d', 'bambulabh2d': 'h2d', 'h2s': 'h2s', 'bambulabh2s': 'h2s',
        'h3c': 'h3c', 'bambulabh3c': 'h3c', 'h2c': 'h2c', 'bambulabh2c': 'h2c',
        'a1': 'a1', 'bambulaba1': 'a1', 'a1mini': 'a1-mini', 'bambulaba1mini': 'a1-mini',
        'p3c': 'p3c', 'bambulabp3c': 'p3c', 'n11': 'p3c', 'n11v2': 'p3c',
        'p2s': 'p2s', 'bambulabp2s': 'p2s', 'h2dpro': 'h2d-pro', 'bambulabh2dpro': 'h2d-pro',
        'x1': 'x1', 'bambulabx1': 'x1', 'x1e': 'x1e', 'bambulabx1e': 'x1e',
        'k1': 'k1', 'crealityk1': 'k1', 'blp001': 'x1c', 'blp002': 'x1', 'c13': 'x1e',
        'c11': 'p1p', 'c12': 'p1s', 'n1': 'a1-mini', 'n2s': 'a1', 'n7': 'p2s', 'n10': 'h3c',
        'o1c2': 'h2c', 'o1d': 'h2d', 'o1e': 'h2d-pro', 'o1s': 'h2s',
    }
    assert prefixes == MODEL_PREFIXES
    assert set(PREFIXES) == {p[0] for p in prefixes.values()} | {'20P', '26A'}


def test_hardware_lists_match_declaration():
    from modules.printers.bambu_chamber_camera import BAMBU_CHAMBER_CAMERA_MODELS
    from modules.printers.camera_urls import BAMBU_RTSPS_CAMERA_MODELS
    from modules.printers.print_objects import BOTTOM_FRONT_MODELS

    assert BAMBU_BEDS == {m: effective(bed) for m, bed in COVERAGE['bed'].items() if effective(bed)}
    assert BAMBU_NOZZLE_COUNTS == {m: effective(n) for m, n in COVERAGE['nozzles'].items() if effective(n) != 1}
    assert BAMBU_RACK_POSITIONS == {m: r for m, r in COVERAGE['rack_positions'].items() if effective(r)}
    assert BAMBU_AMS_MEASURING_IDS == {
        re.sub('[^A-Z0-9]', '', alias) for table in (BAMBU_MODEL_IDS, BAMBU_PRODUCT_NAMES)
        for alias, model in table.items() if model in models_with('ams_weight', True)
    }
    assert BOTTOM_FRONT_MODELS == models_with('preview_front', 'bottom')
    assert BAMBU_CHAMBER_CAMERA_MODELS == models_with('camera', 'chamber')
    rtsps = set()
    for model in models_with('camera', 'rtsps'):
        inputs = COVERAGE['camera_inputs'][model]
        rtsps.update((model,) if inputs == 'normalized' else inputs)
    assert BAMBU_RTSPS_CAMERA_MODELS == rtsps


def test_ams_weight_exclusions_distinguish_evidence_from_fallback():
    weights = COVERAGE['ams_weight']
    assert isinstance(weights['A1'], NOT_SUPPORTED)
    assert 'A1' in weights['A1'].source
    for model in ('P1P', 'P1S', 'A1 Mini', 'P3C', 'H3C', 'H2D Pro', 'H2S', 'H2C'):
        assert weights[model] == UNVERIFIED(False), model


@pytest.mark.parametrize('name,stem', [('(P2S).3mf', '(P2S)'), ('[H3C].gcode', '[H3C]'), ('(X1C).3mf', '(X1C)')])
def test_suffix_only_upload_keeps_its_stem(name, stem):
    from modules.models_library.upload_storage import _normalize_model_name

    assert _normalize_model_name(name) == stem


@pytest.mark.parametrize('model', sorted(set(BAMBU_MODEL_IDS.values()) | set(BAMBU_PRODUCT_NAMES.values())))
def test_upload_variant_suffix(model):
    from modules.models_library.upload_storage import _normalize_model_name

    assert COVERAGE['variant_suffix'][model] is True
    for suffix in (f' ({model})', f'_{model}', f' - {model}', f'[{model}]'):
        assert _normalize_model_name(f'Bracket{suffix}.3mf') == 'Bracket', suffix


def test_upload_suffix_boundaries_and_existing_spellings():
    from modules.models_library.upload_storage import _normalize_model_name

    for suffix in (' (Kobra S1)', '_KobraS1', '_a1mini', ' - h2d pro'):
        assert _normalize_model_name(f'Bracket{suffix}.gcode.3mf') == 'Bracket'
    for name in ('Bracket - Pro', 'Bracket (P2S XL)', 'Bracket-H3C-holder', 'BracketH2S', 'Bracket'):
        assert _normalize_model_name(name + '.3mf') == name


@pytest.mark.parametrize('model', sorted(set(BAMBU_MODEL_IDS.values())))
def test_camera_and_rack_spellings(model, monkeypatch):
    from modules.printers import camera_urls
    from modules.printers.bambu_chamber_camera import SOURCE
    from modules.printers.printer_models import rack_model_identity

    monkeypatch.setattr(camera_urls.crypto, 'decrypt', lambda _: 'fixture|fixture')
    code, products, _, _ = COVERAGE['identity'][model]
    inputs = COVERAGE['camera_inputs'][model]
    for spelling in (model, code, *products, *('Bambu Lab ' + p for p in products)):
        printer = SimpleNamespace(model=spelling, api_type='bambu', api_host='example.invalid',
                                  api_key=True, camera_url=None)
        transport = effective(COVERAGE['camera'][model]) if inputs == 'normalized' or spelling in inputs else None
        urls = {None: None, 'chamber': SOURCE, 'rtsps': 'rtsps://bblp:fixture@example.invalid:322/streaming/live/1'}
        assert camera_urls.get_camera_url(printer) == urls[transport], (model, spelling)
        assert rack_model_identity(spelling) == (model in BAMBU_RACK_POSITIONS)


def literal_groups(function):
    """Read the small model lists in the original parsers, including exact accepted spellings."""
    tree = ast.parse(dedent(inspect.getsource(function)))
    names = set(BAMBU_MODEL_IDS.values()) | set(BAMBU_PRODUCT_NAMES) | set(BAMBU_MODEL_IDS)
    names.update(row[2] for row in COVERAGE['identity'].values())
    groups = []
    for node in sorted(ast.walk(tree), key=lambda n: getattr(n, 'lineno', 0)):
        if isinstance(node, (ast.Tuple, ast.Set)) and all(isinstance(e, ast.Constant) for e in node.elts):
            values = {e.value for e in node.elts}
            if any(isinstance(v, str) and v.removeprefix('Bambu Lab ') in names for v in values):
                groups.append(values)
    return groups


def test_dispatch_and_slicer_lists():
    from core import ams_source_inspection as ams
    from core.h3c_plate import RackPlate
    from modules.printers import dispatch_capability_payload as payload
    from modules.printers.monitors.mqtt_status import observe_bambu_bed

    def slice_names(models):
        return models | {'Bambu Lab ' + m for m in models}

    fixed = models_with('slice_layout', 'fixed-dual')
    switcher = models_with('slice_layout', 'switcher')
    onboard = models_with('slice_layout', 'onboard-rack')
    racks = switcher | onboard
    assert literal_groups(ams.requires_extruder_proof) == [slice_names(switcher), slice_names(fixed | racks)]
    assert literal_groups(ams.PlateExtruders.__init__) == [slice_names(racks), slice_names(fixed)]
    assert literal_groups(ams.inspect_ams_sources) == [slice_names(switcher), slice_names(onboard)]
    assert literal_groups(RackPlate.finish) == [slice_names(onboard)]
    assert {effective(v) for v in COVERAGE['gcode_template'].values() if effective(v)} == {ams._P2S_MODEL}
    assert models_with('gcode_template', ams._P2S_MODEL) == {ams._P2S_MODEL.removeprefix('Bambu Lab ')}
    assert literal_groups(payload._verified_extruders) == [fixed]
    assert literal_groups(payload.inspect_payload) == [racks]
    assert literal_groups(payload.geometry_refusal) == [models_with('nozzle_reach', ((0, 325), (25, 350)))]
    assert literal_groups(observe_bambu_bed) == [models_with('correct_320_bed', True)]
    for model in COVERAGE['identity']:
        assert ams.requires_extruder_proof({'printer_model': model}) == (model in fixed | onboard)


def test_rack_file_identity_and_reach_for_each_model():
    from modules.printers.dispatch_capability_gate import static_refusal
    from modules.printers.dispatch_capability_payload import geometry_refusal

    for model, cell in COVERAGE['nozzle_reach'].items():
        reach = effective(cell)
        creds = {'model': model, 'bed_x_mm': 400, 'bed_y_mm': 400}
        for side, extruder in enumerate((1, 0)):  # Left then right.
            for x in (0, 24, 25, 325, 326, 350, 351):
                facts = {'requirements': [{'extruder': extruder}], 'bbox': [x, 0, x, 10]}
                refused = geometry_refusal(facts, creds) is not None
                assert refused == bool(reach and not reach[side][0] <= x <= reach[side][1]), (model, side, x)
        rack = COVERAGE['slice_layout'][model] == 'onboard-rack'
        assert bool(static_refusal(None, 1, creds, facts={'requirements': []})) == rack
        assert bool(static_refusal(None, 1, {}, facts={'printer_model': model, 'requirements': []})) == rack


def test_legacy_bed_migration_model_spellings():
    # Already-shipped SQL must stay frozen. Check its IN clause without running it.
    from importlib import import_module
    migration = import_module('core.schema.migrations.042_dispatch_capability')
    tree = ast.parse(inspect.getsource(migration.apply))
    update, = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and
               isinstance(n.value, str) and n.value.startswith('UPDATE printers SET bed_x_mm')]
    values = re.search(r' IN \(([^)]+)\)', update).group(1)
    expected = set()
    for model in models_with('correct_320_bed', True):
        code = COVERAGE['identity'][model][0]
        expected.update((model.lower(), code.lower(), 'bambu lab ' + model.lower()))
    assert set(ast.literal_eval('(' + values + ')')) == expected


def test_import_lists(monkeypatch):
    from modules.models_library import print_file_meta as meta

    # Exact literals also preserve lookup precedence and the old unknown-id markers.
    assert list(meta.KNOWN_PRINTER_BEDS.items()) == [
        ('x1 carbon', (256, 256)), ('x1c', (256, 256)), ('x1e', (256, 256)), ('x1', (256, 256)),
        ('p1s', (256, 256)), ('p1p', (256, 256)), ('p3c', (256, 256)), ('a1 mini', (180, 180)), ('a1', (256, 256)),
        ('h2d', (320, 320)), ('mk4', (250, 210)), ('mk3', (250, 210)), ('mini', (180, 180)),
        ('ender 3', (220, 220)), ('ender-3', (220, 220)), ('voron', (300, 300)),
    ]
    assert meta._BAMBU_MACHINE_MARKERS == (
        'bambu lab', 'x1 carbon', 'x1c', 'x1e', 'p1s', 'p1p', 'a1 mini', 'h2d', 'h2s', 'h2c',
        'bl-p001', 'bl-p002', 'bl-p003', 'bl-a001', 'bl-a003', 'c11', 'c12', 'c13', 'o1d',
    )
    markers = {s for group in COVERAGE['file_markers'].values() for s in group}
    assert set(meta._BAMBU_MACHINE_MARKERS) == markers | {'bambu lab', 'bl-p003', 'bl-a001', 'bl-a003'}
    # A substring can mask loss of an exact entry. Exercise exact recognition
    # independently of the legacy fallback as well as with it enabled.
    from modules.printers.printer_models import bambu_model_name
    assert all(cell is True for cell in COVERAGE['file_api_exact'].values())
    assert meta._api_types_for_machine('k1') == []
    assert meta._api_types_for_machine('H3C Prototype') == []
    for model, group in COVERAGE['file_markers'].items():
        assert all(bambu_model_name(marker) == model for marker in group)
    for model, (code, _, _, _) in COVERAGE['identity'].items():
        assert meta._lookup_known_bed(model) == (effective(COVERAGE['file_bed'][model]) or (None, None))
        for spelling in (model, code):
            assert meta._api_types_for_machine(spelling) == (['bambu'] if effective(COVERAGE['file_api_exact'][model]) else [])
        assert meta._api_types_for_machine('Bambu Lab ' + model) == ['bambu']
    monkeypatch.setattr(meta, '_BAMBU_MACHINE_MARKERS', ())
    for model in COVERAGE['identity']:
        assert bool(meta._api_types_for_machine(model)) == effective(COVERAGE['file_api_exact'][model])


def test_seeded_maintenance_filters():
    from modules.system.maintenance_status import _applies
    from modules.system.routes_maintenance import seed_default_maintenance_tasks

    tree = ast.parse(dedent(inspect.getsource(seed_default_maintenance_tasks)))
    defaults, = [ast.literal_eval(n.value) for n in ast.walk(tree) if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == 'defaults' for t in n.targets)]
    filters = [d['printer_model_filter'] for d in defaults if d['printer_model_filter']]
    assert filters == ['X1', 'X1', 'X1', 'P1S', 'P1S', 'A1']
    for model, expected in COVERAGE['maintenance_filter'].items():
        matching = {f for f in filters if _applies(SimpleNamespace(applies_to=None, printer_model_filter=f),
                                                  SimpleNamespace(model=model))}
        assert matching == ({effective(expected)} if effective(expected) else set())


def test_web_model_fixture():
    assert COVERAGE['modal_bed'] == BAMBU_BEDS
    rows = []
    for model, (_, label, slots) in sorted(COVERAGE['menu'].items(), key=lambda entry: entry[1][0]):
        rows.append(dict(model=model, code=COVERAGE['identity'][model][0], label=label, slots=slots,
                         bed=effective(COVERAGE['modal_bed'][model]), hint=COVERAGE['camera_hint'][model],
                         cameraInputs=COVERAGE['camera_inputs'][model], slotCounts=bambu_slot_counts(model, None),
                         dual=COVERAGE['nozzles'][model] == 2, rack=model in BAMBU_RACK_POSITIONS))
    assert [(row['model'], row['label'], row['slots']) for row in rows] == [
        ('X1C', 'X1 Carbon', 4), ('X1E', 'X1E', 4), ('X1', 'X1', 4), ('P1S', 'P1S', 4),
        ('P1P', 'P1P', 1), ('P2S', 'P2S', 4), ('A1', 'A1', 4), ('A1 Mini', 'A1 Mini', 4),
        ('H2D', 'H2D', 4), ('H2D Pro', 'H2D Pro', 4), ('H2S', 'H2S', 4), ('H2C', 'H2C', 4),
        ('H3C', 'H3C', 9), ('P3C', 'P3C', 7),
    ]
    publish('frontend/src/utils/bambuModels.json', rows)
