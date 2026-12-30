"""System alerts preserve delivery choices and history on upgrade."""
import json
from importlib import import_module
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from core.base import AlertType
from core.schema import bootstrap
from core.schema.migrator import MigrationError, _recorded, apply_python_migration
from modules.notifications.schemas import AlertTypeEnum
from tests.test_contracts.test_ams_evidence_v2_migration import skip_114
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.108_system_alert_type")


def test_postgres_appends_exactly_one_label(monkeypatch):
    assert migration.CURRENT == tuple(kind.value for kind in AlertType) == tuple(kind.value for kind in AlertTypeEnum)
    labels = list(migration.PRIOR)
    db = Mock()
    db.dialect.name = "postgresql"
    monkeypatch.setattr(migration, "_recorded", lambda *args: None)
    monkeypatch.setattr(migration.offline, "shape", lambda conn: tuple(labels))
    db.exec_driver_sql.side_effect = lambda ddl: labels.append("system")
    migration.prepare_enum(db)
    migration.prepare_enum(db)
    migration.validate(db)
    db.exec_driver_sql.assert_called_once_with("ALTER TYPE public.alerttype ADD VALUE 'system'")
    labels.append("unexpected")
    with pytest.raises(MigrationError):
        migration.validate(db)


def snapshot(db):
    preferences = db.exec_driver_sql(
        "SELECT id,user_id,alert_type,in_app,browser_push,email,threshold_value FROM alert_preferences ORDER BY id").all()
    webhooks = db.exec_driver_sql("SELECT alert_types FROM webhooks ORDER BY id").scalars().all()
    hooks = db.exec_driver_sql("SELECT CAST(events AS TEXT) FROM automation_hooks ORDER BY id").scalars().all()
    history = db.exec_driver_sql("SELECT alert_type,title FROM alerts ORDER BY id").all()
    return preferences, webhooks, hooks, history


def bootstrap_before_108(engine, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(migration, "prepare_enum", lambda db: None)
        skip_114(patch)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'api_tokens')
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'print_jobs',
                      bootstrap.RAW_REQUIRED_COLUMNS['print_jobs'] - {'archive_deleted_at'})
        patch.setattr(bootstrap, "apply_python_migration",
                      lambda db, name: name not in (migration.__name__, "core.schema.migrations.109_printer_pause_log", "core.schema.migrations.110_slot_reports", "core.schema.migrations.111_traceability_fields", "core.schema.migrations.112_filament_corrections", "core.schema.migrations.113_plate_plans", 'core.schema.migrations.115_drop_folders', 'core.schema.migrations.116_job_name_match', 'core.schema.migrations.117_restricted_print_names', 'core.schema.migrations.118_power_circuits', 'core.schema.migrations.119_printer_connection_issue', 'core.schema.migrations.120_plug_wake_failed', 'core.schema.migrations.121_file_print_record', 'core.schema.migrations.122_library_list_indexes', 'core.schema.migrations.123_archive_deleted') and apply_python_migration(db, name))
        patch.setattr(bootstrap, "RAW_REQUIRED_TABLES", bootstrap.RAW_REQUIRED_TABLES - {"printer_pause_log"})
        field_tables = {"power_circuits", "power_circuit_printers", "traceability_field_definitions", "traceability_field_values", "traceability_certificate_layouts", "filament_corrections", "plate_plans"}
        patch.setattr(bootstrap, "RAW_REQUIRED_TABLES", bootstrap.RAW_REQUIRED_TABLES - field_tables)
        for table in field_tables:
            patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, table)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, "printer_pause_log")
        assert bootstrap.bootstrap_database(engine)["applied"][-2] == "python:107-plug-energy-source"


@pytest.mark.postgresql
@pytest.mark.parametrize("native_engine", ["postgresql"], indirect=True)
def test_restart_after_enum_commit_before_108(native_engine, monkeypatch):
    engine = native_engine
    bootstrap_before_108(engine, monkeypatch)
    with engine.begin() as db:
        migration.started.validate(db)
        assert _recorded(db, migration.started.MIGRATION_ID)
        db.exec_driver_sql("INSERT INTO users(id,username,password_hash,role,is_active) "
                           "VALUES(1,'admin','fixture','admin',TRUE)")
        db.exec_driver_sql("INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email,threshold_value) "
                           "VALUES(1,'maintenance_overdue',FALSE,TRUE,TRUE,7)")
        db.exec_driver_sql("""INSERT INTO webhooks(name,url,alert_types)
                              VALUES('Hook','https://example.test','["maintenance_overdue"]')""")
        before = snapshot(db)

    # Simulate losing the process after PostgreSQL commits the label but before the data transaction.
    with engine.begin() as db:
        migration.prepare_enum(db)
    with engine.connect() as db:
        assert migration.offline.shape(db) == migration.CURRENT
        assert _recorded(db, migration.MIGRATION_ID) is None
        assert snapshot(db) == before

    first = bootstrap.bootstrap_database(engine)
    assert first["applied"] == [migration.MIGRATION_ID, "python:109-printer-pause-log", "python:110-slot-reports", "python:111-traceability-fields", "python:112-filament-corrections", "python:113-plate-plans", "python:114-ams-evidence-v2", "python:115-drop-folders", "python:116-job-name-match", "python:117-restricted-print-names", "python:118-power-circuits", "python:119-printer-connection-issue", "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted"]
    with engine.connect() as db:
        assert _recorded(db, migration.MIGRATION_ID)
        after = snapshot(db)
        original, copied = after[0]
        assert original == before[0][0]
        assert copied[1:] == (1, "system", False, True, True, 7)
        assert list(map(json.loads, after[1])) == [["maintenance_overdue", "system"]]

    second = bootstrap.bootstrap_database(engine)
    assert second["applied"] == [] and first["schema_fingerprint"] == second["schema_fingerprint"]
    with engine.connect() as db:
        assert snapshot(db) == after


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_and_repeat(native_engine, monkeypatch):
    engine = native_engine
    bootstrap_before_108(engine, monkeypatch)
    unchanged = [None, "", "[]", '["all"]', '["ALL","maintenance_overdue"]', '["system","maintenance_overdue"]',
                 '["printer_error"]', "null", "broken", '"maintenance_overdue"', '["maintenance_overdue",null]']
    with engine.begin() as db:
        migration.started.validate(db)
        db.exec_driver_sql("INSERT INTO alerts(user_id,alert_type,severity,title) "
                           "VALUES(1,'maintenance_overdue','critical','Low disk space')")
        db.exec_driver_sql("INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email,threshold_value) "
                           "VALUES(1,'maintenance_overdue',TRUE,FALSE,FALSE,NULL),"
                           "(1,'maintenance_overdue',FALSE,TRUE,TRUE,7),(2,'maintenance_overdue',TRUE,NULL,FALSE,NULL),"
                           "(3,'spool_low',TRUE,FALSE,TRUE,25)")
        if engine.dialect.name == "sqlite":
            db.exec_driver_sql("INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email) "
                               "VALUES(1,'MAINTENANCE_OVERDUE',TRUE,FALSE,FALSE),(4,'MAINTENANCE_OVERDUE',FALSE,FALSE,TRUE)")
        for selection in ['["maintenance_overdue"]', '["HMS_ERROR"," MAINTENANCE_OVERDUE "]', *unchanged]:
            db.execute(text("INSERT INTO webhooks(name,url,alert_types) VALUES('Hook','https://example.test',:events)"),
                       {"events": selection})
        for events in ('["printer_error","maintenance_overdue"]', '["printer_error"]'):
            db.execute(text("INSERT INTO automation_hooks(name,target_url,secret,events) "
                            "VALUES('Hook','https://example.test','unused',:events)"), {"events": events})
        before = snapshot(db)

    first = bootstrap.bootstrap_database(engine)
    assert first["applied"] == [migration.MIGRATION_ID, "python:109-printer-pause-log", "python:110-slot-reports", "python:111-traceability-fields", "python:112-filament-corrections", "python:113-plate-plans", "python:114-ams-evidence-v2", "python:115-drop-folders", "python:116-job-name-match", "python:117-restricted-print-names", "python:118-power-circuits", "python:119-printer-connection-issue", "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted"]
    with engine.begin() as db:
        migration.validate(db)
        after = snapshot(db)
        prefs, webhooks, hooks, history = after
        assert history == before[3] and prefs[:len(before[0])] == before[0]
        expected = [(1, 'system', False, True, True, 7), (2, 'system', True, None, False, None)]
        if engine.dialect.name == "sqlite":
            expected.append((4, 'system', False, False, True, None))
        assert sorted(row[1:] for row in prefs[len(before[0]):]) == expected
        assert list(map(json.loads, webhooks[:2])) == [
            ["maintenance_overdue", "system"], ["HMS_ERROR", " MAINTENANCE_OVERDUE ", "system"]]
        assert webhooks[2:] == unchanged
        assert list(map(json.loads, hooks)) == [["printer_error", "maintenance_overdue", "system"], ["printer_error"]]
        migration.apply(db)
        assert snapshot(db) == after
        db.exec_driver_sql("UPDATE alert_preferences SET email=FALSE WHERE alert_type='system'")
        db.exec_driver_sql("""UPDATE webhooks SET alert_types='["maintenance_overdue"]'""")
        edited = snapshot(db)
    second = bootstrap.bootstrap_database(engine)
    assert second["applied"] == [] and first["schema_fingerprint"] == second["schema_fingerprint"]
    with engine.connect() as db:
        assert snapshot(db) == edited
