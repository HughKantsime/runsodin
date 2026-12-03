"""Manual starts through HTTP and observed physical ends on an isolated SQLite farm."""
import json

import pytest
from sqlalchemy import text

from tests.test_contracts.test_cert_D_job_state_machine import monitor_boundary
from tests.test_contracts.test_cert_D_jobs_lifecycle_idempotency import (
    lifecycle_client, owned_completion_background, _spool,
)
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_order_production_behavior import production_order, snapshot
from tests.test_contracts.test_product_bom_integrity import bom_client


@pytest.fixture
def manual(lifecycle_client):
    from core.app_errors import register_error_handlers
    client, db = lifecycle_client
    register_error_handlers(client.app)
    client.app.middleware_stack = client.app.build_middleware_stack()
    db.execute(text("UPDATE jobs SET status='pending',printer_id=NULL,submitted_by=3,target_type='specific',"
                    "target_filter='10',ams_mapping=NULL WHERE id=111"))
    db.execute(text("UPDATE printers SET api_type='elegoo_cc2',slot_count=1 WHERE id=9"))
    db.commit()
    return client, db


def start(client):
    return client.post('/jobs/111/start', json={'printer_id': 9})


def audit(db, action):
    return json.loads(db.execute(text("SELECT details FROM audit_logs WHERE action=:action AND entity_id=111 "
                                      "ORDER BY id DESC LIMIT 1"), {'action': action}).scalar_one())


@pytest.mark.parametrize('protocol', ['ultimaker', 'elegoo_cc2', 'moonraker'])
def test_pending_start_and_complete_without_a_connection(manual, protocol):
    from modules.printers.plate_clear import select_plate_clear
    client, db = manual
    db.execute(text('UPDATE printers SET api_type=:kind, last_seen=NULL WHERE id=9'), {'kind': protocol})
    db.commit()
    response = start(client)
    assert response.status_code == 200, response.text
    assert (response.json()['status'], response.json()['printer_id'], response.json()['pinned_printer_id']) == ('printing', 9, 9)
    details = audit(db, 'job.started')
    assert details['manual'] and details['printer_assigned'] and details['linked_print_id'] is None
    for _ in range(2):
        assert client.post('/jobs/111/complete').json()['status'] == 'completed'
    assert audit(db, 'job.completed')['manual']
    assert _spool(db) == (90, 1)
    assert db.execute(text('SELECT grams_used FROM quota_usage WHERE user_id=3')).scalars().all() == [10]
    _, latest, busy = select_plate_clear(db, [9])
    assert latest[9][-1] == 111 and 9 not in busy


def test_view_only_plate_contributes_its_recorded_pieces(production_order, review_db, owned_completion_background, monkeypatch):
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService
    from modules.jobs.routes import jobs_lifecycle
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
    client, _, order_id = production_order
    client.app.include_router(jobs_lifecycle.router)
    review_db.execute(text("UPDATE printers SET api_type='ultimaker' WHERE id=9"))
    review_db.commit()
    assert client.post(f'/orders/{order_id}/schedule').status_code == 200
    first = snapshot(review_db, order_id)['jobs'][0]
    path = f"/jobs/{first['id']}"
    linked = client.get('/jobs', params={'order_id': order_id}).json()
    assert {r['id'] for r in linked} == {r['id'] for r in snapshot(review_db, order_id)['jobs']}
    assert client.post(path + '/start', json={'printer_id': 9}).status_code == 200
    assert client.post(path + '/complete').status_code == 200
    # This product needs three printed pieces per unit. A four-piece plate fulfills one unit.
    assert review_db.execute(text('SELECT fulfilled_quantity FROM order_items WHERE order_id=:id'),
                             {'id': order_id}).scalar_one() == 1


@pytest.mark.parametrize(('setup', 'status', 'detail'), [
    ("UPDATE printers SET is_active=false WHERE id=9", 409, 'inactive'),
    ("INSERT INTO printers(id,name,org_id,is_active,shared) VALUES(19,'Private',2,true,false)", 404, 'Printer not found'),
    ("UPDATE jobs SET target_type='model',target_filter='different model' WHERE id=111", 409, 'limited'),
    ("UPDATE jobs SET target_type='protocol',target_filter='bambu' WHERE id=111", 409, 'limited'),
    ("UPDATE jobs SET hold=true WHERE id=111", 409, 'held'),
    ("UPDATE jobs SET not_before='2099-01-01' WHERE id=111", 409, 'not_before'),
    ("UPDATE jobs SET charged_to_org_id=2 WHERE id=111", 404, 'Job not found'),
    ("INSERT INTO jobs(item_name,status,printer_id) VALUES('Another plate','paused',9)", 409, 'already has a job printing: Another plate'),
])
def test_refused_assignment_is_atomic(manual, setup, status, detail):
    client, db = manual
    db.execute(text(setup))
    db.commit()
    printer_id = 19 if detail == 'Printer not found' else 9
    r = client.post('/jobs/111/start', json={'printer_id': printer_id})
    assert r.status_code == status and detail in r.text, r.text
    assert tuple(db.execute(text('SELECT status,printer_id,target_filter FROM jobs WHERE id=111')).one())[:2] == ('pending', None)
    assert db.execute(text("SELECT count(*) FROM audit_logs WHERE action='job.started'")).scalar_one() == 0


def test_bound_file_education_and_strict_body(manual):
    from core.print_file_binding import bind_file
    client, db = manual
    assert client.post('/jobs/13/start', json={'printer_id': 9}).status_code == 409
    assert client.post('/jobs/111/start', json={'printer_id': 9, 'slot': 1}).status_code == 422
    db.execute(text("INSERT INTO print_files(id,filename,stored_path) VALUES(111,'part','part')"))
    db.execute(text('UPDATE jobs SET print_file_id=111 WHERE id=111'))
    bind_file(db, 111, 10)
    db.commit()
    r = start(client)
    assert r.status_code == 409 and 'bound to printer 10' in r.text


@pytest.mark.parametrize('actor', [{'role': 'viewer'}, {'_auth_kind': 'user_api_token', '_token_scopes': ['read:jobs']}])
def test_write_authority(manual, actor):
    from core.dependencies import get_current_user
    client, _ = manual
    client.app.dependency_overrides[get_current_user] = lambda: dict({'id': 3, 'role': 'operator', 'group_id': 1}, **actor)
    assert start(client).status_code == 403


@pytest.mark.parametrize('sequence', ['print_first', 'job_first', 'complete_while_running'])
def test_manual_and_physical_attempt_are_counted_once(manual, monitor_boundary, sequence):
    from modules.notifications import job_events
    from modules.archives import archive
    client, db = manual
    db.execute(text("INSERT INTO print_files(id,filename,stored_path,model_id,org_id,filament_weight_grams) "
                    "VALUES(111,'part.gcode','/synthetic/part.gcode',111,1,10)"))
    db.execute(text("UPDATE jobs SET print_file_id=111 WHERE id=111"))
    db.commit()
    if sequence != 'print_first':
        assert start(client).status_code == 200
    pid = job_events.job_started(9, 'part.gcode')
    assert pid is not None
    if sequence == 'print_first':
        assert start(client).status_code == 200
        assert audit(db, 'job.started')['linked_print_id'] == pid
    if sequence == 'complete_while_running':
        assert client.post('/jobs/111/complete').status_code == 200
        assert audit(db, 'job.completed')['linked_print_id'] == pid
    job_events.job_completed(9, pid, duration_seconds=600)
    assert db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:p'), {'p': pid}).scalar_one() == 111
    assert db.execute(text("SELECT id FROM jobs WHERE status='completed'")).scalars().all() == [111]
    assert client.post('/jobs/111/complete').status_code == 200
    assert db.execute(text('SELECT grams_used FROM quota_usage WHERE user_id=3')).scalars().all() == [10]
    archive_id = archive.create_print_archive(pid, 9, True)
    assert archive_id
    assert db.execute(text('SELECT accounting_reason FROM print_archives WHERE id=:id'),
                      {'id': archive_id}).scalar_one() == 'archive_ownership_unresolved'
    # Telemetry cannot establish file ownership retroactively. An operator completion
    # before telemetry ends can still deduct under its own job authority.
    assert _spool(db) == ((90, 1) if sequence == 'complete_while_running' else (100, 0))


@pytest.mark.parametrize('end', ['cancelled', 'failed'])
def test_adopted_terminal_outcome(manual, monitor_boundary, end):
    from modules.notifications import job_events
    client, db = manual
    assert start(client).status_code == 200
    pid = job_events.job_started(9, 'part.gcode')
    if end == 'cancelled':
        job_events.job_cancelled(9, pid)
    else:
        job_events.job_completed(9, pid, success=False)
    assert db.execute(text('SELECT status FROM jobs WHERE id=111')).scalar_one() == end


@pytest.mark.parametrize('case', ['two_prints', 'two_jobs', 'dispatch_name', 'unproven_start'])
def test_no_ambiguous_or_reserved_link(manual, monitor_boundary, case):
    from modules.notifications import job_events
    client, db = manual
    if case == 'two_prints':
        ids = [job_events.job_started(9, name) for name in ('one.gcode', 'two.gcode')]
        assert start(client).status_code == 200
        assert audit(db, 'job.started')['linked_print_id'] is None
        pid = ids[0]
    else:
        assert start(client).status_code == 200
        if case == 'two_jobs':
            db.execute(text("INSERT INTO jobs(id,item_name,printer_id,status,charged_to_org_id) VALUES(112,'other',9,'pending',1)"))
            db.commit()
            assert client.post('/jobs/112/start').status_code == 200
        if case == 'unproven_start':
            db.execute(text("UPDATE jobs SET actual_start='2026-01-02' WHERE id=111"))
            db.commit()
        pid = job_events.job_started(9, 'odin-dispatch-other.gcode' if case == 'dispatch_name' else 'part.gcode')
    assert pid
    job_events.job_completed(9, pid, duration_seconds=60)
    other = db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:p'), {'p': pid}).scalar_one()
    assert other is not None and other != 111
    if case == 'two_jobs':
        assert other != 112
    assert db.execute(text('SELECT status FROM jobs WHERE id=111')).scalar_one() == 'printing'


def test_concurrent_assignments_have_one_winner(manual):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    client, db = manual
    db.execute(text("INSERT INTO jobs(id,item_name,status,charged_to_org_id) VALUES(112,'Cover','pending',1)"))
    db.commit()
    ready = Barrier(2)

    def request(job_id):
        ready.wait(timeout=10)
        return client.post(f'/jobs/{job_id}/start', json={'printer_id': 9}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(request, (111, 112))) == [200, 409]
    assert db.execute(text("SELECT count(*) FROM jobs WHERE status='printing' AND printer_id=9")).scalar_one() == 1


@pytest.mark.parametrize('reserved', ['claim', 'earlier_attempt', 'already_linked', 'detached_binding'])
def test_preview_and_link_respect_existing_authority(manual, monitor_boundary, reserved):
    from modules.notifications import job_events
    from modules.jobs.routes import jobs_crud
    client, db = manual
    client.app.include_router(jobs_crud.router)
    pid = job_events.job_started(9, 'part.gcode')
    path = '/jobs/111?manual_printer_id=9'
    assert client.get(path).json()['manual_print_name'] == 'part.gcode'
    if reserved == 'claim':
        db.execute(text("INSERT INTO printer_dispatch_claims(printer_id,job_id,owner_org_id,state,token,"
                        "physical_key,configuration_key,payload_sha256) VALUES(9,111,1,'accepted',:t,:k,:k,:k)"),
                   {'t': 'a' * 32, 'k': 'b' * 64})
    elif reserved == 'earlier_attempt':
        db.execute(text("UPDATE print_jobs SET started_at='2020-01-01' WHERE id=:pid"), {'pid': pid})
        from core.print_attempts import bump_print_attempt, sqlalchemy_runner
        bump_print_attempt(sqlalchemy_runner(db), 111)
    elif reserved == 'detached_binding':
        from core.print_attempts import bind_print_attempt, sqlalchemy_runner
        db.execute(text("INSERT INTO jobs (id,item_name,status) VALUES(112,'Previous','completed')"))
        bind_print_attempt(sqlalchemy_runner(db), pid, 112)
    else:
        db.execute(text("INSERT INTO jobs (id,item_name,status) VALUES(112,'Previous','completed')"))
        db.execute(text("UPDATE print_jobs SET scheduled_job_id=112 WHERE id=:pid"), {'pid': pid})
    db.commit()
    assert client.get(path).json()['manual_print_name'] is None
    assert start(client).status_code == 200
    assert audit(db, 'job.started')['linked_print_id'] is None
    linked = db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:pid'), {'pid': pid}).scalar_one()
    assert linked == (112 if reserved == 'already_linked' else None)


def test_timeline_move_accepts_view_only_destination_without_a_measured_duration(manual):
    from modules.jobs.routes import jobs_crud
    client, db = manual
    client.app.include_router(jobs_crud.router)
    db.execute(text("UPDATE jobs SET duration_hours=NULL WHERE id=111"))
    db.commit()
    assert 9 in client.get('/jobs/111').json()['move_printer_ids']
    response = client.patch('/jobs/111/move', json={'printer_id': 9, 'scheduled_start': '2026-12-03T15:00:00Z'})
    assert response.status_code == 200, response.text
    detail = client.get('/jobs/111').json()
    assert detail['status'] == 'scheduled' and detail['printer_id'] == 9
    assert detail['dispatch_unavailable'] is True
    assert start(client).json()['status'] == 'printing'
