"""Slicer destinations are nullable on existing keys and survive repeat bootstrap."""
from importlib import import_module

import pytest
from sqlalchemy import text

from core.schema import bootstrap_database
from core.schema.bootstrap import CURRENT_ORM_BASELINE, POST027_MIGRATIONS
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.079_slicer_arrival")


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_fresh_and_upgraded_destinations(native_engine):
<<<<<<< ours
    assert CURRENT_ORM_BASELINE == "plate_clear_gate_086"
=======
    assert CURRENT_ORM_BASELINE == "alert_external_handoffs_086"
>>>>>>> theirs
    assert (migration.MIGRATION_ID, migration.__name__) in POST027_MIGRATIONS
    fresh = bootstrap_database(native_engine)
    assert migration.MIGRATION_ID in fresh["applied"]
    assert bootstrap_database(native_engine)["applied"] == []
    with native_engine.begin() as conn:
        for column in migration.COLUMNS:
            conn.exec_driver_sql(f"ALTER TABLE api_tokens DROP COLUMN {column}")
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
    upgraded = bootstrap_database(native_engine)
    assert upgraded["applied"] == [migration.MIGRATION_ID]
    assert upgraded["schema_fingerprint"] == fresh["schema_fingerprint"]
    with native_engine.begin() as conn:
        migration.apply(conn)


@pytest.mark.parametrize("column,definition", [
    ("arrival", "INTEGER"), ("printer_id", "INTEGER NOT NULL"), ("cost_center_id", "INTEGER DEFAULT 0"),
])
def test_incompatible_destination_refused_without_ledger(tmp_path, column, definition):
    from sqlalchemy import create_engine
    engine = create_engine("sqlite:///" + str(tmp_path / "wrong.db"))
    bootstrap_database(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"ALTER TABLE api_tokens DROP COLUMN {column}")
        conn.exec_driver_sql(f"ALTER TABLE api_tokens ADD COLUMN {column} {definition}")
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
    with pytest.raises(MigrationError, match="column shape mismatch"):
        bootstrap_database(engine)
    with engine.connect() as conn:
        assert not conn.execute(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id"),
                                {"id": migration.MIGRATION_ID}).first()


def test_published_database_upgrades_through_slicer_migration(tmp_path):
    import sqlite3
    from contextlib import closing
    from tests.test_contracts.test_post027_migration_032 import (
        test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command as upgrade,
    )
    upgrade(tmp_path)
    with closing(sqlite3.connect(tmp_path / "odin.db")) as conn:
        assert conn.execute("SELECT count(*) FROM odin_schema_migrations WHERE migration_id=?",
                            (migration.MIGRATION_ID,)).fetchone() == (1,)
        columns = {r[1] for r in conn.execute("PRAGMA table_info(api_tokens)")}
        assert migration.COLUMNS.keys() <= columns
