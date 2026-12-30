"""Fresh, upgraded and restored MQTT meters."""
from importlib import import_module

import pytest
from sqlalchemy import event, text

from core.schema import bootstrap
from core.schema.migrator import MigrationError, apply_python_migration
from modules.system import backup_service
from tests.test_contracts.test_ams_evidence_v2_migration import skip_114
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.107_plug_energy_source")


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize("upgrade", [False, True])
def test_meter_schema(native_engine, upgrade, monkeypatch):
    engine = native_engine
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

    def seed():
        with engine.begin() as db:
            db.exec_driver_sql("INSERT INTO printers(id,name,plug_type,plug_entity_id) VALUES(301,'Meter','mqtt','cmd')")

    if upgrade:
        with monkeypatch.context() as patch:
            skip_114(patch)
            patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'api_tokens')
            patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'print_jobs',
                          bootstrap.RAW_REQUIRED_COLUMNS['print_jobs'] - {'archive_deleted_at'})
            patch.setattr(bootstrap, "apply_python_migration",
                          lambda db, name: name not in (migration.__name__, "core.schema.migrations.108_system_alert_type", "core.schema.migrations.109_printer_pause_log", "core.schema.migrations.110_slot_reports", "core.schema.migrations.111_traceability_fields", "core.schema.migrations.112_filament_corrections", "core.schema.migrations.113_plate_plans", 'core.schema.migrations.115_drop_folders', 'core.schema.migrations.116_job_name_match', 'core.schema.migrations.117_restricted_print_names', 'core.schema.migrations.118_power_circuits', 'core.schema.migrations.119_printer_connection_issue', 'core.schema.migrations.120_plug_wake_failed', 'core.schema.migrations.121_file_print_record', 'core.schema.migrations.122_library_list_indexes', 'core.schema.migrations.123_archive_deleted') and apply_python_migration(db, name))
            patch.setattr(bootstrap, "RAW_REQUIRED_TABLES", bootstrap.RAW_REQUIRED_TABLES - {migration.TABLE, "printer_pause_log"})
            field_tables = {"power_circuits", "power_circuit_printers", "traceability_field_definitions", "traceability_field_values", "traceability_certificate_layouts", "filament_corrections", "plate_plans"}
            patch.setattr(bootstrap, "RAW_REQUIRED_TABLES", bootstrap.RAW_REQUIRED_TABLES - field_tables)
            for table in field_tables:
                patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, table)
            patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, migration.TABLE)
            patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, "printer_pause_log")
            patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, "printers")
            assert bootstrap.bootstrap_database(engine)["applied"][-2] == "python:106-printer-availability"
        # Fresh ORM creation includes the columns even when the migrations are skipped.
        with engine.begin() as db:
            db.exec_driver_sql("ALTER TABLE printers DROP COLUMN plug_wake_failed_at")
            db.exec_driver_sql("ALTER TABLE printers DROP COLUMN connection_issue_at")
            db.exec_driver_sql("ALTER TABLE printers DROP COLUMN connection_issue")
            db.exec_driver_sql("ALTER TABLE printers DROP COLUMN plug_energy_source")
        seed()
        assert bootstrap.bootstrap_database(engine)["applied"] == [migration.MIGRATION_ID, "python:108-system-alert-type", "python:109-printer-pause-log", "python:110-slot-reports", "python:111-traceability-fields", "python:112-filament-corrections", "python:113-plate-plans", "python:114-ams-evidence-v2", "python:115-drop-folders", "python:116-job-name-match", "python:117-restricted-print-names", "python:118-power-circuits", "python:119-printer-connection-issue", "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted"]
    else:
        assert bootstrap.bootstrap_database(engine)["applied"][-18:-1] == [migration.MIGRATION_ID, "python:108-system-alert-type", "python:109-printer-pause-log", "python:110-slot-reports", "python:111-traceability-fields", "python:112-filament-corrections", "python:113-plate-plans", "python:114-ams-evidence-v2", "python:115-drop-folders", "python:116-job-name-match", "python:117-restricted-print-names", "python:118-power-circuits", "python:119-printer-connection-issue", "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted"]
        seed()
    assert bootstrap.bootstrap_database(engine)["applied"] == []
    with engine.begin() as db:
        migration.validate(db)
        assert db.exec_driver_sql("SELECT plug_entity_id,plug_energy_source FROM printers WHERE id=301").one() == ("cmd", None)
        db.execute(text("INSERT INTO plug_energy_reading(printer_id,source,broker,total_kwh,observed_at) "
                        "VALUES(301,'meter',:broker,2,CURRENT_TIMESTAMP)"), {"broker": "a" * 64})
        db.exec_driver_sql("DELETE FROM printers WHERE id=301")
        assert not db.exec_driver_sql("SELECT * FROM plug_energy_reading").first()


def test_backup_requires_both_parts_after_upgrade(tmp_path):
    from sqlalchemy import create_engine
    path = tmp_path / "meter.db"
    engine = create_engine(f"sqlite:///{path}")
    try:
        bootstrap.bootstrap_database(engine)
        backup_service.validate_database(path)
        with engine.begin() as db:
            db.exec_driver_sql("ALTER TABLE plug_energy_reading DROP COLUMN broker")
            with pytest.raises(MigrationError, match="reading table"):
                migration.validate(db)
        with pytest.raises(backup_service.BackupValidationError, match="energy readings"):
            backup_service.validate_database(path)
        with engine.begin() as db:
            migration.readings.drop(db)
            migration.readings.create(db)
            db.exec_driver_sql("ALTER TABLE printers DROP COLUMN plug_energy_source")
        with pytest.raises(backup_service.BackupValidationError, match="energy source"):
            backup_service.validate_database(path)
        with engine.begin() as db:
            migration.readings.drop(db)
        with pytest.raises(backup_service.BackupValidationError, match="energy"):
            backup_service.validate_database(path)
        with engine.begin() as db:
            db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
        backup_service.validate_database(path)
    finally:
        engine.dispose()
