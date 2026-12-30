"""Pause observations survive upgrades, restarts and printer deletion."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from core.schema import bootstrap
from core.schema.migrator import MigrationError, _recorded, apply_python_migration
from modules.system import backup_service
from tests.test_contracts.test_ams_evidence_v2_migration import skip_114
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.109_printer_pause_log")


def through_108(engine, monkeypatch):
    with monkeypatch.context() as patch:
        skip_114(patch)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'api_tokens')
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'print_jobs',
                      bootstrap.RAW_REQUIRED_COLUMNS['print_jobs'] - {'archive_deleted_at'})
        patch.setattr(bootstrap, "apply_python_migration",
                      lambda db, name: name not in (migration.__name__, "core.schema.migrations.110_slot_reports", "core.schema.migrations.111_traceability_fields", "core.schema.migrations.112_filament_corrections", "core.schema.migrations.113_plate_plans", 'core.schema.migrations.115_drop_folders', 'core.schema.migrations.116_job_name_match', 'core.schema.migrations.117_restricted_print_names', 'core.schema.migrations.118_power_circuits', 'core.schema.migrations.119_printer_connection_issue', 'core.schema.migrations.120_plug_wake_failed', 'core.schema.migrations.121_file_print_record', 'core.schema.migrations.122_library_list_indexes', 'core.schema.migrations.123_archive_deleted') and apply_python_migration(db, name))
        patch.setattr(bootstrap, "RAW_REQUIRED_TABLES", bootstrap.RAW_REQUIRED_TABLES - {migration.TABLE})
        field_tables = {"power_circuits", "power_circuit_printers", "traceability_field_definitions", "traceability_field_values", "traceability_certificate_layouts", "filament_corrections", "plate_plans"}
        patch.setattr(bootstrap, "RAW_REQUIRED_TABLES", bootstrap.RAW_REQUIRED_TABLES - field_tables)
        for table in field_tables:
            patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, table)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, migration.TABLE)
        assert bootstrap.bootstrap_database(engine)["applied"][-2] == "python:108-system-alert-type"


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize("upgrade", [False, True])
def test_pause_schema(native_engine, monkeypatch, upgrade):
    engine = native_engine
    if upgrade:
        through_108(engine, monkeypatch)
        with engine.begin() as db:
            db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(301,'Kept')")
            db.exec_driver_sql("INSERT INTO print_jobs(printer_id,status,started_at) VALUES(301,'running',CURRENT_TIMESTAMP)")
    first = bootstrap.bootstrap_database(engine)
    if upgrade:
        assert first["applied"] == [migration.MIGRATION_ID, "python:110-slot-reports", "python:111-traceability-fields", "python:112-filament-corrections", "python:113-plate-plans", "python:114-ams-evidence-v2", "python:115-drop-folders", "python:116-job-name-match", "python:117-restricted-print-names", "python:118-power-circuits", "python:119-printer-connection-issue", "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted"]
    else:
        assert first["applied"][-16:] == [migration.MIGRATION_ID, "python:110-slot-reports", "python:111-traceability-fields", "python:112-filament-corrections", "python:113-plate-plans", "python:114-ams-evidence-v2", "python:115-drop-folders", "python:116-job-name-match", "python:117-restricted-print-names", "python:118-power-circuits", "python:119-printer-connection-issue", "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted", "orm-baseline:1"]
    with engine.begin() as db:
        migration.validate(db)
        assert not db.exec_driver_sql("SELECT * FROM printer_pause_log").first()
        if not upgrade:
            db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(301,'New')")
        assert bootstrap.RAW_REQUIRED_COLUMNS[migration.TABLE] == {
            "id", "printer_id", "kind", "occurred_at", "gap_before", "print_job_id", "process"}
        db.exec_driver_sql("INSERT INTO printer_pause_log(printer_id,kind,occurred_at,print_job_id,process) "
                           "VALUES(301,'started',CURRENT_TIMESTAMP,501,'monitor')")
        db.exec_driver_sql("INSERT INTO printer_pause_log(printer_id,kind,occurred_at,process) "
                           "VALUES(301,'paused',CURRENT_TIMESTAMP,'monitor')")
        db.exec_driver_sql("DELETE FROM printers WHERE id=301")
        with pytest.raises(IntegrityError), db.begin_nested():
            db.exec_driver_sql("INSERT INTO printer_pause_log(printer_id,kind,occurred_at,process) VALUES(301,'runout',CURRENT_TIMESTAMP,'monitor')")
        with pytest.raises(IntegrityError), db.begin_nested():
            db.exec_driver_sql("INSERT INTO printer_pause_log(printer_id,kind,occurred_at) VALUES(301,'paused',CURRENT_TIMESTAMP)")
    again = bootstrap.bootstrap_database(engine)
    assert again["applied"] == [] and again["schema_fingerprint"] == first["schema_fingerprint"]
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT printer_id,kind,gap_before,print_job_id,process FROM printer_pause_log ORDER BY id").all() == [
            (301, "started", 0, 501, "monitor"), (301, "paused", 0, None, "monitor")]
        if upgrade:
            assert db.scalar(text("SELECT count(*) FROM print_jobs WHERE printer_id=301")) == 1


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_restart_before_ledger_write(native_engine, monkeypatch):
    engine = native_engine
    through_108(engine, monkeypatch)
    with monkeypatch.context() as patch:
        apply = migration.apply

        def interrupted(db):
            apply(db)
            raise RuntimeError("power lost")

        patch.setattr(migration, "apply", interrupted)
        with pytest.raises(RuntimeError, match="power lost"):
            bootstrap.bootstrap_database(engine)
    with engine.connect() as db:
        assert not _recorded(db, migration.MIGRATION_ID)
        assert not inspect(db).has_table(migration.TABLE)
    assert bootstrap.bootstrap_database(engine)["applied"] == [migration.MIGRATION_ID, "python:110-slot-reports", "python:111-traceability-fields", "python:112-filament-corrections", "python:113-plate-plans", "python:114-ams-evidence-v2", "python:115-drop-folders", "python:116-job-name-match", "python:117-restricted-print-names", "python:118-power-circuits", "python:119-printer-connection-issue", "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted"]
    assert not bootstrap.bootstrap_database(engine)["applied"]


def test_backup_checks_table_and_index_after_upgrade(tmp_path, monkeypatch):
    path = tmp_path / "pauses.db"
    engine = create_engine(f"sqlite:///{path}")
    try:
        through_108(engine, monkeypatch)
        backup_service.validate_database(path)
        bootstrap.bootstrap_database(engine)
        backup_service.validate_database(path)
        for index in (migration.window, migration.marker):
            with engine.begin() as db:
                index.drop(db)
                with pytest.raises(MigrationError, match="index"):
                    migration.validate(db)
            with pytest.raises(backup_service.BackupValidationError, match="pause log index"):
                backup_service.validate_database(path)
            with engine.begin() as db:
                index.create(db)
        for column in ("print_job_id", "process"):
            with engine.begin() as db:
                db.exec_driver_sql(f"ALTER TABLE printer_pause_log RENAME COLUMN {column} TO missing")
                with pytest.raises(MigrationError, match="schema"):
                    migration.validate(db)
            with pytest.raises(backup_service.BackupValidationError, match="pause log"):
                backup_service.validate_database(path)
            with engine.begin() as db:
                db.exec_driver_sql(f"ALTER TABLE printer_pause_log RENAME COLUMN missing TO {column}")
        with engine.begin() as db:
            migration.observations.drop(db)
        with pytest.raises(backup_service.BackupValidationError, match="pause log"):
            backup_service.validate_database(path)
    finally:
        engine.dispose()
