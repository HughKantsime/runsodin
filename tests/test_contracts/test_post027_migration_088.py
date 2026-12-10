"""Legacy printer types upgrade without changing the monitor's selection rules."""
from importlib import import_module

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from core import db_compat
from core.schema import bootstrap_database
from core.schema.migrator import apply_python_migration, ensure_ledger
from modules.printers import support_levels
from modules.printers.monitors import moonraker_monitor
from tests.test_contracts import test_post027_migration_032 as released
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module("core.schema.migrations.088_printer_api_type_backfill")


def test_frozen_types_match_write_path():
    # 088 is frozen: adapters added later are not in it, and it never names a type the app dropped.
    assert migration.KNOWN_TYPES <= support_levels.SUPPORT_TABLE.keys()
    for kind in migration.KNOWN_TYPES:
        for spelling in (kind, kind.title(), f"\t{kind.upper()}\u00a0"):
            assert migration._canonical_type(spelling) == support_levels.printer_type_for_write(spelling) == kind
    for blank in (None, "", " \t\u00a0"):
        assert migration._canonical_type(blank) == support_levels.printer_type_for_write(blank) is None
    for unknown in (" Anycubic-LAN ", "Moon raker", "somethingelse"):
        with pytest.raises(HTTPException) as exc:
            support_levels.printer_type_for_write(unknown)
        assert exc.value.status_code == 422
        assert migration._canonical_type(unknown) == unknown


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_existing_printer_types_upgrade_and_monitor_finds_moonraker(native_engine, monkeypatch):
    engine = native_engine
    monkeypatch.setattr(db_compat, "IS_SQLITE", engine.dialect.name == "sqlite")
    monkeypatch.setattr(moonraker_monitor, "engine", engine)
    fresh = bootstrap_database(engine)
    assert migration.MIGRATION_ID in fresh["applied"]
    stored = ["Moonraker", " bambu ", "PrusaLink", "moonraker", "", None, "somethingelse", "\t\u00a0", " Odd Type "]
    expected = ["moonraker", "bambu", "prusalink", "moonraker", None, None, "somethingelse", None, " Odd Type "]
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
        conn.execute(text("INSERT INTO printers (id, name, api_type, api_host, is_active) "
                          "VALUES (:id, :name, :kind, 'printer.invalid', TRUE)"),
                     [{"id": i, "name": f"Workshop {i}", "kind": kind} for i, kind in enumerate(stored, 1)])
    assert {row["id"] for row in moonraker_monitor._rows()} == {4}
    upgraded = bootstrap_database(engine)
    assert {row["id"] for row in moonraker_monitor._rows()} == {1, 4}
    assert upgraded["applied"] == [migration.MIGRATION_ID]
    assert upgraded["schema_fingerprint"] == fresh["schema_fingerprint"]
    saved_types = text("SELECT api_type FROM printers ORDER BY id")
    with engine.connect() as conn:
        assert conn.execute(saved_types).scalars().all() == expected
    assert bootstrap_database(engine)["applied"] == []
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            before = conn.exec_driver_sql("SELECT total_changes()").scalar_one()
        migration.apply(conn)
        if engine.dialect.name == "sqlite":
            assert conn.exec_driver_sql("SELECT total_changes()").scalar_one() == before
        assert conn.execute(saved_types).scalars().all() == expected


def test_failed_rewrite_rolls_back_with_ledger():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        ensure_ledger(conn)
        conn.exec_driver_sql("CREATE TABLE printers(id INTEGER PRIMARY KEY, api_type VARCHAR(50))")
        conn.exec_driver_sql("INSERT INTO printers VALUES (1, 'Moonraker'), (2, 'PRUSALINK')")
        conn.exec_driver_sql("CREATE TRIGGER refuse_second BEFORE UPDATE ON printers "
                             "WHEN EXISTS (SELECT 1 FROM printers WHERE api_type IN ('moonraker', 'prusalink')) "
                             "BEGIN SELECT RAISE(ABORT, 'failed rewrite'); END")
    with pytest.raises(IntegrityError, match="failed rewrite"), engine.begin() as conn:
        apply_python_migration(conn, migration.__name__)
    with engine.connect() as conn:
        saved = conn.exec_driver_sql("SELECT api_type FROM printers ORDER BY id").scalars().all()
        assert saved == ["Moonraker", "PRUSALINK"]
        assert conn.exec_driver_sql("SELECT count(*) FROM odin_schema_migrations").scalar_one() == 0
    engine.dispose()


def test_published_fixture_upgrades_through_088(tmp_path):
    released.test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command(tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'odin.db'}")
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id"),
                           {"id": migration.MIGRATION_ID})
    engine.dispose()


def test_a_column_that_forbids_null_is_refused_before_any_write():
    from sqlalchemy import create_engine, text
    from core.schema.migrator import MigrationError
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE printers (id INTEGER PRIMARY KEY, api_type VARCHAR(50) NOT NULL)"))
        connection.execute(text("INSERT INTO printers (id, api_type) VALUES (1, ''), (2, 'Moonraker')"))
        with pytest.raises(MigrationError):
            migration.apply(connection)
        assert connection.execute(text("SELECT api_type FROM printers ORDER BY id")).scalars().all() == ["", "Moonraker"]
