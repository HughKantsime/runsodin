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
    assert migration.CURRENT == tuple(kind.value for kind in AlertType)[:len(migration.CURRENT)]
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
    assert POST027_MIGRATIONS[-45:] == (
        ("python:079-slicer-arrival", "core.schema.migrations.079_slicer_arrival"),
        (migration.MIGRATION_ID, migration.__name__),
        ("python:081-serial-sequences", "core.schema.migrations.081_serial_sequences"),
        ("python:082-automation-hooks", "core.schema.migrations.082_automation_hooks"),
        ("python:083-label-subject", "core.schema.migrations.083_label_subject"),
        ("python:084-serial-packing", "core.schema.migrations.084_serial_packing"),
        ("python:085-printer-reservations", "core.schema.migrations.085_printer_reservations"),
        ("python:086-plate-clear-gate", "core.schema.migrations.086_plate_clear_gate"),
        ("python:087-alert-external-handoffs", "core.schema.migrations.087_alert_external_handoffs"),
        ("python:088-printer-api-type-backfill", "core.schema.migrations.088_printer_api_type_backfill"),
        ("python:089-print-attempt-evidence", "core.schema.migrations.089_print_attempt_evidence"),
        ("python:090-spoolman-delivery", "core.schema.migrations.090_spoolman_delivery"),
        ("python:091-timelapse-frame-retirement", "core.schema.migrations.091_timelapse_frame_retirement"),
        ("python:092-timelapse-publication-recovery", "core.schema.migrations.092_timelapse_publication_recovery"),
        ("python:093-print-started-alert", "core.schema.migrations.093_print_started_alert"),
        ("python:094-plug-energy-open", "core.schema.migrations.094_plug_energy_open"),
        ("python:095-ams-reported-units", "core.schema.migrations.095_ams_reported_units"),
        ("python:096-power-unsent", "core.schema.migrations.096_power_unsent"),
        ("python:097-store-orders", "core.schema.migrations.097_store_orders"),
        ("python:098-power-attested", "core.schema.migrations.098_power_attested"),
        ("python:099-timelapse-archive", "core.schema.migrations.099_timelapse_archive"),
        ("python:100-library-folders", "core.schema.migrations.100_library_folders"),
        ("python:101-ams-drying", "core.schema.migrations.101_ams_drying"),
        ("python:102-timelapse-original", "core.schema.migrations.102_timelapse_original"),
        ("python:103-printer-firmware", "core.schema.migrations.103_printer_firmware"),
        ("python:104-timelapse-removal", "core.schema.migrations.104_timelapse_removal"),
        ("python:105-pctg", "core.schema.migrations.105_pctg"),
        ("python:106-printer-availability", "core.schema.migrations.106_printer_availability"),
        ("python:107-plug-energy-source", "core.schema.migrations.107_plug_energy_source"),
        ("python:108-system-alert-type", "core.schema.migrations.108_system_alert_type"),
        ("python:109-printer-pause-log", "core.schema.migrations.109_printer_pause_log"),
        ("python:110-slot-reports", "core.schema.migrations.110_slot_reports"),
        ("python:111-traceability-fields", "core.schema.migrations.111_traceability_fields"),
        ("python:112-filament-corrections", "core.schema.migrations.112_filament_corrections"),
        ("python:113-plate-plans", "core.schema.migrations.113_plate_plans"),
        ("python:114-ams-evidence-v2", "core.schema.migrations.114_ams_evidence_v2"),
        ("python:115-drop-folders", "core.schema.migrations.115_drop_folders"),
        ("python:116-job-name-match", "core.schema.migrations.116_job_name_match"),
        ("python:117-restricted-print-names", "core.schema.migrations.117_restricted_print_names"),
        ("python:118-power-circuits", "core.schema.migrations.118_power_circuits"),
        ("python:119-printer-connection-issue", "core.schema.migrations.119_printer_connection_issue"),
        ("python:120-plug-wake-failed", "core.schema.migrations.120_plug_wake_failed"),
        ("python:121-file-print-record", "core.schema.migrations.121_file_print_record"),
        ("python:122-library-list-indexes", "core.schema.migrations.122_library_list_indexes"),
        ("python:123-archive-deleted", "core.schema.migrations.123_archive_deleted"),
    )
    assert migration.MIGRATION_ID in bootstrap_database(native_engine)["applied"]
    assert bootstrap_database(native_engine)["applied"] == []
    with native_engine.begin() as conn:
        import_module("core.schema.migrations.108_system_alert_type").validate(conn)
        for mid in (migration.MIGRATION_ID, migration.offline.MIGRATION_ID):
            conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": mid})
    assert bootstrap_database(native_engine)["applied"] == [migration.offline.MIGRATION_ID, migration.MIGRATION_ID]


@pytest.mark.parametrize("missing_shape", [(), None])
def test_recorded_offline_migration_defers_enum_validation_to_successor(monkeypatch, missing_shape):
    from core.schema import migrator
    db = Mock(dialect=SimpleNamespace(name="postgresql"))
    monkeypatch.setattr(migrator, "ensure_ledger", Mock())
    monkeypatch.setattr(migrator, "_checksum", lambda path: "recorded")
    monkeypatch.setattr(migrator, "_recorded", lambda *args: ("recorded", "postgresql"))
    shape = Mock(return_value=import_module("core.schema.migrations.108_system_alert_type").CURRENT)
    monkeypatch.setattr(migration.offline, "shape", shape)
    assert migrator.apply_python_migration(db, migration.offline.__name__) is False
    shape.assert_not_called()
    assert migrator.apply_python_migration(db, migration.__name__) is False
    shape.assert_not_called()
    assert migrator.apply_python_migration(db, "core.schema.migrations.093_print_started_alert") is False
    shape.assert_not_called()
    assert migrator.apply_python_migration(db, "core.schema.migrations.108_system_alert_type") is False
    shape.assert_called_once_with(db)
    shape.return_value = missing_shape
    with pytest.raises(MigrationError):
        migrator.apply_python_migration(db, "core.schema.migrations.108_system_alert_type")

    # A restore with only 067 ledgered still needs its schema checked.
    monkeypatch.setattr(migrator, "_recorded", lambda conn, mid:
                        ("recorded", "postgresql") if mid == migration.offline.MIGRATION_ID else None)
    with pytest.raises(MigrationError):
        migrator.apply_python_migration(db, migration.offline.__name__)
