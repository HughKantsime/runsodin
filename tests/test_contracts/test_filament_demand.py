"""Planner totals use the same stock identities, queue states and order bindings as their owners."""
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text

from modules.inventory.demand import demand_plan
from modules.inventory.routes.stock import filament_demand, reorder_rollup
from modules.models_library import plate_cache
from tests.test_contracts.test_controlled_request_fast_path import statements
from tests.test_contracts.test_inventory_reliability import stock_client, token_client
from tests.test_contracts.test_order_owed import bom_client, order, production_order, queue_shown, schedule
from tests.test_contracts.test_spool_slot_prevention import graph, review_db, USER


def file_sources(db, *sources):
    db.execute(text("UPDATE print_files SET filaments_json=:f WHERE id=11"), {'f': json.dumps(sources)})


@pytest.fixture
def stock(graph):
    graph.execute(text("UPDATE jobs SET status='completed' WHERE id=13"))
    graph.execute(text("UPDATE spools SET status='active', color_name='Black', color_hex='#000000', remaining_weight_g=1000"))
    file_sources(graph, dict(type='PLA', color='#000000', used_grams=200))
    graph.commit()
    return graph


def job(db, jid, status='pending', quantity=1, org=1, priority=3, held=False, plate=0):
    db.execute(text("""INSERT INTO jobs(id,item_name,model_id,status,quantity,charged_to_org_id,
        priority,hold,plate_index,quantity_on_bed) VALUES(:id,:name,12,:status,:quantity,:org,
        :priority,:held,:plate,19)"""),
        dict(id=jid, name=f'Print {jid}', status=status, quantity=quantity, org=org,
             priority=priority, held=held, plate=plate))


def plan(db):
    return demand_plan(db, USER, 1, True)


def test_shared_stock_repeats_held_printing_and_terminal_states(stock):
    for jid, state in enumerate(('completed', 'failed', 'cancelled', 'rejected'), 50):
        job(stock, jid, state)
    job(stock, 20, quantity=2, held=True)
    job(stock, 21, 'printing')
    result = plan(stock)
    row, = result['rows']
    assert row['queued_jobs'] == 2 and row['queued_g'] == 600 and row['after_g'] == 400
    assert not row['short'] and row['below_threshold_after'] and row['first_short_job'] is None
    assert result['notes'] == ['Prints already in progress count in full.']


def test_first_crossing_uses_priority_and_position_and_strict_stock_boundary(stock):
    job(stock, 20, 'scheduled', priority=4)
    job(stock, 21, quantity=4, priority=1)
    job(stock, 22, 'paused', priority=4)
    stock.execute(text("UPDATE jobs SET queue_position=1 WHERE id=22"))
    stock.execute(text("UPDATE jobs SET scheduled_start='2026-12-06 12:00:00' WHERE id=20"))
    row, = plan(stock)['rows']
    assert row['first_short_job'] == dict(job_id=20, name='Print 20', scheduled_start='2026-12-06 12:00:00')
    assert row['short'] and row['shortfall_g'] == 200 and row['after_g'] == -200


def test_source_colors_share_exact_reorder_identity_or_get_zero_stock(stock):
    file_sources(stock, dict(type='PLA', color='black', used_grams=30),
                 dict(type='PLA', color='#000000FF', used_grams=10),
                 dict(type='PETG', color='#000001', used_grams=4))
    job(stock, 20)
    absent, black = plan(stock)['rows']
    assert (absent['material'], absent['color'], absent['stock_g'], absent['shortfall_g']) == ('PETG','000001',0,4)
    reorder, = reorder_rollup(None, USER, stock)
    assert (black['material'], black['color'], black['stock_g']) == (reorder['material'], reorder['color'], reorder['total_g'])
    assert black['queued_jobs'] == 1 and black['queued_g'] == 40


def test_later_plate_only_uses_its_cached_sources(stock, tmp_path, monkeypatch):
    monkeypatch.setenv('PLATE_CACHE_ROOT', str(tmp_path / 'plates'))
    digest = 'a' * 64
    stock.execute(text("UPDATE print_files SET file_hash=:hash WHERE id=11"), {'hash': digest})
    plate_cache.store(digest, dict(slicer=None, plates=[
        dict(index=2, thumbnail=None, print_time_seconds=None, weight_grams=73, layer_height=None,
             warnings=None, filaments=[dict(type='PLA', slot=1, color='#000000', grams=73)])]))
    job(stock, 20, plate=1)
    job(stock, 21, plate=2)
    result = plan(stock)
    assert result['rows'][0]['queued_g'] == 73
    assert result['unknown'] == [dict(kind='job', id=21, name='Print 21', reason='No filament estimate for this plate')]


def test_unknown_sources_and_repeats_never_assume_a_default(stock):
    file_sources(stock, dict(type='Unknown', color='Black', used_grams=40),
                 dict(type='PLA', color='#FFFFFF', color_stated=False, used_grams=22))
    job(stock, 20)
    job(stock, 21, quantity=None)
    result = plan(stock)
    assert result['rows'][0]['demand_g'] == 0
    assert [x['id'] for x in result['unknown']] == [20, 21]
    assert 'color' in result['unknown'][0]['reason'] and 'quantity' in result['unknown'][1]['reason']


def test_owed_pieces_move_into_jobs_without_changing_demand(order, review_db):
    client, actor, oid = order
    review_db.execute(text("UPDATE models SET color_requirements=:r WHERE id=101"),
                      {'r': json.dumps({'slot1': {'color': 'Blue', 'grams': 80}})})
    review_db.commit()
    queue = schedule(order, review_db)
    review_db.execute(text('DELETE FROM jobs WHERE order_item_id IS NOT NULL'))
    review_db.commit()
    def row():
        return next(r for r in demand_plan(review_db, actor, 1, True)['rows'] if r['color'] == 'BLUE')
    assert len(queue) == 3
    assert (row()['owed_g'], row()['owed_plates'], row()['queued_g']) == (240, 3, 0)
    assert queue_shown(client, oid)['jobs_created'] == 3
    after = row()
    assert (after['owed_g'], after['queued_g'], after['demand_g']) == (0, 240, 240)


def test_http_scoping_matches_reorder_and_order_access(stock_client, review_db, monkeypatch):
    client, issue = stock_client
    enabled = True
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda key: enabled))
    review_db.execute(text("UPDATE users SET role='viewer' WHERE id=3"))
    review_db.execute(text("INSERT INTO spools(id,filament_id,status,org_id,remaining_weight_g) VALUES(199,199,'active',2,98765)"))
    job(review_db, 20, org=2)
    review_db.commit()
    headers = issue(['read'])
    def fetch(headers):
        response = client.get('/spools/demand?org_id=2', headers=headers)
        assert response.status_code == 200
        return response.json()
    result = fetch(headers)
    assert result['rows'] == client.get('/spools/reorder?org_id=2', headers=headers).json() == []
    assert 20 not in [u['id'] for u in result['unknown']]
    assert result['includes_orders'] and not fetch(issue(['read:spools']))['includes_orders']
    file_sources(review_db, dict(type='PLA', color='Black', used_grams=12.5))
    job(review_db, 21)
    review_db.commit()
    wire_row, = fetch(headers)['rows']
    assert wire_row['queued_g'] == 12.5 and wire_row['stock_g'] == 0 and wire_row['after_g'] == -12.5
    enabled = False
    assert not fetch(headers)['includes_orders']
    for route in ('demand', 'reorder'):
        assert client.get('/spools/' + route, headers=issue(['write'])).status_code == 403


def test_bounded_read_only_statements_for_200_jobs(stock, monkeypatch):
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda key: True))
    job(stock, 20)
    with statements(stock) as one:
        filament_demand(None, USER, stock)
    for jid in range(21, 220):
        job(stock, jid)
    with statements(stock) as many:
        result = filament_demand(None, USER, stock)
    assert len(many) == len(one) <= 9
    assert all(q.lstrip().upper().startswith('SELECT') for q in many)
    assert result['rows'][0]['queued_jobs'] == 200


def test_explicit_job_file_wins_over_newest_variant_and_missing_binding_is_unknown(stock):
    file_sources(stock, dict(type='PLA', color='Black', used_grams=35))
    stock.execute(text("""INSERT INTO print_files(id,filename,model_id,org_id,filaments_json)
        VALUES(22,'variant.3mf',12,1,:sources)"""),
        {'sources': json.dumps([dict(type='PLA', color='Black', used_grams=113)])})
    job(stock, 20)
    job(stock, 21)
    job(stock, 22)
    stock.execute(text('UPDATE jobs SET print_file_id=22 WHERE id=21'))
    stock.execute(text("INSERT INTO models(id,name) VALUES(90,'Different model')"))
    stock.execute(text('UPDATE jobs SET model_id=90, print_file_id=11 WHERE id=22'))
    result = plan(stock)
    assert result['rows'][0]['queued_g'] == 35 + 113
    assert result['unknown'] == [dict(kind='job', id=22, name='Print 22', reason='No filament estimate for this file')]


def test_controlled_and_archived_jobs_are_excluded(stock):
    job(stock, 20)
    stock.execute(text("UPDATE jobs SET status='scheduled',quantity=1 WHERE id=13"))
    stock.execute(text("UPDATE education_submissions SET archived_at=CURRENT_TIMESTAMP WHERE job_id=13"))
    stock.execute(text("INSERT INTO controlled_audiences(id,name) VALUES(80,'Restricted')"))
    stock.execute(text("""INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at)
        VALUES(20,'Restricted',80,'Lab',7,'Fixture','2026-01-01')"""))
    result = plan(stock)
    assert result['rows'][0]['queued_jobs'] == 0 and result['unknown'] == []


def test_order_unknown_access_and_stale_requirements(order, review_db, monkeypatch):
    _, actor, oid = order
    schedule(order, review_db)
    review_db.execute(text("UPDATE jobs SET status='failed' WHERE order_item_id IS NOT NULL"))
    review_db.commit()
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda key: True))
    # The order API presents older NULL statuses as pending.
    review_db.execute(text("UPDATE orders SET status=NULL WHERE id=:id"), {'id': oid})
    actor.update(role='viewer', _auth_kind='user_api_token', _token_scopes=['read'])
    def read():
        return filament_demand(None, actor, review_db)
    assert any(u['kind'] == 'order_component' and 'Own model' in u['name'] for u in read()['unknown'])
    actor['_token_scopes'] = ['read:spools']
    limited = read()
    assert not limited['includes_orders'] and not any(u['kind'] == 'order_component' for u in limited['unknown'])
    actor['_token_scopes'] = ['read']
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda key: False))
    assert not any(u['kind'] == 'order_component' for u in read()['unknown'])
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda key: True))
    review_db.execute(text('UPDATE order_items SET quantity=11 WHERE order_id=:id'), {'id': oid})
    assert not any(u['kind'] == 'order_component' for u in read()['unknown'])


def test_read_snapshot_keeps_owed_plates_when_queueing_during_the_read(order, review_db, monkeypatch):
    client, actor, oid = order
    review_db.execute(text('PRAGMA journal_mode=WAL'))
    review_db.execute(text("UPDATE models SET color_requirements=:r WHERE id=101"),
                      {'r': json.dumps({'slot1': {'color': 'Blue', 'grams': 80}})})
    review_db.commit()
    schedule(order, review_db)
    review_db.execute(text("UPDATE jobs SET status='failed' WHERE order_item_id IS NOT NULL"))
    review_db.commit()
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda key: True))
    queued = []

    def queue_between_reads(conn, cursor, statement, *args):
        if 'FROM orders o JOIN order_items i' in statement and not queued:
            queued.append(queue_shown(client, oid)['jobs_created'])

    engine = review_db.get_bind()
    event.listen(engine, 'before_cursor_execute', queue_between_reads)
    try:
        during = filament_demand(None, actor, review_db)
    finally:
        event.remove(engine, 'before_cursor_execute', queue_between_reads)
        review_db.rollback()
    assert queued == [3]
    row, = during['rows']
    assert (row['queued_g'], row['owed_g']) == (0, 240)
    after, = filament_demand(None, actor, review_db)['rows']
    assert (after['queued_g'], after['owed_g']) == (240, 0)


def test_model_color_requirements_keep_their_own_material_and_job_fallback(stock):
    requirements = {'a': dict(filament_type='PETG', color='Black', grams=60),
                    'b': dict(color='Black', grams=40)}
    stock.execute(text("UPDATE models SET color_requirements=:r,default_filament_type='PLA' WHERE id=12"),
                  {'r': json.dumps(requirements)})
    file_sources(stock)
    job(stock, 20)
    stock.execute(text("UPDATE jobs SET filament_type='ASA' WHERE id=20"))
    result = plan(stock)
    assert {r['material']: r['queued_g'] for r in result['rows']} == {'PETG': 60, 'ASA': 40, 'PLA': 0}
    assert result['unknown'] == []
