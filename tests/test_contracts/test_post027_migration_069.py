"""Immediate alert claims on fresh installs, upgrades, restores and contending dispatchers."""
import importlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from sqlalchemy import event, inspect, text
from sqlalchemy.orm import Session

from core import db_compat
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from modules.notifications import alert_dispatch, alert_dispatcher, channels, quiet_hours, send_claims
from modules.system.postgres_backup_service import canonical_tables
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_external_alert_claims import send

M = importlib.import_module('core.schema.migrations.069_alert_send_claims')
both_databases = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)


def insert_user(c):
    c.exec_driver_sql("INSERT INTO users(id,username,password_hash,role,is_active) VALUES(1,'test','fixture','admin',TRUE)")


def insert_claim(c, key='a', channel='email'):
    c.execute(text("INSERT INTO alert_send_claims(user_id,channel,alert_key,claimed_at) "
                   "VALUES(1,:channel,:key,CURRENT_TIMESTAMP)"), {'channel': channel, 'key': key * 64})


@pytest.fixture
def before_069(native_engine):
    fresh = bootstrap_database(native_engine)
    catalog = json.loads(Path(M.__file__).parents[1].joinpath('orm_baselines.json').read_text())
    with native_engine.begin() as c:
        c.exec_driver_sql('DROP TABLE alert_send_claims')
        c.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': M.MIGRATION_ID})
        c.execute(text("UPDATE odin_schema_migrations SET checksum=:checksum WHERE migration_id='orm-baseline:1'"),
                  {'checksum': catalog['maintenance_intervals_068']['checksum']})
        insert_user(c)
    return fresh


@both_databases
def test_068_upgrade_fresh_and_repeat(native_engine, before_069):
    assert M.MIGRATION_ID in before_069['applied']
    assert 'alert_send_claims' in canonical_tables()
    assert bootstrap_database(native_engine)['applied'] == [M.MIGRATION_ID]
    result = bootstrap_database(native_engine)
    assert result['applied'] == []
    assert result['schema_fingerprint'] == before_069['schema_fingerprint']
    assert {c['name'] for c in inspect(native_engine).get_columns(M.TABLE)} == {
        'user_id', 'channel', 'alert_key', 'claimed_at'}
    with native_engine.begin() as c:
        insert_claim(c)


@both_databases
def test_wrong_shape_refused_without_ledger(native_engine, before_069):
    with native_engine.begin() as c:
        c.exec_driver_sql('CREATE TABLE alert_send_claims(user_id INTEGER PRIMARY KEY)')
    with pytest.raises(MigrationError, match='shape differs'):
        bootstrap_database(native_engine)
    with native_engine.connect() as c:
        assert not c.execute(text('SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id'),
                             {'id': M.MIGRATION_ID}).first()


@both_databases
def test_purge_and_user_cascade(native_engine, monkeypatch):
    sqlite = native_engine.dialect.name == 'sqlite'
    monkeypatch.setattr(db_compat, 'IS_SQLITE', sqlite)
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        if sqlite:
            c.exec_driver_sql('PRAGMA foreign_keys=ON')
        insert_user(c)
        insert_claim(c)
        insert_claim(c, channel='push')
        c.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-25 hours')} "
                       "WHERE channel='push'"))
        assert send_claims.purge(c) == 1
        assert c.exec_driver_sql('SELECT channel FROM alert_send_claims').scalar_one() == 'email'
        c.exec_driver_sql('DELETE FROM users WHERE id=1')
        assert c.exec_driver_sql('SELECT count(*) FROM alert_send_claims').scalar_one() == 0


@both_databases
@pytest.mark.parametrize('contender', ['api', 'daemon'])
def test_two_overlapping_dispatches(native_engine, monkeypatch, contender):
    sqlite = native_engine.dialect.name == 'sqlite'
    monkeypatch.setattr(db_compat, 'IS_SQLITE', sqlite)
    bootstrap_database(native_engine)
    from core.alert_preferences import seed_attention_preferences
    with native_engine.begin() as c:
        insert_user(c)
        seed_attention_preferences(c)
        c.exec_driver_sql("INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email) "
                          "VALUES(1,'bed_cooled',FALSE,FALSE,TRUE)")
    handoff = Mock(return_value=True)
    monkeypatch.setattr(alert_dispatch, 'engine', native_engine)
    monkeypatch.setattr(channels, 'send_email', handoff)
    monkeypatch.setattr(alert_dispatcher, '_deliver_email', handoff)
    monkeypatch.setattr(channels, 'send_webhook', Mock())
    monkeypatch.setattr(quiet_hours, '_get_config', lambda: {'enabled': False})
    held, contending = Event(), Event()
    connections = []
    attempted = set()

    def pause_winner(conn, cursor, stmt, params, context, many):
        if 'INSERT INTO alert_send_claims' not in stmt:
            return
        attempted.add(id(conn.connection.driver_connection))
        if not held.is_set():
            connections.append(conn.connection.driver_connection)
            held.set()
            assert contending.wait(10)

    def observe_contender(conn, cursor, stmt, params, context, many):
        # SQLite serializes at the first preference write. PostgreSQL allows
        # both writers through preference seeding, up to the conflicting claim.
        write = 'INSERT INTO alert_preferences' if sqlite else 'INSERT INTO alert_send_claims'
        if held.is_set() and write in stmt and conn.connection.driver_connection is not connections[0]:
            connections.append(conn.connection.driver_connection)
            contending.set()

    event.listen(native_engine, 'after_cursor_execute', pause_winner)
    event.listen(native_engine, 'before_cursor_execute', observe_contender)
    def attempt(path):
        with Session(native_engine) as db:
            send(path, db)
    try:
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(attempt, 'api')
            assert held.wait(10)
            second = pool.submit(attempt, contender)
            first.result(timeout=20)
            second.result(timeout=20)
        assert len(attempted) == 2 and attempted == {id(c) for c in connections}
        handoff.assert_called_once()
        with native_engine.connect() as c:
            assert c.exec_driver_sql('SELECT count(*) FROM alert_send_claims').scalar_one() == 1
    finally:
        event.remove(native_engine, 'after_cursor_execute', pause_winner)
        event.remove(native_engine, 'before_cursor_execute', observe_contender)


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
@pytest.mark.parametrize('audit_enabled', [True, False])
def test_restore_clears_recent_claim(native_engine, monkeypatch, audit_enabled):
    from modules.system.backup_service import (
        apply_pending_restore, create_online_backup, finalize_pending_restore, stage_restore,
    )
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        insert_user(c)
        insert_claim(c)
    url = str(native_engine.url)
    native_engine.dispose()
    backup, _ = create_online_backup(url)
    stage_restore(backup, url)
    apply_pending_restore(url, pid_file=None)
    if not audit_enabled:
        from modules.system import backup_service
        monkeypatch.setattr(backup_service, '_insert_restore_audit', lambda *args: None)
    assert finalize_pending_restore(url, pid_file=None)['status'] == 'restored'
    with native_engine.begin() as c:
        assert c.exec_driver_sql('SELECT count(*) FROM alert_send_claims').scalar_one() == 0
        insert_claim(c)


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
@pytest.mark.parametrize('era', [66, 68])
def test_restore_without_claim_table_upgrades_empty(native_engine, request, era):
    from core.schema import preserved066
    from modules.system.backup_service import (
        apply_pending_restore, create_online_backup, finalize_pending_restore, stage_restore,
    )
    from tests.test_contracts.preserved_restore_helpers import run_frozen
    url = str(native_engine.url)
    if era == 66:
        result = run_frozen(Path(preserved066.__file__).with_name('runner.py'), """
from sqlalchemy import create_engine
from core.schema import bootstrap_database
bootstrap_database(create_engine(sys.argv[2]))
""", url)
        assert result.returncode == 0, result.stderr
        with native_engine.begin() as c:
            insert_user(c)
    else:
        request.getfixturevalue('before_069')
    assert not inspect(native_engine).has_table(M.TABLE)
    archive, _ = create_online_backup(url)

    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        insert_claim(c)
    native_engine.dispose()
    stage_restore(archive, url)
    apply_pending_restore(url, pid_file=None)
    assert M.MIGRATION_ID in bootstrap_database(native_engine)['applied']
    assert finalize_pending_restore(url, pid_file=None)['status'] == 'restored'
    with native_engine.begin() as c:
        assert c.exec_driver_sql('SELECT count(*) FROM alert_send_claims').scalar_one() == 0
        insert_claim(c)


def test_published_fixture_upgrades_with_entrypoint(tmp_path):
    from tests.test_contracts.test_released_database_upgrade import _bootstrap, _load
    path = tmp_path / 'released.db'
    _load('odin-v1.9.24-sqlite.sql', path)
    first, second = _bootstrap(path), _bootstrap(path)
    assert first.returncode == second.returncode == 0
    upgraded, repeated = (json.loads(run.stdout.splitlines()[-1]) for run in (first, second))
    assert M.MIGRATION_ID in upgraded['applied']
    assert repeated['applied'] == [] and repeated['schema_fingerprint'] == upgraded['schema_fingerprint']
