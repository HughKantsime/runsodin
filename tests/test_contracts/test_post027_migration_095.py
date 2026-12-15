"""Released and fresh printer rows upgrade with the reported units unknown."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, text

from core import db_compat
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts import test_post027_migration_032 as released
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.095_ams_reported_units")


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_restart_and_wrong_shape(native_engine, monkeypatch):
    engine = native_engine
    monkeypatch.setattr(db_compat, "IS_SQLITE", engine.dialect.name == "sqlite")
    fresh = bootstrap_database(engine)
    assert migration.MIGRATION_ID in fresh["applied"]
    forget = text("DELETE FROM odin_schema_migrations WHERE migration_id=:id")
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE printers DROP COLUMN ams_reported_units")
        conn.exec_driver_sql("INSERT INTO printers(id,name) VALUES(955,'Workshop')")
        conn.exec_driver_sql("INSERT INTO filament_library(id,brand,name,material) VALUES(956,'Test','Roll','PLA')")
        conn.exec_driver_sql("INSERT INTO spools(id,filament_id,location_printer_id,location_slot) "
                             "VALUES(957,956,955,17)")
        conn.exec_driver_sql("INSERT INTO filament_slots(printer_id,slot_number,filament_type,assigned_spool_id) "
                             "VALUES(955,17,'PLA',957)")
        conn.execute(forget, {"id": migration.MIGRATION_ID})
    upgraded = bootstrap_database(engine)
    assert upgraded["applied"] == [migration.MIGRATION_ID]
    assert upgraded["schema_fingerprint"] == fresh["schema_fingerprint"]
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT name,ams_reported_units FROM printers WHERE id=955").one() == ("Workshop", None)
        assert conn.exec_driver_sql("SELECT f.assigned_spool_id,s.location_printer_id,s.location_slot "
                                    "FROM filament_slots f JOIN spools s ON s.id=f.assigned_spool_id "
                                    "WHERE f.printer_id=955 AND f.slot_number=17").one() == (957, 955, 17)
        conn.execute(text("UPDATE printers SET ams_reported_units=:fact WHERE id=955"), {"fact": '{"units":[0]}'})
    assert bootstrap_database(engine)["applied"] == []
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT ams_reported_units FROM printers WHERE id=955").scalar_one() == '{"units":[0]}'
        conn.exec_driver_sql("ALTER TABLE printers DROP COLUMN ams_reported_units")
        conn.exec_driver_sql("ALTER TABLE printers ADD COLUMN ams_reported_units BOOLEAN")
        conn.execute(forget, {"id": migration.MIGRATION_ID})
    with pytest.raises(MigrationError, match="ams_reported_units"):
        bootstrap_database(engine)
    with engine.connect() as conn:
        assert not conn.scalar(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id"),
                               {"id": migration.MIGRATION_ID})


def test_published_fixture_upgrades_through_095(tmp_path):
    released.test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command(tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'odin.db'}")
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id"),
                           {"id": migration.MIGRATION_ID})
        migration.validate(conn)
    engine.dispose()
