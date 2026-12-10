"""Planner totals use the same stock identities, queue states and order bindings as their owners."""
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from core.farm_time import set_farm_timezone
from core.rbac_routes import ACTION_FALLBACKS, ACTION_ROUTES, PAGE_ROUTES, ROLE_ROUTES
from modules.inventory.demand import demand_plan
from modules.inventory.routes.stock import ReorderPolicy, filament_demand, reorder_rollup, set_reorder_policy
from modules.models_library import plate_cache
from tests.test_contracts.test_controlled_request_fast_path import statements
from tests.test_contracts.test_inventory_reliability import stock_client, token_client
from tests.test_contracts.test_order_owed import bom_client, order, owed, production_order, queue_shown, schedule
from tests.test_contracts.test_spool_slot_prevention import graph, review_db, USER


def file_sources(db, *sources):
    db.execute(text("UPDATE print_files SET filaments_json=:f WHERE id=11"), {'f': json.dumps(sources)})


@pytest.fixture
def stock(graph):
    graph.execute(text("UPDATE jobs SET status='completed' WHERE id=13"))
    graph.execute(text("UPDATE spools SET status='active', color_name='Black', color_hex='000000', remaining_weight_g=1000"))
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


NOW = datetime(2026, 12, 5, 2, tzinfo=timezone.utc)


@pytest.fixture
def forecast_clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return NOW.astimezone(tz)
    monkeypatch.setattr('modules.inventory.demand.datetime', Clock)


def usage(db, days, grams, spool=199):
    db.execute(text("INSERT INTO spool_usage(spool_id,weight_used_g,used_at) VALUES(:id,:g,:at)"),
               dict(id=spool, g=grams, at=(NOW - timedelta(days=days)).replace(tzinfo=None)))


@pytest.mark.parametrize('age,window,daily,days_left', [
    (30, 30, 10, 60), (10, 10, 30, 20), (7, 7, 300 / 7, 14), (7.5, 7, 40, 15), (3, 3, None, None), (None, 0, None, None),
])
def test_run_out_windows_and_farm_date(stock, forecast_clock, age, window, daily, days_left):
    set_farm_timezone(stock, 'America/New_York')
    job(stock, 20, quantity=2)
    if age is not None:
        usage(stock, age, 300)
    usage(stock, 90, -10)
    usage(stock, 30, 0)
    usage(stock, 1, -25)
    usage(stock, -1, 600)
    result = plan(stock)
    row, = result['rows']
    assert row['after_g'] == 600
    assert result['rate_window_days'] == row['rate_days'] == window
    assert row['used_30d_g'] == (300 if age is not None else 0)
    assert row['days_left'] == days_left
    if daily is None:
        assert row['daily_use_g'] is row['run_out_on'] is None
        assert row['rate_basis'] == 'not_enough_history' and len(result['notes']) == 1
    else:
        assert float(row['daily_use_g']) == pytest.approx(daily)
        assert row['rate_basis'] == f'last_{window}_days'
        assert row['run_out_on'] == date(2026, 12, 4) + timedelta(days=days_left)
        assert result['notes'][-1] == f'Run-out dates use the filament recorded as used in the last {window} days.'


def test_history_and_roll_sizes_follow_reorder_org_scope(stock, forecast_clock, monkeypatch):
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda key: False))
    stock.execute(text("""INSERT INTO spools(id,filament_id,color_name,status,org_id,initial_weight_g)
        VALUES(200,199,'BLACK','archived',1,750),(201,199,'black','empty',NULL,750),
              (202,199,'Black','archived',2,2000),(203,199,'Black','archived',2,2000)"""))
    usage(stock, 10, 80, 200)
    usage(stock, 2, 20, 201)
    usage(stock, 45, 300, 202)
    usage(stock, 1, 500, 203)
    def read(actor, org=None):
        row, = filament_demand(org, actor, stock)['rows']
        assert row['stock_g'] == 1000
        return row['used_30d_g'], row['rate_days'], row['daily_use_g'], row['roll_g']
    admin = dict(role='admin', group_id=None)
    assert read(dict(role='viewer', group_id=1), 2) == read(admin, 1) == (100, 10, 10, 750)
    assert read(admin) == (600, 30, 20, 2000)


@pytest.mark.parametrize('size,after,expected', [(1000, 400, 1), (1000, -250, 2), (1000, 1000, 0),
                                                  (750, -501, 3), (750, 0, 2)])
def test_rolls_to_buy_independent_of_usage(stock, forecast_clock, size, after, expected):
    stock.execute(text('UPDATE spools SET initial_weight_g=:size'), dict(size=size))
    file_sources(stock, dict(type='PLA', color='Black', used_grams=1000 - after))
    if after < 1000:
        job(stock, 20)
    row, = plan(stock)['rows']
    assert (row['after_g'], row['roll_g'], row['buy_rolls']) == (after, size, expected)
    assert row['daily_use_g'] is None
    usage(stock, 10, 100)
    row, = plan(stock)['rows']
    assert row['buy_rolls'] == expected
    if after <= 0:
        assert row['days_left'] == 0 and row['run_out_on'] is not None


def test_demand_only_roll_and_zero_recent_use(stock, forecast_clock):
    usage(stock, 31, 300)
    file_sources(stock, dict(type='PETG', color='Red', used_grams=50))
    job(stock, 20)
    absent, black = plan(stock)['rows']
    assert (absent['stock_g'], absent['roll_g'], absent['buy_rolls']) == (0, 1000, 2)
    assert black['used_30d_g'] == black['daily_use_g'] == 0
    assert black['days_left'] is black['run_out_on'] is None


def test_forecast_wire_numbers_fractional_days_and_legacy_timestamp(stock_client, review_db, forecast_clock):
    client, issue = stock_client
    set_farm_timezone(review_db, 'America/New_York')
    review_db.execute(text("""INSERT INTO spools(id,filament_id,status,org_id,remaining_weight_g)
        VALUES(199,199,'active',1,20.5)"""))
    # The same UTC instant as the start of the 30-day window, stored with an offset.
    review_db.execute(text("""INSERT INTO spool_usage(spool_id,weight_used_g,used_at)
        VALUES(199,300,'2026-11-04T21:00:00-05:00')"""))
    review_db.commit()
    response = client.get('/spools/demand', headers=issue(['read:spools']))
    assert response.status_code == 200
    assert response.json()['farm_timezone'] == 'America/New_York'
    row, = response.json()['rows']
    assert (row['used_30d_g'], row['daily_use_g'], row['days_left'], row['run_out_on']) == (300, 10, 2, '2026-12-06')
    assert (row['roll_g'], row['buy_rolls']) == (1000, 1)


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


@pytest.mark.parametrize('tail_start', [None, '2026-12-07 12:00:00'])
def test_equal_or_unscheduled_starts_keep_queue_order_after_earlier_job(stock, tail_start):
    job(stock, 20, 'scheduled', priority=5)
    job(stock, 21, quantity=4, priority=1)
    job(stock, 22, priority=4)
    job(stock, 23, priority=4)
    stock.execute(text("UPDATE jobs SET queue_position=1 WHERE id=23"))
    stock.execute(text("UPDATE jobs SET scheduled_start=:start WHERE id IN (21,22,23)"), {'start': tail_start})
    stock.execute(text("UPDATE jobs SET scheduled_start='2026-12-06 12:00:00' WHERE id=20"))
    row, = plan(stock)['rows']
    # Print 20 and high-priority Print 21 exactly fit. The positioned job is next.
    assert row['first_short_job'] == dict(job_id=23, name='Print 23', scheduled_start=tail_start)
    assert row['queued_g'] == 1400 and row['shortfall_g'] == 400 and row['after_g'] == -400


def test_running_job_reserves_stock_before_a_scheduled_job(stock):
    job(stock, 20, 'printing', quantity=3, priority=4)
    job(stock, 21, 'scheduled', quantity=3, priority=1)
    start = '2027-01-06 12:00:00'
    stock.execute(text('UPDATE jobs SET scheduled_start=:start WHERE id=21'), {'start': start})
    row, = plan(stock)['rows']
    assert row['first_short_job'] == dict(job_id=21, name='Print 21', scheduled_start=start)
    assert (row['stock_g'], row['queued_g'], row['after_g'], row['shortfall_g']) == (1000, 1200, -200, 200)


def test_running_jobs_keep_queue_order_and_omit_their_planned_start(stock):
    job(stock, 20, 'paused', quantity=3, priority=4)
    job(stock, 21, 'printing', quantity=3, priority=1)
    stock.execute(text("UPDATE jobs SET scheduled_start='2026-12-05 12:00:00' WHERE id=20"))
    row, = plan(stock)['rows']
    assert row['first_short_job'] == dict(job_id=20, name='Print 20', scheduled_start=None)
    assert (row['stock_g'], row['queued_g'], row['after_g'], row['shortfall_g']) == (1000, 1200, -200, 200)


def test_sooner_low_priority_job_crosses_first(stock):
    job(stock, 20, 'scheduled', quantity=6, priority=1)
    job(stock, 21, 'scheduled', quantity=6, priority=4)
    stock.execute(text("UPDATE jobs SET scheduled_start='2026-12-06 12:00:00' WHERE id=20"))
    stock.execute(text("UPDATE jobs SET scheduled_start='2026-12-06T13:00:00+02:00' WHERE id=21"))
    row, = plan(stock)['rows']
    assert row['first_short_job']['job_id'] == 21
    assert row['queued_g'] == 2400 and row['shortfall_g'] == 1400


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


def test_hex_policy_uses_unique_spool_backed_color(stock):
    set_reorder_policy(ReorderPolicy(material='PLA', color='#000000', threshold_g=75), USER, stock)
    job(stock, 20)
    rows = {r['color']: r for r in plan(stock)['rows']}
    assert (rows['BLACK']['queued_g'], rows['BLACK']['after_g']) == (200, 800)
    assert rows['000000']['demand_g'] == 0 and not rows['000000']['short']

    stock.execute(text("""INSERT INTO spools(id,filament_id,color_name,color_hex,status,org_id)
        VALUES(201,199,'Onyx','#000000','active',1)"""))
    result = plan(stock)
    assert result['unknown'] == [dict(kind='job', id=20, name='Print 20',
                                      reason='Filament material or color is unknown or ambiguous')]
    assert all(r['demand_g'] == 0 for r in result['rows'])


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


@pytest.mark.parametrize('role,group_id,colors', [
    ('viewer', 1, {'BLACK', 'SHARED'}),
    ('viewer', None, {'SHARED'}),
    ('admin', None, {'BLACK', 'SHARED', 'FOREIGN'}),
])
def test_omitted_org_matches_reorder_stock(stock, monkeypatch, role, group_id, colors):
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda key: False))
    stock.execute(text("""INSERT INTO spools(id,filament_id,color_name,status,org_id,remaining_weight_g)
        VALUES(201,199,'Shared','active',NULL,50),(202,199,'Foreign','active',2,75)"""))
    actor = dict(role=role, group_id=group_id)
    reorder = reorder_rollup(current_user=actor, db=stock)
    demand = filament_demand(current_user=actor, db=stock)['rows']
    assert {r['color'] for r in reorder} == colors
    assert {(r['material'], r['color'], r['stock_g']) for r in demand} == {
        (r['material'], r['color'], r['total_g']) for r in reorder}


def test_demand_uses_reorder_permission_registration():
    def registration(path):
        route = ('GET', '/api/spools/' + path)
        return (ROLE_ROUTES.get(route), ACTION_FALLBACKS.get(route),
                [key for key, routes in ACTION_ROUTES.items() if route in routes],
                [key for key, routes in PAGE_ROUTES.items() if route in routes])
    assert registration('demand') == registration('reorder')


def test_bounded_read_only_statements_for_200_jobs(stock, monkeypatch, forecast_clock):
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda key: True))
    job(stock, 20)
    usage(stock, 30, 300)
    with statements(stock) as one:
        filament_demand(None, USER, stock)
    for jid in range(21, 220):
        job(stock, jid)
        stock.execute(text("INSERT INTO spools(id,filament_id,status,org_id) VALUES(:id,199,'archived',1)"),
                      dict(id=jid + 300))
        usage(stock, 1, 10, jid + 300)
    with statements(stock) as many:
        result = filament_demand(None, USER, stock)
    assert len(many) == len(one) <= 12  # Original route budget of 9, plus usage, roll sizes and farm zone.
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


def test_foreign_model_job_shows_only_the_jobs_list_name(order, review_db):
    client, actor, oid = order
    jid, *_ = schedule(order, review_db)
    review_db.execute(text("""UPDATE jobs SET model_id=102, print_file_id=NULL, item_name='Custom bracket'
        WHERE id=:id"""), {'id': jid})
    review_db.execute(text("""INSERT INTO print_files(id,filename,original_filename,project_name,model_id)
        VALUES(70,'variant.3mf','Other plate.3mf','Custom bracket',102)"""))
    review_db.commit()
    response = client.get('/jobs', params={'q': f'#{jid}'})
    assert response.status_code == 200
    listed, = response.json()
    assert listed['item_name'] == listed['display_name'] == 'Custom bracket'
    unknown, = [u for u in demand_plan(review_db, actor, 1, False)['unknown'] if u['id'] == jid]
    assert unknown['name'] == listed['display_name']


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


@pytest.mark.parametrize('change,reason', [
    ("UPDATE order_items SET quantity=11 WHERE product_id=101", "The order items have changed since scheduling."),
    ("INSERT INTO order_items(order_id,product_id,quantity,unit_price) "
     "SELECT order_id,product_id,1,20 FROM order_items WHERE product_id=101",
     "The order items have changed since scheduling."),
    ("UPDATE products SET org_id=2 WHERE id=101", "An ordered product is missing or you cannot view it."),
    ("UPDATE models SET org_id=2 WHERE id=103", "A required model is missing or you cannot view it."),
    ("UPDATE models SET quantity_per_bed=0 WHERE id=103", "Set the model's pieces per plate to a positive number."),
])
def test_invalid_order_has_one_reason_and_no_grams(order, review_db, change, reason):
    client, actor, oid = order
    assert client.post('/products/101/components', json={'model_id': 103, 'quantity_needed': 1}).status_code == 200
    assert client.post(f'/orders/{oid}/schedule').status_code == 200
    review_db.execute(text("UPDATE jobs SET status='failed' WHERE order_item_id IS NOT NULL"))
    review_db.execute(text("UPDATE models SET color_requirements=:r WHERE id=101"),
                      {'r': json.dumps({'slot1': {'color': 'Blue', 'grams': 80}})})
    review_db.execute(text(change))
    review_db.commit()
    assert owed(client, oid)['reason'] == reason
    result = demand_plan(review_db, actor, 1, True)
    assert [u for u in result['unknown'] if u['kind'] != 'job'] == [
        dict(kind='order', id=oid, name='Order #Synthetic production', reason=reason)]
    assert all(r['owed_g'] == 0 for r in result['rows'])


def test_request_session_reads_before_and_after_queueing(order, review_db, monkeypatch):
    client, actor, oid = order
    review_db.execute(text("UPDATE models SET color_requirements=:r WHERE id=101"),
                      {'r': json.dumps({'slot1': {'color': 'Blue', 'grams': 80}})})
    review_db.commit()
    schedule(order, review_db)
    review_db.execute(text("UPDATE jobs SET status='failed' WHERE order_item_id IS NOT NULL"))
    review_db.commit()
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda key: True))
    with statements(review_db) as queries:
        before, = filament_demand(None, actor, review_db)['rows']
    assert all(q.lstrip().upper().startswith('SELECT') for q in queries)
    assert queue_shown(client, oid)['jobs_created'] == 3
    after, = filament_demand(None, actor, review_db)['rows']
    assert (before['queued_g'], before['owed_g']) == (0, 240)
    assert (after['queued_g'], after['owed_g']) == (240, 0)
    assert before['demand_g'] == after['demand_g'] == 240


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
