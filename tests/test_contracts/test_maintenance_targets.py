"""Target selection through the shared rule, HTTP API, and database upgrade."""
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from modules.system.maintenance_status import _applies
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_maintenance_behavior import maintenance_client

TASKS = '/api/v1/maintenance/tasks'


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
def test_invalid_targets_leave_tasks_unchanged(maintenance_client, fields):
    client, _ = maintenance_client
    before = client.get(TASKS).json()
    for response in (client.post(TASKS, json={'name': 'Invalid', **fields}),
                     client.patch(f'{TASKS}/101', json=fields)):
        assert response.status_code == 422
        assert isinstance(response.json()['detail'], str)
    assert client.get(TASKS).json() == before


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
    assert task['applies_to_summary'] == {'count': 0}
    user['group_id'] = None
    task = update(applies_to='printers', applies_to_values=[11, 12])
    assert task['applies_to_summary'] == {'count': 2, 'printer_names': ['Foreign maintenance', 'Shared maintenance']}
    user['group_id'] = 1
    task = update(description='Leave targeting alone')
    assert task['applies_to_values'] == [12]
    assert task['applies_to_summary'] == {'count': 1, 'printer_names': ['Shared maintenance']}
    task = update(applies_to='all')
    assert task['applies_to_values'] is None and task['applies_to_summary']['count'] >= 2
    task = update(printer_model_filter='mini')
    assert (task['printer_model_filter'], task['applies_to'], task['applies_to_values']) == ('mini', None, None)
    assert task['applies_to_summary']['count'] == 2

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
    assert tasks[only]['applies_to_summary'] == {'count': 0, 'printer_names': []}
    assert tasks[several]['applies_to_values'] == [9]
