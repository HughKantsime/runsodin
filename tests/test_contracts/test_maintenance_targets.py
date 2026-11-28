"""Target selection through the shared rule, HTTP API, and database upgrade."""
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text

from modules.system.maintenance_status import _applies
from modules.system.models import MaintenanceTask
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_maintenance_behavior import maintenance_client

TASKS = '/api/v1/maintenance/tasks'


both_databases = pytest.mark.parametrize('native_engine', [
    'sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql),
], indirect=True)
sqlite_only = pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)


@pytest.fixture
def review_db(native_engine):
    with review_session(native_engine) as db:
        yield db


@pytest.mark.parametrize('mode,values,legacy,model,expected', [
    ('all', None, 'unused', None, True),
    ('models', [' A1 ', 'P1S'], None, ' a1 ', True),
    ('models', ['A1'], None, 'A1 mini', False),
    ('models', ['A1'], None, None, False),
    ('models', [], None, 'A1', False),
    ('printers', [4, 9], None, None, True),
    ('printers', [99], None, 'A1', False),
    ('printers', [], None, 'A1', False),
    (None, None, None, None, True),
    (None, None, 'a1', 'A1 mini', True),
    (None, None, ' A1 ', 'A1', False),
])
def test_target_rule(mode, values, legacy, model, expected):
    task = SimpleNamespace(applies_to=mode, applies_to_values=values, printer_model_filter=legacy)
    assert _applies(task, SimpleNamespace(id=9, model=model)) is expected


@pytest.mark.parametrize('fields', [
    {'applies_to': 'other'}, {'applies_to': 'models'}, {'applies_to': 'printers'},
    {'applies_to': 'models', 'applies_to_values': []},
    {'applies_to': 'printers', 'applies_to_values': []},
    {'applies_to': 'models', 'applies_to_values': [9]},
    {'applies_to': 'models', 'applies_to_values': [' ']},
    {'applies_to': 'models', 'applies_to_values': ['x' * 101]},
    {'applies_to': 'models', 'applies_to_values': ['x'] * 501},
    {'applies_to': 'printers', 'applies_to_values': ['9']},
    {'applies_to': 'printers', 'applies_to_values': [True]},
    {'applies_to': 'printers', 'applies_to_values': [9.0]},
    {'applies_to': 'printers', 'applies_to_values': 9},
    {'applies_to': 'printers', 'applies_to_values': [999]},  # missing
    {'applies_to': 'printers', 'applies_to_values': [9, 11]},  # partly hidden
    {'applies_to': 'all', 'printer_model_filter': 'X1'},
    {'applies_to': 'all', 'applies_to_values': [9]},
    {'applies_to_values': ['A1']},
])
@sqlite_only
def test_invalid_targets_leave_tasks_unchanged(maintenance_client, fields):
    client, _ = maintenance_client
    before = client.get(TASKS).json()
    for response in (client.post(TASKS, json={'name': 'Invalid', **fields}),
                     client.patch(f'{TASKS}/101', json=fields)):
        assert response.status_code == 422
        assert isinstance(response.json()['detail'], str)
    assert client.get(TASKS).json() == before


@sqlite_only
def test_legacy_round_trip_clear_and_scoped_summary(maintenance_client, review_db):
    client, user = maintenance_client
    review_db.execute(text("UPDATE printers SET model='A1 mini' WHERE id IN (9, 11, 12)"))
    review_db.commit()
    tid = client.post(TASKS, json={'name': 'Service', 'printer_model_filter': 'A1'}).json()['id']

    def listed():
        return next(t for t in client.get(TASKS).json() if t['id'] == tid)

    def update(**fields):
        response = client.patch(f'{TASKS}/{tid}', json=fields)
        assert response.status_code == 200, response.text
        return listed()

    task = update(applies_to_values=None)
    assert (task['printer_model_filter'], task['applies_to'], task['applies_to_values']) == ('A1', None, None)
    assert task['applies_to_summary']['count'] == 2
    assert 'Foreign maintenance' not in task['applies_to_summary']['printer_names']
    task = update(applies_to='models', applies_to_values=[' A1 '])
    assert task['printer_model_filter'] is None and task['applies_to_values'] == ['A1']
    assert task['applies_to_summary'] == {'count': 0, 'hidden_printer_count': 0}
    user['group_id'] = None
    task = update(applies_to='printers', applies_to_values=[11, 12])
    assert task['applies_to_summary'] == {'count': 2, 'hidden_printer_count': 0,
                                          'printer_names': ['Foreign maintenance', 'Shared maintenance']}
    user['group_id'] = 1
    task = update(description='Leave targeting alone')
    assert task['applies_to_values'] == [12]
    assert task['applies_to_summary'] == {'count': 1, 'hidden_printer_count': 1, 'printer_names': ['Shared maintenance']}
    user['group_id'] = None
    task = update(applies_to='all')
    assert task['applies_to_values'] is None and task['applies_to_summary']['count'] >= 2
    user['group_id'] = 1
    task = update(printer_model_filter='mini')
    assert (task['printer_model_filter'], task['applies_to'], task['applies_to_values']) == ('mini', None, None)
    assert task['applies_to_summary']['count'] == 2


@pytest.fixture
def scoped_target(maintenance_client):
    client, user = maintenance_client
    user.update(id=1, group_id=None)
    task_id = client.post(TASKS, json={'name': 'Rails', 'applies_to': 'printers',
                                       'applies_to_values': [9, 11]}).json()['id']
    user.update(id=3, group_id=1)
    return client, user, task_id


@pytest.mark.parametrize('selection', [[12], []])
@both_databases
def test_edit_replaces_only_visible_targets(scoped_target, selection):
    client, user, task_id = scoped_target
    response = client.patch(f'{TASKS}/{task_id}', json={'applies_to_values': selection})
    assert response.status_code == 200, response.text
    listed = next(t for t in client.get(TASKS).json() if t['id'] == task_id)
    assert listed['applies_to_values'] == selection
    assert listed['applies_to_summary'] == {
        'count': len(selection), 'printer_names': ['Shared maintenance'] if selection else [],
        'hidden_printer_count': 1,
    }
    user.update(id=1, group_id=None)
    listed = next(t for t in client.get(TASKS).json() if t['id'] == task_id)
    assert set(listed['applies_to_values']) == {11, *selection}


@pytest.mark.parametrize('fields', [
    {'applies_to': 'all'}, {'applies_to': 'models', 'applies_to_values': ['A1']},
    {'printer_model_filter': 'X1'}, {'applies_to': None},
])
@both_databases
def test_hidden_targets_prevent_changing_mode(scoped_target, fields):
    client, user, task_id = scoped_target
    response = client.patch(f'{TASKS}/{task_id}', json=fields)
    assert response.status_code == 409
    assert response.json()['detail'] == ('This task also covers printers you cannot see. '
                                         'Ask an administrator who can see them to change what it applies to.')
    user.update(id=1, group_id=None)
    listed = next(t for t in client.get(TASKS).json() if t['id'] == task_id)
    assert set(listed['applies_to_values']) == {9, 11}


@sqlite_only
def test_cannot_submit_a_hidden_target_even_if_already_selected(scoped_target, review_db):
    client, _, task_id = scoped_target
    review_db.execute(text("INSERT INTO printers(id,name,is_active,org_id) VALUES(13,'Other',TRUE,2)"))
    review_db.commit()
    for hidden_id in (11, 13, 999):
        response = client.patch(f'{TASKS}/{task_id}', json={'applies_to_values': [hidden_id]})
        assert response.status_code == 422
        assert response.json()['detail'] == 'One or more chosen printers are unavailable.'


@sqlite_only
def test_hidden_printers_count_toward_selection_limit(scoped_target, review_db):
    client, _, task_id = scoped_target
    ids = list(range(100, 600))
    review_db.execute(text("INSERT INTO printers(id,name,org_id) VALUES(:id,:name,1)"),
                      [{'id': pid, 'name': f'Visible {pid}'} for pid in ids])
    review_db.commit()
    response = client.patch(f'{TASKS}/{task_id}', json={'applies_to_values': ids})
    assert response.status_code == 422
    assert response.json()['detail'] == 'Choose up to 500 models or printers.'


@pytest.mark.parametrize('initial_mode', [None, 'printers'])
@both_databases
def test_overlapping_edit_cannot_drop_newly_hidden_target(maintenance_client, review_db, monkeypatch, initial_mode):
    from modules.system.routes_maintenance import MaintenanceTaskUpdate

    client, _ = maintenance_client
    if initial_mode == 'printers':
        response = client.patch(f'{TASKS}/101', json={'applies_to': 'printers', 'applies_to_values': [9]})
        assert response.status_code == 200
    original = MaintenanceTaskUpdate.target_fields

    def after_concurrent_edit(data, db, user, task):
        # Another editor commits after the route reads the task and before it validates the PATCH.
        review_db.query(MaintenanceTask).filter_by(id=task.id).update(
            {'applies_to': 'printers', 'applies_to_values': [9, 11]})
        review_db.commit()
        return original(data, db, user, task)

    monkeypatch.setattr(MaintenanceTaskUpdate, 'target_fields', after_concurrent_edit)
    response = client.patch(f'{TASKS}/101', json={'applies_to': 'all'})
    assert response.status_code == 409
    assert review_db.get(MaintenanceTask, 101).applies_to_values == [9, 11]


@sqlite_only
def test_seeding_a_global_task_with_a_targeted_namesake(maintenance_client):
    client, _ = maintenance_client
    name = 'Firmware Update Check'
    payload = {'name': name, 'applies_to': 'printers', 'applies_to_values': [9]}
    assert client.post(TASKS, json=payload).status_code == 200
    seed = '/api/v1/maintenance/seed-defaults'
    assert client.post(seed).status_code == 200
    rows = [t for t in client.get(TASKS).json() if t['name'] == name]
    assert {t['applies_to'] for t in rows} == {None, 'printers'}
    legacy = next(t for t in rows if t['applies_to'] is None)
    assert client.patch(f"{TASKS}/{legacy['id']}", json={'applies_to': 'all'}).status_code == 200
    assert client.post(seed).json()['created'] == 0


@both_databases
def test_deletion_does_not_transfer_targets_to_reused_printer_id(maintenance_client, review_db, monkeypatch):
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService
    from modules.printers.printer_deletion import delete_printer

    client, user = maintenance_client
    review_db.execute(text("INSERT INTO printers(id,name,is_active,org_id) VALUES(20,'Old printer',TRUE,1)"))
    review_db.commit()
    only, several = [client.post(TASKS, json={'name': 'Clean rails', 'applies_to': 'printers',
                                              'applies_to_values': ids}).json()['id'] for ids in ([20], [9, 20])]
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
    assert delete_printer(review_db, 20, user).status_code == 204
    review_db.execute(text("INSERT INTO printers(id,name,is_active,org_id) VALUES(20,'Replacement',TRUE,1)"))
    review_db.commit()
    tasks = {t['id']: t for t in client.get(TASKS).json()}
    assert tasks[only]['applies_to'] == 'printers'
    assert tasks[only]['applies_to_summary'] == {'count': 0, 'hidden_printer_count': 0, 'printer_names': []}
    assert tasks[several]['applies_to_values'] == [9]
    assert review_db.get(MaintenanceTask, only).applies_to_values == []
    response = client.patch(f'{TASKS}/{only}', json={'applies_to_values': [9]})
    assert response.status_code == 200, response.text
    review_db.expire_all()
    assert review_db.get(MaintenanceTask, only).applies_to_values == [9]


@both_databases
def test_create_list_and_replace_visible_printer(maintenance_client):
    client, _ = maintenance_client
    printer = client.post(TASKS, json={'name': 'Rails', 'applies_to': 'printers', 'applies_to_values': [9]})
    model = client.post(TASKS, json={'name': 'Fans', 'applies_to': 'models', 'applies_to_values': ['Bambu Lab P1S']})
    assert printer.status_code == model.status_code == 200
    printer_id, model_id = printer.json()['id'], model.json()['id']
    tasks = {task['id']: task for task in client.get(TASKS).json()}
    assert tasks[printer_id]['applies_to_summary'] == {
        'count': 1, 'hidden_printer_count': 0, 'printer_names': ['P1S-09'],
    }
    assert tasks[model_id]['applies_to_summary'] == {'count': 2, 'hidden_printer_count': 0}
    response = client.patch(f'{TASKS}/{printer_id}', json={'applies_to_values': [12]})
    assert response.status_code == 200, response.text
    listed = next(task for task in client.get(TASKS).json() if task['id'] == printer_id)
    assert listed['applies_to_values'] == [12]
    assert listed['applies_to_summary']['printer_names'] == ['Shared maintenance']


@sqlite_only
def test_edit_accepts_compact_stored_json(scoped_target, review_db):
    client, _, task_id = scoped_target
    review_db.execute(text("UPDATE maintenance_tasks SET applies_to_values='[9,11]' WHERE id=:id"), {'id': task_id})
    review_db.commit()
    response = client.patch(f'{TASKS}/{task_id}', json={'applies_to_values': [12]})
    assert response.status_code == 200, response.text
    assert review_db.get(MaintenanceTask, task_id).applies_to_values == [12, 11]


@sqlite_only
def test_newly_visible_target_is_kept_once_in_submitted_order(scoped_target, review_db):
    client, _, task_id = scoped_target
    engine = review_db.get_bind()

    def share_printer_before_validation(conn, cursor, statement, parameters, context, executemany):
        # The first visibility read has finished. Commit the change before the write transaction starts.
        if statement == 'BEGIN IMMEDIATE':
            with engine.begin() as other:
                other.execute(text('UPDATE printers SET shared=TRUE WHERE id=11'))

    event.listen(engine, 'before_cursor_execute', share_printer_before_validation)
    try:
        response = client.patch(f'{TASKS}/{task_id}', json={'applies_to_values': [12, 11, 9]})
    finally:
        event.remove(engine, 'before_cursor_execute', share_printer_before_validation)
    assert response.status_code == 200, response.text
    assert review_db.get(MaintenanceTask, task_id).applies_to_values == [12, 11, 9]
