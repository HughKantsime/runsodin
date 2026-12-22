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
from sqlalchemy.exc import ProgrammingError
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


@pytest.fixture
def drop_warnings(monkeypatch, caplog):
    monkeypatch.setattr(config, "_drop_warnings", {})
    caplog.set_level("WARNING", logger="odin.database")
    return caplog


def _opens(engine, cycles):
    opened = []
    event.listen(engine, "connect", lambda db, _: opened.append(db))
    for _ in range(cycles):
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1
    return len(opened)


def test_sequential_requests_open_one_connection(engine):
    assert _opens(engine, 50) == 1


@pytest.mark.parametrize("uri", ["true", "t"])
def test_file_uri_and_empty_switch_use_pool(database, monkeypatch, uri):
    monkeypatch.setenv("ODIN_SQLITE_POOL", "")
    path = database.with_name("file with spaces.db")
    engine = config.create_database_engine(f"sqlite:///{path.as_uri()}?mode=rwc&uri={uri}", role="api")
    try:
        assert _opens(engine, 3) == 1
        assert path.is_file()
    finally:
        engine.dispose()


def test_relative_path_survives_directory_change(database, monkeypatch):
    monkeypatch.chdir(database.parent)
    engine = config.create_database_engine(f"sqlite:///{database.name}")
    try:
        with closing(engine.raw_connection()) as raw:
            first = raw.driver_connection
            first.execute("PRAGMA user_version=42")
        other = database.parent / "other"
        other.mkdir()
        monkeypatch.chdir(other)
        with closing(engine.raw_connection()) as raw:
            assert raw.driver_connection is first
            assert raw.execute("PRAGMA user_version").fetchone() == (42,)
    finally:
        engine.dispose()


def test_pooled_connection_requires_a_file_reported_by_sqlite(engine):
    @event.listens_for(engine, "do_connect")
    def open_memory_database(dialect, record, args, kwargs):
        return sqlite3.connect(":memory:")

    with pytest.raises(config.DatabaseConfigurationError, match="database file"):
        engine.connect()


@pytest.mark.parametrize("role", [role for role in config.APPLICATION_NAMES if role != "api"])
def test_other_roles_open_a_connection_each_time(database, role):
    engine = config.create_database_engine(f"sqlite:///{database}", role=role)
    assert _opens(engine, 3) == 3


def test_another_lock_wait_opens_a_connection_each_time(database):
    engine = config.create_database_engine(f"sqlite:///{database}", role="api", sqlite_busy_timeout_ms=250)
    assert isinstance(engine.pool, NullPool)
    assert _opens(engine, 3) == 3
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 250


def test_explicit_null_pool_wins(database):
    engine = config.create_database_engine(f"sqlite:///{database}", role="api", poolclass=NullPool)
    assert _opens(engine, 3) == 3


@pytest.mark.parametrize("url", [
    "sqlite://", "sqlite:///:memory:", "sqlite:///file::memory:?cache=shared&uri=true",
    "sqlite:///file:named?mode=memory&cache=shared&uri=true",
    "sqlite:///file:named?mode=memory&cache=shared&uri=t",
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
    ("busy_timeout", 0, 5000), ("query_only", 1, 0), ("foreign_keys", 0, 1),
])
def test_clean_pragmas_on_reuse(database, pragma, changed, expected):
    engine = config.create_database_engine(f"sqlite:///{database}", role="api")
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


def test_session_rollback_after_raw_autocommit(engine):
    @event.listens_for(engine, "do_connect")
    def use_nondefault_isolation(dialect, record, args, kwargs):
        kwargs["isolation_level"] = "IMMEDIATE"

    with closing(engine.raw_connection()) as raw:
        first = raw.driver_connection
        assert first.isolation_level == "IMMEDIATE"
        first.execute("CREATE TABLE entries (id INTEGER PRIMARY KEY)")
        first.isolation_level = None
    with Session(engine) as session:
        assert session.connection().connection.driver_connection is first
        assert first.isolation_level == "IMMEDIATE"
        session.execute(text("INSERT INTO entries VALUES (1)"))
        session.rollback()
        assert session.scalar(text("SELECT count(*) FROM entries")) == 0


def test_text_factory_is_reset(engine):
    with closing(engine.raw_connection()) as raw:
        first = raw.driver_connection
        first.text_factory = bytes
        assert first.execute("SELECT 'abc'").fetchone() == (b"abc",)
    with closing(engine.raw_connection()) as raw:
        assert raw.driver_connection is first
        assert first.execute("SELECT 'abc'").fetchone() == ("abc",)


@pytest.mark.parametrize("callback", ["progress", "trace", "authorizer"])
def test_driver_callback_is_cleared(engine, callback):
    calls = []
    with closing(engine.raw_connection()) as raw:
        first = raw.driver_connection
        if callback == "progress":
            first.set_progress_handler(lambda: calls.append(True) or 0, 1)
        elif callback == "trace":
            first.set_trace_callback(calls.append)
        else:
            first.set_authorizer(lambda *args: calls.append(args) or sqlite3.SQLITE_OK)
        first.execute("SELECT 1").fetchone()
        assert calls
        calls.clear()
    with closing(engine.raw_connection()) as raw:
        assert raw.driver_connection is first
        assert first.execute("SELECT 2").fetchone() == (2,)
        assert not calls


def test_transaction_remaining_after_pool_rollback_discards_connection(engine, drop_warnings):
    # Simulate a transaction left open between pool reset and our checkin proof.
    @event.listens_for(engine.pool, "checkin", insert=True)
    def reopen_transaction(db, record):
        db.execute("BEGIN")

    with closing(engine.raw_connection()) as raw:
        first = raw.driver_connection
        first.execute("BEGIN")
    event.remove(engine.pool, "checkin", reopen_transaction)
    assert "transaction was still open" in drop_warnings.text
    with closing(engine.raw_connection()) as raw:
        assert raw.driver_connection is not first
        assert not raw.driver_connection.in_transaction


def test_attached_database_discards_connection(engine, drop_warnings):
    with closing(engine.raw_connection()) as raw:
        first = raw.driver_connection
        first.execute("ATTACH DATABASE ':memory:' AS extra")
    assert "database was still attached" in drop_warnings.text
    assert "extra" not in drop_warnings.text
    with closing(engine.raw_connection()) as raw:
        assert raw.driver_connection is not first
        assert "extra" not in {row[1] for row in raw.execute("PRAGMA database_list")}


@pytest.mark.parametrize("pragma,changed", [
    ("synchronous", 0), ("secure_delete", 1), ("legacy_alter_table", 1),
    ("ignore_check_constraints", 1), ("recursive_triggers", 1), ("writable_schema", 1),
    ("trusted_schema", 0), ("read_uncommitted", 1), ("defer_foreign_keys", 1),
    ("automatic_index", 0), ("reverse_unordered_selects", 1), ("cell_size_check", 1),
    ("temp_store", 2), ("cache_size", 321), ("cache_spill", 0), ("wal_autocheckpoint", 11),
    ("checkpoint_fullfsync", 1), ("fullfsync", 1), ("analysis_limit", 10),
    ("threads", 1), ("mmap_size", 1048576), ("locking_mode", "exclusive"),
])
def test_changed_pragma_discards_connection(engine, pragma, changed, drop_warnings):
    with closing(engine.raw_connection()) as raw:
        first = raw.driver_connection
        default = first.execute(f"PRAGMA {pragma}").fetchone()
        if default == (changed,):
            changed = 0 if changed else 1
        first.execute(f"PRAGMA {pragma}={changed}").fetchall()
        assert first.execute(f"PRAGMA {pragma}").fetchone() == (changed,)
    assert pragma in drop_warnings.text
    with closing(engine.raw_connection()) as raw:
        assert raw.driver_connection is not first
        assert raw.execute(f"PRAGMA {pragma}").fetchone() == default


def test_legacy_alter_table_through_sqlalchemy(engine):
    with engine.begin() as connection:
        first = connection.connection.driver_connection
        connection.exec_driver_sql("PRAGMA legacy_alter_table=ON")
        assert connection.exec_driver_sql("PRAGMA legacy_alter_table").scalar_one() == 1
    with engine.connect() as connection:
        assert connection.connection.driver_connection is not first
        assert connection.exec_driver_sql("PRAGMA legacy_alter_table").scalar_one() == 0


@pytest.mark.parametrize("name", [name for name in vars(sqlite3) if name.startswith("SQLITE_LIMIT_")])
def test_changed_limit_discards_connection(engine, name, drop_warnings):
    category = getattr(sqlite3, name)
    with closing(engine.raw_connection()) as raw:
        first = raw.driver_connection
        default = first.getlimit(category)
        first.setlimit(category, default - 1 if default else 1)
        assert first.getlimit(category) != default
    assert name in drop_warnings.text
    with closing(engine.raw_connection()) as raw:
        assert raw.driver_connection is not first
        assert raw.driver_connection.getlimit(category) == default


if hasattr(sqlite3.Connection, "autocommit"):  # Python 3.12 and later; a skip would fail the release gate
    def test_changed_autocommit_discards_connection(engine):
        with closing(engine.raw_connection()) as raw:
            first = raw.driver_connection
            default = first.autocommit
            first.autocommit = True
            assert first.autocommit != default
        with closing(engine.raw_connection()) as raw:
            assert raw.driver_connection is not first
            assert raw.driver_connection.autocommit == default


def test_unreadable_settings_fail_at_connect(engine):
    @event.listens_for(engine, "do_connect")
    def deny_setting(dialect, record, args, kwargs):
        db = sqlite3.connect(*args, **kwargs)
        db.set_authorizer(lambda action, name, *_: sqlite3.SQLITE_DENY
                          if action == sqlite3.SQLITE_PRAGMA and name == "mmap_size" else sqlite3.SQLITE_OK)
        return db

    with pytest.raises(config.DatabaseConfigurationError, match="connection settings"):
        engine.connect()


def test_drop_warnings_are_limited_per_reason(engine, monkeypatch, drop_warnings):
    now = 0
    monkeypatch.setattr(config, "monotonic", lambda: now)

    def change_settings():
        with closing(engine.raw_connection()) as raw:
            raw.execute("PRAGMA legacy_alter_table=ON")
            raw.execute("PRAGMA ignore_check_constraints=ON")

    change_settings()
    now = 59
    change_settings()
    change_settings()
    with closing(engine.raw_connection()) as raw:
        raw.execute("CREATE TEMP TABLE private_name (id INTEGER)")
    now = 60
    change_settings()
    messages = [r.getMessage() for r in drop_warnings.records if r.name == "odin.database"]
    assert len(messages) == 3
    assert "legacy_alter_table" in messages[0] and "ignore_check_constraints" in messages[0]
    assert "0 similar warnings suppressed" in messages[0]
    assert "temporary object" in messages[1] and "private_name" not in messages[1]
    assert "2 similar warnings suppressed" in messages[2]


def test_temp_table_discards_connection(engine):
    with engine.connect() as connection:
        first = connection.connection.driver_connection
        connection.exec_driver_sql("CREATE TEMP TABLE leftover (id INTEGER)")
    with engine.connect() as connection:
        assert connection.connection.driver_connection is not first
        assert connection.exec_driver_sql("SELECT name FROM sqlite_temp_master").all() == []


def test_failed_cleanup_discards_connection(engine, drop_warnings):
    with engine.connect() as connection:
        first = connection.connection.driver_connection
        first.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 1)  # cleanup SQL will raise DataError
    assert "cleanup failed (DataError)" in drop_warnings.text
    with engine.connect() as connection:
        assert connection.connection.driver_connection is not first
        assert connection.exec_driver_sql("SELECT 1").scalar_one() == 1


@pytest.mark.parametrize("api", ["raw", "sqlalchemy"])
def test_half_read_result_discards_connection(engine, database, api, drop_warnings):
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE entries (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql("INSERT INTO entries VALUES (1), (2), (3)")
    query = "SELECT id FROM entries ORDER BY id"
    if api == "raw":
        with closing(engine.raw_connection()) as raw:
            first = raw.driver_connection
            result = raw.execute(query)
            assert result.fetchone() == (1,)
    else:
        with engine.connect() as connection:
            first = connection.connection.driver_connection
            result = connection.exec_driver_sql(query)
            assert result.fetchone() == (1,)

    assert "statement was still running" in drop_warnings.text
    with closing(sqlite3.connect(database, timeout=0)) as writer:
        writer.execute("INSERT INTO entries VALUES (4)")
        writer.commit()
    with engine.begin() as connection:
        assert connection.connection.driver_connection is not first
        assert connection.exec_driver_sql("SELECT max(id) FROM entries").scalar_one() == 4
        connection.exec_driver_sql("INSERT INTO entries VALUES (5)")
    with closing(sqlite3.connect(database, timeout=0)) as other:
        assert other.execute("SELECT max(id) FROM entries").fetchone() == (5,)
        # A closed connection whose statement is still referenced lingers inside SQLite and keeps its
        # read mark, so the log cannot be truncated until the caller lets go of the result. That is
        # the behaviour without a pool too (next test); what the pool must not add is a second user.
        assert other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 1
        with pytest.raises(sqlite3.ProgrammingError if api == "raw" else ProgrammingError):
            result.fetchone()
        if api == "raw":  # pytest's captured log of the error keeps the SQLAlchemy result alive
            del result
            assert other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0


def test_half_read_result_holds_the_log_without_a_pool_too(database):
    engine = config.create_database_engine(f"sqlite:///{database}", role="api", poolclass=NullPool)
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE entries (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql("INSERT INTO entries VALUES (1), (2), (3)")
    with closing(engine.raw_connection()) as raw:
        result = raw.execute("SELECT id FROM entries ORDER BY id")
        assert result.fetchone() == (1,)
    with closing(sqlite3.connect(database, timeout=0)) as other:
        other.execute("INSERT INTO entries VALUES (4)")
        other.commit()
        assert other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 1
        del result
        assert other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0


def test_unfetched_returning_after_rollback_discards_connection(engine):
    with closing(engine.raw_connection()) as raw:
        first = raw.driver_connection
        raw.execute("CREATE TABLE entries (id INTEGER PRIMARY KEY)")
        cursor = raw.execute("INSERT INTO entries VALUES (1) RETURNING id")
        raw.rollback()
    with closing(engine.raw_connection()) as raw:
        assert raw.driver_connection is not first
        assert raw.execute("SELECT count(*) FROM entries").fetchone() == (0,)
    with pytest.raises(sqlite3.ProgrammingError):
        cursor.fetchone()


@pytest.mark.parametrize("case", ["fully_read", "deleted", "single_row"])
def test_finished_statement_allows_reuse(engine, case):
    with closing(engine.raw_connection()) as raw:
        first = raw.driver_connection
        cursor = raw.execute("SELECT 1" if case == "single_row" else "SELECT 1 UNION ALL SELECT 2")
        assert cursor.fetchone() == (1,)
        if case == "fully_read":
            assert cursor.fetchall() == [(2,)]
        elif case == "deleted":
            del cursor
    with closing(engine.raw_connection()) as raw:
        assert raw.driver_connection is first


def test_committed_session_allows_reuse(engine):
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE entries (id INTEGER PRIMARY KEY)")
    with Session(engine) as session:
        first = session.connection().connection.driver_connection
        assert session.scalar(text("SELECT count(*) FROM entries")) == 0
        session.execute(text("INSERT INTO entries VALUES (1)"))
        session.commit()
    with engine.connect() as connection:
        assert connection.connection.driver_connection is first
        assert connection.exec_driver_sql("SELECT id FROM entries").scalar_one() == 1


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


@pytest.mark.parametrize("missing", [False, True])
def test_all_idle_handles_close_before_reconnect(engine, database, missing):
    with engine.connect() as one, engine.connect() as two, engine.connect() as three:
        old = {conn.connection.driver_connection for conn in (one, two, three)}
        one.exec_driver_sql("PRAGMA user_version=1")
    if missing:
        database.unlink()
    else:
        replacement = database.with_suffix(".new")
        with closing(sqlite3.connect(replacement)) as new:
            new.execute("PRAGMA user_version=2")
        os.replace(replacement, database)
    for suffix in ("-wal", "-shm"):
        database.with_name(database.name + suffix).unlink(missing_ok=True)

    events = []
    event.listen(engine, "close", lambda db, _: events.append(("close", db)))
    event.listen(engine, "connect", lambda db, _: events.append(("connect", db)))
    with engine.begin() as connection:
        assert [kind for kind, _ in events] == ["close"] * 3 + ["connect"]
        assert {db for _, db in events[:3]} == old
        assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == (0 if missing else 2)
        connection.exec_driver_sql("CREATE TABLE entries (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql("INSERT INTO entries VALUES (42)")
    with closing(sqlite3.connect(database)) as fresh:
        assert fresh.execute("SELECT id FROM entries").fetchall() == [(42,)]


@pytest.mark.parametrize("setting", ["off", "OfF"])
def test_operator_can_disable_pool(database, monkeypatch, setting):
    monkeypatch.setenv("ODIN_SQLITE_POOL", setting)
    engine = config.create_database_engine(f"sqlite:///{database}", role="api")
    assert isinstance(engine.pool, NullPool)
    assert _opens(engine, 3) == 3


@pytest.mark.parametrize("setting", ["on", "false", " off "])
@pytest.mark.parametrize("role", ["api", "bootstrap"])
def test_invalid_switch_is_refused(database, monkeypatch, setting, role):
    monkeypatch.setenv("ODIN_SQLITE_POOL", setting)
    with pytest.raises(config.DatabaseConfigurationError, match="ODIN_SQLITE_POOL.*off"):
        config.create_database_engine(f"sqlite:///{database}", role=role)


@pytest.mark.parametrize("url", ["sqlite:///:memory:", "postgresql://odin@db/odin"])
def test_invalid_switch_is_refused_before_backend_setup(monkeypatch, url):
    monkeypatch.setenv("ODIN_SQLITE_POOL", "on")
    with pytest.raises(config.DatabaseConfigurationError, match="ODIN_SQLITE_POOL.*off"):
        config.create_database_engine(url)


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
