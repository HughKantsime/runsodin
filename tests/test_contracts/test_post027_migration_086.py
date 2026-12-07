<<<<<<< ours
"""Released and fresh printer rows upgrade with the automatic plate gate off."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, text
=======
"""The live and upgraded handoff tables have the same lifecycle and restore inventory."""
from importlib import import_module

import pytest
from sqlalchemy import inspect, text
>>>>>>> theirs

from core import db_compat
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
<<<<<<< ours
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
        conn.exec_driver_sql("ALTER TABLE printers DROP COLUMN wait_for_plate_clear")
        conn.exec_driver_sql("INSERT INTO printers(id,name) VALUES(955,'Workshop')")
        conn.execute(forget, {"id": migration.MIGRATION_ID})
    upgraded = bootstrap_database(engine)
    assert upgraded["applied"] == [migration.MIGRATION_ID]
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
=======
from modules.notifications.models import external_handoffs
from modules.system.postgres_backup_service import canonical_tables
from tests.test_contracts.test_first_layer_done_alert import (
    both_databases, disposable_postgres, native_engine, pg_engine,
)
from tests.test_contracts import test_post027_migration_032 as released

M = import_module("core.schema.migrations.086_alert_external_handoffs")
COLUMNS = set("id user_id org_id printer_id job_id spool_id channel destination fingerprint alert_type severity "
              "title message source claim_key claimed_at detection_id attempts created_at lease_until admin_database_alert operator_scoped".split())


@both_databases
def test_fresh_upgrade_repeat_and_bad_shape(native_engine, monkeypatch):
    engine = native_engine
    monkeypatch.setattr(db_compat, "IS_SQLITE", engine.dialect.name == "sqlite")
    fresh = bootstrap_database(engine)
    assert M.MIGRATION_ID in fresh["applied"]
    assert M.TABLE in canonical_tables()
    assert {c["name"] for c in inspect(engine).get_columns(M.TABLE)} == set(external_handoffs.c.keys()) == COLUMNS
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE alert_external_handoffs"))
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": M.MIGRATION_ID})
        conn.execute(text("INSERT INTO printers(id,name) VALUES(955,'Workshop')"))
    assert bootstrap_database(engine)["applied"] == [M.MIGRATION_ID]
    again = bootstrap_database(engine)
    assert not again["applied"] and again["schema_fingerprint"] == fresh["schema_fingerprint"]
    with engine.begin() as conn:
        assert conn.scalar(text("SELECT name FROM printers WHERE id=955")) == "Workshop"
        conn.execute(text("ALTER TABLE alert_external_handoffs ADD COLUMN unexpected INTEGER"))
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": M.MIGRATION_ID})
    with pytest.raises(MigrationError, match="shape differs"):
        bootstrap_database(engine)
    with engine.connect() as conn:
        assert not conn.scalar(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id"), {"id": M.MIGRATION_ID})


@both_databases
def test_each_parent_removes_its_own_pending_copy(native_engine, monkeypatch):
    engine = native_engine
    monkeypatch.setattr(db_compat, "IS_SQLITE", engine.dialect.name == "sqlite")
    bootstrap_database(engine)
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.exec_driver_sql("INSERT INTO groups(id,name) VALUES(808,'Fixture')")
        conn.exec_driver_sql("INSERT INTO users(id,username,role,password_hash) VALUES(808,'fixture','viewer','unused')")
        conn.exec_driver_sql("INSERT INTO printers(id,name) VALUES(808,'Fixture')")
        conn.exec_driver_sql("INSERT INTO jobs(id,item_name,status) VALUES(808,'Fixture','pending')")
        conn.exec_driver_sql("INSERT INTO filament_library(id,brand,name) VALUES(808,'Fixture','Fixture')")
        conn.exec_driver_sql("INSERT INTO spools(id,filament_id) VALUES(808,808)")
        parents = {"users": "user_id", "groups": "org_id", "printers": "printer_id", "jobs": "job_id", "spools": "spool_id"}
        for table, column in parents.items():
            conn.execute(external_handoffs.insert().values(id=table, source="daemon",
                         channel="email" if column == "user_id" else "system_webhook",
                         alert_type="bed_cooled", severity="info", title="Fixture", **{column: 808}))
        remaining = set(parents)
        for table in parents:
            conn.execute(text(f"DELETE FROM {table} WHERE id=808"))
            remaining.remove(table)
            assert set(conn.execute(text("SELECT id FROM alert_external_handoffs")).scalars()) == remaining


def test_released_fixture_upgrades_through_086(tmp_path):
    from sqlalchemy import create_engine
    released.test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command(tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'odin.db'}")
    with engine.begin() as conn:
        assert conn.scalar(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id"), {"id": M.MIGRATION_ID})
        M.validate(conn)
>>>>>>> theirs
    engine.dispose()
