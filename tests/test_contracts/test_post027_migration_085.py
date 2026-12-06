"""Fresh, upgraded, malformed and released databases through the reservation migration."""
from importlib import import_module
import pytest
from sqlalchemy import inspect, text
from core import db_compat
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from modules.system.postgres_backup_service import canonical_tables
from tests.test_contracts.test_education_classes_migration import native_engine
from tests.test_contracts.test_idempotency_postgres import pg_engine
from tests.test_contracts import test_post027_migration_032 as released

M = import_module("core.schema.migrations.085_printer_reservations")
COLUMNS = set("id printer_id org_id reserved_for_user_id starts_at ends_at note created_by created_at cancelled_at".split())


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_boot_upgrade_and_bad_shape(native_engine, monkeypatch):
    engine = native_engine
    monkeypatch.setattr(db_compat, "IS_SQLITE", engine.dialect.name == "sqlite")
    first = bootstrap_database(engine)
    assert M.MIGRATION_ID in first["applied"]
    assert M.TABLE in canonical_tables()
    assert {c["name"] for c in inspect(engine).get_columns(M.TABLE)} == COLUMNS
    inspector = inspect(engine)
    assert next(c for c in inspector.get_columns(M.TABLE) if c["name"] == "created_by")["nullable"]
    assert {f["constrained_columns"][0]: f["options"]["ondelete"] for f in inspector.get_foreign_keys(M.TABLE)} == {
        "printer_id": "CASCADE", "org_id": "CASCADE", "reserved_for_user_id": "CASCADE", "created_by": "SET NULL"}
    second = bootstrap_database(engine)
    assert not second["applied"] and second["schema_fingerprint"] == first["schema_fingerprint"]
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE printer_reservations")
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": M.MIGRATION_ID})
        conn.exec_driver_sql("INSERT INTO printers(id,name) VALUES(955,'Workshop')")
    assert bootstrap_database(engine)["applied"] == [M.MIGRATION_ID]
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT name FROM printers WHERE id=955").scalar_one() == "Workshop"
        conn.exec_driver_sql("ALTER TABLE printer_reservations ADD COLUMN unexpected INTEGER")
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": M.MIGRATION_ID})
    with pytest.raises(MigrationError):
        bootstrap_database(engine)
    with engine.connect() as conn:
        assert not conn.scalar(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id"), {"id": M.MIGRATION_ID})


def test_released_fixture_upgrades_through_085(tmp_path):
    from sqlalchemy import create_engine
    released.test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command(tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'odin.db'}")
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id"), {"id": M.MIGRATION_ID})
        M.validate(conn)
    engine.dispose()
