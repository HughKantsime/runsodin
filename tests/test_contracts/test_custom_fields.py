"""F27 slice D: custom fields on spools and filaments (definitions, values, reads, filters, export, RBAC)."""
import csv
import io
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from core.app_errors import register_error_handlers
from core.db import get_db
from core.dependencies import get_current_user
from core.middleware.dry_run import dry_run_middleware
from core.models import SystemConfig
from core.rbac_routes import ACTION_ROUTES
from modules.inventory.routes import router as inventory_router
from modules.reporting.routes.exports import router as reporting_exports_router
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db, review_session  # noqa: F401

SUPERADMIN = {'id': 1, 'role': 'admin', 'group_id': None}
ADMIN_A = {'id': 2, 'role': 'admin', 'group_id': 1}
ADMIN_B = {'id': 3, 'role': 'admin', 'group_id': 2}
OP_A = {'id': 4, 'role': 'operator', 'group_id': 1}
OP_B = {'id': 5, 'role': 'operator', 'group_id': 2}
VIEWER_A = {'id': 6, 'role': 'viewer', 'group_id': 1}
VIEWER_B = {'id': 7, 'role': 'viewer', 'group_id': 2}
UNASSIGNED_VIEWER = {'id': 8, 'role': 'viewer', 'group_id': None}


def _client_for(db, user=SUPERADMIN):
    app = FastAPI()
    register_error_handlers(app)
    app.middleware('http')(dry_run_middleware)
    app.include_router(inventory_router, prefix='/api')
    app.include_router(reporting_exports_router, prefix='/api')
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app)


def _as(client, user):
    client.app.dependency_overrides[get_current_user] = lambda: user


@pytest.fixture
def client(review_db):
    with _client_for(review_db, SUPERADMIN) as c:
        yield c


def _def(client, entity, key, label, field_type, **extra):
    resp = client.post('/api/custom-fields', json={
        'entity': entity, 'key': key, 'label': label, 'field_type': field_type, **extra
    })
    return resp


def _filament(client, name='PLA Basic', **extra):
    resp = client.post('/api/filaments', json={'brand': 'Fixture', 'name': name, 'material': 'PLA', **extra})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _spool(client, filament_id, **extra):
    resp = client.post('/api/spools', json={'filament_id': filament_id, **extra})
    assert resp.status_code == 200, resp.text
    return resp.json()


# ====================================================================
# D1: Definitions
# ====================================================================


def test_definition_validation_key_type_choices_and_strict_fields(client):
    # Invalid keys
    for bad_key in ['', '1abc', 'Upper', 'bad-key', "bad'key", 'a' * 41, 'bad space', 123]:
        r = _def(client, 'spool', bad_key, 'Label', 'text')
        assert r.status_code == 422, (bad_key, r.status_code, r.text)

    assert _def(client, 'spool', 'shelf\n', 'Shelf', 'text').status_code == 422

    # Invalid entity / field type
    assert _def(client, 'printer', 'k1', 'Label', 'text').status_code == 422
    assert _def(client, 'spool', 'k1', 'Label', 'decimal').status_code == 422

    # Choices rules
    assert _def(client, 'spool', 'c1', 'C', 'choice').status_code == 422
    assert _def(client, 'spool', 'c1', 'C', 'choice', choices=[]).status_code == 422
    assert _def(client, 'spool', 'c1', 'C', 'choice', choices=['A', 'A']).status_code == 422
    assert _def(client, 'spool', 'c1', 'C', 'choice', choices=[f'Opt {i}' for i in range(51)]).status_code == 422
    assert _def(client, 'spool', 'c1', 'C', 'choice', choices=['x' * 81]).status_code == 422
    assert _def(client, 'spool', 'c1', 'C', 'choice', choices=['bad\x00val']).status_code == 422
    assert _def(client, 'spool', 'c1', 'C', 'text', choices=['A']).status_code == 422
    assert _def(client, 'spool', 'c1', 'C', 'text', multi_choice=True).status_code == 422
    # Strict boolean/int on new body
    assert _def(client, 'spool', 'c1', 'C', 'choice', choices=['A'], multi_choice=1).status_code == 422
    assert _def(client, 'spool', 'c1', 'C', 'text', sort_order=True).status_code == 422
    assert _def(client, 'spool', 'c1', 'C', 'text', sort_order='1').status_code == 422

    # Valid creation of all 8 types (including 50 choices of 80 chars)
    fifty = [f'Choice-{i:02d}-' + 'x' * 70 for i in range(50)]
    r_ok = _def(client, 'spool', 'a' * 40, 'L' * 80, 'choice', choices=fifty, multi_choice=True, sort_order=5)
    assert r_ok.status_code == 201, r_ok.text
    for idx, ftype in enumerate(['text', 'integer', 'integer_range', 'float', 'float_range', 'datetime', 'boolean']):
        r = _def(client, 'spool', f'f_{ftype}', f'Field {ftype}', ftype, sort_order=idx)
        assert r.status_code == 201, (ftype, r.text)


def test_definition_cap_of_30_per_entity_per_org(client):
    _as(client, ADMIN_A)
    for i in range(30):
        r = _def(client, 'spool', f'k_{i}', f'Field {i}', 'text')
        assert r.status_code == 201, (i, r.text)
    r31 = _def(client, 'spool', 'k_30', 'Too many', 'text')
    assert r31.status_code == 409

    # Org B, shared spools, and filaments each have their own 30 cap
    _as(client, ADMIN_B)
    assert _def(client, 'spool', 'k_0', 'Org B Field', 'text').status_code == 201
    _as(client, SUPERADMIN)
    assert _def(client, 'spool', 'k_0', 'Shared Field', 'text').status_code == 201
    assert _def(client, 'filament', 'k_0', 'Filament Field', 'text').status_code == 201


def test_definition_org_isolation_shared_visibility_and_immutability(client):
    # Superadmin defines shared spool field
    _as(client, SUPERADMIN)
    shared = _def(client, 'spool', 'shared_note', 'Shared note', 'text', sort_order=1).json()
    assert shared['org_id'] is None

    # Org A admin defines org-A spool field
    _as(client, ADMIN_A)
    org_a = _def(client, 'spool', 'org_a_only', 'Org A only', 'text', sort_order=2).json()
    assert org_a['org_id'] == 1

    # Org B admin defines org-B spool field
    _as(client, ADMIN_B)
    org_b = _def(client, 'spool', 'org_b_only', 'Org B only', 'text', sort_order=3).json()
    assert org_b['org_id'] == 2

    # Org A viewer sees shared + org A only (never org B)
    _as(client, VIEWER_A)
    listed_a = client.get('/api/custom-fields?entity=spool').json()
    assert [d['key'] for d in listed_a] == ['shared_note', 'org_a_only']

    # Org B viewer sees shared + org B only (never org A)
    _as(client, VIEWER_B)
    listed_b = client.get('/api/custom-fields?entity=spool').json()
    assert [d['key'] for d in listed_b] == ['shared_note', 'org_b_only']

    # Unassigned viewer sees only shared
    _as(client, UNASSIGNED_VIEWER)
    listed_u = client.get('/api/custom-fields?entity=spool').json()
    assert [d['key'] for d in listed_u] == ['shared_note']

    # Org A admin cannot edit/delete org B's field (404) or shared field (403)
    _as(client, ADMIN_A)
    assert client.patch(f"/api/custom-fields/{org_b['id']}", json={'label': 'Hijack'}).status_code == 404
    assert client.delete(f"/api/custom-fields/{org_b['id']}").status_code == 404
    assert client.patch(f"/api/custom-fields/{shared['id']}", json={'label': 'Hijack'}).status_code == 403
    assert client.delete(f"/api/custom-fields/{shared['id']}").status_code == 403

    # Key and field_type are immutable on PATCH
    assert client.patch(f"/api/custom-fields/{org_a['id']}", json={'key': 'renamed'}).status_code == 422
    assert client.patch(f"/api/custom-fields/{org_a['id']}", json={'field_type': 'integer'}).status_code == 422
    assert client.patch(f"/api/custom-fields/{org_a['id']}", json={'entity': 'filament'}).status_code == 422
    assert client.patch(f"/api/custom-fields/{org_a['id']}", json={'multi_choice': True}).status_code == 422
    # Label and sort_order update succeeds
    upd = client.patch(f"/api/custom-fields/{org_a['id']}", json={'label': 'Org A renamed', 'sort_order': 10})
    assert upd.status_code == 200
    assert upd.json()['label'] == 'Org A renamed' and upd.json()['sort_order'] == 10


def test_delete_preserves_rows_and_recreate_restores_visibility_and_audits_without_values(client, review_db):
    _as(client, ADMIN_A)
    d = _def(client, 'spool', 'secret_tag', 'Secret tag', 'text').json()
    fil = _filament(client)
    sp = _spool(client, fil['id'], custom_fields={'secret_tag': 'TOP-SECRET-VALUE'})
    assert client.get(f"/api/spools/{sp['id']}").json()['custom_fields'] == {'secret_tag': 'TOP-SECRET-VALUE'}

    # Delete definition: stored row untouched, key hidden on read and refused on write
    assert client.delete(f"/api/custom-fields/{d['id']}").status_code == 204
    assert client.get(f"/api/spools/{sp['id']}").json()['custom_fields'] == {}
    assert client.patch(f"/api/spools/{sp['id']}", json={'custom_fields': {'secret_tag': 'new'}}).status_code == 422

    # Re-creating with a DIFFERENT type does not return incompatible string value
    d_int = _def(client, 'spool', 'secret_tag', 'Secret int', 'integer').json()
    assert client.get(f"/api/spools/{sp['id']}").json()['custom_fields'] == {}
    assert client.delete(f"/api/custom-fields/{d_int['id']}").status_code == 204

    # Re-creating with the SAME key and type shows old value again!
    d2 = _def(client, 'spool', 'secret_tag', 'Secret tag restored', 'text').json()
    assert client.get(f"/api/spools/{sp['id']}").json()['custom_fields'] == {'secret_tag': 'TOP-SECRET-VALUE'}
    assert client.patch(f"/api/custom-fields/{d2['id']}", json={'label': 'Updated'}).status_code == 200

    # Verify audit records exist for created/updated/deleted with key & entity, never values
    rows = review_db.execute(
        text("SELECT action, details FROM audit_logs WHERE action LIKE 'custom_field.%' ORDER BY id")
    ).all()
    actions = [r[0] for r in rows]
    assert 'custom_field.created' in actions
    assert 'custom_field.updated' in actions
    assert 'custom_field.deleted' in actions
    for _, raw_details in rows:
        details_str = raw_details if isinstance(raw_details, str) else json.dumps(raw_details)
        assert 'TOP-SECRET-VALUE' not in details_str
        assert 'secret_tag' in details_str
        assert 'spool' in details_str


def test_choice_removal_refused_409_with_count_and_force_keeps_stored_until_next_edit(client):
    _as(client, ADMIN_A)
    d = _def(client, 'spool', 'grade', 'Grade', 'choice', choices=['A', 'B', 'C']).json()
    fil = _filament(client)
    s1 = _spool(client, fil['id'], custom_fields={'grade': 'B'})
    s2 = _spool(client, fil['id'], custom_fields={'grade': 'B'})
    _spool(client, fil['id'], custom_fields={'grade': 'A'})

    # Removing 'C' (unused) succeeds immediately
    assert client.patch(f"/api/custom-fields/{d['id']}", json={'choices': ['A', 'B']}).status_code == 200

    # Removing 'B' (used by 2 spools) refused with 409 and count=2
    conflict = client.patch(f"/api/custom-fields/{d['id']}", json={'choices': ['A']})
    assert conflict.status_code == 409
    assert conflict.json()['detail']['count'] == 2
    assert '2' in conflict.json()['detail']['message']

    # Sending force=True succeeds without rewriting rows
    forced = client.patch(f"/api/custom-fields/{d['id']}", json={'choices': ['A'], 'force': True})
    assert forced.status_code == 200
    assert client.get(f"/api/spools/{s1['id']}").json()['custom_fields'] == {'grade': 'B'}
    assert client.get(f"/api/spools/{s2['id']}").json()['custom_fields'] == {'grade': 'B'}

    # Re-submitting 'B' on next edit is refused 422; changing to 'A' or null succeeds
    assert client.patch(f"/api/spools/{s1['id']}", json={'custom_fields': {'grade': 'B'}}).status_code == 422
    assert client.patch(f"/api/spools/{s1['id']}", json={'custom_fields': {'grade': 'A'}}).status_code == 200


# ====================================================================
# D2: Values, validation, merge, SQL NULL, org scoping
# ====================================================================


def test_all_value_types_accept_and_refuse_cases(client):
    _as(client, SUPERADMIN)
    defs = [
        ('t', 'Text', 'text', {}),
        ('i', 'Int', 'integer', {}),
        ('ir', 'IntRange', 'integer_range', {}),
        ('f', 'Float', 'float', {}),
        ('fr', 'FloatRange', 'float_range', {}),
        ('dt', 'When', 'datetime', {}),
        ('b', 'Flag', 'boolean', {}),
        ('cs', 'Single', 'choice', {'choices': ['Red', 'Blue']}),
        ('cm', 'Multi', 'choice', {'choices': ['X', 'Y', 'Z'], 'multi_choice': True}),
    ]
    for key, label, ftype, extra in defs:
        assert _def(client, 'spool', key, label, ftype, **extra).status_code == 201

    fil = _filament(client)
    valid = {
        't': 'Line 1\n\tLine 2',
        'i': 42,
        'ir': [10, 20],
        'f': 3.5,
        'fr': [1.25, 2.75],
        'dt': '2026-12-02T10:30:00-05:00',
        'b': True,
        'cs': 'Red',
        'cm': ['X', 'Z'],
    }
    sp = _spool(client, fil['id'], custom_fields=valid)
    got = client.get(f"/api/spools/{sp['id']}").json()['custom_fields']
    assert got == {
        't': 'Line 1\n\tLine 2',
        'i': 42,
        'ir': [10, 20],
        'f': 3.5,
        'fr': [1.25, 2.75],
        'dt': '2026-12-02T15:30:00Z',  # stored as UTC text
        'b': True,
        'cs': 'Red',
        'cm': ['X', 'Z'],
    }

    # Refuse cases for every type
    bad_cases = [
        {'t': 'bad\x00char'},
        {'t': 'x' * 501},
        {'t': 123},
        {'i': True},
        {'i': False},
        {'i': '42'},
        {'i': 3.14},
        {'f': True},
        {'f': '3.5'},
        {'ir': [20, 10]},
        {'ir': [1, 2.5]},
        {'ir': [True, 5]},
        {'ir': [1]},
        {'fr': [5.0, 1.0]},
        {'fr': [False, 2.0]},
        {'dt': '2026-12-02T10:30:00'},  # missing offset
        {'dt': '2026-12-02'},           # date only
        {'dt': 'not-a-date'},
        {'b': 1},
        {'b': 'true'},
        {'cs': 'Green'},
        {'cs': ['Red']},
        {'cm': ['X', 'X']},
        {'cm': ['Nope']},
        {'cm': 'X'},
        {'unknown_key': 'x'},
    ]
    for payload in bad_cases:
        resp = client.patch(f"/api/spools/{sp['id']}", json={'custom_fields': payload})
        assert resp.status_code == 422, (payload, resp.status_code, resp.text)
        if 'unknown_key' in payload:
            assert 'unknown_key' in resp.text

    # Raw NaN / Infinity rejected
    for raw_bad in ('{"custom_fields":{"f":NaN}}', '{"custom_fields":{"f":Infinity}}', '{"custom_fields":{"fr":[NaN,1]}}'):
        resp = client.patch(
            f"/api/spools/{sp['id']}", content=raw_bad, headers={'Content-Type': 'application/json'}
        )
        assert resp.status_code == 422, (raw_bad, resp.status_code, resp.text)


def test_merge_semantics_null_removes_and_empty_stores_sql_null(client, review_db):
    _as(client, SUPERADMIN)
    assert _def(client, 'spool', 'a', 'A', 'text').status_code == 201
    assert _def(client, 'spool', 'b', 'B', 'integer').status_code == 201
    assert _def(client, 'filament', 'fa', 'FA', 'text').status_code == 201

    # Filament: empty on create stores SQL NULL; merge & clear stores SQL NULL
    fil = _filament(client)
    assert fil['custom_fields'] == {}
    assert review_db.execute(text('SELECT custom_fields IS NULL FROM filament_library WHERE id=:id'), {'id': fil['id']}).scalar_one()

    r_f1 = client.patch(f"/api/filaments/lib_{fil['id']}", json={'custom_fields': {'fa': 'hello'}})
    assert r_f1.status_code == 200 and r_f1.json()['custom_fields'] == {'fa': 'hello'}
    r_f2 = client.patch(f"/api/filaments/lib_{fil['id']}", json={'custom_fields': {'fa': None}})
    assert r_f2.status_code == 200 and r_f2.json()['custom_fields'] == {}
    assert review_db.execute(text('SELECT custom_fields IS NULL FROM filament_library WHERE id=:id'), {'id': fil['id']}).scalar_one()

    # Spool: merge preserves untouched keys, null removes, empty stores SQL NULL
    sp = _spool(client, fil['id'], custom_fields={'a': 'first'})
    assert client.patch(f"/api/spools/{sp['id']}", json={'custom_fields': {'b': 7}}).status_code == 200
    assert client.get(f"/api/spools/{sp['id']}").json()['custom_fields'] == {'a': 'first', 'b': 7}
    assert client.patch(f"/api/spools/{sp['id']}", json={'custom_fields': {'a': None}}).status_code == 200
    assert client.get(f"/api/spools/{sp['id']}").json()['custom_fields'] == {'b': 7}
    assert client.patch(f"/api/spools/{sp['id']}", json={'custom_fields': {'b': None}}).status_code == 200
    assert client.get(f"/api/spools/{sp['id']}").json()['custom_fields'] == {}
    assert review_db.execute(text('SELECT custom_fields IS NULL FROM spools WHERE id=:id'), {'id': sp['id']}).scalar_one()


def test_spool_values_checked_against_spool_org_not_caller_org_and_bulk_update(client):
    _as(client, ADMIN_A)
    assert _def(client, 'spool', 'only_a', 'Only A', 'text').status_code == 201
    _as(client, ADMIN_B)
    assert _def(client, 'spool', 'only_b', 'Only B', 'text').status_code == 201

    _as(client, OP_A)
    fil = _filament(client)
    sp_a1 = _spool(client, fil['id'], custom_fields={'only_a': 'ok'})
    sp_a2 = _spool(client, fil['id'])

    # Even superadmin cannot write org-B-only field onto org-A spool
    _as(client, SUPERADMIN)
    r = client.patch(f"/api/spools/{sp_a1['id']}", json={'custom_fields': {'only_b': 'nope'}})
    assert r.status_code == 422 and 'only_b' in r.text

    # Bulk update merges custom_fields on org A spools
    _as(client, OP_A)
    bulk = client.post('/api/spools/bulk-update', json={
        'spool_ids': [sp_a1['id'], sp_a2['id']],
        'custom_fields': {'only_a': 'bulk-set'},
    })
    assert bulk.status_code == 200 and bulk.json()['affected'] == 2
    assert client.get(f"/api/spools/{sp_a1['id']}").json()['custom_fields'] == {'only_a': 'bulk-set'}
    assert client.get(f"/api/spools/{sp_a2['id']}").json()['custom_fields'] == {'only_a': 'bulk-set'}

    # Bulk update refuses org-B-only field on org-A spool
    bad_bulk = client.post('/api/spools/bulk-update', json={
        'spool_ids': [sp_a1['id']],
        'custom_fields': {'only_b': 'bad'},
    })
    assert bad_bulk.status_code == 422


def test_every_spool_and_filament_read_route_returns_custom_fields(client):
    _as(client, SUPERADMIN)
    fil = _filament(client)
    sp = _spool(client, fil['id'], initial_weight_g=100, low_stock_threshold_g=500)
    assert client.get('/api/spools').json()[0]['custom_fields'] == {}
    assert client.get(f"/api/spools/{sp['id']}").json()['custom_fields'] == {}
    assert client.get(f"/api/spools/lookup/{sp['qr_code']}").json()['custom_fields'] == {}
    assert client.get('/api/spools/low-stock').json()[0]['custom_fields'] == {}
    assert client.get('/api/filaments').json()[0]['custom_fields'] == {}
    assert client.get(f"/api/filaments/lib_{fil['id']}").json()['custom_fields'] == {}
    assert client.get('/api/filaments/combined').json()[0]['custom_fields'] == {}
    assert client.get('/api/filament-library').json()[0]['custom_fields'] == {}


# ====================================================================
# D2: Filtering & SQL safety
# ====================================================================


def test_filter_every_type_repeatable_and_unknown_key_org_isolation_and_no_sql(client, review_db):
    _as(client, ADMIN_A)
    assert _def(client, 'spool', 'note', 'Note', 'text').status_code == 201
    assert _def(client, 'spool', 'count', 'Count', 'integer').status_code == 201
    assert _def(client, 'spool', 'irange', 'IRange', 'integer_range').status_code == 201
    assert _def(client, 'spool', 'ratio', 'Ratio', 'float').status_code == 201
    assert _def(client, 'spool', 'frange', 'FRange', 'float_range').status_code == 201
    assert _def(client, 'spool', 'flag', 'Flag', 'boolean').status_code == 201
    assert _def(client, 'spool', 'grade', 'Grade', 'choice', choices=['A', 'B']).status_code == 201
    assert _def(client, 'spool', 'tags', 'Tags', 'choice', choices=['Dry', 'QA', 'Fast'], multi_choice=True).status_code == 201
    assert _def(client, 'spool', 'when', 'When', 'datetime').status_code == 201
    assert _def(client, 'filament', 'fnote', 'FNote', 'text').status_code == 201

    f1 = _filament(client, name='F1', custom_fields={'fnote': 'Alpha Filament'})
    f2 = _filament(client, name='F2', custom_fields={'fnote': 'Beta Filament'})
    s1 = _spool(client, f1['id'], custom_fields={
        'note': 'Dry Box Alpha', 'count': 5, 'irange': [10, 20], 'ratio': 1.5, 'frange': [0.5, 1.5],
        'flag': True, 'grade': 'A', 'tags': ['Dry', 'QA'], 'when': '2026-06-15T12:00:00Z',
    })
    s2 = _spool(client, f2['id'], custom_fields={
        'note': 'Shelf Beta', 'count': 9, 'irange': [30, 40], 'ratio': 2.5, 'frange': [2.0, 3.0],
        'flag': False, 'grade': 'B', 'tags': ['Dry'], 'when': '2026-10-01T12:00:00Z',
    })

    def ids(url):
        r = client.get(url)
        assert r.status_code == 200, (url, r.text)
        return [x['id'] for x in r.json()]

    assert ids('/api/spools?custom.note=alpha') == [s1['id']]
    assert ids('/api/spools?custom.count=5') == [s1['id']]
    assert ids('/api/spools?custom.irange=15') == [s1['id']]
    assert ids('/api/spools?custom.ratio=2.5') == [s2['id']]
    assert ids('/api/spools?custom.frange=2.5') == [s2['id']]
    assert ids('/api/spools?custom.flag=true') == [s1['id']]
    assert ids('/api/spools?custom.flag=false') == [s2['id']]
    assert ids('/api/spools?custom.grade=A') == [s1['id']]
    assert ids('/api/spools?custom.tags=Dry') == [s1['id'], s2['id']]
    assert ids('/api/spools?custom.tags=Dry&custom.tags=QA') == [s1['id']]
    assert ids('/api/spools?custom.when=2026-06-01T00:00:00Z|2026-07-01T00:00:00Z') == [s1['id']]
    assert ids('/api/spools?custom.when=2026-09-01T00:00:00Z|') == [s2['id']]
    assert ids('/api/spools?custom.when=|2026-07-01T00:00:00Z') == [s1['id']]
    assert ids('/api/spools?custom.note=box&custom.count=5') == [s1['id']]
    assert ids('/api/spools?custom.note=box&custom.count=9') == []

    # Filament filter
    fil_filtered = client.get('/api/filaments?custom.fnote=alpha')
    assert fil_filtered.status_code == 200
    assert [f['id'] for f in fil_filtered.json()] == [f"lib_{f1['id']}"]
    assert client.get('/api/filaments?custom.missing=1').status_code == 400

    # Unknown key -> 400
    assert client.get('/api/spools?custom.nonexistent=1').status_code == 400

    # Cross-org leak blocked: org B viewer filtering by org A's key -> 400
    _as(client, VIEWER_B)
    assert client.get('/api/spools?custom.note=alpha').status_code == 400

    # Quoted / malformed key is 400 BEFORE any SQL query executes
    executed = []
    engine = review_db.get_bind()
    def _track(conn, cursor, statement, params, context, executemany):
        executed.append(statement)
    event.listen(engine, 'before_cursor_execute', _track)
    try:
        assert client.get('/api/spools?custom.shelf%0A=x').status_code == 400
        assert executed == []
        bad = client.get("/api/spools?custom.bad'quote=1")
        assert bad.status_code == 400
        assert executed == []
        bad_fil = client.get("/api/filaments?custom.bad'quote=1")
        assert bad_fil.status_code == 400
        assert executed == []
    finally:
        event.remove(engine, 'before_cursor_execute', _track)


# ====================================================================
# D2: CSV Export & Permissions / RBAC matrix
# ====================================================================


def test_csv_export_includes_visible_definition_label_columns_only(client, monkeypatch):
    import license_manager
    monkeypatch.setattr(license_manager, 'require_feature', lambda _f: None)
    import modules.inventory.routes.spool_ops as spool_ops
    import modules.reporting.routes.exports as rep_exports
    monkeypatch.setattr(spool_ops, 'require_feature', lambda _f: None)
    monkeypatch.setattr(rep_exports, 'require_feature', lambda _f: None)

    _as(client, SUPERADMIN)
    assert _def(client, 'spool', 'shared_ref', 'Shared Reference', 'text', sort_order=1).status_code == 201
    _as(client, ADMIN_A)
    assert _def(client, 'spool', 'bin_num', 'Bin Number', 'integer', sort_order=2).status_code == 201
    _as(client, ADMIN_B)
    assert _def(client, 'spool', 'secret_b', 'Org B Secret', 'text', sort_order=3).status_code == 201

    _as(client, OP_A)
    fil = _filament(client)
    sp = _spool(client, fil['id'], custom_fields={'shared_ref': 'REF-9', 'bin_num': 12})

    for endpoint in ('/api/spools/export', '/api/export/spools'):
        resp = client.get(endpoint)
        assert resp.status_code == 200, (endpoint, resp.text)
        rows = list(csv.DictReader(io.StringIO(resp.text)))
        assert 'Shared Reference' in rows[0]
        assert 'Bin Number' in rows[0]
        assert 'Org B Secret' not in rows[0]
        mine = next(r for r in rows if r['ID'] == str(sp['id']))
        assert mine['Shared Reference'] == 'REF-9'
        assert mine['Bin Number'] == '12'


def test_permissions_and_rbac_matrix_registration(client, review_db):
    assert ('POST', '/api/custom-fields') in ACTION_ROUTES['spools.edit']
    assert ('PUT', '/api/custom-fields/order') in ACTION_ROUTES['spools.edit']
    assert ('PATCH', '/api/custom-fields/{field_id}') in ACTION_ROUTES['spools.edit']
    assert ('DELETE', '/api/custom-fields/{field_id}') in ACTION_ROUTES['spools.edit']

    _as(client, ADMIN_A)
    created = _def(client, 'spool', 'perm_field', 'Perm Field', 'text')
    assert created.status_code == 201
    fid = created.json()['id']

    # Viewer can list, cannot write
    _as(client, VIEWER_A)
    assert client.get('/api/custom-fields?entity=spool').status_code == 200
    assert _def(client, 'spool', 'v_try', 'No', 'text').status_code == 403
    assert client.patch(f'/api/custom-fields/{fid}', json={'label': 'No'}).status_code == 403
    assert client.delete(f'/api/custom-fields/{fid}').status_code == 403

    # Operator cannot define/edit/delete definitions (admin required)
    _as(client, OP_A)
    assert client.get('/api/custom-fields?entity=spool').status_code == 200
    assert _def(client, 'spool', 'o_try', 'No', 'text').status_code == 403
    assert client.patch(f'/api/custom-fields/{fid}', json={'label': 'No'}).status_code == 403
    assert client.delete(f'/api/custom-fields/{fid}').status_code == 403

    # Narrowing spools.edit in RBAC matrix refuses org admin, keeps superadmin allowed
    review_db.add(SystemConfig(key='rbac_permissions', value={'action_access': {'spools.edit': []}}))
    review_db.commit()
    _as(client, ADMIN_A)
    assert _def(client, 'spool', 'narrowed', 'Narrowed', 'text').status_code == 403
    _as(client, SUPERADMIN)
    assert _def(client, 'filament', 'super_ok', 'Super OK', 'text').status_code == 201


def test_org_deletion_removes_org_custom_field_definitions_and_keeps_shared(client, review_db, monkeypatch):
    import asyncio
    from modules.organizations import routes as org_routes
    monkeypatch.setattr(org_routes, 'require_feature', lambda _f: None)

    review_db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(750,'DeleteOrg',TRUE)"))
    review_db.execute(text(
        "INSERT INTO custom_field_definitions(entity,org_id,key,label,field_type,multi_choice,sort_order) "
        "VALUES('spool',750,'org_field','Org Field','text',FALSE,0),"
        "('spool',NULL,'shared_keep','Shared Keep','text',FALSE,0)"
    ))
    filament = _filament(client)
    _def(client, 'spool', 'batch', 'Shared batch', 'text')
    _as(client, {**ADMIN_A, 'group_id': 750})
    _def(client, 'spool', 'batch', 'Owned batch', 'text')
    from modules.inventory.models import Spool
    kept = Spool(filament_id=filament['id'], org_id=750, custom_fields={'batch': 'private', 'shared_keep': 'visible'})
    cleared = Spool(filament_id=filament['id'], org_id=750, custom_fields={'org_field': 'private'})
    review_db.add_all([kept, cleared])
    review_db.commit()

    res = asyncio.run(org_routes.delete_org(750, SUPERADMIN, review_db))
    assert res == {'status': 'ok'}
    remaining = review_db.execute(
        text("SELECT key, org_id FROM custom_field_definitions WHERE key IN ('org_field', 'shared_keep')")
    ).all()
    assert remaining == [('shared_keep', None)]
    _as(client, SUPERADMIN)
    assert client.get(f'/api/spools/{kept.id}').json()['custom_fields'] == {'shared_keep': 'visible'}
    assert review_db.execute(text('SELECT custom_fields IS NULL FROM spools WHERE id=:id'), {'id': cleared.id}).scalar_one()
    audits = review_db.execute(text("SELECT details FROM audit_logs WHERE action='custom_field.deleted'")).scalars()
    assert sorted((json.loads(d) for d in audits), key=lambda d: d['key']) == [
        {'entity': 'spool', 'key': key, 'org_id': 750, '_writer': 'system'} for key in ('batch', 'org_field')
    ]


def test_org_deletion_clears_values_of_previously_deleted_definitions(client, review_db, monkeypatch):
    import asyncio
    from modules.inventory.models import Spool
    from modules.organizations import routes as org_routes
    monkeypatch.setattr(org_routes, 'require_feature', lambda _: None)
    review_db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(750,'DeleteOrg',TRUE)"))
    filament = _filament(client)
    _as(client, {**ADMIN_A, 'group_id': 750})
    definition = _def(client, 'spool', 'lot', 'Lot', 'text').json()
    spool = Spool(org_id=750, filament_id=filament['id'], custom_fields={'lot': 'local batch'})
    review_db.add(spool)
    review_db.commit()
    sid = spool.id
    assert client.delete(f"/api/custom-fields/{definition['id']}").status_code == 204

    assert asyncio.run(org_routes.delete_org(750, SUPERADMIN, review_db)) == {'status': 'ok'}
    _as(client, SUPERADMIN)
    assert _def(client, 'spool', 'lot', 'Lot', 'text').status_code == 201
    _as(client, VIEWER_B)
    assert client.get(f'/api/spools/{sid}').json()['custom_fields'] == {}
    assert review_db.execute(text('SELECT org_id, custom_fields FROM spools WHERE id=:id'),
                             {'id': sid}).one() == (None, None)


@pytest.mark.parametrize(('kind', 'value'), [
    ('float', 10**399), ('float_range', [0, 10**399]), ('float_range', [-10**399, 0]),
    ('datetime', '0001-01-01T00:00:00+01:00'),
])
def test_unrepresentable_write_read_and_filter(client, review_db, kind, value):
    from modules.inventory.models import Spool
    assert _def(client, 'spool', 'measurement', 'Measurement', kind).status_code == 201
    sid = _spool(client, _filament(client)['id'])['id']
    assert client.patch(f'/api/spools/{sid}', json={'custom_fields': {'measurement': value}}).status_code == 422
    review_db.get(Spool, sid).custom_fields = {'measurement': value}
    review_db.commit()
    assert client.get(f'/api/spools/{sid}').json()['custom_fields'] == {}
    if kind == 'datetime':
        response = client.get('/api/spools', params={'custom.measurement': value})
        assert response.status_code == 400
        assert response.json()['detail'] == 'Measurement is outside the supported date range'
    else:
        assert client.get('/api/spools?custom.measurement=0').json() == []


@pytest.mark.parametrize('kind', ['float', 'integer_range', 'float_range'])
def test_exact_numeric_filter(client, kind):
    n = 2**53
    _def(client, 'spool', 'size', 'Size', kind)
    sid = _spool(client, _filament(client)['id'], custom_fields={'size': n if kind == 'float' else [n, n]})['id']
    assert [r['id'] for r in client.get(f'/api/spools?custom.size={n}').json()] == [sid]
    assert client.get(f'/api/spools?custom.size={n+1}').json() == []


def test_csv_shadowed_definitions_and_formula_cells(client, monkeypatch):
    from modules.inventory.routes import spool_ops
    from modules.reporting.routes import exports
    for module in (spool_ops, exports):
        monkeypatch.setattr(module, 'require_feature', lambda _: None)
    _def(client, 'spool', 'size', 'Size', 'text')
    _def(client, 'spool', 'grade', 'Grade', 'choice', choices=['=1+1'])
    _def(client, 'spool', 'notes', 'Notes field', 'text')
    _def(client, 'spool', 'tags', 'Tags', 'choice', choices=['=1+1', 'B'], multi_choice=True)
    fil = _filament(client)
    shared = _spool(client, fil['id'], custom_fields={'size': 'M', 'grade': '=1+1', 'notes': '=1+1', 'tags': ['=1+1', 'B']})
    _as(client, ADMIN_A)
    _def(client, 'spool', 'size', 'Size', 'integer_range')
    owned = _spool(client, fil['id'], custom_fields={'size': [1, 2]})
    _as(client, SUPERADMIN)
    for route in ('/api/spools/export', '/api/export/spools'):
        reader = csv.DictReader(io.StringIO(client.get(route).text))
        assert reader.fieldnames[14:19] == ['Size', 'Grade', 'Notes field', 'Tags', 'Size (school)']
        rows = {int(r['ID']): r for r in reader}
        assert [rows[shared['id']][k] for k in reader.fieldnames[14:19]] == ['M', "'=1+1", "'=1+1", "'=1+1, B", '']
        assert [rows[owned['id']][k] for k in reader.fieldnames[14:19]] == ['', '', '', '', '1 - 2']


@pytest.mark.parametrize('route', ['/api/spools/export', '/api/export/spools'])
def test_csv_headers_unique_after_org_names_and_builtin_headers(client, monkeypatch, route):
    from modules.inventory.routes import spool_ops
    from modules.reporting.routes import exports
    for module in (spool_ops, exports):
        monkeypatch.setattr(module, 'require_feature', lambda _: None)
    _as(client, ADMIN_A)
    for key, label in [('identifier', 'ID'), ('width', 'Size'), ('height', 'Size'),
                       ('literal', 'Size (school) [width]')]:
        assert _def(client, 'spool', key, label, 'text').status_code == 201
    response = client.get(route)
    assert response.status_code == 200
    headers = next(csv.reader(io.StringIO(response.text)))
    assert len(headers) == len(set(headers))
    assert 'ID' in headers and 'ID [identifier]' in headers
    assert 'Size (school) [height]' in headers
    assert 'Size (school) [width]' in headers and 'Size (school) [width] [width]' in headers


def test_csv_negative_range_is_text():
    from modules.inventory.custom_fields import format_csv_custom_value
    from modules.inventory.models import CustomFieldDefinition
    definition = CustomFieldDefinition(field_type='float_range')
    assert format_csv_custom_value([-5, 3], definition) == "'-5 - 3"


def test_null_custom_fields_on_all_writers(client):
    _def(client, 'filament', 'note', 'Note', 'text')
    _def(client, 'spool', 'note', 'Note', 'text')
    fil = _filament(client, custom_fields=None)
    assert fil['custom_fields'] == {}
    sid = _spool(client, fil['id'], custom_fields=None)['id']
    for url in (f"/api/filaments/lib_{fil['id']}", f'/api/spools/{sid}'):
        assert client.patch(url, json={'custom_fields': {'note': 'keep'}}).status_code == 200
        assert client.patch(url, json={'custom_fields': None}).status_code == 200
        assert client.get(url).json()['custom_fields'] == {'note': 'keep'}
    assert client.post('/api/spools/bulk-update', json={'custom_fields': None, 'spool_ids': [sid]}).status_code == 200
    assert client.get(f'/api/spools/{sid}').json()['custom_fields'] == {'note': 'keep'}


def test_form_definition_scopes(client):
    shared = _def(client, 'spool', 'size', 'Shared', 'text').json()['id']
    fil = _filament(client)
    _as(client, ADMIN_A)
    owned = _def(client, 'spool', 'size', 'School', 'integer').json()['id']
    sid = _spool(client, fil['id'], custom_fields={'size': 1})['id']
    route = '/api/custom-fields?entity=spool'
    for user, expected in ((ADMIN_A, owned), (SUPERADMIN, shared)):
        _as(client, user)
        assert [d['id'] for d in client.get(route + '&for_new=true').json()] == [expected]
        assert [d['id'] for d in client.get(route + f'&spool_id={sid}').json()] == [owned]
    assert client.get(route + f'&spool_id={sid}&for_new=true').status_code == 400
    assert client.get(route + f'&spool_id={sid}&for_new=false').status_code == 400
    assert client.get(f'/api/custom-fields?entity=filament&spool_id={sid}').status_code == 400
    assert client.get(route + '&spool_id=999').status_code == 404
    assert client.get('/api/spools').json()[0]['org_id'] == ADMIN_A['group_id']
    _as(client, ADMIN_B)
    assert client.get(route + f'&spool_id={sid}').status_code == 404


def test_reorder_exact_scope_and_single_audit(client, review_db):
    shared = _def(client, 'spool', 'shared', 'Shared', 'text').json()['id']
    _as(client, ADMIN_A)
    ids = [_def(client, 'spool', key, key, 'text').json()['id'] for key in ('a', 'b', 'c')]
    url = '/api/custom-fields/order'
    body = {'entity': 'spool', 'org_id': 1, 'ids': ids[::-1]}
    for invalid in (ids[1:], ids + [shared], [ids[0], ids[0], ids[2]]):
        conflict = client.put(url, json={**body, 'ids': invalid})
        assert conflict.status_code == 409
        assert conflict.json()['detail'] == 'The list changed. Reload and try again.'
    assert all(d['sort_order'] == 0 for d in client.get('/api/custom-fields?entity=spool').json())
    for user, status in ((VIEWER_A, 403), (OP_A, 403), (ADMIN_B, 404)):
        _as(client, user)
        assert client.put(url, json=body).status_code == status
    _as(client, ADMIN_A)
    assert client.put(url, json={**body, 'org_id': None, 'ids': [shared]}).status_code == 403
    assert client.put(url, json=body).is_success
    ordered = client.get('/api/custom-fields?entity=spool').json()
    assert [(d['id'], d['sort_order']) for d in ordered if d['org_id'] == 1] == list(zip(ids[::-1], (1, 2, 3)))
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action='custom_field.updated'")).scalar_one() == 1


@pytest.mark.parametrize(('field_type', 'multi', 'value'), [
    ('integer_range', False, 'M'), ('float_range', False, [True, 1]), ('choice', True, 1),
])
def test_csv_formatter_ignores_incompatible_values(field_type, multi, value):
    from modules.inventory.custom_fields import format_csv_custom_value
    from modules.inventory.models import CustomFieldDefinition
    definition = CustomFieldDefinition(field_type=field_type, multi_choice=multi)
    assert format_csv_custom_value(value, definition) == ''
