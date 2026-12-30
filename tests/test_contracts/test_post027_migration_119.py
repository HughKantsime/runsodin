"""Nullable printer connection evidence on fresh and upgraded databases."""
import pytest
from sqlalchemy import create_engine, inspect, text

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from modules.system import backup_service
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

ID = "python:119-printer-connection-issue"


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_connection_issue_upgrade(native_engine):
    fresh = bootstrap_database(native_engine)
    assert fresh["applied"][-6:] == [ID, "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted", "orm-baseline:1"]
    with native_engine.begin() as db:
        assert [c["name"] for c in inspect(db).get_columns("printers")][-4:] == [
            "plug_energy_source", "connection_issue", "connection_issue_at", "plug_wake_failed_at"]
        db.exec_driver_sql("ALTER TABLE printers DROP COLUMN plug_wake_failed_at")
        db.exec_driver_sql("ALTER TABLE printers DROP COLUMN connection_issue_at")
        db.exec_driver_sql("ALTER TABLE printers DROP COLUMN connection_issue")
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id IN (:id, 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted')"), {"id": ID})
        db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(901,'Kept')")
    upgrade = bootstrap_database(native_engine)
    assert upgrade["applied"] == [ID, "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted"]
    assert upgrade["schema_fingerprint"] == fresh["schema_fingerprint"]
    assert bootstrap_database(native_engine)["applied"] == []
    with native_engine.begin() as db:
        assert db.exec_driver_sql("SELECT name,connection_issue,connection_issue_at FROM printers WHERE id=901").one() == (
            "Kept", None, None)
        db.exec_driver_sql("ALTER TABLE printers DROP COLUMN connection_issue_at")
        db.exec_driver_sql("ALTER TABLE printers ADD COLUMN connection_issue_at TEXT")
    with pytest.raises(MigrationError, match="connection_issue_at"):
        bootstrap_database(native_engine)


def test_backup_requires_recorded_columns(tmp_path):
    path = tmp_path / "printers.db"
    engine = create_engine("sqlite:///" + str(path))
    try:
        bootstrap_database(engine)
        backup_service.validate_database(path)
        with engine.begin() as db:
            db.exec_driver_sql("ALTER TABLE printers DROP COLUMN connection_issue")
        with pytest.raises(backup_service.BackupValidationError, match="connection issue"):
            backup_service.validate_database(path)
    finally:
        engine.dispose()
