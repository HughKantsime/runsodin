"""Filament demand alerts follow queue transitions and each organization's delivery policy."""
import asyncio
import importlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from core.farm_time import set_farm_timezone
from core.recipient_policy import resolve_deferred_scope, resolve_plan_scope
from core.system_config_values import read_config_mapping
from modules.inventory import demand_alerts
from modules.notifications import alert_dispatcher
from tests.test_contracts.test_controlled_request_fast_path import statements
from tests.test_contracts.test_education_review_workflow import review_db as sqlite_review_db, review_session
from tests.test_contracts.test_filament_demand import (
    bom_client, file_sources, graph, job, order, production_order, schedule, stock,
)
from tests.test_contracts.test_order_owed import queue_shown
from tests.test_contracts.test_post027_migration_039 import pg_engine


@pytest.fixture
def review_db(request):
    if getattr(request, 'param', 'sqlite') == 'postgres':
        with review_session(request.getfixturevalue('pg_engine')) as db:
            yield db
    else:
        yield request.getfixturevalue('sqlite_review_db')


@pytest.fixture
def checker(review_db, tmp_path, monkeypatch):
    db = review_db
    monkeypatch.setattr(demand_alerts, 'LOCK_PATH', tmp_path / 'demand.lock')
    monkeypatch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda _: True))
    monkeypatch.setattr(alert_dispatcher, 'should_suppress_notification', lambda **_: False)
    deliveries = []
    monkeypatch.setattr(alert_dispatcher, 'deliver_staged_alert', lambda db, plan: deliveries.append(plan))
    db.execute(text("UPDATE users SET role='operator' WHERE id=2"))
    db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email,threshold_value) "
                    "SELECT id,'spool_low',TRUE,FALSE,FALSE,1 FROM users"))
    db.commit()

    def run():
        db.commit()
        return demand_alerts.check_demand(session_factory=lambda: Session(db.get_bind()))['raised']
    run.deliveries = deliveries
    return run


def alerts(db):
    from modules.notifications.models import Alert
    return db.query(Alert).order_by(Alert.id).all()


def state(db):
    return read_config_mapping(db, demand_alerts.STATE_KEY)


@pytest.mark.parametrize('review_db', ['sqlite', 'postgres'], indirect=True)
def test_transitions_persist_across_restart(stock, checker, monkeypatch):
    set_farm_timezone(stock, 'America/New_York')
    job(stock, 20, quantity=5)
    assert checker() == 0
    stock.execute(text("UPDATE jobs SET quantity=6, scheduled_start='2026-12-06 02:30:00' WHERE id=20"))
    with statements(stock) as sql:
        assert checker() == 1
    assert [q for q in sql if q.startswith('BEGIN')] == (['BEGIN'] if stock.get_bind().dialect.name == 'sqlite' else [])
    assert len(checker.deliveries) == 1
    rows = alerts(stock)
    assert {r.user_id for r in rows} == {2, 3}
    for row in rows:
        assert row.alert_type.value == 'spool_low' and row.severity.value == 'warning'
        assert row.spool_id is None and row.title == 'Not enough PLA Black for queued prints'
        assert row.message == 'Short by 200 g. First job affected: Print 20, scheduled Dec 05, 2026 at 21:30 EST.'
        assert row.metadata_json == dict(kind='demand_short', material='PLA', color='BLACK', shortfall_g=200)
    assert state(stock) == {'1:PLA:BLACK': 'short'}
    lock = demand_alerts.LOCK_PATH
    importlib.reload(demand_alerts)
    monkeypatch.setattr(demand_alerts, 'LOCK_PATH', lock)
    assert checker() == 0
    stock.execute(text('UPDATE jobs SET quantity=9 WHERE id=20'))
    assert checker() == 0
    stock.execute(text('UPDATE jobs SET quantity=5 WHERE id=20'))
    assert checker() == 0 and state(stock) == {}
    stock.execute(text('UPDATE jobs SET quantity=6 WHERE id=20'))
    assert checker() == 1 and len(alerts(stock)) == 4


def test_already_short_opt_out_and_disappearing_row(stock, checker):
    stock.execute(text("UPDATE alert_preferences SET in_app=FALSE WHERE user_id=2 AND alert_type='spool_low'"))
    file_sources(stock, dict(type='PETG', color='Red', used_grams=0.4))
    job(stock, 20)
    assert checker() == 1
    row, = alerts(stock)
    assert row.user_id == 3 and row.metadata_json['shortfall_g'] == 1
    stock.execute(text("UPDATE jobs SET status='completed' WHERE id=20"))
    assert checker() == 0 and state(stock) == {}
    stock.execute(text("UPDATE jobs SET status='pending' WHERE id=20"))
    assert checker() == 1 and len(alerts(stock)) == 2


def test_quiet_hours_and_delivery_recheck_use_owner(stock, checker, monkeypatch):
    monkeypatch.setattr(alert_dispatcher, 'should_suppress_notification', lambda org_id, db: org_id == 1)
    stock.execute(text("UPDATE alert_preferences SET email=TRUE,in_app=FALSE WHERE user_id=2 AND alert_type='spool_low'"))
    stock.execute(text("UPDATE alert_preferences SET email=TRUE WHERE user_id=3 AND alert_type='spool_low'"))
    job(stock, 20, quantity=6)
    assert checker() == 1
    staged, = checker.deliveries
    assert staged.org_id == 1 and staged.suppress_external and set(staged.email_users) == {2, 3}
    assert [r.user_id for r in alerts(stock)] == [3]
    deferred, admin_email = stock.execute(text(
        "SELECT * FROM quiet_hours_deferred_deliveries WHERE channel='email' ORDER BY user_id")).mappings()
    assert [deferred.user_id, admin_email.user_id] == [2, 3]
    assert deferred.org_id == admin_email.org_id == 1
    assert resolve_deferred_scope(stock, deferred) == ({2, 3}, 1)
    stock.execute(text("UPDATE users SET group_id=2 WHERE id=2"))
    assert resolve_deferred_scope(stock, deferred) == resolve_plan_scope(stock, staged) == ({3}, 1)


@pytest.mark.parametrize('finished, plates', [(False, 3), (True, 2)])
def test_order_only_wording_and_license(order, review_db, checker, monkeypatch, finished, plates):
    review_db.execute(text("UPDATE models SET color_requirements=:requirements WHERE id=101"),
                      {'requirements': json.dumps({'slot1': {'color': 'Blue', 'grams': 80}})})
    review_db.commit()
    client, _, oid = order
    first, *_ = schedule(order, review_db)
    if finished:
        assert client.post(f'/jobs/{first}/complete').status_code == 200
        assert client.get(f'/orders/{oid}').json()['status'] == 'partial'
    review_db.execute(text("DELETE FROM jobs WHERE order_item_id IS NOT NULL AND status != 'completed'"))
    review_db.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(201,'Synthetic','PLA','PLA')"))
    review_db.execute(text("INSERT INTO spools(id,filament_id,status,org_id) VALUES(201,201,'active',1)"))
    with monkeypatch.context() as patch:
        patch.setattr('license_manager.get_license', lambda **_: SimpleNamespace(has_feature=lambda _: False))
        assert checker() == 0
    assert checker() == 1
    rows = alerts(review_db)
    assert {a.title for a in rows} == {'Not enough PLA BLUE for orders owed'}
    assert {a.message for a in rows} == {f'Short by {plates * 80} g for orders owed.'}
    assert queue_shown(client, oid)['jobs_created'] == plates
    assert checker() == 0 and len(alerts(review_db)) == len(rows)


def shared_model(db, material='PLA', color='#000000', grams=200):
    db.execute(text("INSERT INTO models(id,name,color_requirements,default_filament_type) "
                    "VALUES(200,'Shared print',:requirements,:material)"),
               {'requirements': json.dumps({'slot1': {'color': color, 'grams': grams}}), 'material': material})


def shared_job(db, jid, **kwargs):
    job(db, jid, **kwargs)
    db.execute(text("UPDATE jobs SET model_id=200 WHERE id=:id"), {'id': jid})


def test_failed_scope_rolls_back_and_retries_while_other_org_proceeds(stock, checker, monkeypatch):
    job(stock, 20, quantity=6)
    assert checker() == 1
    stock.execute(text("UPDATE jobs SET status='completed' WHERE id=20"))
    shared_model(stock, 'PETG', 'Red', 7)
    shared_job(stock, 21)
    shared_job(stock, 22, org=2)
    stage = demand_alerts.stage_demand_shortage

    def fail_after_staging(db, org, *args):
        staged = stage(db, org, *args)
        if org == 1:
            raise ValueError('Synthetic failure')
        return staged

    with monkeypatch.context() as patch:
        patch.setattr(demand_alerts, 'stage_demand_shortage', fail_after_staging)
        assert checker() == 1
    assert state(stock) == {'1:PLA:BLACK': 'short', '2:PETG:RED': 'short'}
    assert [a.user_id for a in alerts(stock) if a.metadata_json['material'] == 'PETG'] == [5]
    assert checker() == 1
    assert state(stock) == {'1:PETG:RED': 'short', '2:PETG:RED': 'short'}
    stock.execute(text("UPDATE jobs SET status='completed' WHERE id=22"))
    assert checker() == 0 and state(stock) == {'1:PETG:RED': 'short'}


def test_global_pass_only_counts_shared_resources(stock, checker):
    set_farm_timezone(stock, 'America/Los_Angeles')
    stock.execute(text("UPDATE users SET role='operator',group_id=NULL WHERE id=4"))
    shared_model(stock)
    shared_job(stock, 20, org=None)
    stock.execute(text("UPDATE jobs SET scheduled_start='2026-07-06T06:15:00+02:00' WHERE id=20"))
    job(stock, 21, quantity=5, org=1)
    assert checker() == 2
    by_user = {r.user_id: r for r in alerts(stock)}
    assert set(by_user) == {2, 3, 4}
    assert by_user[4].message == 'Short by 200 g. First job affected: Print 20, scheduled Jul 05, 2026 at 21:15 PDT.'
    assert by_user[2].message == 'Short by 200 g. First job affected: Print 21.'
    assert state(stock) == {'global:PLA:000000': 'short', '1:PLA:BLACK': 'short'}


def test_three_orgs_statement_bound_is_independent_of_queue_size(stock, checker):
    stock.execute(text("INSERT INTO groups(id,name,is_org) VALUES(3,'Third',TRUE)"))
    shared_model(stock)
    for org in (1, 2, 3):
        shared_job(stock, 20 + org, org=org)
    checker()  # Existing shortages are now remembered.
    with statements(stock) as few:
        assert checker() == 0
    for jid in range(30, 230):
        shared_job(stock, jid, org=2 + jid % 2)
    stock.commit()
    with statements(stock) as many:
        assert checker() == 0
    assert len(many) == len(few) <= 3 * 15 + 4
    assert sum(q.startswith('UPDATE system_config') for q in many) == 1


def test_failure_to_save_state_also_rolls_back_the_alerts(stock, checker, monkeypatch):
    job(stock, 20, quantity=6)

    def refuse_write(*args):
        raise RuntimeError('Synthetic state write failure')

    with monkeypatch.context() as patch:
        patch.setattr(demand_alerts, 'write_config_text', refuse_write)
        with pytest.raises(RuntimeError, match='state write'):
            checker()
    assert alerts(stock) == [] and state(stock) == {} and checker.deliveries == []
    assert checker() == 1 and len(alerts(stock)) == 2


@pytest.fixture
def writer(stock, checker):
    job(stock, 20, quantity=6)
    stock.commit()
    with stock.get_bind().connect() as other:
        assert other.exec_driver_sql('PRAGMA journal_mode=WAL').scalar() == 'wal'
        other.commit()
        yield other


@pytest.mark.parametrize('inside_scope', [False, True])
def test_stale_snapshot_restarts_entire_demand_scan(stock, checker, writer, monkeypatch, caplog, inside_scope):
    stage = demand_alerts.stage_demand_shortage
    attempts = []

    def race(db, org, title, message, metadata):
        attempts.append(metadata['shortfall_g'])
        if len(attempts) == 1:
            writer.execute(text('UPDATE jobs SET quantity=7 WHERE id=20'))
            writer.commit()
            if not inside_scope:
                # A delivery with no database writes leaves the state save as the first write.
                return object()
        return stage(db, org, title, message, metadata)

    monkeypatch.setattr(demand_alerts, 'stage_demand_shortage', race)
    with statements(stock) as sql:
        assert checker() == 1
    assert [q for q in sql if q.startswith('BEGIN')] == ['BEGIN', 'BEGIN IMMEDIATE']
    assert attempts == [200, 400]
    assert 'failed for organization' not in caplog.text
    assert state(stock) == {'1:PLA:BLACK': 'short'}
    assert sorted((a.user_id, a.metadata_json['shortfall_g']) for a in alerts(stock)) == [(2, 400), (3, 400)]
    delivered, = checker.deliveries
    assert delivered.message == 'Short by 400 g. First job affected: Print 20.'
    assert checker() == 0


@pytest.mark.parametrize('inside_scope', [False, True])
def test_a_writer_that_is_still_open_also_restarts_the_scan(stock, checker, writer, monkeypatch, caplog, inside_scope):
    stage = demand_alerts.stage_demand_shortage
    attempts = []

    def race(db, *args):
        attempts.append(1)
        if len(attempts) == 1:
            writer.exec_driver_sql('BEGIN IMMEDIATE')
            if not inside_scope:
                return object()
        return stage(db, *args)

    def release_writer(conn, cursor, sql, *args):
        if sql == 'BEGIN IMMEDIATE' and conn is not writer:
            writer.rollback()

    monkeypatch.setattr(demand_alerts, 'stage_demand_shortage', race)
    event.listen(stock.get_bind(), 'before_cursor_execute', release_writer)
    try:
        assert checker() == 1
    finally:
        event.remove(stock.get_bind(), 'before_cursor_execute', release_writer)
    assert len(attempts) == 2 and 'failed for organization' not in caplog.text
    assert state(stock) == {'1:PLA:BLACK': 'short'}
    assert len(alerts(stock)) == 2 and len(checker.deliveries) == 1


def test_retry_timeout_is_reported_once_without_delivery(stock, checker, writer, monkeypatch, caplog):
    from modules.system.services import run_periodic_alert_check

    def stage(*args):
        writer.execute(text('UPDATE jobs SET quantity=7 WHERE id=20'))
        writer.commit()
        return object()

    def hold_writer(conn, cursor, sql, *args):
        if sql == 'BEGIN IMMEDIATE' and conn is not writer:
            cursor.execute('PRAGMA busy_timeout=20')
            writer.exec_driver_sql('BEGIN IMMEDIATE')

    monkeypatch.setattr(demand_alerts, 'stage_demand_shortage', stage)
    monkeypatch.setattr(asyncio, 'sleep', AsyncMock(side_effect=[None, asyncio.CancelledError]))
    event.listen(stock.get_bind(), 'before_cursor_execute', hold_writer)
    try:
        with statements(stock) as sql, pytest.raises(asyncio.CancelledError):
            asyncio.run(run_periodic_alert_check(checker, demand_alerts.log))
    finally:
        event.remove(stock.get_bind(), 'before_cursor_execute', hold_writer)
        writer.rollback()
    assert sql.count('BEGIN IMMEDIATE') == 2  # The competing writer and one retry.
    failure, = [r for r in caplog.records if r.name == demand_alerts.log.name]
    assert failure.message == 'Periodic alert check failed'
    assert isinstance(failure.exc_info[1], OperationalError)
    assert failure.exc_info[1].statement == 'BEGIN IMMEDIATE'
    assert checker.deliveries == [] and alerts(stock) == [] and state(stock) == {}


def test_unrelated_database_error_does_not_retry(stock, checker, monkeypatch):
    job(stock, 20, quantity=6)
    save = Mock(side_effect=lambda db, *args: db.execute(text('SELECT * FROM missing_table')))
    monkeypatch.setattr(demand_alerts, 'write_config_text', save)
    with pytest.raises(OperationalError, match='missing_table'):
        checker()
    save.assert_called_once()
    assert checker.deliveries == [] and alerts(stock) == [] and state(stock) == {}


def test_list_push_and_automation_hook_accept_spoolless_warning(stock, checker, monkeypatch):
    from modules.notifications.models import deliveries, hooks
    from modules.notifications.routes.alerts import list_alerts
    from modules.push import fanout

    for org in (1, 2):
        stock.execute(hooks.insert().values(org_id=org, name='Stock', target_url='https://example.invalid',
                                           secret='fixture', events=['spool_low']))
    stock.execute(text("UPDATE alert_preferences SET email=TRUE WHERE user_id=3 AND alert_type='spool_low'"))
    job(stock, 20, quantity=6)
    assert checker() == 1
    row, = asyncio.run(list_alerts(current_user={'id': 3, 'role': 'admin', 'group_id': 1}, db=stock))
    assert row.spool_name is row.spool_id is None and row.metadata_json['kind'] == 'demand_short'
    payload = json.loads(stock.execute(deliveries.select()).one().payload)
    assert (payload['event'], payload['org_id'], payload['printer'], payload['job']) == ('spool_low', 1, None, None)

    staged, = checker.deliveries
    assert staged.email_users == (3,)
    device = SimpleNamespace(token='fixture', platform='apns', preferences_json=None, user_id=staged.in_app_users[0])
    lookup, provider = Mock(return_value=[device]), Mock()
    monkeypatch.setattr(fanout, '_get_devices_for_users', lookup)
    monkeypatch.setattr(fanout, 'get_provider', lambda **_: provider)
    fanout.deliver_alert(stock, staged)
    lookup.assert_called_once()
    reader, recipients = lookup.call_args.args
    assert recipients == [2, 3]
    assert reader.get_bind().engine is stock.get_bind().engine
    assert reader is not stock and not reader.in_transaction()
    sent = provider.send_push_result.call_args.kwargs
    assert sent['category'] == 'SPOOL_LOW' and 'spool_id' not in sent['data']
    assert (sent['title'], sent['body']) == (row.title, row.message)


def test_only_a_shortage_row_takes_the_organisation_scope(stock):
    """Another producer's spool-low row without resource ids keeps the resource rule it always had."""
    from core.recipient_policy import resolve_alert_scope
    row = dict(alert_type='spool_low', title='Filament may run out mid-print', org_id=1,
               printer_id=None, job_id=None, spool_id=None)
    assert resolve_deferred_scope(stock, row) == resolve_alert_scope(stock)
    shortage = dict(row, title='Not enough PLA Black for queued prints')
    assert resolve_deferred_scope(stock, shortage) != resolve_alert_scope(stock)
