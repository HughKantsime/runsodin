"""cert-D jobsC: capture the actual HTTP producer shapes the Jobs/Timeline/Analytics UI consumes.

One owned SQLite scenario (real bootstrap schema, real FastAPI routers, no printers contacted)
is driven through the exact request bodies the SPA sends; every response is written to
frontend/src/test-fixtures/certD-jobsC-wire.json for the *.certDjobsC.cert.test.tsx consumers.
The fixture is regenerated on every run (some analytics values depend on the wall clock),
and the load-bearing producer values are asserted here before the file is written.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_archive_reprint_behavior import reprint_client  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401
from tests.test_contracts.cert_D_capture import publish

# Exercises Pro-gated routes (cert-fix-G tier gates): run under a real signed license.
pytestmark = pytest.mark.usefixtures("pro_license")

FIXTURE = Path(__file__).resolve().parents[2] / 'frontend/src/test-fixtures/certD-jobsC-wire.json'
CREATED = '2026-10-01 08:00:00'
# A committed 16x16 red PNG. Encoding one at run time would make these bytes depend on the zlib build.
THUMBNAIL_PNG = 'iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAIUlEQVR4nGP8z0AaYCJRPcOoBmIAE1GqkMCoBmIAyaEEAEAuAR9UPEsJAAAAAElFTkSuQmCC'


def seed(db, stored_file):
    # Raw fixture printers lack ORM defaults; give them the values the create route would.
    db.execute(text("UPDATE printers SET slot_count=COALESCE(slot_count,1),tags=COALESCE(tags,'[]'),"
                    "timelapse_enabled=COALESCE(timelapse_enabled,0),shared=COALESCE(shared,0)"))
    db.execute(text("INSERT INTO products(id,name) VALUES(901,'CertC product')"))
    db.execute(text("INSERT INTO orders(id,order_number,status) VALUES(901,'CERTC-901','pending')"))
    db.execute(text("INSERT INTO order_items(id,order_id,product_id,quantity) VALUES(901,901,901,1)"))
    db.execute(text("INSERT INTO print_files(id,model_id,filename,original_filename,stored_path,org_id,thumbnail_b64) "
                    "VALUES(301,101,'certc.3mf','certc.3mf',:path,1,:image)"),
               {'path': str(stored_file), 'image': THUMBNAIL_PNG})
    rows = [
        # id, name, status, printer, due, sched_start, sched_end, act_start, act_end, order_item, created, duration, file
        (201, 'CertC adhoc pending A', 'pending', None, '2026-10-10 00:00:00', None, None, None, None, None, '2026-10-01 08:00:00', 2.0, None),
        (202, 'CertC adhoc pending B', 'pending', None, '2026-10-20 00:00:00', None, None, None, None, None, '2026-10-01 09:00:00', 1.5, None),
        (203, 'CertC order scheduled', 'scheduled', 10, None, '2026-10-12 02:00:00', '2026-10-12 05:00:00', None, None, 901, '2026-10-01 10:00:00', 3.0, None),
        (204, 'CertC printing', 'printing', 9, '2026-10-09 00:00:00', '2026-10-12 06:00:00', '2026-10-12 09:00:00', '2026-10-12 06:00:00', None, None, '2026-10-01 11:00:00', 3.0, None),
        (205, 'CertC completed overdue', 'completed', 9, '2026-10-09 00:00:00', '2026-10-11 10:00:00', '2026-10-11 12:00:00', '2026-10-11 10:00:00', '2026-10-11 12:30:00', None, '2026-10-01 12:00:00', 2.0, 301),
        (206, 'CertC failed clog', 'failed', 10, None, '2026-10-11 13:00:00', '2026-10-11 14:00:00', '2026-10-11 13:00:00', '2026-10-11 13:45:00', None, '2026-10-01 13:00:00', 1.0, 301),
    ]
    # Eight more terminal outcomes so the recent grid must choose the newest eight of eleven.
    for offset in range(8):
        identifier = 210 + offset
        end_hour = 1 + offset  # 2026-10-10 01:00 .. 08:00, all older than 205/206
        rows.append((identifier, f'CertC history {offset}', 'failed' if offset % 3 == 0 else 'completed', 9,
                     None, None, None, f'2026-10-10 00:00:00', f'2026-10-10 {end_hour:02d}:00:00', None,
                     '2026-10-01 14:00:00', 1.0, None))
    for r in rows:
        db.execute(text(
            "INSERT INTO jobs(id,item_name,status,printer_id,due_date,scheduled_start,scheduled_end,actual_start,actual_end,"
            "order_item_id,created_at,updated_at,duration_hours,print_file_id,model_id,charged_to_org_id,charged_to_user_id,"
            "quantity,priority,hold,is_locked,filament_type) "
            "VALUES(:id,:name,:status,:printer,:due,:ss,:se,:as_,:ae,:oi,:created,:created,:dur,:file,101,1,3,1,3,0,0,'PLA')"),
            dict(zip(['id', 'name', 'status', 'printer', 'due', 'ss', 'se', 'as_', 'ae', 'oi', 'created', 'dur', 'file'], r)))
    db.execute(text("UPDATE jobs SET fail_reason='adhesion' WHERE id IN (210,213)"))
    db.execute(text("UPDATE jobs SET created_at=:c,updated_at=:c WHERE id IN (13,101)"), {'c': CREATED})
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fixture SQL
    db.execute(text("UPDATE jobs SET ams_mapping='[0]' WHERE id=204"))
    db.commit()


@pytest.fixture
def wire_client(reprint_client, review_db):  # noqa: F811
    from modules.jobs.routes import router as jobs_router
    from modules.jobs import scheduler_routes
    from modules.printers import routes_crud
    from modules.reporting.routes import analytics, exports
    from modules.organizations import routes_permissions
    from core.errors import OdinError
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    base, identity, source = reprint_client
    # Production order: the jobs package registers static paths before /jobs/{job_id}.
    app = FastAPI()
    for router in (jobs_router, scheduler_routes.router, routes_crud.router, analytics.router, exports.router,
                   routes_permissions.router):
        app.include_router(router)
    app.dependency_overrides = base.app.dependency_overrides
    # Same envelope handler core/app.py registers for agent-surface routes (cancel).
    app.add_exception_handler(OdinError, lambda request, exc: JSONResponse(status_code=exc.status, content=exc.to_envelope()))
    client = TestClient(app, raise_server_exceptions=False)
    stored_file = source.with_name('certc.3mf')
    stored_file.write_bytes(source.read_bytes())
    seed(review_db, stored_file)
    return client, identity, review_db


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def test_capture_jobs_queue_timeline_recent_and_failure_wire(wire_client):
    client, identity, db = wire_client
    wire = {'scope': 'Owned synthetic SQLite scenario; real routers; operator id 3 org 1; no printer contacted',
            'me_operator': {'id': 3, 'group_id': 1, 'role': 'operator', 'username': 'admin'},
            'me_viewer': {'id': 1, 'group_id': 1, 'role': 'viewer', 'username': 'student'}}
    wire['permissions'] = ok(client.get('/permissions'))
    assert wire['permissions']['action_access']['jobs.edit'] == ['admin', 'operator']
    wire['printers'] = ok(client.get('/printers', params={'active_only': 'true'}))
    assert sorted(p['id'] for p in wire['printers']) == [9, 10]

    wire['jobs_before'] = ok(client.get('/jobs'))
    queue = [j['id'] for j in wire['jobs_before'] if j['status'] in ('pending', 'scheduled')]
    assert queue == [201, 202, 203]
    # Jobs.tsx: drag B (202) onto A (201) -> splice gives [202,201,203].
    wire['reorder_request'] = {'job_ids': [202, 201, 203]}
    wire['reorder_response'] = ok(client.patch('/jobs/reorder', json=wire['reorder_request']))
    assert wire['reorder_response'] == {'reordered': 3}
    db.expire_all()
    assert db.execute(text('SELECT id,queue_position FROM jobs WHERE id IN (201,202,203) ORDER BY queue_position')).all() == [(202, 0), (201, 1), (203, 2)]
    wire['jobs_after_reorder'] = ok(client.get('/jobs'))

    # FailureReasonModal -> updateJobFailure(jobId, reason, notes) body.
    wire['failure_reasons'] = ok(client.get('/failure-reasons'))
    wire['failure_request'] = {'fail_reason': 'clog', 'fail_notes': 'Synthetic nozzle clog at layer 12'}
    wire['failure_response'] = ok(client.patch('/jobs/206/failure', json=wire['failure_request']))
    assert tuple(db.execute(text('SELECT fail_reason,fail_notes,status FROM jobs WHERE id=206')).one()) == ('clog', 'Synthetic nozzle clog at layer 12', 'failed')

    # EditJobModal.handleSubmit body for job 202 after: name, priority 1, printer 9, notes changed.
    wire['edit_request'] = {'item_name': 'CertC adhoc pending B edited', 'quantity': 2, 'priority': 1, 'duration_hours': 1.5,
                            'colors_required': None, 'filament_type': 'PLA', 'notes': 'Synthetic edited notes',
                            'due_date': '2026-10-21', 'pinned_printer_id': 9}
    wire['edit_response'] = ok(client.patch('/jobs/202', json=wire['edit_request']))
    db.execute(text("UPDATE jobs SET updated_at=:c"), {'c': CREATED}); db.commit()
    saved = db.execute(text('SELECT item_name,quantity,priority,duration_hours,filament_type,notes,due_date,target_filter,status FROM jobs WHERE id=202')).one()
    assert tuple(saved)[:6] == ('CertC adhoc pending B edited', 2, 1, 1.5, 'PLA', 'Synthetic edited notes')
    assert str(saved.due_date).startswith('2026-10-21') and saved.target_filter == '9' and saved.status == 'pending'
    # Clearing the pin from the edit modal (null = any printer) is honoured.
    cleared = ok(client.patch('/jobs/202', json={'pinned_printer_id': None}))
    assert cleared['pinned_printer_id'] is None
    ok(client.patch('/jobs/202', json={'pinned_printer_id': 9}))
    wire['jobs_after'] = ok(client.get('/jobs'))

    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,job_name,status,started_at,ended_at) "
                    "VALUES(305,9,205,'part.gcode','completed','2026-10-11 10:00:00','2026-10-11 12:30:00')"))
    db.commit()
    wire['timeline'] = ok(client.get('/timeline', params={'start_date': '2026-10-12T00:00:00', 'days': 1}))
    assert {(s['job_id'], s['printer_id']) for s in wire['timeline']['slots']} == {(203, 10), (204, 9)}
    wire['timeline_two_day'] = ok(client.get('/timeline', params={'start_date': '2026-10-11T00:00:00', 'days': 2}))
    assert {s['job_id'] for s in wire['timeline_two_day']['slots']} == {203, 204, 205, 206} - {206}  # failed jobs are not timeline statuses
    finished, = [s for s in wire['timeline_two_day']['slots'] if s['job_id'] == 205 or s['mqtt_job_id'] == 305]
    assert (finished['job_id'], finished['mqtt_job_id'], finished['end']) == (205, 305, '2026-10-11T12:30:00')
    wire['job_205'] = ok(client.get('/jobs/205'))
    assert (wire['job_205']['duration_hours'], wire['job_205']['actual_start'], wire['job_205']['actual_end']) == (2.0, '2026-10-11T10:00:00', '2026-10-11T12:30:00')
    assert wire['job_205']['ams_mapping'] is None
    wire['job_204'] = ok(client.get('/jobs/204'))
    assert wire['job_204']['ams_mapping'] == [0]
    wire['job_203'] = ok(client.get('/jobs/203'))

    wire['recent_terminal'] = ok(client.get('/jobs/recent-terminal'))
    assert [r['id'] for r in wire['recent_terminal']] == [206, 205, 217, 216, 215, 214, 213, 212]
    assert wire['recent_terminal'][0]['thumbnail_data'] == 'data:image/png;base64,' + THUMBNAIL_PNG
    assert wire['recent_terminal'][1]['duration_seconds'] == 9000.0

    wire['failure_analytics'] = ok(client.get('/analytics/failures', params={'days': 365}))
    wire['analytics'] = ok(client.get('/analytics', params={'days': 365}))
    wire['time_accuracy'] = ok(client.get('/analytics/time-accuracy', params={'days': 365}))
    # Cancel refuses a printing job; Jobs.tsx 'markFailed' uses POST /jobs/{id}/fail instead.
    cancel = client.post('/jobs/204/cancel')
    assert cancel.status_code == 400
    wire['cancel_printing_status'] = cancel.status_code
    wire['cancel_printing_response'] = cancel.json()
    wire['fail_printing_response'] = ok(client.post('/jobs/204/fail'))
    assert wire['fail_printing_response']['status'] == 'failed'
    wire['repeat_response'] = ok(client.post('/jobs/206/repeat'))
    assert wire['repeat_response']['original_job_id'] == 206
    # A job pinned to printer 10, then that printer deactivated: pending with a visible reason.
    pinned = ok(client.post('/jobs', json={'item_name': 'CertC pinned blocked', 'duration_hours': 1, 'printer_id': 10}), 201)
    db.execute(text('UPDATE printers SET is_active=0 WHERE id=10')); db.commit()
    wire['pinned_blocked_job'] = ok(client.get(f"/jobs/{pinned['id']}"))
    assert (wire['pinned_blocked_job']['pinned_printer_id'], wire['pinned_blocked_job']['pinned_printer_issue']) == (10, 'pinned_printer_inactive')
    db.execute(text('UPDATE printers SET is_active=1 WHERE id=10')); db.commit()
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    publish(FIXTURE, wire, indent=1, volatile={'utilization_pct'})  # hours over a wall-clock window


@pytest.mark.parametrize('capture', ['job_203', 'job_204', 'job_205', 'pinned_blocked_job'])
def test_captured_job_detail_without_selected_printer_has_empty_preview(capture):
    detail = json.loads(FIXTURE.read_text())[capture]
    assert (detail['manual_print_id'], detail['manual_print_name']) == (None, None)


# ---------------- F04-4.3-01 drag-and-drop reorder (backend) ----------------

def test_reorder_persists_only_pending_scheduled_and_skips_foreign(wire_client):
    client, identity, db = wire_client
    db.execute(text("INSERT INTO jobs(id,item_name,status,charged_to_org_id,quantity,hold,priority,queue_position) VALUES(299,'Foreign queue',"
                    "'pending',2,1,0,3,77)"))
    db.commit()
    response = ok(client.patch('/jobs/reorder', json={'job_ids': [203, 205, 299, 201]}))
    assert response == {'reordered': 3}  # foreign job 299 skipped; completed 205 counted but unchanged
    db.expire_all()
    rows = dict(db.execute(text('SELECT id,queue_position FROM jobs WHERE id IN (201,203,205,299)')).all())
    assert rows == {203: 0, 205: None, 299: 77, 201: 3}


@pytest.mark.parametrize('role,scopes', [('viewer', None), ('operator', ['read:jobs'])])
def test_reorder_denied_for_viewer_and_read_token_without_writes(wire_client, role, scopes):
    client, identity, db = wire_client
    identity['role'] = role
    if scopes is not None:
        identity.update(_auth_kind='user_api_token', _token_scopes=scopes)
    assert client.patch('/jobs/reorder', json={'job_ids': [202, 201]}).status_code == 403
    db.expire_all()
    assert db.execute(text('SELECT COUNT(*) FROM jobs WHERE queue_position IS NOT NULL')).scalar_one() == 0


def test_reorder_order_drives_next_auto_dispatch_selection(wire_client, monkeypatch):
    import core.db
    from modules.printers.dispatch import _get_next_scheduled_job
    client, identity, db = wire_client
    db.execute(text("UPDATE jobs SET status='scheduled',printer_id=9 WHERE id IN (201,202)"))
    db.commit()
    monkeypatch.setattr(core.db, 'engine', db.get_bind())
    ok(client.patch('/jobs/reorder', json={'job_ids': [201, 202]}))
    assert _get_next_scheduled_job(9)['id'] == 201
    ok(client.patch('/jobs/reorder', json={'job_ids': [202, 201]}))
    assert _get_next_scheduled_job(9)['id'] == 202


def test_reordered_queue_is_listed_in_reordered_order(wire_client):
    client, identity, db = wire_client
    ok(client.patch('/jobs/reorder', json={'job_ids': [202, 201, 203]}))
    listed = [j['id'] for j in ok(client.get('/jobs')) if j['status'] in ('pending', 'scheduled')]
    assert listed == [202, 201, 203]


def test_scheduler_honours_reordered_pending_queue(wire_client):
    from datetime import datetime, timezone
    from modules.jobs.scheduler import Scheduler
    client, identity, db = wire_client
    db.execute(text("UPDATE jobs SET status='completed' WHERE id NOT IN (201,202) AND status IN ('pending','scheduled','printing')"))
    db.execute(text("UPDATE jobs SET due_date=NULL,model_id=NULL,print_file_id=NULL WHERE id IN (201,202)"))
    db.execute(text("UPDATE printers SET is_active=0 WHERE id<>9"))
    db.commit()
    ok(client.patch('/jobs/reorder', json={'job_ids': [202, 201]}))
    Scheduler().run(db, start_date=datetime(2026, 10, 20, tzinfo=timezone.utc)); db.commit(); db.expire_all()
    starts = dict(db.execute(text('SELECT id,scheduled_start FROM jobs WHERE id IN (201,202)')).all())
    assert starts[202] is not None and starts[201] is not None and str(starts[202]) < str(starts[201])


@pytest.mark.parametrize('unplaced_priority', [3, None], ids=['priority-3', 'priority-null'])
def test_queue_order_is_priority_then_position_nulls_last_then_age(wire_client, monkeypatch, unplaced_priority):
    """GET /jobs, the scheduler and dispatch share one order on SQLite (PostgreSQL in the native probe)."""
    import core.db
    from modules.printers.dispatch import _get_next_scheduled_job
    client, identity, db = wire_client
    db.execute(text("UPDATE jobs SET status='completed' WHERE status IN ('pending','scheduled') AND id NOT IN (201,202,203)"))
    db.execute(text("INSERT INTO jobs(id,item_name,status,charged_to_org_id,quantity,hold,priority,created_at) "
                    "VALUES(207,'CertC urgent late','pending',1,1,0,1,'2026-10-02 00:00:00')"))
    db.commit()
    ok(client.patch('/jobs/reorder', json={'job_ids': [207, 202]}))  # positions only set for 207 and 202
    db.execute(text('UPDATE jobs SET priority=:p, queue_position=NULL WHERE id=201'), {'p': unplaced_priority}); db.commit()
    listed = [j['id'] for j in ok(client.get('/jobs', params={'status': 'pending'}))]
    # 207 (P1) beats every P3 job; among P3 the placed 202 precedes unplaced 201 despite 201 being older.
    assert listed == [207, 202, 201], listed
    # Dispatch (jobs 201/202 carry stored payloads): same rule for scheduled jobs on one printer.
    db.execute(text("UPDATE jobs SET status='scheduled', printer_id=9 WHERE id IN (201,202)")); db.commit()
    monkeypatch.setattr(core.db, 'engine', db.get_bind())
    assert _get_next_scheduled_job(9)['id'] == 202          # placed beats unplaced (NULLs last) at equal priority
    db.execute(text('UPDATE jobs SET queue_position=0 WHERE id=201')); db.execute(text('UPDATE jobs SET queue_position=5 WHERE id=202')); db.commit()
    assert _get_next_scheduled_job(9)['id'] == 201          # lower position first within the priority
    db.execute(text('UPDATE jobs SET priority=1 WHERE id=202')); db.commit()
    assert _get_next_scheduled_job(9)['id'] == 202          # priority beats position


@pytest.mark.parametrize('module_path', [
    'modules.printers.dispatch_loading',
    'modules.printers.dispatch_records',
], ids=['dispatch_loading', 'dispatch_records'])
def test_dispatch_selectors_order_priority_one_null_and_three(wire_client, monkeypatch, module_path):
    """Both dispatch selectors treat NULL priority as 3 (1 before NULL and 3; NULL ties with 3 by position)."""
    import importlib
    import core.db
    selector = importlib.import_module(module_path)._get_next_scheduled_job
    _, _, db = wire_client
    db.execute(text("UPDATE jobs SET status='completed' WHERE status='scheduled' AND id NOT IN (201,202,203)"))
    db.execute(text("UPDATE jobs SET status='scheduled', printer_id=9, priority=NULL, queue_position=1 WHERE id=201"))
    db.execute(text("UPDATE jobs SET status='scheduled', printer_id=9, priority=3, queue_position=2 WHERE id=202"))
    db.execute(text("UPDATE jobs SET status='scheduled', printer_id=9, priority=1, queue_position=9 WHERE id=203"))
    db.commit()
    monkeypatch.setattr(core.db, 'engine', db.get_bind())
    # Priority 1 beats NULL (even with a worse queue_position) and explicit 3.
    assert selector(9)['id'] == 203
    # Once priority 1 is gone, NULL (pos 1) beats explicit 3 (pos 2).
    db.execute(text("UPDATE jobs SET status='completed' WHERE id=203")); db.commit()
    assert selector(9)['id'] == 201
    # And explicit 3 with a lower position beats NULL (NULL does not outrank 3).
    db.execute(text("UPDATE jobs SET queue_position=0 WHERE id=202"))
    db.execute(text("UPDATE jobs SET queue_position=5 WHERE id=201"))
    db.commit()
    assert selector(9)['id'] == 202


@pytest.mark.parametrize('route', ['complete', 'fail', 'cancel'])
def test_terminal_transition_clears_queue_position(wire_client, route):
    client, identity, db = wire_client
    source = 'scheduled' if route == 'cancel' else 'printing'
    db.execute(text("UPDATE jobs SET status=:s, queue_position=4 WHERE id=202"), {'s': source}); db.commit()
    response = client.post(f'/jobs/202/{route}')
    assert response.status_code == 200, response.text
    db.expire_all()
    assert db.execute(text('SELECT queue_position FROM jobs WHERE id=202')).scalar_one() is None


# ---------------- F04-4.3-04 edit modal (backend) ----------------

def test_edit_denied_for_viewer_and_foreign_job_unchanged(wire_client):
    client, identity, db = wire_client
    db.execute(text("INSERT INTO jobs(id,item_name,status,charged_to_org_id,quantity,hold,priority) VALUES(298,'Foreign edit','pending',2,1,0,3)"))
    db.commit()
    assert client.patch('/jobs/298', json={'item_name': 'hijack'}).status_code == 404
    identity['role'] = 'viewer'
    assert client.patch('/jobs/202', json={'item_name': 'viewer edit', 'priority': 1}).status_code == 403
    db.expire_all()
    assert db.execute(text("SELECT item_name FROM jobs WHERE id=298")).scalar_one() == 'Foreign edit'
    assert db.execute(text("SELECT item_name,priority FROM jobs WHERE id=202")).one() == ('CertC adhoc pending B', 3)


# ---------------- F04-4.4 Print Again (backend) ----------------

@pytest.mark.parametrize('source', [205, 206])
def test_repeat_completed_or_failed_creates_fresh_pending_job_same_model_printer(wire_client, source):
    client, identity, db = wire_client
    if source == 206:
        ok(client.patch('/jobs/206/failure', json={'fail_reason': 'clog', 'fail_notes': 'x'}))
    before = db.execute(text('SELECT COUNT(*) FROM jobs')).scalar_one()
    body = ok(client.post(f'/jobs/{source}/repeat'))
    assert body['success'] is True and body['original_job_id'] == source and body['new_job_id'] != source
    db.expire_all()
    assert db.execute(text('SELECT COUNT(*) FROM jobs')).scalar_one() == before + 1
    original = db.execute(text('SELECT model_id,printer_id,item_name,quantity,priority,print_file_id FROM jobs WHERE id=:id'), {'id': source}).one()
    clone = db.execute(text('SELECT model_id,printer_id,item_name,quantity,priority,print_file_id,status,actual_start,actual_end,'
                            'fail_reason,fail_notes,scheduled_start,scheduled_end,is_locked,queue_position,submitted_by,notes '
                            'FROM jobs WHERE id=:id'), {'id': body['new_job_id']}).one()
    assert tuple(clone[:6]) == tuple(original)
    assert clone.model_id == 101 and clone.printer_id == (9 if source == 205 else 10)
    assert clone.status == 'pending'
    assert (clone.actual_start, clone.actual_end, clone.fail_reason, clone.fail_notes, clone.scheduled_start, clone.scheduled_end) == (None,) * 6
    assert clone.submitted_by == 3 and clone.notes == f'Repeat of job #{source}'
    # source unchanged
    assert db.execute(text('SELECT status FROM jobs WHERE id=:id'), {'id': source}).scalar_one() == ('completed' if source == 205 else 'failed')


@pytest.mark.parametrize('role,scopes', [('viewer', None), ('operator', ['read:jobs'])])
def test_repeat_denied_without_write_and_writes_nothing(wire_client, role, scopes):
    client, identity, db = wire_client
    identity['role'] = role
    if scopes is not None:
        identity.update(_auth_kind='user_api_token', _token_scopes=scopes)
    before = db.execute(text('SELECT COUNT(*) FROM jobs')).scalar_one()
    assert client.post('/jobs/205/repeat').status_code == 403
    assert db.execute(text('SELECT COUNT(*) FROM jobs')).scalar_one() == before


# ---------------- F04-4.5-01 failure logging (backend) ----------------

def test_failure_reasons_include_advertised_categories(wire_client):
    client, identity, db = wire_client
    reasons = {r['value']: r['label'] for r in ok(client.get('/failure-reasons'))}
    assert reasons['clog'] == 'Nozzle Clog' and reasons['adhesion'] == 'Bed Adhesion Failure' and reasons['filament_tangle'] == 'Filament Tangle'
    assert len(reasons) == 12 and 'other' in reasons


def test_failure_info_only_on_failed_jobs_and_operator_only(wire_client):
    client, identity, db = wire_client
    assert client.patch('/jobs/205/failure', json={'fail_reason': 'clog'}).status_code == 400
    identity['role'] = 'viewer'
    assert client.patch('/jobs/206/failure', json={'fail_reason': 'clog'}).status_code == 403
    db.expire_all()
    assert db.execute(text('SELECT fail_reason FROM jobs WHERE id IN (205,206) ORDER BY id')).scalars().all() == [None, None]


def test_printing_job_cannot_be_cancelled_into_failure_flow(wire_client):
    """Cancel refuses a printing job; the dedicated fail route (used by Jobs.tsx 'markFailed') works."""
    client, identity, db = wire_client
    response = client.post('/jobs/204/cancel')
    assert response.status_code == 400, response.text
    db.expire_all()
    assert db.execute(text('SELECT status FROM jobs WHERE id=204')).scalar_one() == 'printing'
    # The dedicated fail route works; Jobs.tsx 'Mark job failed' calls it.
    assert ok(client.post('/jobs/204/fail'))['status'] == 'failed'


def test_saved_failure_reason_is_returned_by_queue_list(wire_client):
    client, identity, db = wire_client
    ok(client.patch('/jobs/206/failure', json={'fail_reason': 'clog', 'fail_notes': 'n'}))
    row = next(j for j in ok(client.get('/jobs')) if j['id'] == 206)
    assert row.get('fail_reason') == 'clog' and row.get('fail_notes') == 'n'


# ---------------- F04-4.5-02 failure analytics (backend) ----------------

def test_failure_analytics_groups_by_printer_model_filament_and_reason(wire_client):
    client, identity, db = wire_client
    ok(client.patch('/jobs/206/failure', json={'fail_reason': 'clog', 'fail_notes': 'n'}))
    data = ok(client.get('/analytics/failures', params={'days': 365}))
    # terminal: 101 c (printer 9, no filament), 205 c, 206 f(clog, printer 10), 210..217 with 210/213/216 failed
    assert data['total_failed'] == 4 and data['total_completed'] == 7 and data['overall_success_rate'] == 63.6
    printers = {p['name']: p for p in data['by_printer']}
    assert (printers['P1S-09']['completed'], printers['P1S-09']['failed'], printers['P1S-09']['success_rate']) == (7, 3, 70.0)
    assert (printers['P1S-10']['completed'], printers['P1S-10']['failed'], printers['P1S-10']['success_rate']) == (0, 1, 0.0)
    assert printers['P1S-09']['mtbf_hours'] == 3.0  # failures end 01:00, 04:00, 07:00
    model = next(m for m in data['by_model'] if m['name'] == 'Original model')
    assert (model['completed'], model['failed'], model['success_rate']) == (7, 4, 63.6)
    assert {r['reason']: r['count'] for r in data['top_failure_reasons']} == {'adhesion': 2, 'clog': 1, 'unspecified': 1}
    assert data['top_failure_reasons'][0] == {'reason': 'adhesion', 'count': 2}
    assert sorted(data['by_filament'], key=lambda f: f['type']) == [{'type': 'PLA', 'completed': 6, 'failed': 4, 'stopped': 0, 'did_not_complete': 4, 'failure_rate': 40.0}, {'type': 'unknown', 'completed': 1, 'failed': 0, 'stopped': 0, 'did_not_complete': 0, 'failure_rate': 0.0}]


# ---------------- F04-4.7 time tracking (backend) ----------------

def test_start_and_complete_record_actual_interval_without_touching_estimate(wire_client):
    client, identity, db = wire_client
    db.execute(text("UPDATE jobs SET status='scheduled',printer_id=9,duration_hours=2.25 WHERE id=201")); db.commit()
    started = ok(client.post('/jobs/201/start'))
    assert started['status'] == 'printing' and started['actual_start'] is not None
    done = ok(client.post('/jobs/201/complete'))
    assert done['status'] == 'completed' and done['actual_end'] is not None
    assert done['duration_hours'] == 2.25  # slicer/estimate field retained by the HTTP lifecycle
    assert done['actual_end'] >= done['actual_start']


def test_jobs_export_carries_estimate_and_actual_start_end(wire_client):
    import csv, io
    client, identity, db = wire_client
    response = client.get('/export/jobs', params={'status': 'completed'})
    assert response.status_code == 200 and response.headers['content-type'].startswith('text/csv')
    rows = list(csv.DictReader(io.StringIO(response.text)))
    row = next(r for r in rows if r['ID'] == '205')
    assert row['Duration (hrs)'] == '2.0'
    assert row['Actual Start'].startswith('2026-10-11T10:00:00') and row['Actual End'].startswith('2026-10-11T12:30:00')
    assert 'Actual Duration' not in rows[0]  # actual duration is derivable (start/end), not a column


# ---------------- F04-4.8 timeline (backend) ----------------

@pytest.fixture
def timeline_print(wire_client, monkeypatch):
    from modules.jobs import scheduler_routes

    class Clock(datetime):
        current = datetime(2026, 10, 12, 8, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(scheduler_routes, 'datetime', Clock)
    client, _, db = wire_client
    db.execute(text("UPDATE jobs SET colors_required='red,blue',due_date='2026-10-12 10:00:00' WHERE id=204"))

    def slots(now=Clock.current):
        Clock.current = now
        db.commit()
        data = ok(client.get('/timeline', params={'start_date': '2026-10-12T00:00:00Z', 'days': 1}))
        return [s for s in data['slots'] if s['job_id'] != 203]

    return db, slots


@pytest.mark.parametrize('remaining,scheduled_end,expected', [
    (150, '09:00', '10:30'), (None, '09:00', '09:00'), (None, '07:00', '08:00'), (0, '09:00', '08:00'),
])
def test_timeline_running_print_uses_job_identity_and_live_end(timeline_print, remaining, scheduled_end, expected):
    db, slots = timeline_print
    db.execute(text("UPDATE jobs SET scheduled_end=:end WHERE id=204"), {'end': f'2026-10-12 {scheduled_end}:00'})
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,job_name,status,started_at,remaining_minutes) "
                    "VALUES(304,9,204,'part.gcode','running','2026-10-12 06:25:00',:remaining)"), {'remaining': remaining})
    slot, = slots()
    assert (slot['job_id'], slot['mqtt_job_id'], slot['printer_id']) == (204, 304, 9)
    assert (slot['display_name'], slot['colors'], slot['status']) == ('CertC printing', ['red', 'blue'], 'printing')
    assert (slot['start'], slot['end']) == ('2026-10-12T06:25:00', f'2026-10-12T{expected}:00')
    assert slot['deadline_state'] == ('late' if remaining == 150 else None)


def test_timeline_only_latest_attempt_gets_queue_job(timeline_print):
    db, slots = timeline_print
    db.execute(text("UPDATE jobs SET status='completed',actual_end='2026-10-12 10:30:00' WHERE id=204"))
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at,ended_at) VALUES "
                    "(304,9,204,'completed','2026-10-12 07:35:00','2026-10-12 10:30:00'),"
                    "(305,9,204,'failed','2026-10-12T06:15:00Z','2026-10-12T07:00:00Z')"))
    rows = slots()
    assert len(rows) == 2
    latest, earlier = sorted(rows, key=lambda s: s['mqtt_job_id'])
    assert (latest['job_id'], latest['status'], latest['deadline_state']) == (204, 'completed', 'late')
    assert (latest['start'], latest['end']) == ('2026-10-12T07:35:00', '2026-10-12T10:30:00')
    assert (earlier['job_id'], earlier['status'], earlier['colors']) == (None, 'failed', [])
    assert (earlier['start'], earlier['end']) == ('2026-10-12T06:15:00', '2026-10-12T07:00:00')


def test_timeline_tied_starts_use_newest_id_and_never_end_before_start(timeline_print):
    db, slots = timeline_print
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at,ended_at,remaining_minutes) VALUES "
                    "(304,9,204,'failed','2026-10-12 08:05:00','2026-10-12 08:05:00',NULL),"
                    "(305,9,204,'running','2026-10-12T08:05:00Z',NULL,1)"))
    retry, = [s for s in slots() if s['job_id'] == 204]
    assert retry['mqtt_job_id'] == 305
    assert retry['end'] == retry['start'] == '2026-10-12T08:05:00'


def test_timeline_attempts_outside_window_leave_job_unchanged(timeline_print):
    db, slots = timeline_print
    original = slots()
    db.execute(text("INSERT INTO print_jobs(printer_id,scheduled_job_id,status,started_at,ended_at) VALUES "
                    "(9,204,'failed','2026-10-11 23:00:00','2026-10-12T00:00:00Z'),"
                    "(9,204,'completed','2026-10-13 00:00:00','2026-10-13 01:00:00')"))
    assert slots() == original


def test_timeline_retry_after_window_keeps_live_deadline_and_failed_print(timeline_print):
    db, slots = timeline_print
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at,ended_at,remaining_minutes) VALUES "
                    "(304,9,204,'failed','2026-10-12 06:15:00','2026-10-12 07:00:00',NULL),"
                    "(305,9,204,'running','2026-10-13 00:15:00',NULL,90)"))
    rows = slots(now=datetime(2026, 10, 13, 1, tzinfo=timezone.utc))
    assert len(rows) == 2
    job, = [s for s in rows if s['job_id'] == 204]
    assert (job['mqtt_job_id'], job['start'], job['end']) == (None, '2026-10-12T06:00:00', '2026-10-12T09:00:00')
    assert (job['ready_at'], job['deadline_state']) == ('2026-10-13T02:30:00', 'late')
    failed, = [s for s in rows if s['job_id'] is None]
    assert (failed['mqtt_job_id'], failed['status'], failed['colors']) == (304, 'failed', [])


def test_timeline_completed_retry_after_window_never_merges_older_ended_print(timeline_print):
    db, slots = timeline_print
    db.execute(text("UPDATE jobs SET status='completed',actual_end='2026-10-13 01:00:00' WHERE id=204"))
    planned, = slots()
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at,ended_at) VALUES "
                    "(304,9,204,'failed','2026-10-12 06:15:00','2026-10-12 07:00:00'),"
                    "(305,9,204,'completed','2026-10-13 00:15:00','2026-10-13 01:00:00')"))
    rows = slots()
    assert len(rows) == 2 and planned in rows
    failed, = [s for s in rows if s['job_id'] is None]
    assert (failed['mqtt_job_id'], failed['status']) == (304, 'failed')


def test_timeline_requeued_job_keeps_its_plan_and_can_move(timeline_print, wire_client):
    db, slots = timeline_print
    client, _, _ = wire_client
    db.execute(text("UPDATE jobs SET status='scheduled',actual_start=NULL WHERE id=204"))
    planned, = slots()
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at,ended_at) VALUES "
                    "(304,9,204,'failed','2026-10-12 03:00:00','2026-10-12 04:00:00')"))
    rows = slots()
    assert len(rows) == 2 and planned in rows
    failed, = [s for s in rows if s['job_id'] is None]
    assert (failed['mqtt_job_id'], failed['status'], failed['start']) == (304, 'failed', '2026-10-12T03:00:00')
    ok(client.patch('/jobs/204/move', json={'printer_id': 9, 'scheduled_start': '2026-10-12T12:00:00Z'}))
    moved, = [s for s in slots() if s['job_id'] == 204]
    assert (moved['start'], moved['mqtt_job_id']) == ('2026-10-12T12:00:00', None)


def test_timeline_printing_job_stays_separate_from_ended_attempt(timeline_print):
    db, slots = timeline_print
    planned, = slots()
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at,ended_at) VALUES "
                    "(304,9,204,'completed','2026-10-12 06:15:00','2026-10-12 07:00:00')"))
    rows = slots()
    assert len(rows) == 2 and planned in rows
    ended, = [s for s in rows if s['job_id'] is None]
    assert (ended['mqtt_job_id'], ended['status']) == (304, 'completed')


def test_timeline_sqlite_standalone_print_finished_on_first_day(timeline_print):
    db, slots = timeline_print
    db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at,ended_at) VALUES "
                    "(304,9,'completed','2026-10-12 01:00:00','2026-10-12 02:00:00')"))
    finished, = [s for s in slots() if s['job_id'] is None]
    assert (finished['mqtt_job_id'], finished['status']) == (304, 'completed')
    assert (finished['start'], finished['end']) == ('2026-10-12T01:00:00', '2026-10-12T02:00:00')


def test_timeline_print_started_after_the_clock_was_read_does_not_end_before_it_starts(timeline_print):
    db, slots = timeline_print
    db.execute(text("INSERT INTO print_jobs(id,printer_id,job_name,status,started_at) "
                    "VALUES(305,9,'late.gcode','running','2026-10-12 08:00:01')"))
    tracked, = [s for s in slots() if s['mqtt_job_id'] == 305]
    assert (tracked['start'], tracked['end']) == ('2026-10-12T08:00:01', '2026-10-12T08:00:01')


@pytest.mark.parametrize('link,printer', [(None, 9), (204, 10), (204, 11)])
def test_timeline_unlinked_other_printer_or_hidden_print(timeline_print, link, printer):
    db, slots = timeline_print
    job, = slots()
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,job_name,status,started_at,remaining_minutes) "
                    "VALUES(304,:printer,:link,'part.gcode','running','2026-10-12 06:25:00',150)"),
               {'printer': printer, 'link': link})
    rows = slots()
    assert job in rows
    if printer == 11:  # private to another organization
        assert rows == [job]
    else:
        assert len(rows) == 2
        tracked, = [s for s in rows if s['job_id'] is None]
        assert (tracked['mqtt_job_id'], tracked['printer_id'], tracked['colors']) == (304, printer, [])
        assert (tracked['start'], tracked['end']) == ('2026-10-12T06:25:00', '2026-10-12T08:00:00')


@pytest.mark.parametrize('job', [205, 204])
def test_timeline_print_without_in_range_visible_job(timeline_print, job):
    db, slots = timeline_print
    # Job 205 was scheduled yesterday. Job 204 belongs to a different organization on a visible printer.
    db.execute(text("UPDATE jobs SET charged_to_org_id=2 WHERE id=204"))
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,job_name,status,started_at) "
                    "VALUES(304,9,:job,'part.gcode','running','2026-10-12 06:25:00')"), {'job': job})
    slot, = slots()
    assert (slot['job_id'], slot['mqtt_job_id'], slot['colors'], slot['deadline_state']) == (None, 304, [], None)
    assert slot['display_name'] not in ('CertC printing', 'CertC completed overdue')
    assert slot['end'] == '2026-10-12T08:00:00'


def test_timeline_places_jobs_on_printers_and_hides_foreign(wire_client):
    client, identity, db = wire_client
    db.execute(text("INSERT INTO jobs(id,item_name,status,printer_id,scheduled_start,scheduled_end,charged_to_org_id,quantity,hold,priority) "
                    "VALUES(297,'Foreign timeline','scheduled',11,'2026-10-12 01:00:00','2026-10-12 02:00:00',2,1,0,3)"))
    db.commit()
    data = ok(client.get('/timeline', params={'start_date': '2026-10-12T00:00:00', 'days': 1}))
    assert data['slot_duration_minutes'] == 30
    assert sorted(p['id'] for p in data['printers']) == [9, 10]
    slots = {s['job_id']: s for s in data['slots']}
    assert set(slots) == {203, 204}
    assert (slots[203]['printer_name'], slots[203]['start'][:19], slots[203]['end'][:19]) == ('P1S-10', '2026-10-12T02:00:00', '2026-10-12T05:00:00')
    assert (slots[204]['printer_name'], slots[204]['start'][:19], slots[204]['end'][:19]) == ('P1S-09', '2026-10-12T06:00:00', '2026-10-12T09:00:00')
    # completed 205 is on 10-11: outside a 1-day window starting 10-12
    assert 205 not in slots


def test_archive_reprint_pins_the_chosen_printer(reprint_client, review_db):  # noqa: F811
    from modules.jobs.pinning import pinned_printer_id
    client, identity, source = reprint_client
    response = client.post('/archives/101/reprint', json={'printer_id': 9})
    assert response.status_code == 200, response.text
    review_db.expire_all()
    row = review_db.execute(text('SELECT target_type,target_filter FROM jobs WHERE id=:id'), {'id': response.json()['job_id']}).one()
    assert pinned_printer_id(*row) == 9


@pytest.mark.parametrize('role', ['admin', 'operator', 'viewer'])
def test_ams_mapping_read_contract_and_rbac(wire_client, role):
    client, identity, db = wire_client
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fixture SQL
    db.execute(text("UPDATE jobs SET ams_mapping='[0]' WHERE id=205"))
    db.commit()
    identity['role'] = role
    assert ok(client.get('/jobs/205'))['ams_mapping'] == [0]
    # The same field never grants access to another organization's job.
    identity['group_id'] = 2
    assert client.get('/jobs/205').status_code in (403, 404)


def test_job_detail_preserves_defaults_for_finished_work(wire_client):
    client, _, _ = wire_client
    detail = ok(client.get('/jobs/205'))
    assert detail['ams_mapping_editable'] is False
    assert detail['move_printer_ids'] is None


@pytest.mark.parametrize('binding,offered', [(None, [9, 19]), (9, [9])])
def test_move_choices_for_bound_and_unbound_jobs(wire_client, binding, offered):
    from core.print_file_binding import bind_file
    client, _, db = wire_client
    db.execute(text("UPDATE jobs SET print_file_id=301 WHERE id=201"))
    if binding:
        bind_file(db, 301, binding)
    db.execute(text("UPDATE printers SET is_active=FALSE WHERE id=10"))
    db.execute(text("INSERT INTO printers(id,name,org_id,shared,is_active,api_type,model) VALUES "
                    "(18,'Private',2,FALSE,TRUE,'moonraker','Voron'),"
                    "(19,'Shared',2,TRUE,TRUE,'moonraker','Voron')"))
    db.commit()
    ids = ok(client.get('/jobs/201'))['move_printer_ids']
    assert ids == offered
    for printer_id in (9, 18, 19):
        response = client.patch('/jobs/201/move', json={
            'printer_id': printer_id, 'scheduled_start': '2026-12-20T12:00:00Z'})
        if printer_id in ids:
            ok(response)
        else:
            assert response.status_code in (404, 409), response.text


def test_private_file_binding_has_no_move_choices(wire_client):
    from core.print_file_binding import bind_file
    client, _, db = wire_client
    db.execute(text("INSERT INTO printers(id,name,org_id,shared,is_active) VALUES (18,'Private',2,FALSE,TRUE)"))
    db.execute(text("UPDATE jobs SET print_file_id=301 WHERE id=203"))
    bind_file(db, 301, 18)
    db.commit()
    assert ok(client.get('/jobs/203'))['move_printer_ids'] == []


def test_job_token_only_sees_move_choices_it_can_identify(wire_client):
    client, identity, _ = wire_client
    identity.update(_auth_kind='user_api_token', _token_scopes=['read:jobs', 'write:jobs'])
    assert ok(client.get('/jobs/203'))['move_printer_ids'] == [10]
    identity['_token_scopes'].append('read:printers')
    assert ok(client.get('/jobs/203'))['move_printer_ids'] == [9, 10]
