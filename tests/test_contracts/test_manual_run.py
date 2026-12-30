"""Manual starts through HTTP and observed physical ends on an isolated SQLite farm."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from tests.test_contracts.test_cert_D_job_state_machine import monitor_boundary
from tests.test_contracts.test_cert_D_jobs_lifecycle_idempotency import (
    lifecycle_client, owned_completion_background, _spool,
)
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_order_production_behavior import production_order, snapshot
from tests.test_contracts.test_product_bom_integrity import bom_client


def freeze_clock(monkeypatch, module, instant):
    clock = Mock(wraps=datetime)
    clock.now.return_value = instant
    monkeypatch.setattr(module, 'datetime', clock)


@pytest.fixture
def manual(lifecycle_client, monkeypatch):
    from modules.jobs.routes import jobs_lifecycle
    # Model a start before the terminal callback even when both run in the
    # same SQLite clock tick. The late-end cases set their own start instant.
    freeze_clock(monkeypatch, jobs_lifecycle, datetime.now(timezone.utc).replace(microsecond=0))
    from core.app_errors import register_error_handlers
    client, db = lifecycle_client
    # The small lifecycle app overrides authentication. Stage its verified fixture
    # identity in the real audit columns, as the production middleware does.
    from core.audit_actor import RequestAuditScope, bind_verified_actor
    from core.db import get_db
    from core.dependencies import get_current_user
    from sqlalchemy.orm import Session
    def request_db():
        with Session(db.get_bind()) as session:
            scope = RequestAuditScope(None)
            scope.register(session)
            actor = client.app.dependency_overrides[get_current_user]()
            bind_verified_actor(session, dict(actor, username='operator'), actor.get('_auth_kind', 'session_jwt'))
            try:
                yield session
            finally:
                scope.clear()
    client.app.dependency_overrides[get_db] = request_db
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


@pytest.mark.parametrize('protocol', ['ultimaker', 'raise3d', 'elegoo_cc2', 'moonraker'])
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
    assert _spool(db) == (90, 1)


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
    db.execute(text("UPDATE printers SET api_type='ultimaker' WHERE id=9"))
    db.execute(text("UPDATE jobs SET duration_hours=NULL WHERE id=111"))
    db.commit()
    assert 9 in client.get('/jobs/111').json()['move_printer_ids']
    response = client.patch('/jobs/111/move', json={'printer_id': 9, 'scheduled_start': '2026-12-03T15:00:00Z'})
    assert response.status_code == 200, response.text
    detail = client.get('/jobs/111').json()
    assert detail['status'] == 'scheduled' and detail['printer_id'] == 9
    assert detail['dispatch_unavailable'] is True
    assert start(client).json()['status'] == 'printing'


@pytest.mark.parametrize('replacement', ['none', 'unlinked', 'busy'])
def test_start_refuses_stale_preview_without_mutation(manual, monitor_boundary, replacement):
    from modules.jobs.routes import jobs_crud
    from modules.notifications import job_events
    client, db = manual
    client.app.include_router(jobs_crud.router)
    pid = job_events.job_started(9, 'first.gcode')
    preview = client.get('/jobs/111?manual_printer_id=9').json()
    assert preview['manual_print_id'] == pid
    job_events.job_completed(9, pid)
    if replacement != 'none':
        job_events.job_started(9, 'next.gcode')
    if replacement == 'busy':
        db.execute(text("INSERT INTO jobs(item_name,status,printer_id) VALUES('Replacement','printing',9)"))
        db.commit()
    response = client.post('/jobs/111/start', json={'printer_id': 9, 'print_id': pid})
    assert response.status_code == 409
    assert response.json()['detail'] == 'That print has just finished. Check the Jobs list before starting by hand.'
    assert tuple(db.execute(text('SELECT status,printer_id FROM jobs WHERE id=111')).one()) == ('pending', None)
    assert not db.execute(text("SELECT 1 FROM audit_logs WHERE action='job.started' AND entity_id=111")).first()


@pytest.mark.parametrize('state', ['completed', 'failed'])
def test_terminal_job_does_not_bind_walk_up_at_completion(manual, monitor_boundary, state):
    from modules.notifications import job_events
    client, db = manual
    db.execute(text("UPDATE jobs SET status=:state, printer_id=9 WHERE id=111"), {'state': state})
    db.commit()
    pid = job_events.job_started(9, 'walk-up.gcode')
    assert client.post('/jobs/111/complete').status_code == 200
    assert db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:p'), {'p': pid}).scalar_one() is None
    job_events.job_completed(9, pid)
    owner = db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:p'), {'p': pid}).scalar_one()
    assert owner is not None and owner != 111


@pytest.mark.parametrize('endpoint', ['start', 'preview'])
def test_missing_manual_printer(manual, endpoint):
    from modules.jobs.routes import jobs_crud
    client, _ = manual
    client.app.include_router(jobs_crud.router)
    response = (client.post('/jobs/111/start', json={'printer_id': 9999}) if endpoint == 'start'
                else client.get('/jobs/111?manual_printer_id=9999'))
    assert (response.status_code, response.json().get('detail')) == (404, 'Printer not found')


@pytest.mark.parametrize('when', ['start', 'complete', 'end'])
def test_manual_binding_uses_print_policy(manual, monitor_boundary, monkeypatch, when):
    from modules.jobs import manual_run
    from modules.jobs.routes import jobs_crud
    from modules.notifications import job_events
    client, db = manual
    client.app.include_router(jobs_crud.router)
    original = manual_run.allowed
    def policy(view, kind, identifier, actor):
        if kind == 'print_job':
            assert actor['id'] == 3
            return False
        return original(view, kind, identifier, actor)
    monkeypatch.setattr(manual_run, 'allowed', policy)
    if when != 'start':
        assert start(client).status_code == 200
    pid = job_events.job_started(9, 'walk-up.gcode')
    if when == 'start':
        assert client.get('/jobs/111?manual_printer_id=9').json()['manual_print_name'] is None
        refused = client.post('/jobs/111/start', json={'printer_id': 9, 'print_id': pid})
        assert (refused.status_code, refused.json()['detail']) == (403, 'You do not have permission to view that print.')
        assert start(client).status_code == 200
        assert audit(db, 'job.started')['linked_print_id'] is None
    elif when == 'complete':
        assert client.post('/jobs/111/complete').status_code == 200
        assert audit(db, 'job.completed')['linked_print_id'] is None
    else:
        job_events.job_completed(9, pid)
    assert db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:p'), {'p': pid}).scalar_one() != 111


@pytest.mark.parametrize(('api_type', 'model'), [('octoprint', 'Test'), ('moonraker', 'Kobra S1')])
def test_dispatch_visibility_ignores_experimental_opt_in(manual, monkeypatch, api_type, model):
    from modules.jobs.routes import jobs_crud
    from modules.printers import support_levels
    client, db = manual
    client.app.include_router(jobs_crud.router)
    monkeypatch.delenv('ODIN_KOBRA_S1_SENDING', raising=False)
    db.execute(text("UPDATE printers SET api_type=:kind,model=:model WHERE id=9"), {'kind': api_type, 'model': model})
    db.execute(text("UPDATE jobs SET status='scheduled', printer_id=9 WHERE id=111"))
    db.commit()
    reads = []
    original = support_levels._read_store
    def read_store(session):
        reads.append(True)
        return original(session)
    monkeypatch.setattr(support_levels, '_read_store', read_store)
    rows = client.get('/jobs?status=scheduled').json()
    assert not next(row for row in rows if row['id'] == 111).get('dispatch_unavailable')
    assert not reads


def test_missed_terminal_callback_then_walk_up_keeps_its_own_job(manual, monitor_boundary):
    from modules.notifications import job_events
    client, db = manual
    first = job_events.job_started(9, 'first.gcode')
    assert start(client).status_code == 200
    assert audit(db, 'job.started')['linked_print_id'] == first
    # The physical record ended without the terminal callback finishing job 111.
    db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE id=:id"), {'id': first})
    db.commit()
    walk_up = job_events.job_started(9, 'walk-up.gcode')
    assert client.post('/jobs/111/complete').status_code == 200
    assert audit(db, 'job.completed')['linked_print_id'] is None
    job_events.job_completed(9, walk_up)
    owner = db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:id'), {'id': walk_up}).scalar_one()
    assert owner is not None and owner != 111


def test_monitor_and_archive_share_filament_claim(manual, monitor_boundary):
    from core.filament_ledger import record_job_filament
    from core.print_attempts import sqlalchemy_runner
    from modules.notifications import job_events
    client, db = manual
    pid = job_events.job_started(9, 'part.gcode')
    assert start(client).status_code == 200
    claimed = record_job_filament(sqlalchemy_runner(db), 111, source='archive', print_job_id=pid,
                                  grams_by_spool={111: 6})
    assert claimed.deducted
    db.commit()
    job_events.job_completed(9, pid)
    assert client.post('/jobs/111/complete').status_code == 200
    assert _spool(db) == (94, 1)


def test_failed_monitor_transaction_rolls_back_materials_and_adoption(manual, monitor_boundary, monkeypatch):
    from modules.notifications import job_events
    client, db = manual
    assert start(client).status_code == 200
    pid = job_events.job_started(9, 'part.gcode')
    def fail_commit(*args):
        raise RuntimeError('fixture failure before commit')
    with monkeypatch.context() as patch:
        patch.setattr(job_events, 'reconcile_job_write', fail_commit)
        job_events.job_completed(9, pid)
    assert _spool(db) == (100, 0)
    assert tuple(db.execute(text('SELECT scheduled_job_id,status FROM print_jobs WHERE id=:id'),
                            {'id': pid}).one()) == (None, 'running')
    job_events.job_completed(9, pid)
    assert _spool(db) == (90, 1)


def test_monitor_requires_an_active_recorded_actor(manual, monitor_boundary):
    from modules.notifications import job_events
    client, db = manual
    assert start(client).status_code == 200
    db.execute(text('UPDATE users SET is_active=false WHERE id=3'))
    db.commit()
    pid = job_events.job_started(9, 'walk-up.gcode')
    job_events.job_completed(9, pid)
    assert db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:id'),
                      {'id': pid}).scalar_one() != 111


def test_legacy_start_without_candidate_does_not_write_printer(manual, monkeypatch):
    from modules.jobs.routes import jobs_lifecycle
    client, db = manual
    db.execute(text("UPDATE jobs SET printer_id=9 WHERE id=111"))
    db.commit()
    monkeypatch.setattr(jobs_lifecycle, 'lock_printer', lambda *args: pytest.fail('unexpected printer lock'))
    assert client.post('/jobs/111/start').json()['status'] == 'printing'
    assert audit(db, 'job.started')['printer_assigned'] is False


def test_manual_run_changelog_wording():
    from pathlib import Path
    lines = (Path(__file__).resolve().parents[2] / 'CHANGELOG.md').read_text().splitlines()
    assert '- Run a job by hand on a printer ODIN can only watch or cannot reach: choose the printer, press Start by hand when the print begins and Mark complete when it ends. Filament, quota and the order update as for any print.' in lines
    assert '- Start by hand is now offered for jobs that are still pending, and from the Timeline and the order.' in lines
    assert '- A job you start by hand on a monitored printer is no longer listed twice when the printer reports the same print.' in lines


@pytest.mark.parametrize(('dialect', 'equality', 'lock'), [
    ('sqlite', 'filename IS :filename', 'UPDATE printers SET id=id'),
    ('postgresql', 'filename IS NOT DISTINCT FROM :filename', 'FOR UPDATE'),
])
def test_manual_bind_sql_for_configured_dialect(dialect, equality, lock):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from core.dispatch_observation_executor import TransactionView
    from modules.jobs.manual_run import _bind, lock_printer
    view = Mock(spec=TransactionView)
    view.dialect = SimpleNamespace(name=dialect)
    view.execute.return_value.rowcount = 0
    lock_printer(view, 9)
    assert lock in str(view.execute.call_args.args[0])
    assert _bind(view, 111, 9, {'id': 12, 'filename': None, 'job_name': None}) is None
    statement = str(view.execute.call_args.args[0])
    assert equality in statement and 'RETURNING' not in statement


def test_start_with_current_preview_binds_that_print(manual, monitor_boundary):
    from modules.notifications import job_events
    client, db = manual
    pid = job_events.job_started(9, 'first.gcode')
    assert client.post('/jobs/111/start', json={'printer_id': 9, 'print_id': pid}).status_code == 200
    assert audit(db, 'job.started')['linked_print_id'] == pid


def test_write_only_start_cannot_bind_or_authorize_later_adoption(manual, monitor_boundary):
    from core.dependencies import get_current_user
    from modules.notifications import job_events
    client, db = manual
    client.app.dependency_overrides[get_current_user] = lambda: {
        'id': 3, 'role': 'operator', 'group_id': 1, '_auth_kind': 'user_api_token', '_token_scopes': ['write:jobs'],
    }
    pid = job_events.job_started(9, 'walk-up.gcode')
    refused = client.post('/jobs/111/start', json={'printer_id': 9, 'print_id': pid})
    assert (refused.status_code, refused.json()['detail']) == (403, 'You do not have permission to view that print.')
    assert start(client).status_code == 200
    assert audit(db, 'job.started')['linked_print_id'] is None
    job_events.job_completed(9, pid)
    assert db.execute(text('SELECT status FROM jobs WHERE id=111')).scalar_one() == 'printing'


def test_legacy_start_binds_visible_running_print_on_its_assignment(manual, monitor_boundary):
    from modules.notifications import job_events
    client, db = manual
    db.execute(text("UPDATE jobs SET printer_id=9 WHERE id=111"))
    db.commit()
    pid = job_events.job_started(9, 'first.gcode')
    assert client.post('/jobs/111/start').status_code == 200
    details = audit(db, 'job.started')
    assert (details['printer_assigned'], details['linked_print_id']) == (False, pid)


@pytest.mark.parametrize('path', ['operator', 'notification'])
def test_completion_records_unattributed_material_once(manual, monitor_boundary, path):
    from modules.notifications import job_events
    client, db = manual
    db.execute(text('UPDATE filament_slots SET assigned_spool_id=NULL WHERE printer_id=9'))
    db.commit()
    assert start(client).status_code == 200
    if path == 'notification':
        pid = job_events.job_started(9, 'part.gcode')
        job_events.job_completed(9, pid)
    assert client.post('/jobs/111/complete').status_code == 200
    actions = db.execute(text("SELECT action FROM audit_logs WHERE entity_type='job' AND entity_id=111 "
                              "AND action IN ('filament.unattributed', 'job.completed') ORDER BY id")).scalars().all()
    expected = ['filament.unattributed', 'job.completed'] if path == 'operator' else ['filament.unattributed']
    assert actions == expected
    assert audit(db, 'filament.unattributed') == {
        'consumption': [{'grams': 10, 'slot_number': 1, 'reason': 'no_bound_spool'}]}
    assert _spool(db) == (100, 0)


@pytest.mark.parametrize('estimate', [None, 0, 10])
def test_hand_completion_flags_only_an_unattributable_estimate(manual, monitor_boundary, estimate):
    from modules.notifications import job_events
    client, db = manual
    requirements = json.dumps({'slot1': {'grams': estimate}}) if estimate is not None else None
    db.execute(text('UPDATE models SET color_requirements=:req WHERE id=111'), {'req': requirements})
    db.execute(text('UPDATE filament_slots SET assigned_spool_id=NULL WHERE printer_id=9'))
    db.commit()
    pid = job_events.job_started(9, 'part.gcode')
    assert start(client).status_code == 200
    assert audit(db, 'job.started')['linked_print_id'] == pid
    for _ in range(2):
        assert client.post('/jobs/111/complete').status_code == 200
    reasons = db.execute(text('SELECT reason FROM print_filament_evidence WHERE print_job_id=:pid'),
                         {'pid': pid}).scalars().all()
    assert reasons == (['unattributed_estimate'] if estimate else [])
    assert _spool(db) == (100, 0)


@pytest.mark.parametrize(('extruded_mm', 'charged_g'), [
    (0, 10), (-1, 10), (1, 10), ('unknown', 10), (float('nan'), 10), (float('inf'), 10), (5000, 14.9),
])
def test_tied_moonraker_end_uses_only_positive_measured_grams(manual, monitor_boundary, monkeypatch,
                                                             extruded_mm, charged_g):
    from types import SimpleNamespace
    from modules.notifications import event_dispatcher, job_events
    from modules.printers.monitors import moonraker_monitor
    client, db = manual
    db.execute(text("UPDATE printers SET api_type='moonraker' WHERE id=9"))
    db.commit()
    pid = job_events.job_started(9, 'part.gcode')
    assert start(client).status_code == 200
    assert audit(db, 'job.started')['linked_print_id'] == pid
    monkeypatch.setattr(moonraker_monitor, 'engine', db.get_bind())
    monkeypatch.setattr(event_dispatcher, 'dispatch_alert', lambda **kwargs: None)
    monitor = moonraker_monitor.MoonrakerMonitor(9, 'Fixture', '127.0.0.1')
    monitor._current_job_db_id = pid
    monitor._job_ended('completed', SimpleNamespace(filename='part.gcode', filament_used_mm=extruded_mm,
                                                     error_message=None))
    assert db.execute(text('SELECT status FROM jobs WHERE id=111')).scalar_one() == 'completed'
    assert _spool(db) == (100 - charged_g, 1)
    assert client.post('/jobs/111/complete').status_code == 200
    assert _spool(db) == (100 - charged_g, 1)


def test_material_helper_returns_unstaged_kobra_audit(manual):
    from modules.jobs.completion_materials import deduct_completion_materials
    from modules.jobs.models import Job
    client, db = manual
    db.execute(text("UPDATE printers SET api_type='moonraker',model='Kobra S1' WHERE id=9"))
    db.execute(text('UPDATE models SET color_requirements=NULL WHERE id=111'))
    db.commit()
    assert start(client).status_code == 200
    _, _, _, rows = deduct_completion_materials(db, db.get(Job, 111))
    assert rows == [('filament.unattributed', 'job', 111, {'consumption': [{'reason': 'unknown_material_quantity'}]})]
    db.flush()
    assert not db.execute(text("SELECT id FROM audit_logs WHERE action='filament.unattributed'")).first()


@pytest.mark.parametrize('protocol', ['moonraker', 'bambu'])
@pytest.mark.parametrize('spool_bound', [True, False])
def test_native_monitor_deducts_the_manual_attempt(manual, monitor_boundary, monkeypatch, protocol, spool_bound):
    from types import SimpleNamespace
    from modules.notifications import alert_dispatch, event_dispatcher
    from modules.printers import committed_terminal_events
    from modules.printers.monitors import moonraker_monitor, mqtt_job_lifecycle
    client, db = manual
    db.execute(text('UPDATE printers SET api_type=:kind WHERE id=9'), {'kind': protocol})
    if not spool_bound:
        db.execute(text('UPDATE filament_slots SET assigned_spool_id=NULL WHERE printer_id=9'))
    if protocol == 'bambu':
        db.execute(text("UPDATE jobs SET ams_mapping='[0]' WHERE id=111"))
    db.execute(text("INSERT INTO print_jobs(id,printer_id,filename,job_name,started_at,status) "
                    "VALUES(191,9,'part.gcode','part.gcode',CURRENT_TIMESTAMP,'running')"))
    db.commit()
    assert start(client).status_code == 200
    assert audit(db, 'job.started')['linked_print_id'] == 191
    monkeypatch.setattr(committed_terminal_events, 'publish_committed_completion', lambda *args: None)
    monkeypatch.setattr(event_dispatcher, 'dispatch_alert', lambda **kwargs: None)
    monkeypatch.setattr(alert_dispatch, 'dispatch_alert', lambda **kwargs: None)
    monkeypatch.setattr(alert_dispatch, '_start_bed_cooled_monitor', lambda *args: None)
    if protocol == 'moonraker':
        monkeypatch.setattr(moonraker_monitor, 'engine', db.get_bind())
        monitor = moonraker_monitor.MoonrakerMonitor(9, 'Fixture', '127.0.0.1')
        monitor._current_job_db_id = 191
        monitor._last_filename = 'part.gcode'
        status = SimpleNamespace(filename='part.gcode', filament_used_mm=0, error_message=None)
        # Fail after all work on the actual connection, just before engine.begin() commits.
        from contextlib import contextmanager
        begin = db.get_bind().begin
        staged = []

        @contextmanager
        def rollback_at_exit():
            with begin() as conn:
                yield conn
                staged.append((
                    conn.execute(text('SELECT count(*) FROM spool_usage WHERE job_id=111')).scalar_one(),
                    conn.execute(text("SELECT count(*) FROM audit_logs WHERE entity_id=111 "
                                      "AND action='filament.unattributed'")).scalar_one(),
                ))
                raise RuntimeError('fixture failure before commit')

        with monkeypatch.context() as patch:
            patch.setattr(db.get_bind(), 'begin', rollback_at_exit)
            monitor._job_ended('completed', status)
        assert staged == ([(1, 0)] if spool_bound else [(0, 1)])
        assert _spool(db) == (100, 0)
        assert not db.execute(text("SELECT id FROM audit_logs WHERE action='filament.unattributed'")).first()
        assert db.execute(text('SELECT status FROM print_jobs WHERE id=191')).scalar_one() == 'running'
        assert db.execute(text('SELECT status FROM jobs WHERE id=111')).scalar_one() == 'printing'
        monitor._job_ended('completed', status)
    else:
        mqtt_job_lifecycle.record_job_ended(9, 'Fixture', 191, 111, 'completed', {}, {}, lambda **kwargs: None)
    assert db.execute(text('SELECT status FROM jobs WHERE id=111')).scalar_one() == 'completed'
    if spool_bound:
        assert _spool(db) == (90, 1)
    else:
        assert _spool(db) == (100, 0)
        assert audit(db, 'filament.unattributed') == {
            'consumption': [{'grams': 10, 'slot_number': 1, 'reason': 'no_bound_spool'}]}


@pytest.mark.parametrize(('scope', 'expected'), [('read:jobs', 200), ('read:printers', 403)])
def test_order_filter_keeps_jobs_list_scope(manual, scope, expected):
    from core.dependencies import get_current_user
    from modules.jobs.routes import jobs_crud
    client, _ = manual
    client.app.include_router(jobs_crud.router)
    client.app.dependency_overrides[get_current_user] = lambda: {
        'id': 3, 'role': 'viewer', 'group_id': 1, '_auth_kind': 'user_api_token', '_token_scopes': [scope],
    }
    assert client.get('/jobs?order_id=77').status_code == expected


@pytest.mark.parametrize(('media', 'body'), [
    ('application/json', b''), ('application/json', b'{}'), ('application/json', b'null'),
    ('text/plain', b'legacy client'), ('text/plain', b'{"printer_id": 5}'), ('application/json', b'{"unrelated": 1}'),
    ('application/json', b'["printer_id"]'), ('application/json', b'incomplete json'),
])
def test_start_ignores_bodies_without_assignment(manual, media, body):
    client, _ = manual
    response = client.post('/jobs/111/start', content=body, headers={'content-type': media})
    assert response.status_code == 200, response.text
    assert (response.json()['status'], response.json()['printer_id']) == ('printing', None)


def test_busy_name_requires_job_read_scope(manual):
    from core.dependencies import get_current_user
    client, db = manual
    db.execute(text("INSERT INTO jobs(item_name,status,printer_id) VALUES('Other plate','printing',9)"))
    name = db.execute(text('SELECT name FROM printers WHERE id=9')).scalar_one()
    db.commit()
    client.app.dependency_overrides[get_current_user] = lambda: {
        'id': 3, 'role': 'operator', 'group_id': 1, '_auth_kind': 'user_api_token', '_token_scopes': ['write:jobs']}
    response = start(client)
    assert (response.status_code, response.json()['detail']) == (409, f'{name} already has a job printing.')


@pytest.mark.parametrize('refusal', ['inactive', 'hold', 'bound'])
def test_refusal_precedes_physical_binding(manual, monitor_boundary, monkeypatch, refusal):
    from modules.notifications import job_events
    from modules.jobs import manual_run
    from core.print_file_binding import bind_file
    client, db = manual
    pid = job_events.job_started(9, 'part.gcode')
    if refusal == 'inactive':
        db.execute(text('UPDATE printers SET is_active=false WHERE id=9'))
    elif refusal == 'hold':
        db.execute(text('UPDATE jobs SET hold=true WHERE id=111'))
    else:
        db.execute(text("INSERT INTO print_files(id,filename,stored_path) VALUES(111,'part','part')"))
        db.execute(text('UPDATE jobs SET print_file_id=111 WHERE id=111'))
        bind_file(db, 111, 10)
    db.commit()
    from unittest.mock import Mock
    bind = Mock(wraps=manual_run._bind)
    monkeypatch.setattr(manual_run, '_bind', bind)
    assert client.post('/jobs/111/start', json={'printer_id': 9, 'print_id': pid}).status_code == 409
    bind.assert_not_called()


@pytest.mark.parametrize('restricted', ['starter', 'completer', 'stale_start'])
def test_completion_uses_recorded_starter_authority(manual, monitor_boundary, restricted):
    from core.dependencies import get_current_user
    from modules.notifications import job_events
    client, db = manual
    def actor(scoped):
        return {'id': 3, 'role': 'operator', 'group_id': 1, **(
            {'_auth_kind': 'user_api_token', '_token_scopes': ['write:jobs']} if scoped else {})}
    client.app.dependency_overrides[get_current_user] = lambda: actor(restricted != 'completer')
    assert start(client).status_code == 200
    if restricted == 'stale_start':
        db.execute(text("UPDATE jobs SET actual_start='2026-01-01' WHERE id=111"))
        db.commit()
    pid = job_events.job_started(9, 'part.gcode')
    client.app.dependency_overrides[get_current_user] = lambda: actor(restricted == 'completer')
    assert client.post('/jobs/111/complete').status_code == 200
    assert audit(db, 'job.completed')['linked_print_id'] == (pid if restricted == 'completer' else None)


@pytest.mark.parametrize('initial', ['scheduled', 'pending', 'paused', None])
def test_transitioning_completion_owns_one_job(manual, monitor_boundary, initial):
    from modules.notifications import job_events
    client, db = manual
    db.execute(text('UPDATE jobs SET status=:initial,printer_id=9 WHERE id=111'), {'initial': initial})
    db.commit()
    pid = job_events.job_started(9, 'part.gcode')
    assert client.post('/jobs/111/complete').status_code == 200
    assert db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:p'), {'p': pid}).scalar_one() == 111
    job_events.job_completed(9, pid)
    assert db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:p'), {'p': pid}).scalar_one() == 111
    assert db.execute(text("SELECT id FROM jobs WHERE status='completed'")).scalars().all() == [111]


def freeze_notification_clock(monkeypatch, instant):
    from modules.notifications import job_events
    # Keep SQLite's datetime() formatting when substituting its clock.
    monkeypatch.setattr(job_events.sql, 'now', lambda: f"datetime('{instant.isoformat()}')")


@pytest.mark.parametrize('path', ['notification', 'cancel', 'mqtt', 'same_second', 'mqtt_same_second'])
def test_late_end_cannot_adopt_later_start(manual, monitor_boundary, path, monkeypatch):
    from core.db_compat import as_utc_datetime
    from modules.jobs.routes import jobs_lifecycle
    from modules.notifications import job_events
    from modules.printers.monitors import mqtt_job_lifecycle
    client, db = manual
    end = datetime(2026, 10, 14, 11, 30, tzinfo=timezone.utc)
    later = timedelta(microseconds=500000) if path.endswith('same_second') else timedelta(minutes=2)
    freeze_clock(monkeypatch, jobs_lifecycle, end + later)
    assert start(client).status_code == 200
    pid = job_events.job_started(9, 'part.gcode')
    db.execute(text('UPDATE print_jobs SET started_at=:start WHERE id=:p'),
               {'p': pid, 'start': (end - timedelta(hours=1)).replace(tzinfo=None)})
    db.commit()
    freeze_notification_clock(monkeypatch, end)
    if path in ('notification', 'same_second'):
        job_events.job_completed(9, pid)
    elif path == 'cancel':
        job_events.job_cancelled(9, pid)
    else:
        freeze_clock(monkeypatch, mqtt_job_lifecycle, end + timedelta(microseconds=750000))
        mqtt_job_lifecycle.record_job_ended(9, 'Fixture', pid, None, 'completed', {}, {}, lambda **kw: None)
    owner, stored = db.execute(text('SELECT scheduled_job_id,ended_at FROM print_jobs WHERE id=:p'), {'p': pid}).one()
    assert owner is not None and owner != 111
    assert as_utc_datetime(stored) == end


@pytest.mark.parametrize('protocol', ['bambu', 'moonraker', 'notification'])
@pytest.mark.parametrize('kind', ['dispatched', 'unmatched', 'hand_run'])
def test_print_and_job_store_lifecycle_end(manual, monitor_boundary, monkeypatch, tmp_path, protocol, kind):
    from modules.jobs.routes import jobs_lifecycle
    from modules.notifications import event_dispatcher, job_events
    from modules.printers import dispatch
    from modules.printers.monitors import moonraker_monitor, mqtt_job_lifecycle, mqtt_printer
    from tests.test_contracts.dispatch_test_support import configure_dispatch

    client, db = manual
    end = datetime(2026, 10, 14, 11, 30, 0, 654321, tzinfo=timezone.utc)
    began = end - timedelta(hours=1)
    printer_id, job_id, filename = 9, None, 'part.gcode'
    adapter = 'prusalink' if protocol == 'notification' else protocol
    if kind == 'dispatched':
        from core.registry import registry
        from modules.orders.production import OrderFulfillmentService
        monkeypatch.setitem(registry._providers, 'OrderFulfillmentProvider', OrderFulfillmentService())
        configure_dispatch(db, tmp_path, monkeypatch, protocol=adapter)
        accept = Mock(return_value=(True, 'Accepted'))
        monkeypatch.setattr(dispatch, '_dispatch_' + adapter, accept)
        printer_id, job_id = 59, 53
        assert dispatch.dispatch_job(printer_id, job_id)[0]
        filename = accept.call_args.args[2]
    else:
        db.execute(text('UPDATE printers SET api_type=:adapter WHERE id=9'), {'adapter': adapter})
        db.commit()

    pid = job_events.job_started(printer_id, filename)
    assert pid is not None
    if kind == 'dispatched':
        assert db.execute(text('SELECT observed_print_job_id FROM dispatch_attempt_receipts WHERE job_id=:job'),
                          {'job': job_id}).scalar_one() == pid
    elif kind == 'hand_run':
        freeze_clock(monkeypatch, jobs_lifecycle, began)
        assert start(client).status_code == 200
        assert audit(db, 'job.started')['linked_print_id'] == pid
        job_id = 111
    db.execute(text('UPDATE print_jobs SET started_at=:start WHERE id=:p'),
               {'start': began.replace(tzinfo=None), 'p': pid})
    db.commit()

    from core import pending_print_ends
    freeze_clock(monkeypatch, pending_print_ends, end)
    if protocol == 'bambu':
        freeze_clock(monkeypatch, mqtt_job_lifecycle, end)
        monitor = mqtt_printer.PrinterMonitor(printer_id, 'Fixture', '127.0.0.1', 'Fixture', '')
        monitor._current_job_id, monitor._linked_job_id = pid, job_id
        monitor._state_observed_at = end + timedelta(days=1)
        monkeypatch.setattr(monitor, '_dispatch_alert', lambda **kw: None)
        monitor._job_ended('completed')
    elif protocol == 'moonraker':
        freeze_clock(monkeypatch, moonraker_monitor, end)
        monkeypatch.setattr(moonraker_monitor, 'engine', db.get_bind())
        monkeypatch.setattr(event_dispatcher, 'dispatch_alert', lambda **kw: None)
        monitor = moonraker_monitor.MoonrakerMonitor(printer_id, 'Fixture', '127.0.0.1')
        monitor._current_job_db_id = pid
        monitor._job_ended('completed', SimpleNamespace(filename=filename, filament_used_mm=0, error_message=None))
    else:
        freeze_notification_clock(monkeypatch, end)
        monkeypatch.setitem(job_events._active_print_jobs, printer_id, pid)
        job_events.on_print_complete(printer_id, filename)

    owner, physical_end, job_end = db.execute(text(
        "SELECT j.id,p.ended_at,j.actual_end FROM print_jobs p JOIN jobs j ON j.id=p.scheduled_job_id "
        "WHERE p.id=:p AND p.status='completed' AND j.status='completed'"), {'p': pid}).one()
    if kind == 'unmatched':
        assert owner != 111
    else:
        assert owner == job_id
    expected = '2026-10-14 11:30:00.654321' if protocol == 'moonraker' else '2026-10-14 11:30:00'
    assert physical_end == job_end == expected


def test_dbapi_completion_closes_borrowed_wrappers(monitor_boundary, review_db):
    from core.db_utils import get_db
    from modules.jobs.completion_materials import completion_session
    wrappers = []
    with get_db() as executor:
        executor.execute("UPDATE printers SET name='in flight' WHERE id=9")
        for _ in range(2):
            with completion_session(executor) as db:
                connection = db.connection()
                wrappers.append((connection, connection.get_transaction()))
                assert db.execute(text('SELECT name FROM printers WHERE id=9')).scalar_one() == 'in flight'
            assert sum(not conn.closed for conn, _ in wrappers) == 0
            assert all(not tx.is_active for _, tx in wrappers)
        assert executor.execute('SELECT name FROM printers WHERE id=9').fetchone()[0] == 'in flight'
        executor.rollback()
    assert review_db.execute(text('SELECT name FROM printers WHERE id=9')).scalar_one() != 'in flight'


@pytest.mark.parametrize(('protocol', 'estimate', 'file_owner', 'first', 'measured'), [
    ('moonraker', None, False, 'telemetry', 15), ('moonraker', 10, False, 'operator', 15),
    ('bambu', 10, False, 'telemetry', 12), ('bambu', 10, True, 'telemetry', 12),
    ('bambu', 10, False, 'operator', 12), ('bambu', 10, True, 'operator', 12),
    ('bambu', 10, False, 'operator', None), ('bambu', 10, 'foreign', 'telemetry', 12),
    ('bambu', 10, True, 'telemetry', None), ('bambu', 10, True, 'operator_unloaded', 12),
    ('bambu', 10, False, 'telemetry', None), ('bambu', 10, 'changed', 'telemetry', None),
    ('bambu', 10, 'foreign', 'telemetry', None), ('bambu', 10, 'replaced', 'telemetry', None),
    ('elegoo_cc2', 10, True, 'operator', 12), ('elegoo_cc2', 10, True, 'telemetry', 12),
])
def test_first_completion_accounts_once(manual, monitor_boundary, monkeypatch, protocol, estimate, file_owner,
                                        first, measured):
    from types import SimpleNamespace
    from modules.notifications import alert_dispatch, event_dispatcher
    from modules.printers.monitors import moonraker_monitor, mqtt_job_lifecycle
    from modules.printers import committed_terminal_events
    from modules.archives.services import capture_attempt_spools
    client, db = manual
    db.execute(text('UPDATE printers SET api_type=:kind WHERE id=9'), {'kind': protocol})
    if estimate is None:
        db.execute(text('UPDATE models SET color_requirements=NULL WHERE id=111'))
    if protocol == 'bambu':
        db.execute(text("UPDATE jobs SET ams_mapping='[0]' WHERE id=111"))
    if file_owner:
        db.execute(text("INSERT INTO print_files(id,filename,stored_path,model_id,org_id,filament_weight_grams,filaments_json) "
                        "VALUES(111,'part.gcode','/synthetic/part.gcode',111,1,10,:materials)"),
                   {'materials': json.dumps([{'slot': 1, 'used_grams': 10}])})
        db.execute(text('UPDATE jobs SET print_file_id=111 WHERE id=111'))
    db.execute(text("INSERT INTO print_jobs(id,printer_id,filename,job_name,started_at,status) "
                    "VALUES(191,9,'part.gcode','part.gcode',CURRENT_TIMESTAMP,'running')"))
    if file_owner == 'foreign':
        db.execute(text('UPDATE print_files SET org_id=2 WHERE id=111'))
    db.commit()
    assert start(client).status_code == 200
    assert capture_attempt_spools(db.connection(), 191, 9, source=protocol)
    if file_owner == 'changed':
        db.execute(text('UPDATE print_files SET org_id=2 WHERE id=111'))
    if file_owner == 'replaced':
        db.execute(text("INSERT INTO print_files(id,filename,model_id,org_id) VALUES(112,'other.gcode',111,1)"))
        db.execute(text('UPDATE jobs SET print_file_id=112 WHERE id=111'))
    db.commit()
    if protocol == 'bambu' and measured is None and file_owner is not True:
        from core.db_utils import get_db
        with get_db() as conn:
            mqtt_job_lifecycle.capture_mqtt_start_weights(conn, 191, 9, {'_ams_remain': {1: 100}})
            conn.commit()
    operator_first = first != 'telemetry'
    if operator_first:
        if first == 'operator_unloaded':
            db.execute(text('UPDATE filament_slots SET assigned_spool_id=NULL WHERE printer_id=9'))
            db.commit()
        assert client.post('/jobs/111/complete').status_code == 200
        assert _spool(db) == ((100, 0) if first == 'operator_unloaded' else (100 - estimate, 1))
        assert 'deferred_print_id' not in audit(db, 'job.completed')
    monkeypatch.setattr(committed_terminal_events, 'publish_committed_completion', lambda *args: None)
    monkeypatch.setattr(event_dispatcher, 'dispatch_alert', lambda *args, **kwargs: None)
    monkeypatch.setattr(alert_dispatch, 'dispatch_alert', lambda *args, **kwargs: None)
    monkeypatch.setattr(alert_dispatch, '_start_bed_cooled_monitor', lambda *args: None)
    if protocol == 'moonraker':
        monkeypatch.setattr(moonraker_monitor, 'engine', db.get_bind())
        monitor = moonraker_monitor.MoonrakerMonitor(9, 'Fixture', '127.0.0.1')
        monitor._current_job_db_id = 191
        monitor._last_filename = 'part.gcode'
        monitor._job_ended('completed', SimpleNamespace(filename='part.gcode', filament_used_mm=measured / 2.98 * 1000,
                                                         error_message=None))
    elif protocol == 'elegoo_cc2':
        from modules.notifications import job_events
        db.execute(text('UPDATE print_jobs SET filament_used_g=:grams WHERE id=191'), {'grams': measured})
        db.commit()
        job_events.job_completed(9, 191)
    else:
        state = {'_ams_remain': {1: 88}} if measured else {}
        weights = {111: {'slot': 1, 'initial_weight_g': 100, 'remain_pct': 100}}
        mqtt_job_lifecycle.record_job_ended(9, 'Fixture', 191, 111, 'completed', state, weights, lambda **kw: None)
    if protocol == 'bambu' and (file_owner is False or (file_owner is True and measured is None)):
        assert _spool(db) == (100 - estimate, 1)
    if protocol == 'bambu' and file_owner is False and measured is None:
        # A hand run without a file keeps the manual model estimate.
        assert 'operator_complete' in db.execute(text('SELECT notes FROM spool_usage WHERE job_id=111')).scalar_one()
    if protocol == 'bambu' and file_owner in ('changed', 'foreign', 'replaced'):
        assert _spool(db) == (100, 0)
        assert db.execute(text('SELECT accounting_state,accounting_reason FROM print_archives WHERE print_job_id=191')).one() == (
            'unresolved', 'archive_ownership_unresolved')
    from modules.archives.archive import create_print_archive
    assert create_print_archive(191, 9, True)
    assert client.post('/jobs/111/complete').status_code == 200
    if file_owner in ('changed', 'foreign', 'replaced') or first == 'operator_unloaded':
        assert _spool(db) == (100, 0)
    else:
        charged = estimate if operator_first or measured is None or (protocol == 'bambu' and not file_owner) else measured
        assert _spool(db) == (100 - charged, 1)
    if protocol == 'bambu':
        state, reason = db.execute(text('SELECT ownership_state,accounting_reason FROM print_archives WHERE print_job_id=191')).one()
        if file_owner is True:
            assert state == 'known'
            if first == 'operator_unloaded':
                assert reason == 'job_usage_unattributed'
            elif operator_first or measured is None:
                assert reason == 'attempt_already_accounted'
            else:
                assert 'archive' in db.execute(text('SELECT notes FROM spool_usage WHERE job_id=111')).scalar_one()
        else:
            assert (state, reason) == ('unresolved', 'archive_ownership_unresolved')


def test_missing_recorded_read_grant_cannot_authorize_adoption(manual, monitor_boundary, monkeypatch):
    from modules.jobs.routes import jobs_lifecycle
    from modules.notifications import job_events
    client, db = manual
    log_audit = jobs_lifecycle.log_audit

    def legacy_details(session, action, kind, identifier, details):
        if action == 'job.started':
            details['may_link'] = details.pop('may_read_print')
        return log_audit(session, action, kind, identifier, details)

    monkeypatch.setattr(jobs_lifecycle, 'log_audit', legacy_details)
    assert start(client).status_code == 200
    pid = job_events.job_started(9, 'part.gcode')
    job_events.job_completed(9, pid)
    assert db.execute(text('SELECT scheduled_job_id FROM print_jobs WHERE id=:p'), {'p': pid}).scalar_one() != 111


@pytest.mark.parametrize('protocol,state', [('moonraker', 'OFFLINE'), ('elegoo_cc2', 'IDLE')])
def test_preview_without_an_observed_print(manual, protocol, state):
    from modules.jobs.routes import jobs_crud
    client, db = manual
    db.execute(text('UPDATE printers SET api_type=:protocol,gcode_state=:state,last_seen=NULL WHERE id=9'),
               {'protocol': protocol, 'state': state})
    db.commit()
    client.app.include_router(jobs_crud.router)
    response = client.get('/jobs/111?manual_printer_id=9')
    assert response.status_code == 200
    assert response.json()['manual_print_id'] is None
    assert response.json()['manual_print_name'] is None


def test_dispatched_moonraker_end_uses_native_measurement(review_db, monitor_boundary, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from modules.notifications import event_dispatcher
    from core.registry import registry
    from modules.orders.production import OrderFulfillmentService
    from modules.printers import dispatch
    from modules.printers.monitors import moonraker_monitor
    from tests.test_contracts.dispatch_test_support import configure_dispatch

    monkeypatch.setitem(registry._providers, 'OrderFulfillmentProvider', OrderFulfillmentService())
    engine, _ = configure_dispatch(review_db, tmp_path, monkeypatch)
    names = []
    def accept(job_id, path, name, credentials):
        names.append(name)
        return True, 'Accepted'
    monkeypatch.setattr(dispatch, '_dispatch_moonraker', accept)
    monkeypatch.setattr(moonraker_monitor, 'engine', engine)
    monkeypatch.setattr(event_dispatcher, 'dispatch_alert', lambda **kwargs: None)
    review_db.execute(text("INSERT INTO filament_library(id,brand,name) VALUES (111,'Fixture','PLA')"))
    review_db.execute(text("INSERT INTO spools(id,filament_id,status,location_printer_id,remaining_weight_g,org_id) "
                           "VALUES(111,111,'active',59,100,1)"))
    review_db.commit()
    assert dispatch.dispatch_job(59, 53)[0]
    monitor = moonraker_monitor.MoonrakerMonitor(59, 'Fixture', '127.0.0.1')
    status = SimpleNamespace(filename=names[0], total_layers=10, bed_target=60, nozzle_target=200,
                             filament_used_mm=5000, error_message=None)
    monitor._job_started(status)
    physical = monitor._current_job_db_id
    assert physical is not None
    assert review_db.execute(text('SELECT observed_print_job_id FROM dispatch_attempt_receipts '
                                  'WHERE job_id=53')).scalar_one() == physical
    monitor._job_ended('completed', status)
    assert review_db.execute(text('SELECT status FROM jobs WHERE id=53')).scalar_one() == 'completed'
    assert review_db.execute(text('SELECT remaining_weight_g FROM spools WHERE id=111')).scalar_one() == pytest.approx(85.1)
    assert review_db.execute(text('SELECT print_job_id,weight_used_g FROM spool_usage WHERE job_id=53')).all() == [
        (physical, 14.9)]


@pytest.mark.parametrize('job_id', [None, 111])
def test_monitor_owns_filament_without_a_hand_run(manual, job_id):
    from modules.jobs.completion_materials import deduct_manual_print_end
    _, db = manual
    assert deduct_manual_print_end(db.connection(), job_id, 9, 191, None) is None


def test_assigned_pending_cc2_job_offers_manual_dispatch(manual):
    from modules.jobs.routes import jobs_crud
    from modules.printers import support_levels
    from modules.printers.models import Printer
    client, db = manual
    client.app.include_router(jobs_crud.router)
    db.execute(text("UPDATE jobs SET printer_id=9,target_filter='9' WHERE id=111"))
    db.commit()
    job = client.get('/jobs/111').json()
    assert job['status'] == 'pending' and job['experimental_manual_dispatch'] is True
    assert not job.get('dispatch_unavailable')
    assert job['experimental_dispatch_disabled_reason'] == support_levels.CC2_DISPATCH_REFUSAL.partition(': ')[2]
    support_levels.set_experimental_enabled(db, db.get(Printer, 9), False, 3, send_jobs=True)
    db.commit()
    enabled = client.get('/jobs/111').json()
    assert enabled['experimental_manual_dispatch'] and 'experimental_dispatch_disabled_reason' not in enabled
    db.execute(text("UPDATE printers SET api_type='moonraker' WHERE id=9"))
    db.commit()
    assert 'experimental_manual_dispatch' not in client.get('/jobs/111').json()
