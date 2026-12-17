"""Attended visit advice against the same SQLite queue as Start next."""
from datetime import datetime, timedelta, timezone
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event, text

from core.db import get_db
from core.dependencies import get_current_user
from core.license_info import LicenseInfo
from modules.printers.routes_visit import build_visit, router
from tests.test_contracts.test_completion_summary import queue, review_db  # noqa: F401


NOW = datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
VIEWER = {'id': 1, 'role': 'viewer', 'group_id': None}


def hours(db, *starts):
    visits = [{'start': (NOW + timedelta(minutes=m)).isoformat(),
               'end': (NOW + timedelta(minutes=m + 60)).isoformat()} for m in starts]
    db.execute(text("INSERT INTO system_config(key,value) VALUES('attended_hours',:cfg)"),
               {'cfg': json.dumps(dict(enabled=True, visits=visits, bed_clear_minutes=8))})
    db.commit()


def test_no_default_visit_or_visit_beyond_horizon(review_db):
    off = build_visit(review_db, VIEWER, NOW)
    assert off['visit'] is None and 'off' in off['reason']
    hours(review_db, 14 * 24 * 60)
    empty = build_visit(review_db, VIEWER, NOW)
    assert empty['visit'] is None and '14 days' in empty['reason']
    assert not empty['printers'] and not empty['bring']


@pytest.mark.parametrize('offset,active', [(-20, True), (60, False)])
def test_window_next_job_and_earliest_finish(queue, review_db, offset, active):
    hours(review_db, offset, 180)
    queue.last_seen = NOW
    review_db.execute(text("UPDATE jobs SET not_before='2026-12-15 12:00:00' WHERE id=202"))
    review_db.commit()
    visit = build_visit(review_db, VIEWER, NOW)
    start = NOW + timedelta(minutes=offset)
    assert visit['visit'] == dict(start=start, end=start + timedelta(hours=1), active=active)
    assert visit['following_visit_start'] == NOW + timedelta(hours=3)
    job = visit['printers'][0]['next_job']
    assert job['id'] == 203 and job['duration_hours'] == 1
    assert job['ends_at'] == max(NOW, start) + timedelta(hours=1)
    assert job['ends_before_following_visit'] is True


def test_states_clear_first_finish_order_and_name_ties(queue, review_db):
    db = review_db
    hours(db, 60, 150)
    for pid, name in enumerate(['Z plate', 'B early', 'A later', 'C during', 'D late', 'E held',
                                'F unknown', 'G tie', 'H start', 'I end', 'J idle'], 301):
        db.execute(text("INSERT INTO printers(id,name,api_type,is_active) VALUES(:id,:name,'moonraker',TRUE)"),
                   {'id': pid, 'name': name})
    db.execute(text("UPDATE printers SET gcode_state='IDLE',last_seen=:now WHERE id<>204"), {'now': NOW})
    db.execute(text("UPDATE printers SET bed_clear_minutes=2 WHERE id=304"))
    db.execute(text("UPDATE jobs SET printer_id=304 WHERE id=203"))
    db.execute(text("INSERT INTO print_jobs(printer_id,filename,status,started_at,ended_at) "
                    "VALUES(301,'part.gcode','completed','2026-12-14 09:00:00','2026-12-14 09:50:00')"))
    db.execute(text("INSERT INTO system_config(key,value) VALUES('printer.maintenance.306',:hold)"),
               {'hold': json.dumps({'state': 'hold', 'note': 'Service'})})
    for pid, minutes in [(302, 10), (303, 20), (304, 72), (305, 130), (307, None),
                         (308, 10), (309, 60), (310, 120)]:
        db.execute(text("UPDATE printers SET gcode_state='PRINTING' WHERE id=:id"), {'id': pid})
        db.execute(text("INSERT INTO jobs(id,item_name,printer_id,status) VALUES(:id,'Printing',:id,'printing')"),
                   {'id': pid})
        db.execute(text("INSERT INTO print_jobs(printer_id,scheduled_job_id,status,filename,started_at,remaining_minutes) "
                        "VALUES(:id,:id,'running','part.gcode','2026-12-14 09:00:00',:minutes)"), {'id': pid, 'minutes': minutes})
    db.commit()
    rows = build_visit(db, VIEWER, NOW)['printers']
    assert [(row['printer']['id'], row['state']) for row in rows] == [
        (301, 'ready_now'), (302, 'finishes_before_visit'), (308, 'finishes_before_visit'),
        (303, 'finishes_before_visit'), (309, 'finishes_during_visit'), (304, 'finishes_during_visit'),
        (201, 'ready_now'), (305, 'still_printing'), (306, 'on_hold'), (307, 'still_printing'),
        (310, 'still_printing'), (311, 'ready_now'), (204, 'offline')]
    assert rows[0]['clear_plate']['needed'] and rows[0]['clear_plate']['last_print_ended_at']
    assert rows[5]['next_job']['ends_at'] == NOW + timedelta(minutes=134)
    assert rows[8]['next_job'] is None and 'hold' in rows[8]['reason']
    assert rows[9]['finishes_at'] is None


@pytest.mark.parametrize('minutes,state', [(20, 'finishes_before_visit'), (75, 'finishes_during_visit'),
                                          (-1, 'still_printing'), (None, 'still_printing')])
def test_print_started_at_printer_uses_live_remaining_time(queue, review_db, minutes, state):
    hours(review_db, 60, 150)
    queue.last_seen = NOW
    queue.gcode_state = 'PRINTING'
    review_db.execute(text("INSERT INTO print_jobs(printer_id,status,filename,started_at,remaining_minutes) "
                           "VALUES(201,'running','local.gcode','2026-12-14 09:00:00',:minutes)"), {'minutes': minutes})
    review_db.commit()
    row = next(r for r in build_visit(review_db, VIEWER, NOW)['printers'] if r['printer']['id'] == queue.id)
    assert row['state'] == state
    if state == 'still_printing':
        assert row['finishes_at'] is None and row['next_job']['ends_at'] is None
    else:
        assert row['finishes_at'] == NOW + timedelta(minutes=minutes)
        assert row['next_job']['ends_at'] == NOW + timedelta(minutes=max(60, minutes) + 8 + 60)
    assert not row['load'] and row['filament'] == 'verify_needed'


@pytest.mark.parametrize('reading,age,active,state', [
    ('OFFLINE', 0, True, 'offline'),
    ('PRINTING', 90, True, 'offline'),
    ('RUNNING', 0, False, 'offline'),
    ('ERROR', 0, True, 'on_hold'),
    ('ERROR', 90, True, 'offline'),
    ('ATTENTION', 0, True, 'on_hold'),
    ('PAUSED', 0, True, 'still_printing'),
    ('IDLE', 0, True, 'still_printing'),
])
def test_running_record_without_live_printing_does_not_supply_a_finish(queue, review_db, reading, age, active, state):
    hours(review_db, 60)
    queue.gcode_state = reading
    queue.last_seen = NOW - timedelta(seconds=age)
    queue.is_active = active
    review_db.execute(text("INSERT INTO print_jobs(printer_id,status,filename,started_at,remaining_minutes) "
                           "VALUES(201,'running','local.gcode','2026-12-14 09:00:00',20)"))
    review_db.commit()
    row = next(r for r in build_visit(review_db, VIEWER, NOW)['printers'] if r['printer']['id'] == queue.id)
    assert row['state'] == state
    assert row['finishes_at'] is None
    if row['next_job']:
        assert row['next_job']['ends_at'] is None


def test_hidden_running_job_does_not_supply_a_finish(queue, review_db):
    hours(review_db, 60)
    queue.last_seen = NOW
    queue.gcode_state = 'PRINTING'
    review_db.execute(text("UPDATE jobs SET status='printing',charged_to_org_id=99 WHERE id=201"))
    review_db.execute(text("INSERT INTO print_jobs(printer_id,status,filename,started_at,remaining_minutes) "
                           "VALUES(201,'running','older.gcode','2026-12-14 08:00:00',10)"))
    review_db.execute(text("INSERT INTO print_jobs(printer_id,scheduled_job_id,status,filename,started_at,remaining_minutes) "
                           "VALUES(201,201,'running','private.gcode','2026-12-14 09:00:00',20)"))
    review_db.commit()
    visit = build_visit(review_db, dict(VIEWER, group_id=1), NOW)
    row = next(r for r in visit['printers'] if r['printer']['id'] == queue.id)
    assert row['state'] == 'still_printing' and row['finishes_at'] is None


def load_stock(db):
    db.execute(text("UPDATE printers SET api_type='moonraker', is_active=TRUE, last_seen=:now"), {'now': NOW})
    db.execute(text('UPDATE jobs SET printer_id=204 WHERE id=203'))
    for pid in (201, 204):
        db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,color,loaded_at) "
                        "VALUES(:id,1,'PLA','white','2026-12-14 09:00:00')"), {'id': pid})
    db.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(201,'Synthetic','PLA','PLA')"))
    db.execute(text("INSERT INTO spools(filament_id,status,color_name,remaining_weight_g,org_id) "
                    "VALUES(201,'active','Black',320,NULL),(201,'active','Black',500,2)"))
    db.commit()


def test_bring_counts_slots_across_printers_and_limits_stock(queue, review_db):
    hours(review_db, 60)
    load_stock(review_db)
    visit = build_visit(review_db, VIEWER, NOW)
    assert visit['bring'] == [dict(material='PLA', color='black', printers=['Other printer', 'Queue printer'],
                                   slots=2, stock_g=320)]
    assert not visit['unknown']
    scoped = build_visit(review_db, dict(VIEWER, _token_scopes=['read:printers']), NOW)
    assert scoped['bring'][0]['slots'] == 2 and 'stock_g' not in scoped['bring'][0]
    assert 'Queue job' not in str(scoped)
    assert visit['printers'][0]['next_job']['name'] == 'Queue job'


def test_bring_counts_named_and_hex_loads_against_one_visible_stock_group(queue, review_db):
    hours(review_db, 60)
    load_stock(review_db)
    review_db.execute(text("UPDATE spools SET color_hex='#000000' WHERE filament_id=201"))
    review_db.execute(text("UPDATE jobs SET colors_required='#000000' WHERE id=202"))
    review_db.commit()
    visit = build_visit(review_db, VIEWER, NOW)
    assert [row['load'][0]['color'] for row in visit['printers']] == ['black', '#000000']
    assert visit['bring'] == [dict(material='PLA', color='black', printers=['Other printer', 'Queue printer'],
                                   slots=2, stock_g=320)]
    scoped = build_visit(review_db, dict(VIEWER, _token_scopes=['read:printers']), NOW)
    assert len(scoped['bring']) == 2 and all('stock_g' not in item for item in scoped['bring'])


def test_missing_required_color_never_becomes_a_load(queue, review_db):
    hours(review_db, 60)
    load_stock(review_db)
    review_db.execute(text("UPDATE jobs SET colors_required=NULL WHERE model_id=201"))
    review_db.execute(text("UPDATE print_files SET filaments_json=:source WHERE id=201"),
                      {'source': json.dumps([{'type': 'PLA', 'color': None}])})
    review_db.commit()
    visit = build_visit(review_db, VIEWER, NOW)
    assert not visit['bring'] and len(visit['unknown']) == 2
    assert all(not row['load'] for row in visit['printers'])


@pytest.mark.parametrize('running', [True, False])
def test_uncertain_filament_shows_requirements_without_slots(queue, review_db, running, monkeypatch):
    from modules.jobs import completion_summary
    hours(review_db, 60)
    load_stock(review_db)
    if running:
        review_db.execute(text("UPDATE printers SET gcode_state='PRINTING'"))
        review_db.commit()
    else:
        monkeypatch.setattr(completion_summary, 'finished_attempt', lambda *args: None)
    visit = build_visit(review_db, VIEWER, NOW)
    assert not visit['bring']
    assert all(not row['load'] and row['filament'] == 'verify_needed' for row in visit['printers'])
    check = next(item for item in visit['unknown'] if item['printer']['id'] == 201)
    assert check['reason'] == 'Check filament at the printer'
    assert check['required'] == [dict(material='PLA', color='black')]


def test_plate_clear_estimate_uses_farm_default(queue, review_db):
    hours(review_db, 60, 125)
    queue.last_seen = NOW
    review_db.execute(text("INSERT INTO print_jobs(printer_id,filename,status,started_at,ended_at) "
                           "VALUES(201,'part.gcode','completed','2026-12-14 09:00:00','2026-12-14 09:50:00')"))
    review_db.commit()
    row = build_visit(review_db, VIEWER, NOW)['printers'][0]
    assert row['clear_plate']['needed'] and not row['clear_plate']['has_waiting_job']
    assert row['next_job']['ends_at'] == NOW + timedelta(minutes=128)
    assert row['next_job']['ends_before_following_visit'] is False


@pytest.mark.parametrize('printer_only', [False, True])
def test_no_finish_for_pending_job_when_plate_clear_releases_another_job(queue, review_db, printer_only):
    hours(review_db, 60, 150)
    queue.last_seen = NOW
    review_db.execute(text("UPDATE jobs SET status='waiting_plate_clear',item_name='Waiting',duration_hours=2 WHERE id=201"))
    review_db.commit()
    actor = dict(VIEWER, _token_scopes=['read:printers']) if printer_only else VIEWER
    row = build_visit(review_db, actor, NOW)['printers'][0]
    assert row['clear_plate']['needed'] and row['clear_plate']['has_waiting_job']
    assert row['clear_plate']['releases_job'] == (None if printer_only else {'id': 201, 'name': 'Waiting'})
    assert row['next_job']['id'] == 202
    if printer_only:
        assert 'Waiting' not in str(row) and 'Queue job' not in str(row)
    assert row['next_job']['ends_at'] is None and row['next_job']['ends_before_following_visit'] is None


def test_filament_is_not_listed_for_a_job_behind_the_one_the_plate_releases(queue, review_db):
    hours(review_db, 60, 150)
    load_stock(review_db)
    before = build_visit(review_db, VIEWER, NOW)
    assert 'Queue printer' in before['bring'][0]['printers']
    review_db.execute(text("UPDATE jobs SET status='waiting_plate_clear',item_name='Waiting',duration_hours=2 WHERE id=201"))
    review_db.commit()
    visit = build_visit(review_db, VIEWER, NOW)
    row = next(r for r in visit['printers'] if r['printer']['id'] == queue.id)
    assert row['clear_plate']['has_waiting_job'] and row['next_job']['id'] == 202
    assert row['load'] == [] and row['filament'] == 'verify_needed'
    assert row['next_job']['reason'] == 'Starts after the job waiting for the plate.'
    assert not any('Queue printer' in item['printers'] for item in visit['bring'])
    assert queue.id not in {item['printer']['id'] for item in visit['unknown']}


def test_no_projected_start_during_a_fault_or_without_a_live_finish(queue, review_db):
    hours(review_db, 60)
    queue.last_seen = NOW
    queue.gcode_state = 'ERROR'
    review_db.commit()
    row = next(r for r in build_visit(review_db, VIEWER, NOW)['printers'] if r['printer']['id'] == queue.id)
    assert row['state'] == 'on_hold' and row['next_job']['ends_at'] is None
    queue.gcode_state = 'PREPARE'
    review_db.commit()
    row = next(r for r in build_visit(review_db, VIEWER, NOW)['printers'] if r['printer']['id'] == queue.id)
    assert row['state'] == 'still_printing' and row['finishes_at'] is None
    assert row['next_job']['ends_at'] is None and row['next_job']['ends_before_following_visit'] is None


def test_private_printer_and_foreign_job_on_shared_printer_are_hidden(queue, review_db):
    hours(review_db, 60)
    review_db.execute(text("UPDATE printers SET org_id=2,shared=(id=201) WHERE id IN (201,204)"))
    review_db.execute(text("UPDATE jobs SET charged_to_org_id=2,item_name='Private order' WHERE id BETWEEN 201 AND 203"))
    review_db.commit()
    visit = build_visit(review_db, dict(VIEWER, group_id=1), NOW)
    ids = [row['printer']['id'] for row in visit['printers']]
    assert 201 in ids and 204 not in ids and 'Private order' not in str(visit)
    assert all(row['next_job'] is None for row in visit['printers'])


def test_viewer_read_only_tiers_and_scope(queue, review_db, monkeypatch):
    import license_manager
    from modules.printers import routes_visit

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(routes_visit, 'datetime', Clock)
    hours(review_db, 60)
    load_stock(review_db)
    info = LicenseInfo()
    monkeypatch.setattr(license_manager, 'get_license', lambda **kwargs: info)
    actor = dict(VIEWER, _token_scopes=['read:printers', 'read:spools'])
    app = FastAPI()
    app.include_router(router, prefix='/api')
    app.dependency_overrides[get_db] = lambda: review_db
    app.dependency_overrides[get_current_user] = lambda: actor
    client = TestClient(app)
    assert client.get('/api/visits/next').status_code == 403
    info.valid = True
    for info.tier in ('pro', 'education', 'enterprise'):
        assert 'visit_list' in info.effective_features()
    actor['_token_scopes'] = ['read:spools']
    assert client.get('/api/visits/next').status_code == 403
    actor['_token_scopes'].append('read:printers')
    writes = []

    @event.listens_for(review_db.get_bind(), 'before_cursor_execute')
    def watch(conn, cursor, statement, params, context, many):
        if statement.strip().split()[0].upper() not in ('SELECT', 'WITH', 'PRAGMA'):
            writes.append(statement)

    result = client.get('/api/visits/next')
    assert result.status_code == 200 and result.json()['bring'][0]['stock_g'] == 320
    assert not writes and not review_db.dirty and not review_db.new
