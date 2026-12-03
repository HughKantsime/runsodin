"""Fresh and upgraded databases agree on nullable scheduling columns."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, text

from core.schema import bootstrap_database
from core.schema.bootstrap import CURRENT_ORM_BASELINE, POST027_MIGRATIONS
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.078_job_not_before_printer_bed_clear")


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_and_reapply(native_engine):
    assert CURRENT_ORM_BASELINE == "job_not_before_printer_bed_clear_078"
    assert POST027_MIGRATIONS[-1] == (migration.MIGRATION_ID, migration.__name__)
    fresh = bootstrap_database(native_engine)
    with native_engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE jobs DROP COLUMN not_before")
        conn.exec_driver_sql("ALTER TABLE printers DROP COLUMN bed_clear_minutes")
        conn.exec_driver_sql("INSERT INTO printers(id,name) VALUES(7801,'Existing printer')")
        conn.exec_driver_sql("INSERT INTO jobs(id,item_name) VALUES(7801,'Existing job')")
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
    upgraded = bootstrap_database(native_engine)
    assert upgraded["applied"] == [migration.MIGRATION_ID]
    assert upgraded["schema_fingerprint"] == fresh["schema_fingerprint"]
    with native_engine.begin() as conn:
        migration.apply(conn)
        assert conn.exec_driver_sql("SELECT not_before FROM jobs WHERE id=7801").one() == (None,)
        assert conn.exec_driver_sql("SELECT bed_clear_minutes FROM printers WHERE id=7801").one() == (None,)
    assert bootstrap_database(native_engine)["applied"] == []


@pytest.mark.parametrize("table,column,kind", [("jobs", "not_before", "DATETIME"), ("printers", "bed_clear_minutes", "INTEGER")])
@pytest.mark.parametrize("invalid", ["TEXT", "{kind} NOT NULL", "{kind} DEFAULT 0"])
def test_refuses_incompatible_column(table, column, kind, invalid):
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql(f"CREATE TABLE {table}(id INTEGER, {column} {invalid.format(kind=kind)})")
        other = "jobs" if table == "printers" else "printers"
        conn.exec_driver_sql(f"CREATE TABLE {other}(id INTEGER)")
        with pytest.raises(MigrationError, match="column shape differs"):
            migration.apply(conn)
