"""A plug wake failure has no initial value, including on existing printers."""
import pytest
from sqlalchemy import TIMESTAMP, inspect

from core.schema import bootstrap_database
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

ID = "python:120-plug-wake-failed"


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_plug_wake_upgrade(native_engine):
    fresh = bootstrap_database(native_engine)
    assert fresh["applied"][-5:] == [ID, "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted", "orm-baseline:1"]
    with native_engine.begin() as db:
        db.exec_driver_sql("DELETE FROM odin_schema_migrations WHERE migration_id IN ('python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted')")
        db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(901,'Kept')")
        db.exec_driver_sql("ALTER TABLE printers DROP COLUMN plug_wake_failed_at")
    upgrade = bootstrap_database(native_engine)
    assert upgrade["applied"] == [ID, "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted"]
    assert upgrade["schema_fingerprint"] == fresh["schema_fingerprint"]
    assert bootstrap_database(native_engine)["applied"] == []
    with native_engine.connect() as db:
        column = inspect(db).get_columns("printers")[-1]
        assert column["nullable"] and column["default"] is None
        assert column["name"] == "plug_wake_failed_at"
        assert column["type"].compile(dialect=db.dialect) == TIMESTAMP(timezone=True).compile(dialect=db.dialect)
        assert db.exec_driver_sql("SELECT name,plug_wake_failed_at FROM printers WHERE id=901").one() == ("Kept", None)
