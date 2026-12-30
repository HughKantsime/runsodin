"""Startup retries only PostgreSQL lock refusals, with a fresh pool each time."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from core import filament_evidence_backfill
from core.schema.migrator import MIGRATION_TABLE, MigrationError
from core.schema.postgres_version import UnsupportedPostgresVersion
from scripts import bootstrap_database as script
from tests.test_contracts.test_education_classes_migration import pg_engine  # noqa: F401


def waiting(attempt):
    return f"O.D.I.N. is waiting for the database: a table was busy (attempt {attempt} of 5)."


@pytest.fixture(autouse=True)
def startup(monkeypatch):
    # Restore the module-level progress callback that main installs.
    monkeypatch.setattr(filament_evidence_backfill, "announce", filament_evidence_backfill.announce)
    monkeypatch.setenv("DATABASE_URL", "postgresql://odin@localhost/odin")
    monkeypatch.setattr(script, "create_database_engine", Mock())
    monkeypatch.setattr(script, "sleep", Mock(), raising=False)


def ledger(engine):
    with engine.connect() as connection:
        return connection.execute(MIGRATION_TABLE.select().order_by(MIGRATION_TABLE.c.migration_id)).all()


@pytest.fixture(scope="module")
def current_ledger(pg_engine):
    result = script.bootstrap_database(pg_engine)
    rows = ledger(pg_engine)
    assert rows and [row.migration_id for row in rows] == sorted(result["applied"])
    return rows


@pytest.mark.postgresql
@pytest.mark.real_bootstrap
def test_postgres_releases_lock_after_first_failure(pg_engine, current_ledger, capsys):
    script.create_database_engine.return_value = pg_engine
    busy, release = Event(), Event()
    original_pool = pg_engine.pool

    def hold_lock():
        with pg_engine.begin() as holder:
            holder.exec_driver_sql("LOCK TABLE public.spools IN ROW EXCLUSIVE MODE")
            busy.set()
            assert release.wait(90)

    with ThreadPoolExecutor(max_workers=1) as executor:
        holder = executor.submit(hold_lock)

        def pause(seconds):
            assert seconds == 2
            assert pg_engine.pool is not original_pool
            release.set()
            holder.result(timeout=10)

        script.sleep.side_effect = pause
        try:
            assert busy.wait(10)
            assert script.main() == 0
        finally:
            release.set()
    script.sleep.assert_called_once_with(2)
    assert capsys.readouterr().err.splitlines() == [waiting(1)]
    assert ledger(pg_engine) == current_ledger


@pytest.mark.postgresql
@pytest.mark.real_bootstrap
def test_postgres_stays_busy_then_next_start_succeeds(pg_engine, current_ledger, monkeypatch, capsys):
    script.create_database_engine.return_value = pg_engine
    bootstrap = Mock(wraps=script.bootstrap_database)
    monkeypatch.setattr(script, "bootstrap_database", bootstrap)
    with pg_engine.begin() as holder:
        holder.exec_driver_sql("LOCK TABLE public.printers IN ROW EXCLUSIVE MODE")
        assert script.main() == 1
        assert bootstrap.call_count == 5
        assert [call.args[0] for call in script.sleep.call_args_list] == [2, 4, 6, 8]
        output = capsys.readouterr()
        assert output.out == ""
        assert output.err.splitlines() == [
            *(waiting(n) for n in range(1, 5)),
            "O.D.I.N. could not start: the database stayed busy. It will try again on the next restart.",
        ]
        assert ledger(pg_engine) == current_ledger
    assert script.main() == 0
    assert bootstrap.call_count == 6
    assert ledger(pg_engine) == current_ledger


def database_error(code):
    driver_error = Exception("driver message")
    driver_error.sqlstate = code
    return OperationalError("private statement", {"param": "private value"}, driver_error)


@pytest.fixture(params=["postgresql", "sqlite"])
def dialect(request, monkeypatch):
    if request.param == "sqlite":
        monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    script.create_database_engine.return_value.dialect.name = request.param
    monkeypatch.setattr(script, "bootstrap_database", Mock())
    monkeypatch.setattr("modules.vision.default_model.register_default_model", Mock())
    return request.param


def raised(outer, inner):
    """``outer`` as Python leaves it after ``raise outer from None`` while handling ``inner``."""
    try:
        try:
            raise inner
        except Exception:
            raise outer from None
    except Exception as error:
        return error


@pytest.mark.parametrize("failure", ["ams", "lock", "wrapped_deadlock", "hidden_lock", "wrapped_ams", "backfill_deadlock"])
def test_only_postgres_retries_lock_errors(dialect, failure, capsys):
    if failure == "ams":
        error = MigrationError("AMS validation authority busy")
    elif failure == "lock":
        error = database_error("55P03")
    elif failure == "hidden_lock":
        error = raised(MigrationError("storage contract differs"), database_error("55P03"))
        assert error.__cause__ is None
    elif failure == "wrapped_ams":
        error = RuntimeError("wrapped")
        error.__cause__ = MigrationError("AMS validation authority busy")
    elif failure == "backfill_deadlock":
        error = filament_evidence_backfill.FilamentEvidenceBackfillError("Backfill failed")
        error.__cause__ = database_error("40P01")
    else:
        error = RuntimeError("wrapped")
        error.__cause__ = database_error("40P01")
    script.bootstrap_database.side_effect = [error, {}]
    if dialect == "sqlite" and failure == "backfill_deadlock":
        assert script.main() == 1
        script.sleep.assert_not_called()
        assert capsys.readouterr().err.startswith("Backfill failed\nCause: ")
    elif dialect == "sqlite":
        with pytest.raises(type(error)) as caught:
            script.main()
        assert caught.value is error
        script.sleep.assert_not_called()
        assert capsys.readouterr().err == ""
    else:
        assert script.main() == 0
        script.sleep.assert_called_once_with(2)
        assert capsys.readouterr().err.splitlines() == [waiting(1)]


@pytest.mark.parametrize("failure", ["migration", "constraint", "version", "backfill"])
def test_other_failures_stop_immediately(dialect, failure, capsys):
    if failure == "version":
        error = UnsupportedPostgresVersion("Unsupported version")
        expected = "Unsupported version\n"
    elif failure == "backfill":
        error = filament_evidence_backfill.FilamentEvidenceBackfillError("Backfill failed")
        error.__cause__ = ValueError("first line\nprivate statement")
        expected = "Backfill failed\nCause: ValueError: first line\n"
    else:
        error = database_error("23505") if failure == "constraint" else MigrationError("AMS validation authority busy!")
        expected = ""
    script.bootstrap_database.side_effect = error
    if expected:
        assert script.main() == 1
    else:
        with pytest.raises(type(error)) as caught:
            script.main()
        assert caught.value is error
    script.bootstrap_database.assert_called_once()
    script.sleep.assert_not_called()
    assert capsys.readouterr().err == expected


def test_sqlite_database_locked_is_not_retried(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    script.create_database_engine.return_value.dialect.name = "sqlite"
    error = OperationalError("statement", {}, sqlite3.OperationalError("database is locked"))
    bootstrap = Mock(side_effect=error)
    monkeypatch.setattr(script, "bootstrap_database", bootstrap)
    with pytest.raises(OperationalError) as caught:
        script.main()
    assert caught.value is error
    bootstrap.assert_called_once()
    script.sleep.assert_not_called()
