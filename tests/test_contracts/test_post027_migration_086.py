"""Released and fresh printer rows upgrade with the automatic plate gate off."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, text

from core import db_compat
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts import test_post027_migration_032 as released
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.086_plate_clear_gate")


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_restart_and_wrong_shape(native_engine, monkeypatch):
    engine = native_engine
    monkeypatch.setattr(db_compat, "IS_SQLITE", engine.dialect.name == "sqlite")
    fresh = bootstrap_database(engine)
    assert migration.MIGRATION_ID in fresh["applied"]
    forget = text("DELETE FROM odin_schema_migrations WHERE migration_id=:id")
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE printers DROP COLUMN ams_reported_units")
        conn.execute(forget, {"id": "python:095-ams-reported-units"})
        conn.exec_driver_sql("ALTER TABLE printers DROP COLUMN wait_for_plate_clear")
        conn.exec_driver_sql("INSERT INTO printers(id,name) VALUES(955,'Workshop')")
        conn.execute(forget, {"id": migration.MIGRATION_ID})
    upgraded = bootstrap_database(engine)
    assert upgraded["applied"] == [migration.MIGRATION_ID, "python:095-ams-reported-units"]
    assert upgraded["schema_fingerprint"] == fresh["schema_fingerprint"]
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT name,wait_for_plate_clear FROM printers WHERE id=955").one() == ("Workshop", False)
        conn.exec_driver_sql("UPDATE printers SET wait_for_plate_clear=TRUE WHERE id=955")
    assert bootstrap_database(engine)["applied"] == []
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT wait_for_plate_clear FROM printers WHERE id=955").scalar_one()
        conn.exec_driver_sql("ALTER TABLE printers DROP COLUMN wait_for_plate_clear")
        conn.exec_driver_sql("ALTER TABLE printers ADD COLUMN wait_for_plate_clear BOOLEAN")
        conn.execute(forget, {"id": migration.MIGRATION_ID})
    with pytest.raises(MigrationError, match="wait_for_plate_clear"):
        bootstrap_database(engine)
    with engine.connect() as conn:
        assert not conn.scalar(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id"),
                               {"id": migration.MIGRATION_ID})


def test_published_fixture_upgrades_through_086(tmp_path):
    released.test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command(tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'odin.db'}")
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id"),
                           {"id": migration.MIGRATION_ID})
        migration.validate(conn)
    engine.dispose()
