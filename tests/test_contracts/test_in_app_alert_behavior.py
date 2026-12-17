"""Real alert HTTP persistence, ownership and token-scope acceptance."""
from datetime import datetime, timedelta
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from sqlalchemy import text
from tests.test_contracts.test_education_review_workflow import review_db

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
    assert client.get('/alerts/summary?current_only=true').json()['total'] == 3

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
