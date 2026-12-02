from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import String, create_engine, text
from sqlalchemy.dialects.postgresql import ENUM

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError, apply_python_migration
from tests.test_contracts.test_education_classes_migration import pg_engine

migration = import_module("core.schema.migrations.067_printer_offline_alert")


def test_pinned_enum_matches_model():
    from core.base import AlertType
    assert migration.CURRENT == tuple(item.value for item in AlertType)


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


def test_published_sqlite_fixture_upgrades_through_offline_alert(tmp_path):
    from tests.test_contracts.test_post027_migration_032 import test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command
    test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command(tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'odin.db'}")
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM odin_schema_migrations WHERE migration_id=:id"),
                          {"id": migration.MIGRATION_ID}).scalar_one() == 1
    engine.dispose()


@pytest.mark.postgresql
def test_native_upgrade_from_066_and_repeat_boot(pg_engine, monkeypatch):
    from core.schema import bootstrap
    # The fixture owns this isolated database. Build the previous ledger first.
    # Later migrations exist (068 since the F31 merge): cut the registry at this migration, not at the end.
    at = [mid for mid, _ in bootstrap.POST027_MIGRATIONS].index(migration.MIGRATION_ID)
    with monkeypatch.context() as previous:
        previous.setattr(bootstrap, 'POST027_MIGRATIONS', bootstrap.POST027_MIGRATIONS[:at])
        bootstrap_database(pg_engine)
    with pg_engine.begin() as db:
        assert migration.shape(db) == migration.PRIOR
        db.exec_driver_sql("INSERT INTO alerts(user_id,alert_type,severity,title) VALUES(1,'printer_error','info','Prior')")
    with monkeypatch.context() as through:
        through.setattr(bootstrap, 'POST027_MIGRATIONS', bootstrap.POST027_MIGRATIONS[:at + 1])
        assert bootstrap_database(pg_engine)['applied'] == [migration.MIGRATION_ID]
    with pg_engine.begin() as db:
        migration.validate(db)
        db.exec_driver_sql("INSERT INTO alerts(user_id,alert_type,severity,title) VALUES(1,'printer_offline','warning','Offline')")
        assert db.exec_driver_sql("SELECT count(*) FROM alerts").scalar_one() == 2
    assert bootstrap_database(pg_engine)['applied'] == [mid for mid, _ in bootstrap.POST027_MIGRATIONS[at + 1:]]
    assert bootstrap_database(pg_engine)['applied'] == []
