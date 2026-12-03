import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import String, create_engine, text
from sqlalchemy.dialects.postgresql import ENUM

from core.schema import bootstrap_database, preserved066
from core.schema.bootstrap import POST027_MIGRATIONS
from core.schema.audit_integrity_version import MIGRATION_ID as AUDIT_MIGRATION_ID
from core.schema.migrator import MigrationError, apply_python_migration
from tests.fixtures.database_legacy import FIXTURE_NAMES, assert_fixture, build_fixture
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.067_printer_offline_alert")
BACKEND = Path(__file__).resolve().parents[2] / "backend"


@pytest.mark.postgresql
@pytest.mark.parametrize('native_engine', ['postgresql'], indirect=True)
@pytest.mark.parametrize('fixture_name', FIXTURE_NAMES)
def test_native_legacy_fixture_replay(native_engine, fixture_name):
    # native_engine resets the public schema before each case.
    built = build_fixture(native_engine, BACKEND, fixture_name)
    first = bootstrap_database(native_engine, BACKEND)
    assert_fixture(native_engine, fixture_name)
    ledger = 'SELECT migration_id, checksum FROM odin_schema_migrations ORDER BY migration_id'
    with native_engine.connect() as db:
        before = db.exec_driver_sql(ledger).all()
    second = bootstrap_database(native_engine, BACKEND)
    assert second['applied'] == []
    assert second['schema_fingerprint'] == first['schema_fingerprint']
    assert_fixture(native_engine, fixture_name)
    with native_engine.connect() as db:
        assert db.exec_driver_sql(ledger).all() == before
    if fixture_name == 'current_noop':
        assert first['applied'] == []
        assert first['schema_fingerprint'] == built['before']['schema_fingerprint']


@pytest.mark.postgresql
@pytest.mark.parametrize('native_engine', ['postgresql'], indirect=True)
@pytest.mark.parametrize(('damage', 'error'), [
    ('DELETE FROM audit_chain_state', 'Audit chain state'),
    ('UPDATE audit_logs SET prev_hash=NULL', 'Audit log backfill'),
    ('ALTER TABLE audit_logs DISABLE TRIGGER odin_audit_append', 'Audit append trigger'),
])
def test_unledgered_audit_requires_completed_047(native_engine, damage, error):
    bootstrap_database(native_engine)
    with native_engine.begin() as db:
        db.exec_driver_sql("INSERT INTO audit_logs(action) VALUES ('retained')")
        db.exec_driver_sql(damage)
        db.exec_driver_sql('DROP TABLE odin_schema_migrations')
    with pytest.raises(MigrationError, match=error):
        bootstrap_database(native_engine)
    with native_engine.connect() as db:
        assert not db.execute(text('SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id'),
                              {'id': AUDIT_MIGRATION_ID}).first()


def test_pinned_enum_matches_model():
    from core.base import AlertType
    assert migration.CURRENT == tuple(item.value for item in AlertType)[:len(migration.CURRENT)]


def test_sqlite_ledger_restart_and_upgrade(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'farm.db'}")
    first = bootstrap_database(engine)
    assert migration.MIGRATION_ID in first['applied']
    with engine.begin() as db:
        db.execute(text("INSERT INTO alerts(user_id,alert_type,severity,title) VALUES(1,'printer_error','info','Prior')"))
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
    assert bootstrap_database(engine)['applied'] == [migration.MIGRATION_ID]
    assert bootstrap_database(engine)['applied'] == []
    with engine.begin() as db:
        assert db.execute(text("SELECT title FROM alerts")).scalar_one() == 'Prior'
    engine.dispose()


def test_wrong_sqlite_shape_has_no_ledger_row(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'wrong.db'}")
    with engine.begin() as db:
        db.exec_driver_sql("CREATE TABLE alerts(alert_type VARCHAR(19) CHECK(alert_type='printer_error'))")
        with pytest.raises(MigrationError):
            apply_python_migration(db, migration.__name__)
        assert not db.execute(text("SELECT 1 FROM odin_schema_migrations")).first()


def test_postgres_native_enum_upgrade_exact_shape_and_retry(monkeypatch):
    labels = list(migration.PRIOR)
    connection = Mock(dialect=SimpleNamespace(name='postgresql'))
    inspector = Mock()
    inspector.get_columns.return_value = [{'name': 'alert_type', 'type': ENUM(name='alerttype')}]
    inspector.get_enums.side_effect = lambda schema: [{'name': 'alerttype', 'labels': labels}]
    monkeypatch.setattr(migration, 'inspect', lambda db: inspector)
    connection.exec_driver_sql.side_effect = lambda ddl: labels.append('printer_offline')
    migration.apply(connection)
    migration.apply(connection)
    connection.exec_driver_sql.assert_called_once_with("ALTER TYPE public.alerttype ADD VALUE 'printer_offline'")
    labels.append('unexpected')
    with pytest.raises(MigrationError):
        migration.apply(connection)
    inspector.get_columns.return_value = [{'name': 'alert_type', 'type': String(19)}]
    with pytest.raises(MigrationError):
        migration.validate(connection)


def test_offline_audit_checks_the_migration_supplied_by_the_migrator(monkeypatch):
    from core.schema import audit_after_offline
    audit = Mock()
    inspector = Mock()
    inspector.get_indexes.return_value = []
    monkeypatch.setattr(audit_after_offline, 'inspect', lambda db: inspector)
    with pytest.raises(MigrationError, match='Audit sequence index differs'):
        audit_after_offline.validate_audit_objects(audit, Mock())
    audit._source.assert_called_once_with()


def test_published_sqlite_fixture_upgrades_through_offline_alert(tmp_path):
    from tests.test_contracts.test_post027_migration_032 import test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command
    test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command(tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'odin.db'}")
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM odin_schema_migrations WHERE migration_id=:id"),
                          {"id": migration.MIGRATION_ID}).scalar_one() == 1
    engine.dispose()


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_native_upgrade_from_066_and_repeat_boot(native_engine, tmp_path):
    runner = Path(preserved066.__file__).with_name('runner.py')
    code = """
import runpy, sys
runpy.run_path(sys.argv[1])['prepare_sources']()
from core.schema import bootstrap_database
from sqlalchemy import create_engine
bootstrap_database(create_engine(sys.stdin.read()))
"""
    subprocess.run([sys.executable, '-I', '-c', code, str(runner)], check=True, cwd=tmp_path,
                   timeout=90, text=True, input=native_engine.url.render_as_string(hide_password=False))
    with native_engine.begin() as db:
        released = set(db.exec_driver_sql("SELECT migration_id FROM odin_schema_migrations").scalars())
        assert released == preserved066.ledger_ids()
        if db.dialect.name == 'postgresql':
            assert migration.shape(db) == migration.PRIOR
        db.exec_driver_sql("INSERT INTO alerts(user_id,alert_type,severity,title) VALUES(1,'printer_error','info','Prior')")

    applied = bootstrap_database(native_engine)['applied']
    assert applied[0] == migration.MIGRATION_ID
    assert applied == [mid for mid, _ in POST027_MIGRATIONS if mid not in released]
    with native_engine.begin() as db:
        import_module("core.schema.migrations.080_first_layer_done_alert").validate(db)
        db.exec_driver_sql("INSERT INTO alerts(user_id,alert_type,severity,title) VALUES(1,'printer_offline','warning','Offline')")
        assert db.exec_driver_sql("SELECT alert_type,title FROM alerts ORDER BY id").all() == [
            ('printer_error', 'Prior'), ('printer_offline', 'Offline')]
        # Exercise adoption of an already-upgraded enum with just 067 missing from the ledger.
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
    assert bootstrap_database(native_engine)['applied'] == [migration.MIGRATION_ID]
    assert bootstrap_database(native_engine)['applied'] == []
