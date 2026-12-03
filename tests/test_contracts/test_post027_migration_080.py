"""Migration 080 changes only the native enum and keeps the previous ledger valid."""
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.dialects.postgresql import ENUM

from core.base import AlertType
from core.schema import bootstrap_database
from core.schema.bootstrap import POST027_MIGRATIONS
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine


migration = import_module("core.schema.migrations.080_first_layer_done_alert")


def test_postgres_appends_exactly_one_label(monkeypatch):
    assert migration.CURRENT == tuple(kind.value for kind in AlertType)
    labels = list(migration.PRIOR)
    db = Mock(dialect=SimpleNamespace(name="postgresql"))
    inspector = Mock()
    inspector.get_columns.return_value = [{"name": "alert_type", "type": ENUM(name="alerttype")}]
    inspector.get_enums.side_effect = lambda schema: [{"name": "alerttype", "labels": labels}]
    monkeypatch.setattr(migration.offline, "inspect", lambda conn: inspector)
    db.exec_driver_sql.side_effect = lambda ddl: labels.append("first_layer_done")
    migration.apply(db)
    migration.apply(db)
    db.exec_driver_sql.assert_called_once_with("ALTER TYPE public.alerttype ADD VALUE 'first_layer_done'")
    labels.append("unexpected")
    with pytest.raises(MigrationError):
        migration.apply(db)


def test_sqlite_preserves_schema_and_rows():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        for table in ("alerts", "alert_preferences"):
            conn.exec_driver_sql(f"CREATE TABLE {table} (alert_type VARCHAR(19))")
            conn.exec_driver_sql(f"INSERT INTO {table} VALUES ('bed_cooled')")
        schema_version = conn.exec_driver_sql("PRAGMA schema_version").scalar_one()
        migration.apply(conn)
        migration.apply(conn)
        assert conn.exec_driver_sql("PRAGMA schema_version").scalar_one() == schema_version
        for table in ("alerts", "alert_preferences"):
            assert conn.exec_driver_sql(f"SELECT * FROM {table}").all() == [("bed_cooled",)]


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_ledger_restart_and_previous_migration_adoption(native_engine):
    assert POST027_MIGRATIONS[-2:] == (
        ("python:079-slicer-arrival", "core.schema.migrations.079_slicer_arrival"),
        (migration.MIGRATION_ID, migration.__name__),
    )
    assert migration.MIGRATION_ID in bootstrap_database(native_engine)["applied"]
    assert bootstrap_database(native_engine)["applied"] == []
    with native_engine.begin() as conn:
        migration.validate(conn)
        for mid in (migration.MIGRATION_ID, migration.offline.MIGRATION_ID):
            conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": mid})
    assert bootstrap_database(native_engine)["applied"] == [migration.offline.MIGRATION_ID, migration.MIGRATION_ID]
