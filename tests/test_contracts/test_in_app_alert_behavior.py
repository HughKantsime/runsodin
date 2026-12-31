"""Real alert HTTP persistence, ownership and token-scope acceptance."""
from datetime import datetime, timedelta
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from sqlalchemy import text
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_session


@pytest.fixture
def review_db(native_engine):
    with review_session(native_engine) as db:
        yield db


@pytest.fixture
def alert_client(review_db):
    from core.db import get_db
    from core.dependencies import get_current_user
    from core.errors import OdinError
    from core.base import AlertType, AlertSeverity
    from modules.notifications.models import Alert
    from modules.notifications.routes import alerts
    app=FastAPI();app.include_router(alerts.router)
    @app.exception_handler(OdinError)
    async def error(request,exc):return JSONResponse(status_code=exc.status,content=exc.to_envelope())
    def db_session():
        with Session(review_db.get_bind()) as db:yield db
    user={'id':3,'role':'admin','group_id':1,'is_active':True}
    app.dependency_overrides[get_db]=db_session
    app.dependency_overrides[get_current_user]=lambda:user
    now=datetime(2026,10,11,12)
    for id,uid,kind,severity,read in [
        (701,3,AlertType.PRINT_COMPLETE,AlertSeverity.INFO,False),
        (702,3,AlertType.PRINT_FAILED,AlertSeverity.CRITICAL,False),
        (703,3,AlertType.SPOOL_LOW,AlertSeverity.WARNING,True),
        (704,5,AlertType.PRINT_FAILED,AlertSeverity.CRITICAL,False),
    ]:
        review_db.add(Alert(id=id,user_id=uid,alert_type=kind,severity=severity,title=f'Synthetic alert {id}',is_read=read,created_at=now+timedelta(seconds=id)))
    review_db.commit()
    with TestClient(app) as client:yield client,user

@pytest.mark.parametrize('query,ids',[
    ('',[703,702,701]),('?severity=critical',[702]),('?alert_type=print_complete',[701]),
    ('?is_read=false',[702,701]),('?is_read=true',[703]),('?limit=1&offset=1',[702]),
    ('?severity=critical&is_read=true',[]),
])
def test_list_filters_pagination_order_and_ownership(alert_client,query,ids):
    client,user=alert_client
    response=client.get('/alerts'+query)
    assert response.status_code==200
    assert [row['id'] for row in response.json()]==ids


def test_cursor_pages_use_response_precision_and_id_tiebreaker(alert_client, review_db):
    from modules.notifications.models import Alert
    from tests.test_contracts.test_controlled_request_fast_path import statements
    client, _ = alert_client
    base = datetime(2026, 11, 1, 12)
    for identifier, micros in [(810, 2), (809, 2), (811, 1), (813, 0), (812, 0)]:
        review_db.add(Alert(id=identifier, user_id=3, alert_type='system', severity='info',
                            title='Cursor', created_at=base + timedelta(microseconds=micros)))
    # The dispatcher also writes timestamps without a fractional part on SQLite.
    review_db.add(Alert(id=808, user_id=3, alert_type='system', severity='info',
                        title='Cursor', created_at=datetime(2026, 10, 31, 12)))
    for identifier in (815, 814):
        review_db.execute(text("INSERT INTO alerts(id,user_id,alert_type,severity,title,created_at) "
                               "VALUES (:id,3,'system','info','Cursor','2026-10-31 12:00:00')"), {'id': identifier})
    review_db.commit()
    # Preserve each engine's existing order even for mixed timestamp spellings.
    expected = [810, 809, 811, 813, 812]
    expected += [808, 815, 814] if review_db.get_bind().dialect.name == 'sqlite' else [815, 814, 808]
    assert [a['id'] for a in client.get('/alerts?alert_type=system').json()] == expected
    assert [a['id'] for a in client.get('/alerts?alert_type=system&offset=2&limit=3').json()] == expected[2:5]
    params = {'alert_type': 'system', 'limit': 1}
    for identifier in expected:
        with statements(review_db) as queries:
            response = client.get('/alerts', params=params)
        if identifier == expected[0]:
            count = len(queries)
        assert len(queries) == count
        assert response.status_code == 200
        page = response.json()
        assert [a['id'] for a in page] == [identifier]
        params.update(before_created_at=page[0]['created_at'], before_id=page[0]['id'])
    assert client.get('/alerts', params=params).json() == []
    # A deleted boundary must still allow a tied row on the next page.
    review_db.query(Alert).filter_by(id=813).delete()
    review_db.commit()
    params.update(before_created_at=base.isoformat(), before_id=813)
    assert [a['id'] for a in client.get('/alerts', params=params).json()] == [812]


def test_deleted_cursor_keeps_rows_with_mixed_timestamp_spellings(alert_client, review_db):
    from modules.notifications.models import Alert
    client, _ = alert_client
    review_db.add(Alert(id=808, user_id=3, alert_type='system', severity='info',
                        title='Cursor', created_at=datetime(2026, 10, 31, 12)))
    review_db.execute(text("INSERT INTO alerts(id,user_id,alert_type,severity,title,created_at) "
                           "VALUES (815,3,'system','info','Cursor','2026-10-31 12:00:00')"))
    review_db.commit()
    params = {'alert_type': 'system', 'limit': 1}
    first, = client.get('/alerts', params=params).json()
    expected = [808, 815] if review_db.get_bind().dialect.name == 'sqlite' else [815, 808]
    assert first['id'] == expected[0]
    review_db.query(Alert).filter_by(id=first['id']).delete()
    review_db.commit()
    params.update(before_created_at=first['created_at'], before_id=first['id'])
    assert [a['id'] for a in client.get('/alerts', params=params).json()] == expected[1:]


def test_cursor_requires_pair_and_plain_list(alert_client):
    client, _ = alert_client
    cursor = {'before_created_at': '2026-10-11T12:00:00', 'before_id': 701}
    for key, value in cursor.items():
        assert client.get('/alerts', params={key: value}).status_code == 422
    for extra in [{'offset': 1}, {'offset': -1}, {'dashboard': True}, {'current_only': True},
                  {'needs_you': True}, {'before_created_at': 'bad'}, {'before_id': 'bad'}]:
        assert client.get('/alerts', params=cursor | extra).status_code == 422


def test_mark_read_is_persisted_idempotent_and_updates_count(alert_client,review_db):
    client,user=alert_client
    assert client.get('/alerts/unread-count').json()=={'unread_count':2}
    for _ in range(2):assert client.patch('/alerts/701/read').status_code==200
    assert review_db.execute(text('SELECT is_read FROM alerts WHERE id=701')).scalar_one()==1
    assert client.get('/alerts/unread-count').json()=={'unread_count':1}
    assert client.patch('/alerts/704/read').status_code==404
    assert review_db.execute(text('SELECT is_read FROM alerts WHERE id=704')).scalar_one()==0


def test_mark_all_read_changes_only_current_user(alert_client,review_db):
    client,user=alert_client
    assert client.post('/alerts/mark-all-read').status_code==200
    assert client.get('/alerts/unread-count').json()=={'unread_count':0}
    assert review_db.execute(text('SELECT is_read FROM alerts WHERE id=704')).scalar_one()==0

@pytest.mark.parametrize('operation',['single','all'])
def test_read_only_token_cannot_mark_alerts_read(alert_client,review_db,operation):
    client,user=alert_client;user['_token_scopes']=['agent:read']
    response=client.patch('/alerts/701/read') if operation=='single' else client.post('/alerts/mark-all-read')
    assert response.status_code==403
    assert review_db.execute(text('SELECT is_read FROM alerts WHERE id=701')).scalar_one()==0


def test_operator_can_delete_own_alert_without_deleting_foreign_alert(alert_client,review_db):
    client,user=alert_client;user['role']='operator'
    assert client.delete('/alerts/701').status_code==200
    assert review_db.execute(text('SELECT COUNT(*) FROM alerts WHERE id=701')).scalar_one()==0
    assert client.delete('/alerts/704').status_code==404
    assert review_db.execute(text('SELECT COUNT(*) FROM alerts WHERE id=704')).scalar_one()==1

@pytest.mark.parametrize('role,scopes,allowed',[
    ('operator',None,True),('admin',None,True),('viewer',None,False),
    ('operator',['agent:write'],True),('admin',['admin'],True),
    ('admin',['agent:read'],False),('admin',['read'],False),('admin',['printers:write'],False),
])
def test_delete_enforces_role_and_scope_and_repeat_is_not_found(alert_client,review_db,role,scopes,allowed):
    client,user=alert_client;user['role']=role
    if scopes is not None:user['_token_scopes']=scopes
    response=client.delete('/alerts/701')
    assert response.status_code==(200 if allowed else 403)
    assert review_db.execute(text('SELECT COUNT(*) FROM alerts WHERE id=701')).scalar_one()==int(not allowed)
    if allowed:assert client.delete('/alerts/701').status_code==404

@pytest.mark.parametrize('scopes',[['read'],['printers:write'],['agent:read']])
def test_mark_all_read_denies_unrelated_scopes_without_mutation(alert_client,review_db,scopes):
    client,user=alert_client;user['_token_scopes']=scopes
    assert client.post('/alerts/mark-all-read').status_code==403
    assert review_db.execute(text('SELECT is_read FROM alerts WHERE id=701')).scalar_one()==0
    assert review_db.execute(text('SELECT is_read FROM alerts WHERE id=702')).scalar_one()==0


def test_unread_scale_and_dashboard_paging(alert_client, review_db):
    from modules.notifications.models import Alert
    client, _ = alert_client
    review_db.query(Alert).filter_by(user_id=3).delete()
    review_db.commit()
    assert client.get('/alerts/unread-count').json() == {'unread_count': 0}
    assert client.get('/alerts/summary?current_only=true').json()['total'] == 0
    assert client.get('/alerts?dashboard=true').json() == []
    kinds = ['print_failed', 'print_paused', 'maintenance_overdue', 'spool_low']
    for n in range(400):
        review_db.add(Alert(user_id=3, alert_type=kinds[n % 4], severity='info', title=str(n),
                            metadata_json={'kind': 'backup_failed'} if n == 398 else None))
    review_db.commit()
    assert client.get('/alerts/unread-count').json() == {'unread_count': 400}
    assert len(client.get('/alerts').json()) == 25
    assert client.get('/alerts/summary').json()['total'] == 299
    first = client.get('/alerts?dashboard=true&limit=2').json()
    assert [a['title'] for a in first] == ['399', '396']
    assert client.get('/alerts?dashboard=true&limit=1&offset=2').json()[0]['title'] == '395'


def test_live_conditions_share_one_maintenance_lookup_and_preserve_history(alert_client, review_db):
    from sqlalchemy import event
    from modules.inventory.models import FilamentLibrary, Spool
    from modules.notifications.models import Alert
    from modules.printers.models import Printer
    from modules.system.models import MaintenanceTask, MaintenanceLog

    client, _ = alert_client
    printer = review_db.get(Printer, 9)
    printer.last_seen = datetime.utcnow()
    printer.gcode_state = 'PAUSE'
    printer.hms_errors = '[{"code":"A"}]'
    printer.total_print_hours = 110
    spool = Spool(filament=FilamentLibrary(brand='Synthetic', name='Blue'), remaining_weight_g=45)
    task = MaintenanceTask(name='Service', interval_print_hours=100)
    review_db.add_all([spool, task])
    review_db.flush()
    for kind, meta in [
        ('printer_offline', None), ('print_paused', None),
        ('spool_low', {'threshold_g': 50}), ('printer_error', {'source': 'bambu_hms', 'code': 'A'}),
        ('maintenance_overdue', {'kind': 'maintenance_task', 'stage': 'overdue', 'task_id': task.id}),
    ]:
        review_db.add(Alert(user_id=3, printer_id=9, spool_id=spool.id if kind == 'spool_low' else None,
                            severity='warning', alert_type=kind, metadata_json=meta, title=kind))
    review_db.commit()
    queries = []

    def track(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith('SELECT'):
            queries.append(statement)

    def read():
        queries.clear()
        event.listen(review_db.get_bind(), 'before_cursor_execute', track)
        try:
            rows = client.get('/alerts').json()
        finally:
            event.remove(review_db.get_bind(), 'before_cursor_execute', track)
        assert sum('maintenance_logs' in q for q in queries) == 1
        assert all(not r['is_read'] for r in rows if not r['title'].startswith('Synthetic'))
        return {r['title']: r['condition_active'] for r in rows}

    before = read()
    calls = len(queries)
    assert before['Synthetic alert 703'] is None
    assert before['printer_offline'] is False
    assert all(before[k] is True for k in ('print_paused', 'printer_error', 'spool_low', 'maintenance_overdue'))
    assert client.get('/alerts/summary?current_only=true').json()['total'] == 4

    printer.gcode_state = 'IDLE'
    printer.hms_errors = '[]'
    spool.remaining_weight_g = 50
    review_db.add(MaintenanceLog(printer_id=9, task_id=task.id, task_name='Service', print_hours_at_service=110))
    for n in range(10):
        review_db.add(Alert(user_id=3, printer_id=9, severity='warning', alert_type='maintenance_overdue',
                            metadata_json={'kind': 'maintenance_task', 'stage': 'overdue', 'task_id': task.id},
                            title=f'Older service {n}'))
    review_db.commit()
    after = read()
    assert len(queries) == calls
    assert all(after[k] is False for k in ('print_paused', 'printer_error', 'spool_low', 'maintenance_overdue'))
    assert client.get('/alerts/summary?current_only=true').json()['total'] == 1
    assert client.get('/alerts/summary').json()['total'] == 13
    assert [a['id'] for a in client.get('/alerts?dashboard=true&current_only=true&limit=1').json()] == [702]
    printer.last_seen = datetime.utcnow() - timedelta(minutes=10)
    review_db.commit()
    stale = read()
    assert stale['printer_offline'] is True
    assert stale['print_paused'] is stale['printer_error'] is None
    assert client.get('/alerts/unread-count').json() == {'unread_count': 17}


def test_default_service_and_unknown_conditions(alert_client, review_db):
    from modules.notifications.models import Alert
    from modules.printers.models import Printer
    from modules.system.models import MaintenanceLog, MaintenanceTask

    client, user = alert_client
    review_db.query(MaintenanceTask).delete()
    printer = review_db.get(Printer, 9)
    printer.total_print_hours = 2100
    printer.last_seen = datetime.utcnow()
    printer.gcode_state = 'ERROR'
    for title, kind, metadata in [
        ('Default', 'maintenance_overdue', {'kind': 'maintenance_task', 'default': True, 'stage': 'overdue'}),
        ('Temperature', 'printer_error', {'kind': 'temperature_anomaly'}),
        ('Fault', 'printer_error', None),
        ('Low', 'spool_low', {'kind': 'demand_short'}),
    ]:
        review_db.add(Alert(user_id=3, printer_id=9, severity='warning', alert_type=kind,
                            metadata_json=metadata, title=title))

    def read():
        review_db.commit()
        return {a['title']: a['condition_active'] for a in client.get('/alerts').json()}

    states = read()
    assert states['Default'] is states['Fault'] is True
    assert states['Temperature'] is states['Low'] is None
    review_db.add(MaintenanceLog(printer_id=9, task_name='General service', print_hours_at_service=2100))
    assert read()['Default'] is False
    user['group_id'] = 2
    assert read()['Fault'] is None


def test_due_soon_service_that_became_overdue_and_an_archived_spool(alert_client, review_db):
    from core.base import SpoolStatus
    from modules.inventory.models import FilamentLibrary, Spool
    from modules.notifications.models import Alert
    from modules.printers.models import Printer
    from modules.system.models import MaintenanceTask

    client, _ = alert_client
    review_db.get(Printer, 9).total_print_hours = 110
    spool = Spool(filament=FilamentLibrary(brand='Synthetic', name='Blue'), remaining_weight_g=5)
    task = MaintenanceTask(name='Service', interval_print_hours=100)
    review_db.add_all([spool, task])
    review_db.flush()
    review_db.add(Alert(user_id=3, printer_id=9, severity='info', alert_type='maintenance_overdue', title='Soon',
                        metadata_json={'kind': 'maintenance_task', 'stage': 'due_soon', 'task_id': task.id}))
    review_db.add(Alert(user_id=3, spool_id=spool.id, severity='warning', alert_type='spool_low', title='Low',
                        metadata_json={'threshold_g': 50}))

    def read():
        review_db.commit()
        return {a['title']: a['condition_active'] for a in client.get('/alerts').json()}

    assert read() | {'Soon': True, 'Low': True} == read()
    spool.status = SpoolStatus.ARCHIVED
    assert read()['Low'] is False


def test_current_dashboard_lists_latest_pause_with_failures_before_paging(alert_client, review_db):
    from modules.notifications.models import Alert
    from modules.printers.models import Printer

    client, _ = alert_client
    printer = review_db.get(Printer, 9)
    printer.last_seen = datetime.utcnow()
    printer.gcode_state = 'PAUSE'
    for minute in (1, 2):
        review_db.add(Alert(id=710 + minute, user_id=3, printer_id=9, alert_type='print_paused',
                            severity='warning', title='Paused', created_at=datetime(2026, 10, 12, 0, minute)))
    review_db.commit()

    def ids(query):
        response = client.get('/alerts?dashboard=true' + query)
        assert response.status_code == 200
        return [a['id'] for a in response.json()]

    current = '&current_only=true'
    rows = ids(current)
    assert rows == [712, 702]
    assert len(rows) == client.get('/alerts/summary?current_only=true').json()['total']
    assert ids(current + '&limit=1') == [712]
    assert ids(current + '&limit=1&offset=1') == [702]
    assert ids(current + '&alert_type=print_failed') == [702]
    assert ids(current + '&alert_type=PRINT_PAUSED') == [712]
    assert ids('') == [702]


def test_current_pauses_match_the_dashboard_link_before_paging(alert_client, review_db):
    from modules.notifications.models import Alert
    from modules.printers.models import Printer

    client, _ = alert_client
    now = datetime.utcnow()
    first, second = (review_db.get(Printer, pid) for pid in (9, 10))
    for printer in (first, second):
        printer.last_seen = now
        printer.gcode_state = 'PAUSE'

    def pause(printer, title, user=3, **fields):
        review_db.add(Alert(user_id=user, printer_id=printer.id, title=title, created_at=now,
                            alert_type='print_paused', severity='warning', **fields))

    link = '/alerts?dashboard=true&current_only=true&alert_type=print_paused'

    def check(*titles):
        review_db.commit()
        assert client.get('/alerts/summary?current_only=true').json() == {
            'print_paused': len(titles), 'print_failed': 1, 'spool_low': 0,
            'maintenance_overdue': 0, 'total': 1 + len(titles),
        }
        assert [a['title'] for a in client.get(link).json()] == list(titles)

    pause(first, 'Read', is_read=True)
    pause(first, 'Dismissed', is_dismissed=True)
    pause(first, 'Other user', user=5)
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=13"))
    pause(first, 'Previous job', job_id=13)
    check()
    pause(first, 'Pause')
    check('Pause')
    pause(first, 'Reminder')
    check('Reminder')
    pause(second, 'Second')
    check('Second', 'Reminder')
    assert client.get(link + '&limit=1&offset=1').json()[0]['title'] == 'Reminder'
    assert [a['id'] for a in client.get('/alerts?dashboard=true').json()] == [702]
    summary = client.get('/alerts/summary').json()
    assert summary['print_paused'] == 0 and summary['total'] == 1
    first.gcode_state = 'RUNNING'
    check('Second')
    second.gcode_state = 'FINISH'
    check()
    second.gcode_state = 'UNKNOWN'
    check()
    second.gcode_state = 'PAUSE'
    second.last_seen = now - timedelta(hours=1)
    check()


def test_needs_you_chooses_latest_unresolved_cause_per_printer(alert_client, review_db):
    from modules.notifications.models import Alert
    from modules.printers.models import Printer

    client, _ = alert_client
    printer = review_db.get(Printer, 9)
    printer.last_seen = datetime.utcnow()
    printer.gcode_state = 'PAUSE'
    printer.hms_errors = '[]'
    now = datetime.utcnow()
    for title, kind, meta in [
        ('Previous', 'print_paused', None), ('Pause', 'print_paused', None),
        ('Fault', 'printer_error', {'source': 'bambu_hms', 'code': 'A'}),
    ]:
        review_db.add(Alert(user_id=3, printer_id=9, severity='warning', alert_type=kind,
                            title=title, created_at=now, metadata_json=meta))

    def read():
        review_db.commit()
        return [(a['title'], a['condition_active']) for a in client.get('/alerts?needs_you=true').json()]

    assert read() == [('Pause', True)]
    printer.hms_errors = '[{"code":"A"}]'
    assert read() == [('Fault', True)]
    printer.hms_errors = None
    assert read() == [('Fault', None)]
    printer.hms_errors = '[]'
    printer.gcode_state = 'IDLE'
    assert read() == []


@pytest.mark.parametrize('status', ['empty', 'archived'])
def test_inactive_spool_resolves_even_with_missing_measurements(alert_client, review_db, status):
    from modules.inventory.models import FilamentLibrary, Spool
    from modules.notifications.models import Alert

    client, _ = alert_client
    spool = Spool(filament=FilamentLibrary(brand='Synthetic', name='Blue'), status=status)
    review_db.add(spool)
    review_db.flush()
    spool.remaining_weight_g = None
    review_db.add(Alert(user_id=3, spool_id=spool.id, severity='warning', alert_type='spool_low', title='Low'))
    review_db.commit()
    assert next(a for a in client.get('/alerts').json() if a['title'] == 'Low')['condition_active'] is False
    assert client.get('/alerts/summary?current_only=true').json()['total'] == 1


@pytest.mark.parametrize('status', ['completed', 'failed', 'cancelled'])
def test_ended_job_resolves_pause_while_offline(alert_client, review_db, status):
    from modules.notifications.models import Alert
    from modules.printers.models import Printer

    client, _ = alert_client
    review_db.get(Printer, 9).gcode_state = 'OFFLINE'
    review_db.execute(text('UPDATE jobs SET status=:status WHERE id=13'), {'status': status})
    review_db.add(Alert(user_id=3, printer_id=9, job_id=13, severity='warning',
                        alert_type='print_paused', title='Ended'))
    review_db.commit()
    assert next(a for a in client.get('/alerts').json() if a['title'] == 'Ended')['condition_active'] is False
    assert client.get('/alerts?needs_you=true').json() == []


def test_group_outages_share_lookup_and_respect_printer_access(alert_client, review_db):
    from sqlalchemy import event
    from modules.notifications.models import Alert
    from modules.printers.models import Printer

    client, user = alert_client
    first, second = [review_db.get(Printer, pid) for pid in (9, 10)]
    first.last_seen = second.last_seen = datetime.utcnow()
    first.gcode_state, second.gcode_state = 'IDLE', 'OFFLINE'

    def add(title, **meta):
        review_db.add(Alert(user_id=3, printer_id=9, severity='warning', alert_type='printer_offline',
                            title=title, metadata_json={'kind': 'group_outage', **meta}))

    def read():
        review_db.commit()
        queries = []

        def track(conn, cursor, statement, *args):
            if statement.lstrip().upper().startswith('SELECT'):
                queries.append(statement)

        event.listen(review_db.get_bind(), 'before_cursor_execute', track)
        try:
            rows = client.get('/alerts').json()
        finally:
            event.remove(review_db.get_bind(), 'before_cursor_execute', track)
        return {a['title']: a['condition_active'] for a in rows}, len(queries)

    add('Both', printer_ids=[9, 10])
    one, calls = read()
    assert one['Both'] is True
    add('Missing')
    add('Empty', printer_ids=[])
    add('Unknown', printer_ids=[9, 999])
    for n in range(10):
        add(str(n), printer_ids=[10, 9])
    second.gcode_state = 'IDLE'
    many, more_calls = read()
    assert more_calls == calls
    assert many['Both'] is many['9'] is False
    assert many['Missing'] is many['Empty'] is many['Unknown'] is None
    second.last_seen -= timedelta(minutes=10)
    assert read()[0]['Both'] is True
    first.shared = True
    user['group_id'] = 2
    # Outside the organization the alert is shown without its printers or title, and with no state.
    hidden = read()[0]
    assert 'Both' not in hidden
    assert hidden['Several printers stopped reporting'] is None
