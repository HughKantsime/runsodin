"""Slice A (F27a): filament record fields, validation, weight defaults, and use by length."""
import json
import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from core.app_errors import register_error_handlers
from core.db import get_db
from core.dependencies import get_current_user
from core.middleware.dry_run import dry_run_middleware
from modules.inventory.filament_record import (
    FILAMENT_RECORD_FIELDS,
    grams_to_length,
    length_to_grams,
)
from modules.inventory.models import FilamentLibrary, Spool
from modules.inventory.routes import router as inventory_router
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_session, review_db  # noqa: F401

ADMIN = {'id': 3, 'role': 'admin', 'group_id': None}
OPERATOR = {'id': 4, 'role': 'operator', 'group_id': 1}
VIEWER = {'id': 5, 'role': 'viewer', 'group_id': 1}

FULL_RECORD = {
    'density_g_cm3': 1.24,
    'diameter_mm': 1.75,
    'net_weight_g': 750.0,
    'empty_spool_weight_g': 180.0,
    'nozzle_temp_min_c': 195,
    'nozzle_temp_max_c': 220,
    'bed_temp_min_c': 50,
    'bed_temp_max_c': 65,
    'chamber_temp_c': 40,
    'drying_temp_c': 55,
    'drying_hours': 6.5,
    'article_number': 'ART-001',
    'finish': 'Matte',
    'pattern': 'Marble',
    'translucent': True,
    'glow': False,
    'multi_color_hexes': ['11AA22', '33BB44', '55CC66'],
    'multi_color_direction': 'coaxial',
}


def _client_for(db):
    app = FastAPI()
    register_error_handlers(app)
    app.middleware('http')(dry_run_middleware)
    app.include_router(inventory_router, prefix='/api')
    app.dependency_overrides[get_current_user] = lambda: OPERATOR
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


@pytest.fixture
def client(review_db):
    with _client_for(review_db) as c:
        yield c


def _set_user(client, user):
    client.app.dependency_overrides[get_current_user] = lambda: user


def _create_filament(client, **extra):
    body = {'brand': 'SynthBrand', 'name': 'Synth PLA', 'material': 'PLA', **extra}
    resp = client.post('/api/filaments', json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_unset_and_cleared_colours_are_sql_null(native_engine):
    with review_session(native_engine) as db, _client_for(db) as api:
        bare = _create_filament(api)
        coloured = _create_filament(api, name='Dual', multi_color_hexes=['123456', 'ABCDEF'], multi_color_direction='coaxial')
        clear = api.patch(f"/api/filaments/{coloured['id']}", json={'multi_color_hexes': None, 'multi_color_direction': None})
        assert clear.status_code == 200, clear.text
        # Older ORM writes stored JSON null, which also deserializes to Python None.
        legacy = _create_filament(api, name='Legacy')
        db.execute(text("UPDATE filament_library SET multi_color_hexes='null' WHERE id=:id"), {'id': legacy['id']})
        db.commit()
        assert api.patch(f"/api/filaments/{legacy['id']}", json={'multi_color_hexes': None}).status_code == 200
        rows = db.execute(text(
            'SELECT id FROM filament_library WHERE id IN (:bare, :cleared, :legacy) AND multi_color_hexes IS NULL'
        ), {'bare': bare['id'], 'cleared': coloured['id'], 'legacy': legacy['id']}).scalars()
        assert set(rows) == {bare['id'], coloured['id'], legacy['id']}


@pytest.mark.parametrize('method', ['create', 'update'])
def test_filament_numeric_coercion_and_bool_rejection(client, method):
    _set_user(client, ADMIN)
    if method == 'update':
        row = _create_filament(client)
        def send(fields):
            return client.patch(f"/api/filaments/{row['id']}", json=fields)
    else:
        def send(fields):
            return client.post('/api/filaments', json={'brand': 'Test', 'name': 'PLA', **fields})
    accepted = send({'density_g_cm3': '1.24', 'nozzle_temp_max_c': 220.0, 'cost_per_gram': '0.02'})
    assert accepted.status_code == 200
    for key, value in [('density_g_cm3', 1.24), ('nozzle_temp_max_c', 220), ('cost_per_gram', .02)]:
        assert accepted.json()[key] == value
        assert send({key: True}).status_code == 422


def test_pure_length_weight_conversion_round_trip():
    grams = length_to_grams(10_000.0, 1.24, 1.75)
    assert grams == pytest.approx(29.83, abs=0.01)
    assert grams_to_length(grams, 1.24, 1.75) == pytest.approx(10_000.0, abs=1e-6)


def test_create_round_trips_all_read_routes_and_clears_with_null(client):
    # No invented defaults when fields are omitted.
    bare = _create_filament(client, name='Bare PLA')
    for field in FILAMENT_RECORD_FIELDS:
        assert bare[field] is None

    # Create with all 18 new fields (with # prefix and lowercase hex to check normalization).
    create_payload = {
        **FULL_RECORD,
        'article_number': '  ART-001  ',
        'finish': '  Matte ',
        'pattern': ' Marble  ',
        'multi_color_hexes': ['#11aa22', '33bb44', '#55CC66'],
    }
    created = _create_filament(client, name='Full PLA', **create_payload)
    fid = created['id']
    lib_id = f'lib_{fid}'

    for field, expected in FULL_RECORD.items():
        assert created[field] == expected, f'POST reply mismatch on {field}'

    # Verify every read route in item 3 returns all new fields identically.
    list_row = next(r for r in client.get('/api/filaments').json() if r['id'] == lib_id)
    combined_row = next(r for r in client.get('/api/filaments/combined').json() if r['id'] == lib_id)
    detail_row = client.get(f'/api/filaments/{fid}').json()
    alias_row = next(r for r in client.get('/api/filament-library').json() if r['id'] == lib_id)

    for route_name, row in [
        ('GET /api/filaments', list_row),
        ('GET /api/filaments/combined', combined_row),
        ('GET /api/filaments/{id}', detail_row),
        ('GET /api/filament-library', alias_row),
    ]:
        for field, expected in FULL_RECORD.items():
            assert row[field] == expected, f'{route_name} mismatch on {field}'

    # Update every field to a new valid value (including empty_spool_weight_g = 0).
    updated_values = {
        'density_g_cm3': 1.27,
        'diameter_mm': 2.85,
        'net_weight_g': 500.0,
        'empty_spool_weight_g': 0.0,
        'nozzle_temp_min_c': 225,
        'nozzle_temp_max_c': 250,
        'bed_temp_min_c': 70,
        'bed_temp_max_c': 85,
        'chamber_temp_c': 50,
        'drying_temp_c': 65,
        'drying_hours': 8.0,
        'article_number': 'ART-002',
        'finish': 'Glossy',
        'pattern': 'Sparkle',
        'translucent': False,
        'glow': True,
        'multi_color_hexes': ['AABBCC', 'DDEEFF'],
        'multi_color_direction': 'longitudinal',
    }
    patch_resp = client.patch(f'/api/filaments/{fid}', json=updated_values)
    assert patch_resp.status_code == 200, patch_resp.text
    for field, expected in updated_values.items():
        assert patch_resp.json()[field] == expected

    # Empty whitespace strings become null; explicit null clears every field.
    ws_resp = client.patch(f'/api/filaments/{fid}', json={'article_number': '   ', 'finish': '', 'pattern': '  '})
    assert ws_resp.status_code == 200
    assert ws_resp.json()['article_number'] is None
    assert ws_resp.json()['finish'] is None
    assert ws_resp.json()['pattern'] is None

    clear_payload = {field: None for field in FILAMENT_RECORD_FIELDS}
    cleared = client.patch(f'/api/filaments/{fid}', json=clear_payload)
    assert cleared.status_code == 200, cleared.text
    for field in FILAMENT_RECORD_FIELDS:
        assert cleared.json()[field] is None
    re_read = client.get(f'/api/filaments/{fid}').json()
    for field in FILAMENT_RECORD_FIELDS:
        assert re_read[field] is None


@pytest.mark.parametrize(
    'field,bad_value',
    [
        ('density_g_cm3', 0.09),
        ('density_g_cm3', 25.01),
        ('density_g_cm3', True),
        ('diameter_mm', 0.49),
        ('diameter_mm', 5.01),
        ('net_weight_g', -0.01),
        ('net_weight_g', 100000.01),
        ('empty_spool_weight_g', -0.01),
        ('empty_spool_weight_g', 100000.01),
        ('nozzle_temp_min_c', -1),
        ('nozzle_temp_min_c', 601),
        ('nozzle_temp_max_c', -1),
        ('nozzle_temp_max_c', 601),
        ('bed_temp_min_c', -1),
        ('bed_temp_min_c', 601),
        ('bed_temp_max_c', -1),
        ('bed_temp_max_c', 601),
        ('chamber_temp_c', -1),
        ('chamber_temp_c', 601),
        ('drying_temp_c', -1),
        ('drying_temp_c', 601),
        ('drying_hours', -0.01),
        ('drying_hours', 240.01),
        ('article_number', 'A' * 65),
        ('article_number', 'bad\nline'),
        ('article_number', 'bad\x00null'),
        ('finish', 'F' * 33),
        ('finish', 'bad\x7fchar'),
        ('pattern', 'P' * 33),
        ('finish', 'Matte\u0085'),
        ('pattern', 'tab\there'),
    ],
)
def test_filament_field_bounds_refused_on_create_and_update(client, field, bad_value):
    base = _create_filament(client, name='BoundsTarget')
    create_resp = client.post('/api/filaments', json={'brand': 'B', 'name': 'N', 'material': 'PLA', field: bad_value})
    assert create_resp.status_code == 422, (field, bad_value, create_resp.text)
    patch_resp = client.patch(f"/api/filaments/{base['id']}", json={field: bad_value})
    assert patch_resp.status_code == 422, (field, bad_value, patch_resp.text)


@pytest.mark.parametrize('raw_number', ['NaN', 'Infinity', '-Infinity'])
def test_filament_non_finite_numbers_refused(client, raw_number):
    body = f'{{"brand":"B","name":"N","material":"PLA","density_g_cm3":{raw_number}}}'
    resp = client.post('/api/filaments', content=body, headers={'Content-Type': 'application/json'})
    assert resp.status_code == 422


def test_temperature_min_above_max_refused_on_create_and_against_stored_end(client):
    assert client.post('/api/filaments', json={
        'brand': 'B', 'name': 'BadNozzle', 'material': 'PLA',
        'nozzle_temp_min_c': 230, 'nozzle_temp_max_c': 210,
    }).status_code == 422
    assert client.post('/api/filaments', json={
        'brand': 'B', 'name': 'BadBed', 'material': 'PLA',
        'bed_temp_min_c': 80, 'bed_temp_max_c': 60,
    }).status_code == 422

    created = _create_filament(
        client, name='RangeCheck',
        nozzle_temp_min_c=200, nozzle_temp_max_c=220,
        bed_temp_min_c=50, bed_temp_max_c=70,
    )
    fid = created['id']

    # Against stored max / min on update
    assert client.patch(f'/api/filaments/{fid}', json={'nozzle_temp_min_c': 225}).status_code == 422
    assert client.patch(f'/api/filaments/{fid}', json={'nozzle_temp_max_c': 195}).status_code == 422
    assert client.patch(f'/api/filaments/{fid}', json={'bed_temp_min_c': 75}).status_code == 422
    assert client.patch(f'/api/filaments/{fid}', json={'bed_temp_max_c': 45}).status_code == 422
    # Equal min and max is allowed
    assert client.patch(f'/api/filaments/{fid}', json={'nozzle_temp_min_c': 220}).status_code == 200


@pytest.mark.parametrize(
    'payload',
    [
        {'multi_color_hexes': ['112233', '445566']},  # missing direction
        {'multi_color_direction': 'coaxial'},  # direction without colours
        {'multi_color_hexes': ['112233'], 'multi_color_direction': 'coaxial'},  # 1 colour
        {'multi_color_hexes': ['112233'] * 9, 'multi_color_direction': 'coaxial'},  # 9 colours
        {'multi_color_hexes': ['1234567', '445566'], 'multi_color_direction': 'coaxial'},  # 7-digit hex
        {'multi_color_hexes': ['112233', '445566'], 'multi_color_direction': 'spiral'},  # bad direction
        {'multi_color_hexes': ['112233\u0085', '445566'], 'multi_color_direction': 'coaxial'},
        {'multi_color_hexes': ['112233', '445566'], 'multi_color_direction': '\u0085coaxial'},
    ],
)
def test_multi_color_invalid_combinations_refused(client, payload):
    assert client.post('/api/filaments', json={'brand': 'B', 'name': 'MC', 'material': 'PLA', **payload}).status_code == 422
    base = _create_filament(client, name='MCBase')
    assert client.patch(f"/api/filaments/{base['id']}", json=payload).status_code == 422


def test_catalogue_row_refuses_multi_color_409_and_requires_catalogue_admin(client, review_db):
    cat = FilamentLibrary(
        brand='Bambu Lab', name='PLA Matte Red', material='PLA', color_hex='FF0000',
        is_custom=False, catalogue_type='PLA Matte', catalogue_code='CAT-001',
        catalogue_colors=['#FF0000FF', '#00FF00FF'],
    )
    review_db.add(cat)
    review_db.commit()

    # Viewer cannot create or update custom or catalogue filaments.
    _set_user(client, VIEWER)
    assert client.post('/api/filaments', json={'brand': 'V', 'name': 'V', 'material': 'PLA', 'density_g_cm3': 1.24}).status_code == 403
    custom = FilamentLibrary(brand='Custom', name='Custom PLA', material='PLA', is_custom=True)
    review_db.add(custom)
    review_db.commit()
    assert client.patch(f'/api/filaments/{custom.id}', json={'density_g_cm3': 1.24}).status_code == 403
    assert client.patch(f'/api/filaments/{cat.id}', json={'density_g_cm3': 1.24}).status_code == 403

    # Non-catalogue-admin operator cannot write new fields on a catalogue row.
    _set_user(client, OPERATOR)
    assert client.patch(f'/api/filaments/{cat.id}', json={'density_g_cm3': 1.24}).status_code == 403

    # Catalogue admin (superadmin) CAN write non-multicolour fields on a catalogue row...
    _set_user(client, ADMIN)
    ok = client.patch(f'/api/filaments/{cat.id}', json={'density_g_cm3': 1.24, 'diameter_mm': 1.75})
    assert ok.status_code == 200
    assert ok.json()['density_g_cm3'] == 1.24

    # ...but multi_color_hexes and multi_color_direction are refused with 409, and catalogue_colors stays intact.
    r1 = client.patch(f'/api/filaments/{cat.id}', json={'multi_color_hexes': ['112233', '445566'], 'multi_color_direction': 'coaxial'})
    r2 = client.patch(f'/api/filaments/{cat.id}', json={'multi_color_hexes': ['112233', '445566']})
    r3 = client.patch(f'/api/filaments/{cat.id}', json={'multi_color_direction': 'longitudinal'})
    assert r1.status_code == r2.status_code == r3.status_code == 409
    detail = client.get(f'/api/filaments/{cat.id}').json()
    assert detail['catalogue_colors'] == ['#FF0000FF', '#00FF00FF']
    assert detail['multi_color_hexes'] is None
    assert detail['multi_color_direction'] is None


def test_spool_creation_and_receiving_inherit_filament_weights(client, review_db):
    f_with = _create_filament(client, name='WithWeights', net_weight_g=750.0, empty_spool_weight_g=190.0)
    f_zero_tare = _create_filament(client, name='RefillRoll', net_weight_g=800.0, empty_spool_weight_g=0.0)
    f_without = _create_filament(client, name='WithoutWeights')

    # Omitted weights inherit from filament
    s1 = client.post('/api/spools', json={'filament_id': f_with['id']}).json()['id']
    d1 = client.get(f'/api/spools/{s1}').json()
    assert d1['initial_weight_g'] == 750.0
    assert d1['remaining_weight_g'] == 750.0
    assert d1['spool_weight_g'] == 190.0

    # Zero empty-spool weight is respected (not treated as missing)
    s2 = client.post('/api/spools', json={'filament_id': f_zero_tare['id']}).json()['id']
    d2 = client.get(f'/api/spools/{s2}').json()
    assert d2['initial_weight_g'] == 800.0
    assert d2['spool_weight_g'] == 0.0

    # Explicit weight wins, even when equal to old defaults 1000/250
    s3 = client.post('/api/spools', json={
        'filament_id': f_with['id'], 'initial_weight_g': 1000.0, 'spool_weight_g': 250.0,
    }).json()['id']
    d3 = client.get(f'/api/spools/{s3}').json()
    assert d3['initial_weight_g'] == 1000.0
    assert d3['spool_weight_g'] == 250.0

    # Filament without default weights uses today's defaults (1000 / 250)
    s4 = client.post('/api/spools', json={'filament_id': f_without['id']}).json()['id']
    d4 = client.get(f'/api/spools/{s4}').json()
    assert d4['initial_weight_g'] == 1000.0
    assert d4['spool_weight_g'] == 250.0

    # Receiving follows the same rule: omitted weights inherit from filament, explicit wins.
    rec_inherited = client.post('/api/spools/receive', json={
        'filament_id': f_with['id'], 'color_name': 'Blue', 'quantity': 1, 'storage_location': 'Shelf A', 'sealed': True,
    })
    assert rec_inherited.status_code == 200, rec_inherited.text
    r_id = rec_inherited.json()['spools'][0]['id']
    rd = client.get(f'/api/spools/{r_id}').json()
    assert rd['initial_weight_g'] == 750.0
    assert rd['spool_weight_g'] == 190.0

    rec_explicit = client.post('/api/spools/receive', json={
        'filament_id': f_with['id'], 'color_name': 'Red', 'quantity': 1,
        'initial_weight_g': 1000.0, 'spool_weight_g': 250.0, 'storage_location': 'Shelf B', 'sealed': True,
    })
    assert rec_explicit.status_code == 200, rec_explicit.text
    r_exp_id = rec_explicit.json()['spools'][0]['id']
    rd_exp = client.get(f'/api/spools/{r_exp_id}').json()
    assert rd_exp['initial_weight_g'] == 1000.0
    assert rd_exp['spool_weight_g'] == 250.0


@pytest.mark.parametrize('method', ['post', 'patch'])
def test_use_by_length_records_grams_ledger_and_audit(client, review_db, method):
    fil = _create_filament(client, name=f'PLA-{method}', density_g_cm3=1.24, diameter_mm=1.75)
    sid = client.post('/api/spools', json={'filament_id': fil['id'], 'initial_weight_g': 1000.0}).json()['id']

    resp = getattr(client, method)(f'/api/spools/{sid}/use', json={'length_mm': 10_000, 'notes': 'benchy'})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['remaining_weight_g'] == pytest.approx(1000.0 - 29.83, abs=0.01)

    usage = review_db.execute(
        text('SELECT weight_used_g, notes FROM spool_usage WHERE spool_id=:sid'), {'sid': sid}
    ).one()
    assert usage[0] == pytest.approx(29.83, abs=0.01)
    assert usage[1] == 'manual: benchy'

    audit_raw = review_db.execute(
        text("SELECT details FROM audit_logs WHERE action='use' AND entity_type='spool' AND entity_id=:sid ORDER BY id DESC LIMIT 1"),
        {'sid': sid},
    ).scalar_one()
    audit = json.loads(audit_raw) if isinstance(audit_raw, str) else audit_raw
    assert audit['weight_used_g'] == pytest.approx(29.83, abs=0.01)
    assert audit['length_mm'] == 10_000.0
    assert audit['density_g_cm3'] == 1.24
    assert audit['diameter_mm'] == 1.75


@pytest.mark.parametrize('field', ['weight_used_g', 'grams', 'length_mm'])
@pytest.mark.parametrize('invalid', [True, '1.25'])
def test_spool_use_rejects_non_numeric_json(client, review_db, field, invalid):
    filament = _create_filament(client, density_g_cm3=1.24, diameter_mm=1.75)
    sid = client.post('/api/spools', json={'filament_id': filament['id']}).json()['id']
    response = client.post(f'/api/spools/{sid}/use', json={field: invalid})
    assert response.status_code == 422
    assert review_db.execute(text('SELECT count(*) FROM spool_usage WHERE spool_id=:id'), {'id': sid}).scalar_one() == 0


def test_use_by_length_refusals_and_no_side_effects(client, review_db):
    f_ok = _create_filament(client, name='HasSpecs', density_g_cm3=1.24, diameter_mm=1.75)
    f_no_density = _create_filament(client, name='NoDensity', diameter_mm=1.75)
    f_no_diameter = _create_filament(client, name='NoDiameter', density_g_cm3=1.24)
    f_neither = _create_filament(client, name='Neither')

    s_ok = client.post('/api/spools', json={'filament_id': f_ok['id'], 'initial_weight_g': 500.0}).json()['id']
    s_no_den = client.post('/api/spools', json={'filament_id': f_no_density['id'], 'initial_weight_g': 500.0}).json()['id']
    s_no_dia = client.post('/api/spools', json={'filament_id': f_no_diameter['id'], 'initial_weight_g': 500.0}).json()['id']
    s_neither = client.post('/api/spools', json={'filament_id': f_neither['id'], 'initial_weight_g': 500.0}).json()['id']

    # Length together with weight_used_g or grams -> 400 with exact message
    for weight_key in ('weight_used_g', 'grams'):
        r = client.post(f'/api/spools/{s_ok}/use', json={weight_key: 10.0, 'length_mm': 1000.0})
        assert r.status_code == 400
        assert 'Send a weight or a length, not both' in r.text

    # Missing density / diameter / both -> 400 naming missing field and filament
    r_den = client.post(f'/api/spools/{s_no_den}/use', json={'length_mm': 1000.0})
    assert r_den.status_code == 400
    assert 'density' in r_den.text.lower() and 'filament' in r_den.text.lower()

    r_dia = client.post(f'/api/spools/{s_no_dia}/use', json={'length_mm': 1000.0})
    assert r_dia.status_code == 400
    assert 'diameter' in r_dia.text.lower() and 'filament' in r_dia.text.lower()

    r_both = client.post(f'/api/spools/{s_neither}/use', json={'length_mm': 1000.0})
    assert r_both.status_code == 400
    assert 'density' in r_both.text.lower() and 'diameter' in r_both.text.lower() and 'filament' in r_both.text.lower()

    # Zero, negative, NaN, Infinity, over-limit lengths -> 400
    for raw_val in ['0', '-10', 'NaN', 'Infinity', '2000001']:
        r = client.post(
            f'/api/spools/{s_ok}/use',
            content=f'{{"length_mm":{raw_val}}}',
            headers={'Content-Type': 'application/json'},
        )
        assert r.status_code == 400, (raw_val, r.status_code, r.text)

    # Nothing written to spool_usage or spool balances
    for sid in (s_ok, s_no_den, s_no_dia, s_neither):
        assert review_db.execute(text('SELECT count(*) FROM spool_usage WHERE spool_id=:sid'), {'sid': sid}).scalar_one() == 0
        assert review_db.get(Spool, sid).remaining_weight_g == 500.0


def test_use_by_length_dry_run_previews_and_writes_nothing(client, review_db):
    fil = _create_filament(client, name='DryRunPLA', density_g_cm3=1.24, diameter_mm=1.75)
    sid = client.post('/api/spools', json={'filament_id': fil['id'], 'initial_weight_g': 500.0}).json()['id']

    resp = client.post(f'/api/spools/{sid}/use', json={'length_mm': 10_000}, headers={'X-Dry-Run': 'true'})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data['dry_run'] is True
    we = data['would_execute']
    assert we['grams_consumed'] == pytest.approx(29.83, abs=0.01)
    assert we['new_remaining_g'] == pytest.approx(500.0 - 29.83, abs=0.01)
    assert we['length_mm'] == 10_000.0
    assert we['density_g_cm3'] == 1.24
    assert we['diameter_mm'] == 1.75

    # Nothing written
    assert review_db.execute(text('SELECT count(*) FROM spool_usage WHERE spool_id=:sid'), {'sid': sid}).scalar_one() == 0
    assert review_db.get(Spool, sid).remaining_weight_g == 500.0


def test_use_by_length_exceeding_remaining_empties_spool(client, review_db):
    fil = _create_filament(client, name='DepletePLA', density_g_cm3=1.24, diameter_mm=1.75)
    sid = client.post('/api/spools', json={'filament_id': fil['id'], 'initial_weight_g': 20.0}).json()['id']

    # 10,000 mm is ~29.83 g > 20.0 g remaining
    resp = client.post(f'/api/spools/{sid}/use', json={'length_mm': 10_000})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body['remaining_weight_g'] == 0.0
    assert body['status'] == 'empty'


def test_length_capability_independent_of_measured_weight(client, review_db):
    for specs, capable in [({'density_g_cm3': 1.24, 'diameter_mm': 1.75}, True),
                           ({'density_g_cm3': 1.24}, False), ({'diameter_mm': 1.75}, False)]:
        filament = _create_filament(client, name=str(specs), **specs)
        sid = client.post('/api/spools', json={'filament_id': filament['id']}).json()['id']
        review_db.get(Spool, sid).remaining_weight_g = None
        review_db.commit()
        detail = client.get(f'/api/spools/{sid}').json()
        listed = next(row for row in client.get('/api/spools').json() if row['id'] == sid)
        for row in (listed, detail):
            assert row['remaining_length_mm'] is None
            assert row['used_length_mm'] is None
            assert row['can_use_by_length'] is capable


def test_qr_lookup_includes_remaining_length(client):
    for name, specs in [('Measured', {'density_g_cm3': 1.24, 'diameter_mm': 1.75}), ('Unknown', {})]:
        filament = _create_filament(client, name=name, **specs)
        spool = client.post('/api/spools', json={'filament_id': filament['id'], 'initial_weight_g': 500}).json()
        lookup = client.get(f"/api/spools/lookup/{spool['qr_code']}").json()
        assert lookup['remaining_weight'] == 500
        assert lookup['remaining_length_mm'] == (round(grams_to_length(500, 1.24, 1.75)) if specs else None)


def test_list_and_detail_lengths_and_constant_query_count(client, review_db):
    f_specs = _create_filament(client, name='WithLength', density_g_cm3=1.24, diameter_mm=1.75)
    f_plain = _create_filament(client, name='NoLength')

    s_specs = client.post('/api/spools', json={'filament_id': f_specs['id'], 'initial_weight_g': 1000.0}).json()['id']
    s_plain = client.post('/api/spools', json={'filament_id': f_plain['id'], 'initial_weight_g': 1000.0}).json()['id']
    client.post(f'/api/spools/{s_specs}/use', json={'length_mm': 10_000})

    expected_remaining = round(grams_to_length(1000.0 - length_to_grams(10_000, 1.24, 1.75), 1.24, 1.75))
    expected_used = 10_000

    # Detail route
    d_specs = client.get(f'/api/spools/{s_specs}').json()
    d_plain = client.get(f'/api/spools/{s_plain}').json()
    assert d_specs['remaining_length_mm'] == expected_remaining
    assert d_specs['used_length_mm'] == expected_used
    assert d_plain['remaining_length_mm'] is None
    assert d_plain['used_length_mm'] is None

    # List route + constant query count as spool count grows
    engine = review_db.get_bind()
    queries = []

    def _count_query(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    event.listen(engine, 'before_cursor_execute', _count_query)
    try:
        review_db.expunge_all()
        queries.clear()
        list_small = client.get('/api/spools').json()
        count_small = len(queries)
        row_specs = next(r for r in list_small if r['id'] == s_specs)
        row_plain = next(r for r in list_small if r['id'] == s_plain)
        assert row_specs['remaining_length_mm'] == expected_remaining
        assert row_specs['used_length_mm'] == expected_used
        assert row_plain['remaining_length_mm'] is None
        assert row_plain['used_length_mm'] is None

        # Create 10 more spools and verify query count does not grow
        for i in range(10):
            filament = _create_filament(client, name=f'Extra-{i}', density_g_cm3=1.24, diameter_mm=1.75)
            response = client.post('/api/spools', json={'filament_id': filament['id']})
            assert response.status_code == 200

        review_db.expunge_all()
        queries.clear()
        list_large = client.get('/api/spools').json()
        count_large = len(queries)
        assert len(list_large) == len(list_small) + 10
        assert count_large == count_small
    finally:
        event.remove(engine, 'before_cursor_execute', _count_query)
