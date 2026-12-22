"""The API may reuse a SQLite connection only while it is clean and owns the same file."""
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool, QueuePool

from core import database_config as config


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.delenv("ODIN_SQLITE_POOL", raising=False)
    return tmp_path / "api.db"


@pytest.fixture
def engine(database):
    engine = config.create_database_engine(f"sqlite:///{database}", role="api")
    yield engine
    engine.dispose()


def _opens(engine, cycles):
    opened = []
    event.listen(engine, "connect", lambda db, _: opened.append(db))
    for _ in range(cycles):
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1
    return len(opened)


def test_sequential_requests_open_one_connection(engine):
    assert _opens(engine, 50) == 1


def test_file_uri_and_empty_switch_use_pool(database, monkeypatch):
    monkeypatch.setenv("ODIN_SQLITE_POOL", "")
    path = database.with_name("file with spaces.db")
    engine = config.create_database_engine(f"sqlite:///{path.as_uri()}?mode=rwc&uri=true", role="api")
    try:
        assert _opens(engine, 3) == 1
        assert path.is_file()
    finally:
        engine.dispose()


@pytest.mark.parametrize("role", [role for role in config.APPLICATION_NAMES if role != "api"])
def test_other_roles_open_a_connection_each_time(database, role):
    engine = config.create_database_engine(f"sqlite:///{database}", role=role)
    assert _opens(engine, 3) == 3


def test_explicit_null_pool_wins(database):
    engine = config.create_database_engine(f"sqlite:///{database}", role="api", poolclass=NullPool)
    assert _opens(engine, 3) == 3


@pytest.mark.parametrize("url", [
    "sqlite://", "sqlite:///:memory:", "sqlite:///file::memory:?cache=shared&uri=true",
    "sqlite:///file:named?mode=memory&cache=shared&uri=true",
])
def test_memory_databases_remain_unpooled(url):
    engine = config.create_database_engine(url, role="api")
    assert isinstance(engine.pool, NullPool)
    assert _opens(engine, 3) == 3


def test_postgres_pool_options_are_unchanged(monkeypatch):
    monkeypatch.setenv("ODIN_SQLITE_POOL", "off")
    options = {}
    monkeypatch.setattr(config, "assert_postgres_restore_ready", lambda *_: None)
    monkeypatch.setattr(config, "create_engine", lambda url, **kw: options.update(kw) or SimpleNamespace())
    monkeypatch.setattr(config.event, "listens_for", lambda *args: lambda fn: fn)
    config.create_database_engine(make_url("postgresql+psycopg://odin@db/odin"), role="api")
    assert options["poolclass"] is QueuePool
    assert options["pool_size"] == 10 and options["max_overflow"] == 20
    assert options["pool_timeout"] == 30 and options["pool_recycle"] == 1800
    assert options["connect_args"] == {"application_name": "odin-api", "options": "-c TimeZone=UTC"}


@pytest.mark.parametrize("pragma,changed,expected", [
    ("busy_timeout", 0, 1234), ("query_only", 1, 0), ("foreign_keys", 0, 1),
])
def test_clean_pragmas_on_reuse(database, pragma, changed, expected):
    engine = config.create_database_engine(f"sqlite:///{database}", role="api", sqlite_busy_timeout_ms=1234)
    try:
        with closing(engine.raw_connection()) as raw:
            first = raw.driver_connection
            assert first.execute(f"PRAGMA {pragma}").fetchone() == (expected,)
            first.execute(f"PRAGMA {pragma}={changed}")
            assert first.execute(f"PRAGMA {pragma}").fetchone() == (changed,)
        with closing(engine.raw_connection()) as raw:
            assert raw.driver_connection is first
            assert raw.execute(f"PRAGMA {pragma}").fetchone() == (expected,)
    finally:
        engine.dispose()


def test_db_utils_row_factory_and_timeout_do_not_leak(engine, monkeypatch):
    from core import db_utils
    monkeypatch.setattr(db_utils, "engine", engine)
    with db_utils.get_db(row_factory=sqlite3.Row) as db:
        first = db.driver_connection
        assert isinstance(db.execute("SELECT 1").fetchone(), sqlite3.Row)
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 10000
    with closing(engine.raw_connection()) as raw:
        assert raw.driver_connection is first
        assert raw.driver_connection.row_factory is None
        assert raw.execute("PRAGMA busy_timeout").fetchone() == (config.SQLITE_BUSY_TIMEOUT_MS,)


def test_raw_uncommitted_write_is_rolled_back(engine):
    with closing(engine.raw_connection()) as raw:
        first = raw.driver_connection
        raw.execute("CREATE TABLE entries (id INTEGER PRIMARY KEY)")
        raw.execute("INSERT INTO entries VALUES (1)")
        assert first.in_transaction
    with engine.connect() as connection:
        assert connection.connection.driver_connection is first
        assert connection.exec_driver_sql("SELECT count(*) FROM entries").scalar_one() == 0


def test_temp_table_discards_connection(engine):
    with engine.connect() as connection:
        first = connection.connection.driver_connection
        connection.exec_driver_sql("CREATE TEMP TABLE leftover (id INTEGER)")
    with engine.connect() as connection:
        assert connection.connection.driver_connection is not first
        assert connection.exec_driver_sql("SELECT name FROM sqlite_temp_master").all() == []


def test_failed_cleanup_discards_connection(engine):
    with engine.connect() as connection:
        first = connection.connection.driver_connection
        first.set_authorizer(lambda *args: sqlite3.SQLITE_DENY)
    with engine.connect() as connection:
        assert connection.connection.driver_connection is not first
        assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1


def test_burst_can_hold_sixty_connections_and_keeps_at_most_twenty(engine):
    opened, closed = [], []
    event.listen(engine, "connect", lambda db, _: opened.append(db))
    event.listen(engine, "close", lambda db, _: closed.append(db))
    held = Barrier(60, timeout=10)

    def borrow():
        with engine.connect():
            held.wait()

    with ThreadPoolExecutor(max_workers=60) as workers:
        futures = [workers.submit(borrow) for _ in range(60)]
        for future in futures:
            future.result()
    assert len(opened) == 60
    assert len(opened) - len(closed) == 20


@pytest.mark.parametrize("action", ["replace", "recreate", "missing"])
def test_checkout_reopens_changed_file(engine, database, action):
    with engine.connect() as connection:
        first = connection.connection.driver_connection
        connection.exec_driver_sql("PRAGMA user_version=1")
    if action != "replace":
        database.unlink()
    for suffix in ("-wal", "-shm"):
        database.with_name(database.name + suffix).unlink(missing_ok=True)
    if action != "missing":
        target = database.with_suffix(".new") if action == "replace" else database
        with closing(sqlite3.connect(target)) as new:
            new.execute("PRAGMA user_version=2")
        if action == "replace":
            os.replace(target, database)
    with engine.connect() as connection:
        assert connection.connection.driver_connection is not first
        assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == (0 if action == "missing" else 2)


def test_dispose_closes_all_idle_connections(engine, database):
    closed = []
    event.listen(engine, "close", lambda db, _: closed.append(db))
    with engine.connect() as one, engine.connect() as two:
        opened = {one.connection.driver_connection, two.connection.driver_connection}
    assert not closed
    engine.dispose()
    assert set(closed) == opened
    replacement = database.with_suffix(".new")
    with closing(sqlite3.connect(replacement)) as new:
        new.execute("PRAGMA user_version=2")
    os.replace(replacement, database)


@pytest.mark.parametrize("setting", ["off", "OfF"])
def test_operator_can_disable_pool(database, monkeypatch, setting):
    monkeypatch.setenv("ODIN_SQLITE_POOL", setting)
    engine = config.create_database_engine(f"sqlite:///{database}", role="api")
    assert isinstance(engine.pool, NullPool)
    assert _opens(engine, 3) == 3


@pytest.mark.parametrize("setting", ["on", "false", " off "])
def test_invalid_switch_is_refused(database, monkeypatch, setting):
    monkeypatch.setenv("ODIN_SQLITE_POOL", setting)
    with pytest.raises(config.DatabaseConfigurationError, match="ODIN_SQLITE_POOL.*off"):
        config.create_database_engine(f"sqlite:///{database}", role="api")


def test_concurrent_sessions_write_then_read(engine):
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE entries (id INTEGER PRIMARY KEY)")
    ready = Barrier(8, timeout=10)

    def write_then_read(worker):
        ready.wait()
        for index in range(200):
            params = {"id": worker * 200 + index}
            with Session(engine) as session:
                session.execute(text("INSERT INTO entries VALUES (:id)"), params)
                session.commit()
                assert session.scalar(text("SELECT id FROM entries WHERE id=:id"), params) == params["id"]

    with ThreadPoolExecutor(max_workers=8) as workers:
        list(workers.map(write_then_read, range(8)))
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT count(*) FROM entries").scalar_one() == 1600
