"""Deleting the last archive suppresses both recovery and late completion events."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from threading import Barrier, Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import TIMESTAMP, event, inspect, text
from sqlalchemy.orm import Session

from core import db_compat, db_utils
from core.db import get_db
from core.dependencies import get_current_user
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from modules.archives import archive
from modules.archives.routes import router
from tests.test_contracts.test_archive_persistence_accounting_behavior import archive_case
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_session

both = pytest.mark.parametrize(
    "native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)


@pytest.fixture
def review_db(native_engine, monkeypatch):
    from modules.notifications import alert_dispatch
    monkeypatch.setattr(alert_dispatch, "engine", native_engine)
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    monkeypatch.setattr(db_compat, "IS_POSTGRES", native_engine.dialect.name == "postgresql")
    monkeypatch.setattr(db_utils, "engine", native_engine)
    with review_session(native_engine) as db:
        yield db


@pytest.fixture
def archived(archive_case, monkeypatch):
    _, engine = archive_case
    # Use the production placeholder adapter on both databases.
    monkeypatch.setattr(archive, "get_db", db_utils.get_db)
    identifier = archive.create_print_archive(7099, 9, True)
    assert identifier
    user = dict(id=3, role="admin", group_id=1, is_active=True)
    app = FastAPI()
    app.include_router(router, prefix="/api")

    def session():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app) as client:
        yield client, identifier, user


def delete(client, identifier):
    response = client.delete(f"/api/archives/{identifier}")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "deleted"}


def usage(engine):
    with engine.connect() as db:
        return db.exec_driver_sql("SELECT * FROM spool_usage ORDER BY id").all()


def state(engine):
    with engine.connect() as db:
        return db.exec_driver_sql(
            "SELECT (SELECT count(*) FROM print_archives WHERE print_job_id=7099), "
            "archive_deleted_at IS NOT NULL FROM print_jobs WHERE id=7099").one()


@both
def test_delete_then_recover(archived, native_engine):
    client, identifier, _ = archived
    before = usage(native_engine)
    assert before
    delete(client, identifier)
    assert archive.recover_missing_archives() == {
        "attempted": 0, "recovered": 0, "pending_count": 0, "next_after_id": None}
    assert state(native_engine) == (0, True)
    assert usage(native_engine) == before
    from modules.jobs.routes import presets
    client.app.include_router(presets.router, prefix="/api")
    response = client.get("/api/print-jobs/7099")
    assert response.status_code == 200, response.text
    assert "archive_deleted_at" not in response.json()


@both
def test_late_completion(archived, native_engine, caplog):
    client, identifier, _ = archived
    before = usage(native_engine)
    delete(client, identifier)
    caplog.clear()
    with caplog.at_level("INFO", logger="odin.archive"):
        assert archive.create_print_archive(7099, 9, True) is None
    assert not [r for r in caplog.records if r.name == "odin.archive" and r.levelno > 10]
    assert state(native_engine) == (0, True)
    assert usage(native_engine) == before


@both
def test_recover_unmarked_print_only(archived, native_engine):
    client, identifier, _ = archived
    delete(client, identifier)
    with native_engine.begin() as db:
        db.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,status,started_at,ended_at) "
                           "VALUES(7100,9,'completed',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)")
    assert archive.recover_missing_archives() == {
        "attempted": 1, "recovered": 1, "pending_count": 0, "next_after_id": 7100}
    with native_engine.connect() as db:
        assert db.exec_driver_sql("SELECT print_job_id FROM print_archives").one() == (7100,)


@both
def test_concurrent_creation_and_deletion(archived, native_engine, monkeypatch):
    client, identifier, _ = archived
    ready = Barrier(2, timeout=10)

    @contextmanager
    def creator_connection():
        with db_utils.get_db() as conn:
            ready.wait()
            yield conn

    # Both connections must be open before either writes to the print.
    def before_write(conn):
        ready.wait()

    monkeypatch.setattr(archive, "get_db", creator_connection)
    event.listen(native_engine, "begin", before_write, once=True)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            created = pool.submit(archive.create_print_archive, 7099, 9, True)
            delete(client, identifier)
            assert created.result(timeout=15) in (None, identifier)
    finally:
        event.remove(native_engine, "begin", before_write)
    assert state(native_engine) in ((1, False), (0, True))


@both
def test_completion_during_an_open_deletion(archived, native_engine, monkeypatch):
    """The completion begins after the mark is written and before the delete commits: it must create nothing."""
    client, identifier, _ = archived
    before = usage(native_engine)
    entered = Event()
    started = []

    @contextmanager
    def creator_connection():
        with db_utils.get_db() as conn:
            entered.set()
            yield conn

    monkeypatch.setattr(archive, "get_db", creator_connection)
    with ThreadPoolExecutor(max_workers=1) as pool:
        def during_delete(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("DELETE FROM print_archives") and not started:
                started.append(pool.submit(archive.create_print_archive, 7099, 9, True))
                assert entered.wait(10)

        event.listen(native_engine, "before_cursor_execute", during_delete)
        try:
            delete(client, identifier)
            assert started[0].result(timeout=15) is None
        finally:
            event.remove(native_engine, "before_cursor_execute", during_delete)
    assert state(native_engine) == (0, True)
    assert usage(native_engine) == before


@both
@pytest.mark.parametrize("print_id", [None, 99999])
def test_archive_without_print(archived, native_engine, print_id):
    client, _, _ = archived
    with native_engine.begin() as db:
        identifier = db.scalar(text(
            "INSERT INTO print_archives(print_job_id,org_id,ownership_state) VALUES(:print,1,'known') "
            "RETURNING id"), {"print": print_id})
    delete(client, identifier)
    with native_engine.connect() as db:
        assert not db.scalar(text("SELECT count(*) FROM print_archives WHERE id=:id"), {"id": identifier})
    assert state(native_engine) == (1, False)


@both
@pytest.mark.parametrize("role,group,user_id,expected", [("viewer", 1, 1, 403), ("admin", 2, 5, 404)])
def test_refused_delete(archived, native_engine, role, group, user_id, expected):
    client, identifier, user = archived
    user.update(id=user_id, group_id=group, role=role)
    assert client.delete(f"/api/archives/{identifier}").status_code == expected
    assert state(native_engine) == (1, False)


@both
def test_delete_last_duplicate_only(archived, native_engine):
    client, identifier, _ = archived
    with native_engine.begin() as db:
        duplicate = db.exec_driver_sql(
            "INSERT INTO print_archives(print_job_id,org_id,ownership_state) VALUES(7099,1,'known') "
            "RETURNING id").scalar_one()
    delete(client, identifier)
    assert state(native_engine) == (1, False)
    delete(client, duplicate)
    assert state(native_engine) == (0, True)


@both
def test_failed_delete_rolls_back_mark(archived, native_engine):
    client, identifier, _ = archived

    def refuse_delete(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("DELETE FROM print_archives"):
            raise RuntimeError("interrupted delete")

    event.listen(native_engine, "before_cursor_execute", refuse_delete)
    try:
        with pytest.raises(RuntimeError, match="interrupted delete"):
            delete(client, identifier)
    finally:
        event.remove(native_engine, "before_cursor_execute", refuse_delete)
    assert state(native_engine) == (1, False)


@both
def test_upgrade_from_122(native_engine):
    migration = import_module("core.schema.migrations.123_archive_deleted")
    fresh = bootstrap_database(native_engine)
    assert fresh["applied"][-3:] == ["python:122-library-list-indexes", migration.MIGRATION_ID, "orm-baseline:1"]
    with native_engine.begin() as db:
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
        db.exec_driver_sql("ALTER TABLE print_jobs DROP COLUMN archive_deleted_at")
        db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(9,'Printer')")
        db.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,status,started_at,ended_at) "
                           "VALUES(7099,9,'completed',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)")
    upgrade = bootstrap_database(native_engine)
    assert upgrade["applied"] == [migration.MIGRATION_ID]
    assert upgrade["schema_fingerprint"] == fresh["schema_fingerprint"]
    assert bootstrap_database(native_engine)["applied"] == []
    assert state(native_engine) == (0, False)
    with native_engine.begin() as db:
        migration.apply(db)
        columns = {c["name"]: c for c in inspect(db).get_columns("print_jobs")}
        column = columns["archive_deleted_at"]
        assert column["nullable"] and column["default"] is None
        assert isinstance(column["type"], TIMESTAMP)
        assert column["type"].compile(dialect=db.dialect) == columns["completed_counted_at"]["type"].compile(dialect=db.dialect)
        db.exec_driver_sql("ALTER TABLE print_jobs DROP COLUMN archive_deleted_at")
        db.exec_driver_sql("ALTER TABLE print_jobs ADD COLUMN archive_deleted_at TEXT")
        with pytest.raises(MigrationError, match="archive_deleted_at"):
            migration.apply(db)
    with pytest.raises(MigrationError, match="archive_deleted_at"):
        bootstrap_database(native_engine)


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_backup_restores_deletion(archived, native_engine, tmp_path, monkeypatch):
    from modules.system import backup_service as backup

    monkeypatch.setenv("ODIN_AUDIT_KEY_DIR", str(tmp_path / "audit"))
    client, identifier, _ = archived
    delete(client, identifier)
    url = str(native_engine.url)
    candidate, _ = backup.create_online_backup(url)
    with native_engine.begin() as db:
        db.exec_driver_sql("UPDATE print_jobs SET archive_deleted_at=NULL")
    native_engine.dispose()
    backup.stage_restore(candidate, url)
    assert backup.apply_pending_restore(url, pid_file=None)["status"] == "applied_pending_validation"
    assert bootstrap_database(native_engine)["applied"] == []
    backup.finalize_pending_restore(url, pid_file=None)
    assert state(native_engine) == (0, True)
    assert archive.recover_missing_archives()["attempted"] == 0
    with native_engine.begin() as db:
        db.exec_driver_sql("ALTER TABLE print_jobs DROP COLUMN archive_deleted_at")
    with pytest.raises(backup.BackupValidationError, match="archive deletion"):
        backup.validate_database(Path(native_engine.url.database))
