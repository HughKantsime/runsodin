"""Migration 077 preserves existing records and enforces scoped design names."""
from importlib import import_module

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from core.schema import bootstrap_database
from core.schema.bootstrap import CURRENT_ORM_BASELINE, POST027_MIGRATIONS
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.077_label_designs")


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_and_reapply(native_engine):
    assert CURRENT_ORM_BASELINE == "label_designs_077"
    assert POST027_MIGRATIONS[-1] == (migration.MIGRATION_ID, migration.__name__)
    baseline = bootstrap_database(native_engine)
    with native_engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO filament_library(id,brand,name) VALUES(7701,'Maker','Sample')")
        conn.exec_driver_sql("DROP TABLE label_designs")
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
    upgraded = bootstrap_database(native_engine)
    assert upgraded["applied"] == [migration.MIGRATION_ID]
    assert upgraded["schema_fingerprint"] == baseline["schema_fingerprint"]
    with native_engine.begin() as conn:
        migration.apply(conn)
        assert conn.exec_driver_sql("SELECT name FROM filament_library WHERE id=7701").scalar_one() == "Sample"
        for org in [1, 2, None]:
            insert = text("INSERT INTO label_designs(org_id,name,spec) VALUES(:org,'Shelf','{}')")
            conn.execute(insert, {"org": org})
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(insert, {"org": org})
        conn.exec_driver_sql("DROP INDEX uq_label_design_shared_name")
        conn.exec_driver_sql("CREATE UNIQUE INDEX uq_label_design_shared_name ON label_designs(name) WHERE org_id=99")
        with pytest.raises(MigrationError, match="condition differs"):
            migration.validate(conn)
