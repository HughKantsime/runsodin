"""Print and filament service intervals through their existing API and ledger."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from core.filament_ledger import record_print_usage
from tests.test_contracts.test_maintenance_notifications import LOGS, _alerts, _task, checker, maintenance_client, review_db

TASKS = '/api/v1/maintenance/tasks'


def new_task(client, **intervals):
    result = client.post(TASKS, json={'name': 'Plate service', 'applies_to': 'printers',
                                     'applies_to_values': [9], **intervals})
    assert result.is_success, result.text
    return result.json()['id']


def service(client, task, **extra):
    result = client.post(LOGS, json={'printer_id': 9, 'task_id': task, 'task_name': 'Plate service', **extra})
    assert result.is_success, result.text
    return next(row for row in client.get(LOGS).json() if row['id'] == result.json()['id'])


def test_print_interval_thresholds_alert_and_reset(maintenance_client, review_db, checker):
    client, _ = maintenance_client
    task = new_task(client, interval_print_count=500)
    for count, stage in [(399, 'ok'), (400, 'due_soon'), (500, 'overdue'), (512, 'overdue')]:
        review_db.execute(text('UPDATE printers SET total_print_count=:count WHERE id=9'), {'count': count})
        review_db.commit()
        status = _task(client, task)
        assert (status['status'], status['prints_since_service']) == (stage, count)
        if stage != 'ok':
            assert status['due_detail'] == f'{count} of 500 prints'
        checker()
    notices = [a for a in _alerts(review_db) if a['meta'].get('task_id') == task and a['meta']['stage'] == 'overdue']
    assert notices and len({a['user_id'] for a in notices}) == len(notices)
    assert all('500 of 500 prints' in a['message'] for a in notices)
    assert service(client, task)['print_count_at_service'] == 512
    status = _task(client, task)
    assert (status['status'], status['prints_since_service']) == ('ok', 0)


def test_mixed_intervals_follow_largest_fraction_and_legacy_service(maintenance_client, review_db):
    client, _ = maintenance_client
    review_db.execute(text('UPDATE printers SET total_print_count=1000, total_filament_g=5000 WHERE id=9'))
    review_db.commit()
    # Task 101 already has a pre-upgrade service with an hours reading and no count.
    assert client.patch(f'{TASKS}/101', json={'interval_print_count': 5, 'interval_print_hours': 100, 'interval_filament_g': 1000}).is_success
    status = _task(client, 101)
    assert (status['status'], status['prints_since_service'], status['filament_g_since_service']) == ('ok', None, None)
    service(client, 101)
    review_db.execute(text('UPDATE printers SET total_print_count=1005, total_print_hours=190 WHERE id=9'))
    review_db.commit()
    assert _task(client, 101)['due_detail'] == '5 of 5 prints'
    review_db.execute(text('UPDATE printers SET total_print_hours=300 WHERE id=9'))
    review_db.commit()
    assert _task(client, 101)['due_detail'] == '200 of 100 print hours'


def test_filament_charge_correction_reversal_and_backdated_service(maintenance_client, review_db):
    client, _ = maintenance_client
    task = new_task(client, interval_filament_g=100)
    def run(query, params):
        return review_db.execute(text(query), params)

    review_db.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(111,'Test','Grey','PLA')"))
    review_db.execute(text("INSERT INTO spools(id,filament_id,remaining_weight_g) VALUES(111,111,1000)"))
    for pid, outcome, grams in [(210, 'failed', 80), (211, 'cancelled', 20)]:
        run("INSERT INTO print_jobs(id,printer_id,job_name,status,started_at) VALUES(:p,9,'test',:s,CURRENT_TIMESTAMP)",
            {'p': pid, 's': outcome})
        assert record_print_usage(run, pid, source='archive', grams_by_spool={111: grams}).deducted
        review_db.commit()
        assert _task(client, task)['status'] == ('due_soon' if grams == 80 else 'overdue')
    assert _task(client, task)['due_detail'] == '100 of 100 g of filament'
    run('UPDATE spool_usage SET weight_used_g=10.5 WHERE print_job_id=211', {})
    review_db.commit()
    assert _task(client, task)['filament_g_since_service'] == 90.5
    run('DELETE FROM spool_usage WHERE print_job_id=210', {})
    review_db.commit()
    assert _task(client, task)['status'] == 'ok'
    assert _task(client, task)['filament_g_since_service'] == 10.5
    when = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    assert service(client, task, performed_at=when)['filament_g_at_service'] == 0
    assert _task(client, task)['filament_g_since_service'] == 10.5
    assert service(client, task)['filament_g_at_service'] == 10.5
    assert _task(client, task)['filament_g_since_service'] == 0


@pytest.mark.parametrize(('field', 'value'), [
    ('interval_print_count', 0), ('interval_print_count', -1), ('interval_print_count', 'abc'),
    ('interval_print_count', 1.5), ('interval_print_count', True), ('interval_filament_g', 0),
    ('interval_filament_g', -1), ('interval_filament_g', 'abc'), ('interval_filament_g', True),
])
def test_invalid_interval_rejected_on_create_and_edit(maintenance_client, field, value):
    client, _ = maintenance_client
    assert client.post(TASKS, json={'name': 'Test', field: value}).status_code == 422
    assert client.patch(f'{TASKS}/101', json={field: value}).status_code == 422


def test_all_intervals_still_optional(maintenance_client):
    client, _ = maintenance_client
    task_id = new_task(client)
    assert _task(client, task_id)['status'] == 'ok'


def test_fractional_gram_charges_reach_the_interval(maintenance_client, review_db):
    client, _ = maintenance_client
    task = new_task(client, interval_filament_g=1)
    review_db.execute(text('UPDATE printers SET total_filament_g=:g WHERE id=9'), {'g': sum([0.1] * 10)})
    review_db.commit()
    assert _task(client, task)['status'] == 'overdue'
