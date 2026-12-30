"""Slot reports are optional on fresh, upgraded and restored databases."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, inspect, text

from core.schema import bootstrap
from core.schema.migrator import MigrationError, _recorded
from modules.system import backup_service
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.110_slot_reports")
both = pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)],
                               indirect=True)


def through_109(engine):
    # Fresh bootstrap creates the current ORM columns even if migration 110 is skipped.
    bootstrap.bootstrap_database(engine)
    with engine.begin() as db:
        for name in migration.COLUMNS:
            db.exec_driver_sql(f"ALTER TABLE filament_slots DROP COLUMN {name}")
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
        assert _recorded(db, "python:109-printer-pause-log")


@both
@pytest.mark.parametrize("upgrade", [False, True])
def test_slot_schema(native_engine, upgrade):
    engine = native_engine
    if upgrade:
        through_109(engine)
        with engine.begin() as db:
            db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(301,'Kept')")
            db.exec_driver_sql("INSERT INTO filament_slots(printer_id,slot_number,filament_type,color_hex) "
                               "VALUES(301,1,'PLA','112233')")
    first = bootstrap.bootstrap_database(engine)
    if upgrade:
        assert first["applied"] == [migration.MIGRATION_ID]
    else:
        assert first["applied"][-15:] == [migration.MIGRATION_ID, "python:111-traceability-fields", "python:112-filament-corrections", "python:113-plate-plans", "python:114-ams-evidence-v2", "python:115-drop-folders", "python:116-job-name-match", "python:117-restricted-print-names", "python:118-power-circuits", "python:119-printer-connection-issue", "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted", "orm-baseline:1"]
    with engine.begin() as db:
        migration.validate(db)
        migration.apply(db)
        columns = {c["name"]: c for c in inspect(db).get_columns("filament_slots")}
        for name, kind in (("reported_type", "TEXT"), ("reported_color_hex", "TEXT"), ("edited_at", "TIMESTAMP")):
            assert str(columns[name]["type"]) == kind
            assert columns[name]["nullable"] and columns[name]["default"] is None
        if upgrade:
            assert db.exec_driver_sql("SELECT filament_type,color_hex,reported_type,reported_color_hex,edited_at "
                                      "FROM filament_slots WHERE printer_id=301").one() == ("PLA", "112233", None, None, None)
    again = bootstrap.bootstrap_database(engine)
    assert again["applied"] == [] and again["schema_fingerprint"] == first["schema_fingerprint"]


@both
def test_restart_before_ledger_write(native_engine, monkeypatch):
    engine = native_engine
    through_109(engine)
    apply = migration.apply

    def interrupted(db):
        apply(db)
        raise RuntimeError("power lost")

    with monkeypatch.context() as patch:
        patch.setattr(migration, "apply", interrupted)
        with pytest.raises(RuntimeError, match="power lost"):
            bootstrap.bootstrap_database(engine)
    with engine.connect() as db:
        assert not _recorded(db, migration.MIGRATION_ID)
        assert not set(migration.COLUMNS).intersection(c["name"] for c in inspect(db).get_columns("filament_slots"))
    assert bootstrap.bootstrap_database(engine)["applied"] == [migration.MIGRATION_ID]
    assert not bootstrap.bootstrap_database(engine)["applied"]


@both
@pytest.mark.parametrize("definition", ["reported_type TEXT NOT NULL", "reported_color_hex TEXT DEFAULT 'red'", "edited_at TEXT"])
def test_wrong_shape_refused(native_engine, definition):
    through_109(native_engine)
    with native_engine.begin() as db:
        db.exec_driver_sql("ALTER TABLE filament_slots ADD COLUMN " + definition)
    with pytest.raises(MigrationError, match="filament_slots"):
        bootstrap.bootstrap_database(native_engine)
    with native_engine.connect() as db:
        assert not _recorded(db, migration.MIGRATION_ID)


def test_backup_checks_slot_columns_after_upgrade(tmp_path):
    path = tmp_path / "slots.db"
    engine = create_engine(f"sqlite:///{path}")
    try:
        through_109(engine)
        backup_service.validate_database(path)
        bootstrap.bootstrap_database(engine)
        backup_service.validate_database(path)
        for name in migration.COLUMNS:
            with engine.begin() as db:
                db.exec_driver_sql(f"ALTER TABLE filament_slots RENAME COLUMN {name} TO missing")
                with pytest.raises(MigrationError, match=name):
                    migration.validate(db)
            with pytest.raises(backup_service.BackupValidationError, match="slot reports"):
                backup_service.validate_database(path)
            with engine.begin() as db:
                db.exec_driver_sql(f"ALTER TABLE filament_slots RENAME COLUMN missing TO {name}")
    finally:
        engine.dispose()
