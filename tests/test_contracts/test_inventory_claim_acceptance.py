"""Inventory claim assertions through actual isolated HTTP/ORM handlers."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from core.db import get_db
from core.dependencies import get_current_user
from modules.inventory.routes import router as inventory_router
from tests.test_contracts.test_education_review_workflow import review_db

@pytest.fixture
def inventory_client(review_db):
    review_db.execute(text("INSERT INTO filament_library(id,brand,name,material,cost_per_gram) VALUES(990,'Synthetic','Test PETG','PETG',0.025)"))
    review_db.commit()
    from modules.reporting.routes import exports
    app=FastAPI();app.include_router(inventory_router,prefix='/api');app.include_router(exports.router,prefix='/api')
    app.dependency_overrides[get_current_user]=lambda:{'id':3,'role':'operator','group_id':1}
    app.dependency_overrides[get_db]=lambda:review_db
    with TestClient(app) as client:yield client


def test_spool_creation_generates_distinct_qr_and_preserves_inventory_fields(inventory_client):
    body={'filament_id':990,'initial_weight_g':750,'price':18.75,'lot_number':'synthetic-batch','vendor':'synthetic vendor'}
    first=inventory_client.post('/api/spools',json=body);second=inventory_client.post('/api/spools',json=body)
    assert first.status_code==second.status_code==200
    assert first.json()['qr_code']!=second.json()['qr_code']
    rows=inventory_client.get('/api/spools').json()
    row=next(x for x in rows if x['id']==first.json()['id'])
    assert row['remaining_weight_g']==750 and row['lot_number']=='synthetic-batch'
    assert row['filament_material']=='PETG' and row['filament_brand']=='Synthetic'
    assert row['status']=='active'
    assert inventory_client.patch('/api/spools/'+str(row['id']),json={'remaining_weight_g':20}).status_code==200
    assert inventory_client.delete('/api/spools/'+str(row['id'])).status_code==200
    assert inventory_client.get('/api/spools/'+str(row['id'])).json()['status']=='archived'


def test_low_stock_boundary_active_scope_and_list_flags(inventory_client,review_db):
    for identity,weight,threshold,status,org in [(991,49,50,'active',1),(992,50,50,'active',1),(993,75,100,'active',1),(994,0,50,'archived',1),(995,0,50,'active',2)]:
        review_db.execute(text('INSERT INTO spools(id,filament_id,remaining_weight_g,low_stock_threshold_g,status,org_id) VALUES(:id,990,:weight,:threshold,:status,:org)'),dict(id=identity,weight=weight,threshold=threshold,status=status,org=org))
    review_db.commit()
    low=inventory_client.get('/api/spools/low-stock')
    assert low.status_code==200 and {x['id'] for x in low.json()}=={991,993}
    rows={x['id']:x for x in inventory_client.get('/api/spools').json()}
    assert rows[991]['is_low_stock'] is True and rows[992]['is_low_stock'] is False
    assert rows[993]['low_stock_threshold_g']==100 and 995 not in rows


@pytest.mark.parametrize('field,value',[('low_stock_threshold_g',100),('pa_profile','synthetic K0.025')])
def test_advertised_spool_profile_fields_can_be_saved(inventory_client,field,value):
    identity=inventory_client.post('/api/spools',json={'filament_id':990}).json()['id']
    response=inventory_client.patch(f'/api/spools/{identity}',json={field:value})
    assert response.status_code==200
    rows=inventory_client.get('/api/spools').json()
    assert next(row for row in rows if row['id']==identity)[field]==value


def test_drying_history_retains_multiple_conditions(inventory_client):
    identity=inventory_client.post('/api/spools',json={'filament_id':990}).json()['id']
    for duration,temp,note in [(4,55,'synthetic first'),(6,60,'synthetic second')]:
        response=inventory_client.post(f'/api/spools/{identity}/dry',params={'duration_hours':duration,'temp_c':temp,'notes':note})
        assert response.status_code==200 and response.json()['dried_at']
    history=inventory_client.get(f'/api/spools/{identity}/drying-history').json()
    assert {(x['duration_hours'],x['temp_c'],x['notes']) for x in history}=={(4,55,'synthetic first'),(6,60,'synthetic second')}


def test_advertised_spool_export_path_downloads_csv(inventory_client, pro_license):
    response=inventory_client.get('/api/spools/export')
    assert response.status_code==200
    assert response.headers['content-type'].startswith('text/csv')


def test_spool_csv_contains_advertised_material_brand_and_pa(inventory_client, pro_license):
    import csv,io
    response=inventory_client.get('/api/spools/export')
    assert response.status_code==200
    fields=set(csv.DictReader(io.StringIO(response.text)).fieldnames)
    assert {'Material','Brand','PA Profile'} <= fields


@pytest.mark.parametrize('role,can_write',[('viewer',False),('operator',True),('admin',True)])
def test_role_floor_on_real_inventory_read_and_create(inventory_client,role,can_write):
    inventory_client.app.dependency_overrides[get_current_user]=lambda:{'id':3,'role':role,'group_id':1}
    assert inventory_client.get('/api/spools').status_code==200
    response=inventory_client.post('/api/spools',json={'filament_id':990})
    assert response.status_code==(200 if can_write else 403)


def shelf_spool(client, **fields):
    response = client.post('/api/spools', json={'filament_id': 990, 'color_name': 'Slate', **fields})
    assert response.status_code == 200, response.text
    return response.json()['id']


@pytest.mark.parametrize('change,reason', [
    ("UPDATE spools SET status='archived' WHERE id=:id", 'Only active spools can be marked as sealed.'),
    ("UPDATE spools SET rfid_tag='tag' WHERE id=:id", 'This spool already has an RFID tag.'),
    ("UPDATE spools SET tray_uuid='tray' WHERE id=:id", 'This spool already has a tray identity.'),
    ("UPDATE spools SET location_printer_id=9 WHERE id=:id", 'This spool has a printer location.'),
    ("UPDATE spools SET location_slot=1 WHERE id=:id", 'This spool has a printer location.'),
    ("UPDATE filament_slots SET assigned_spool_id=:id WHERE printer_id=9 AND slot_number=1",
     'This spool is assigned to a filament slot.'),
    ("UPDATE spools SET color_name=NULL WHERE id=:id", 'Color name is required for sealed shelf stock'),
    ("UPDATE spools SET color_name='  ' WHERE id=:id", 'Color name is required for sealed shelf stock'),
    ("INSERT INTO spool_usage(spool_id,weight_used_g) VALUES(:id,5)", 'This spool has recorded filament use.'),
    ("UPDATE spools SET remaining_weight_g=995 WHERE id=:id", 'The remaining weight must match the starting weight.'),
    ("UPDATE spools SET remaining_weight_g=NULL WHERE id=:id", 'The remaining weight must match the starting weight.'),
])
def test_existing_spool_seal_refusals(inventory_client, review_db, change, reason):
    spool_id = shelf_spool(inventory_client)
    review_db.execute(text(change), {'id': spool_id})
    review_db.commit()
    res = inventory_client.post(f'/api/spools/{spool_id}/seal')
    assert (res.status_code, res.json()['detail']) == (409, reason)
    assert inventory_client.get(f'/api/spools/{spool_id}').json()['sealed'] is False
    assert not review_db.execute(text("SELECT id FROM audit_logs WHERE action='inventory.spool_sealed'")).first()


@pytest.mark.parametrize('role,org,expected', [('operator', 2, 404), ('viewer', 1, 403)])
@pytest.mark.parametrize('method', ['post', 'delete'])
def test_seal_routes_protect_stock(inventory_client, review_db, role, org, expected, method):
    spool_id = shelf_spool(inventory_client)
    url = f'/api/spools/{spool_id}/seal'
    sealed = method == 'delete'
    prepare = inventory_client.post if sealed else inventory_client.delete
    assert prepare(url).json() == {'sealed': sealed}
    inventory_client.app.dependency_overrides[get_current_user] = lambda: {'id': 5, 'role': role, 'group_id': org}
    assert getattr(inventory_client, method)(url).status_code == expected
    count = review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action LIKE 'inventory.spool_%'")).scalar()
    assert count == int(sealed)
    from core.models import SystemConfig
    from modules.inventory.stock import seal_key
    assert (review_db.get(SystemConfig, seal_key(spool_id)) is not None) == sealed


def test_seal_retries_audit_only_changes_with_actor(inventory_client, review_db):
    from core.audit_actor import RequestAuditScope, bind_verified_actor
    spool_id = shelf_spool(inventory_client)
    actor = {'id': 3, 'username': 'admin', 'role': 'operator', 'group_id': 1}
    scope = RequestAuditScope(None)
    scope.register(review_db)
    bind_verified_actor(review_db, actor, 'session_jwt')
    inventory_client.app.dependency_overrides[get_current_user] = lambda: actor
    try:
        for method, sealed in [('post', True), ('post', True), ('delete', False), ('delete', False)]:
            response = getattr(inventory_client, method)(f'/api/spools/{spool_id}/seal')
            assert response.status_code == 200, response.text
            assert response.json() == {'sealed': sealed}
            assert inventory_client.get(f'/api/spools/{spool_id}').json()['sealed'] is sealed
        audits = review_db.execute(text("""SELECT action,entity_type,entity_id,actor_user_id FROM audit_logs
            WHERE action LIKE 'inventory.spool_%' ORDER BY id""")).all()
        assert audits == [('inventory.spool_sealed', 'spool', spool_id, 3),
                          ('inventory.spool_unsealed', 'spool', spool_id, 3)]
    finally:
        scope.clear()


def test_spool_list_batches_seal_flags_definitions_and_tags(inventory_client, review_db):
    from sqlalchemy import event
    engine = review_db.get_bind()
    def assert_list(expected):
        queries = []
        def capture(conn, cursor, statement, *args):
            queries.append(statement.lower())
        event.listen(engine, 'before_cursor_execute', capture)
        try:
            response = inventory_client.get('/api/spools')
        finally:
            event.remove(engine, 'before_cursor_execute', capture)
        assert response.status_code == 200, response.text
        assert {row['id']: row['sealed'] for row in response.json()} == expected
        assert len(queries) == (3 if expected else 2)
        assert sum("from spool_tags" in q for q in queries) == int(bool(expected))
        assert sum("from custom_field_definitions" in q for q in queries) == 1

    assert_list({})
    sealed = shelf_spool(inventory_client)
    assert inventory_client.post(f'/api/spools/{sealed}/seal').status_code == 200
    for extra in (0, 6):
        opened = [shelf_spool(inventory_client) for _ in range(extra)]
        assert_list({sealed: True, **dict.fromkeys(opened, False)})


def test_bulk_delete_clears_only_the_deleted_spools_seal(inventory_client, review_db):
    from modules.inventory.rfid_identity import candidate_rows
    from modules.inventory.stock import seal_key
    keep = shelf_spool(inventory_client)
    removed = shelf_spool(inventory_client)
    for spool_id in (keep, removed):
        assert inventory_client.post(f'/api/spools/{spool_id}/seal').status_code == 200
    assert inventory_client.delete(f'/api/spools/{removed}').json()['message'] == 'Spool archived'
    response = inventory_client.post('/api/spools/bulk-update', json={
        'action': 'delete', 'spool_ids': [keep, removed]})
    assert response.json()['affected'] == 1
    keys = review_db.execute(text("SELECT key FROM system_config WHERE key LIKE 'inventory.sealed.%'")).scalars().all()
    assert keys == [seal_key(keep)]
    assert shelf_spool(inventory_client) == removed
    assert {s['id']: s['sealed'] for s in inventory_client.get('/api/spools').json()} == {keep: True, removed: False}
    assert [r[0] for r in candidate_rows(review_db, 1)] == [keep]


def test_new_spool_discards_an_orphan_seal(inventory_client, review_db):
    from modules.inventory.rfid_identity import candidate_rows
    from modules.inventory.stock import seal_key
    next_id = shelf_spool(inventory_client) + 1
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,'true')"), {'key': seal_key(next_id)})
    review_db.commit()
    assert shelf_spool(inventory_client) == next_id
    assert inventory_client.get(f'/api/spools/{next_id}').json()['sealed'] is False
    assert candidate_rows(review_db, 1) == []


@pytest.mark.parametrize('method,suffix,body', [
    ('post', '/use', {'grams': 1}),
    ('post', '/weigh', {'gross_weight_g': 1199}),
    ('patch', '', {'remaining_weight_g': 999}),
])
def test_recorded_use_breaks_the_seal(inventory_client, review_db, method, suffix, body):
    from modules.inventory.stock import seal_key
    spool_id = shelf_spool(inventory_client, initial_weight_g=1000, spool_weight_g=200)
    url = f'/api/spools/{spool_id}'
    assert inventory_client.post(url + '/seal').status_code == 200
    assert inventory_client.post(url + '/weigh', json={'gross_weight_g': 1200}).status_code == 200
    assert inventory_client.get(url).json()['sealed'] is True
    assert getattr(inventory_client, method)(url + suffix, json=body).status_code == 200
    assert review_db.execute(text('SELECT weight_used_g FROM spool_usage WHERE spool_id=:id'), {'id': spool_id}).scalar_one() == 1
    assert review_db.execute(text('SELECT key FROM system_config WHERE key=:key'), {'key': seal_key(spool_id)}).first() is None
    assert inventory_client.get(url).json()['sealed'] is False


def test_spool_list_exposes_organization_write_access_for_seal(inventory_client):
    owned = shelf_spool(inventory_client)
    actors = inventory_client.app.dependency_overrides
    scoped_editor = actors[get_current_user]
    actors[get_current_user] = lambda: {'id': 3, 'role': 'admin', 'group_id': None}
    shared = shelf_spool(inventory_client)
    actors[get_current_user] = scoped_editor
    assert inventory_client.post(f'/api/spools/{shared}/seal').status_code == 403
    assert {s['id']: s['org_write_allowed'] for s in inventory_client.get('/api/spools').json()} == {owned: True, shared: False}


def test_seal_usage_lookup_is_correlated(review_db):
    from modules.inventory.stock import SEAL_FACTS
    plan = review_db.execute(text(f'EXPLAIN QUERY PLAN SELECT {SEAL_FACTS} FROM spools s WHERE s.id=1')).all()
    steps = {node: detail for node, _, _, detail in plan}
    parents = [steps[parent] for _, parent, _, detail in plan if 'spool_usage' in detail]
    assert len(parents) == 1 and parents[0].startswith('CORRELATED SCALAR SUBQUERY')


@pytest.mark.parametrize('change', [
    "UPDATE spools SET status='archived' WHERE id=:id",
    'UPDATE filament_slots SET assigned_spool_id=:id WHERE printer_id=9',
    'INSERT INTO spool_usage(spool_id,weight_used_g) VALUES(:id,1)',
])
def test_ineligible_legacy_flag_is_hidden_in_reads_and_rfid(inventory_client, review_db, change):
    from modules.inventory.rfid_identity import candidate_rows
    spool_id = shelf_spool(inventory_client)
    url = f'/api/spools/{spool_id}'
    assert inventory_client.post(url + '/seal').status_code == 200
    review_db.execute(text(change), {'id': spool_id})
    review_db.commit()
    assert inventory_client.get('/api/spools').json()[0]['sealed'] is False
    assert inventory_client.get(url).json()['sealed'] is False
    assert candidate_rows(review_db, 1) == []
