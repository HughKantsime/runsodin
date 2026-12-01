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


def test_live_completions_match_backdated_service(maintenance_client, review_db, monkeypatch):
    from core import committed_terminal_events, db as core_db, db_utils
    from modules.notifications import job_events

    client, _ = maintenance_client
    task = new_task(client, interval_print_count=10)
    for module in (core_db, db_utils):
        monkeypatch.setattr(module, 'engine', review_db.get_bind())
    monkeypatch.setattr(job_events, '_active_print_jobs', {})
    monkeypatch.setattr(job_events, 'dispatch_alert', lambda **kw: None)
    monkeypatch.setattr(job_events, 'record_error', lambda **kw: None)
    monkeypatch.setattr(job_events, '_start_bed_cooled_monitor', lambda *args: None)
    monkeypatch.setattr(committed_terminal_events, 'publish_committed_completion', lambda *args, **kw: None)

    def reading():
        return review_db.execute(text('SELECT total_print_count, total_print_hours FROM printers WHERE id=9')).one()

    boundary = '2026-01-01 10:00:00'
    later = '2026-01-01 11:00:00'
    for pid, stamp, outcome in [(210, boundary, 'completed'), (211, later, 'completed'),
                                (212, later, 'failed'), (213, later, 'cancelled')]:
        # The second success also has zero elapsed wall time.
        review_db.execute(text("INSERT INTO print_jobs(id,printer_id,filename,started_at,status) "
                               "VALUES(:id,9,'plate',:start,'running')"),
                          {'id': pid, 'start': later if pid == 211 else '2026-01-01 09:00:00'})
        review_db.commit()
        monkeypatch.setattr(job_events.sql, 'now', lambda: "'" + stamp + "'")
        if outcome == 'cancelled':
            job_events.job_cancelled(9, pid)
        else:
            job_events.job_completed(9, pid, success=outcome == 'completed',
                                     duration_seconds=3600 if pid == 210 else None)
        assert review_db.execute(text('SELECT status FROM print_jobs WHERE id=:id'), {'id': pid}).scalar_one() == outcome
        if pid == 210:
            at_service = reading()
        if pid == 211:
            job_events.job_completed(9, pid, duration_seconds=None)
            job_events.on_print_complete(9, 'plate')  # restarted monitor with an empty tracking map

    assert at_service == (1, 101)
    assert reading() == (2, 101)
    log = service(client, task, performed_at=boundary)
    assert log['print_count_at_service'] == at_service.total_print_count
    assert _task(client, task)['prints_since_service'] == 1


def test_backdated_service_with_missing_print_history_is_unknown(maintenance_client, review_db):
    client, _ = maintenance_client
    task = new_task(client, interval_print_count=1)
    review_db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at,ended_at) VALUES "
                           "(210,9,'completed','2026-01-02','2026-01-02'),"
                           "(211,9,'completed','2026-01-03','2026-01-03')"))
    review_db.execute(text("DELETE FROM print_jobs WHERE id=210"))
    review_db.commit()
    assert review_db.scalar(text("SELECT total_print_count FROM printers WHERE id=9")) == 2
    assert service(client, task, performed_at='2026-01-01')['print_count_at_service'] is None
    status = _task(client, task)
    assert (status['prints_since_service'], status['status']) == (None, 'ok')
    assert service(client, task)['print_count_at_service'] == 2
    assert _task(client, task)['prints_since_service'] == 0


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


def stock(db):
    db.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(111,'Test','Grey','PLA')"))
    db.execute(text("INSERT INTO spools(id,filament_id,remaining_weight_g) VALUES(111,111,1000)"))


def charge(db, grams, used_at, printer=9):
    return db.execute(text("INSERT INTO spool_usage(spool_id,weight_used_g,used_at,charged_printer_id) "
                           "VALUES(111,:g,:at,:p) RETURNING id"),
                      {'g': grams, 'at': used_at, 'p': printer}).scalar_one()


def test_move_pre_service_charge_between_two_serviced_printers(maintenance_client, review_db):
    client, _ = maintenance_client
    task = new_task(client, interval_filament_g=100)
    assert client.patch(f'{TASKS}/{task}', json={'applies_to': 'all'}).is_success
    stock(review_db)
    usage = charge(review_db, 100, '2026-11-29 12:00:00')
    review_db.commit()
    for printer in (9, 12):
        assert client.post(LOGS, json={'printer_id': printer, 'task_id': task, 'task_name': 'Plate service',
                                      'performed_at': '2026-11-30T12:00:00Z'}).is_success
    charge(review_db, 15, '2026-11-30 18:00:00')
    from core.filament_ledger import close_print, note_candidates
    from core.print_attempts import sqlalchemy_runner
    run = sqlalchemy_runner(review_db)
    review_db.execute(text("INSERT INTO print_jobs(id,printer_id,started_at) VALUES(210,12,'2026-11-29')"))
    note_candidates(run, 210, [usage], kind='manual', source='manual_use')
    close_print(run, 210, source='settlement', reason='counted', counted_usage_ids=[usage])
    review_db.commit()
    assert [_task(client, task, p)['filament_g_since_service'] for p in (9, 12)] == [15, 0]


def test_backdated_service_with_deleted_usage_is_unknown(maintenance_client, review_db):
    client, _ = maintenance_client
    task = new_task(client, interval_filament_g=100)
    stock(review_db)
    charge(review_db, 100, '2026-11-30 18:00:00')
    review_db.execute(text('DELETE FROM spools WHERE id=111'))
    review_db.commit()
    assert review_db.execute(text('SELECT COUNT(*) FROM spool_usage WHERE spool_id=111')).scalar_one() == 0
    assert _task(client, task)['filament_g_since_service'] == 100
    assert service(client, task, performed_at='2026-11-30T09:00:00-08:00')['filament_g_at_service'] is None
    assert _task(client, task)['filament_g_since_service'] is None
    assert service(client, task, performed_at='2026-11-30T18:00:00Z')['filament_g_at_service'] == 100
    assert service(client, task)['filament_g_at_service'] == 100


def test_backdated_service_compares_offset_at_utc_instant(maintenance_client, review_db):
    client, _ = maintenance_client
    task = new_task(client, interval_filament_g=100)
    stock(review_db)
    for grams, hour in [(30, 16), (10, 17), (60, 18)]:
        charge(review_db, grams, f'2026-11-30 {hour}:00:00.000000')
    review_db.commit()
    log = service(client, task, performed_at='2026-11-30T09:00:00-08:00')
    assert (log['performed_at'], log['filament_g_at_service']) == ('2026-11-30T17:00:00', 40)
    assert _task(client, task)['filament_g_since_service'] == 60


@pytest.mark.parametrize(('field', 'used', 'limit', 'detail'), [
    ('interval_print_hours', 12 + 50/60, 10, '12.8 of 10 print hours'),
    ('interval_print_hours', 9.95, 10, '10 of 10 print hours'),
    ('interval_filament_g', 100.5, 101, '101 of 101 g of filament'),
    ('interval_filament_g', sum([10.1] * 10), 101, '101 of 101 g of filament'),
])
def test_displayed_threshold_and_alert_agree(maintenance_client, review_db, checker, field, used, limit, detail):
    client, _ = maintenance_client
    task = new_task(client, **{field: limit})
    column = 'total_print_hours' if field == 'interval_print_hours' else 'total_filament_g'
    review_db.execute(text(f'UPDATE printers SET {column}=:used WHERE id=9'), {'used': used})
    review_db.commit()
    status = _task(client, task)
    assert (status['status'], status['due_detail']) == ('overdue', detail)
    checker()
    expected = detail if field == 'interval_filament_g' else f'every 10 print hours; {detail.split()[0]} since last service'
    assert any(a['meta'].get('task_id') == task and a['meta']['stage'] == 'overdue' and expected in a['message']
               for a in _alerts(review_db))


@pytest.mark.parametrize(('log_sep', 'use_sep'), [(' ', 'T'), ('T', ' ')])
def test_mixed_timestamp_charge_moves_across_service(maintenance_client, review_db, log_sep, use_sep):
    client, _ = maintenance_client
    task = new_task(client, interval_filament_g=100)
    assert client.patch(f'{TASKS}/{task}', json={'applies_to': 'all'}).is_success
    stock(review_db)
    usage = charge(review_db, 30, f'2026-01-01{use_sep}16:59:59.999999')
    review_db.commit()
    assert service(client, task, performed_at='2026-01-01T17:00:00')['filament_g_at_service'] == 30
    assert client.post(LOGS, json={'printer_id': 12, 'task_id': task, 'task_name': 'Plate service',
                                   'performed_at': '2026-01-01T17:00:00'}).is_success
    review_db.execute(text("UPDATE maintenance_logs SET performed_at=:stamp WHERE task_id=:task"),
                      {'stamp': f'2026-01-01{log_sep}17:00:00.000000', 'task': task})
    review_db.execute(text('UPDATE spool_usage SET charged_printer_id=12, used_at=:stamp WHERE id=:id'),
                      {'stamp': f'2026-01-01{use_sep}17:00:00.000001', 'id': usage})
    review_db.commit()
    readings = review_db.execute(text('SELECT filament_g_at_service FROM maintenance_logs WHERE task_id=:task '
                                      'ORDER BY printer_id'), {'task': task}).scalars().all()
    assert readings == [0, 0]
    assert [_task(client, task, p)['filament_g_since_service'] for p in (9, 12)] == [0, 30]


@pytest.mark.parametrize(('first_sep', 'second_sep'), [('T', ' '), (' ', 'T')])
def test_deleted_history_keeps_latest_instant(maintenance_client, review_db, first_sep, second_sep):
    client, _ = maintenance_client
    task = new_task(client, interval_filament_g=100)
    stock(review_db)
    review_db.execute(text('INSERT INTO spools(id,filament_id) VALUES(112,111)'))
    charge(review_db, 20, f'2026-01-01{first_sep}17:00:00.000001')
    review_db.execute(text('DELETE FROM spools WHERE id=111'))
    review_db.execute(text('INSERT INTO spool_usage(spool_id,weight_used_g,used_at,charged_printer_id) '
                           'VALUES(112,30,:stamp,9)'), {'stamp': f'2026-01-01{second_sep}17:00:00.000002'})
    review_db.execute(text('DELETE FROM spools WHERE id=112'))
    review_db.commit()
    assert service(client, task, performed_at='2026-01-01T17:00:00.000001Z')['filament_g_at_service'] is None
    assert service(client, task, performed_at='2026-01-01T17:00:00.000002Z')['filament_g_at_service'] == 50


def test_server_sends_display_values_and_preserves_edit_precision(maintenance_client, review_db):
    client, _ = maintenance_client
    task = new_task(client, interval_print_hours=0.15, interval_filament_g=1.5)
    review_db.execute(text('UPDATE printers SET total_print_hours=0.15,total_filament_g=1.5 WHERE id=9'))
    review_db.commit()
    template = next(t for t in client.get(TASKS).json() if t['id'] == task)
    status = _task(client, task)
    assert (template['interval_print_hours'], template['interval_filament_g']) == (0.15, 1.5)
    for row in (template, status):
        assert (row['display_interval_print_hours'], row['display_interval_filament_g']) == (0.2, 2)
    assert (status['hours_since_service'], status['display_filament_g_since_service']) == (0.2, 2)
