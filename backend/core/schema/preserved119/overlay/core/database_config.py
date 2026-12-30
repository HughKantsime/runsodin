"""Database URL, secret, and engine construction for every ODIN process."""

from __future__ import annotations

import logging
import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.parse import unquote, urlsplit

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.exc import DisconnectionError
from sqlalchemy.pool import NullPool, QueuePool
from sqlalchemy.util import asbool
from core.postgres_restore_gate import assert_postgres_restore_ready
from core.audit_integrity import install_sqlite  # installs hash UDF on every Engine connection


class DatabaseConfigurationError(ValueError):
    """Raised when database configuration could expose secrets or is unsupported."""


APPLICATION_NAMES = {
    "api": "odin-api",
    "bootstrap": "odin-bootstrap",
    "monitor-bambu": "odin-monitor-bambu",
    "monitor-moonraker": "odin-monitor-moonraker",
    "monitor-prusalink": "odin-monitor-prusalink",
    "monitor-octoprint": "odin-monitor-octoprint",
    "monitor-ultimaker": "odin-monitor-ultimaker",
    "monitor-raise3d": "odin-monitor-raise3d",
    "monitor-elegoo-cc2": "odin-monitor-elegoo-cc2",
    "monitor-elegoo": "odin-monitor-elegoo",
    "monitor-anycubic-lan": "odin-monitor-anycubic-lan",
    "vision": "odin-vision",
    "timelapse": "odin-timelapse",
    "reports": "odin-reports",
    "backup": "odin-backup",
    "restore": "odin-restore",
}

_POSTGRES_BACKENDS = frozenset({"postgresql", "postgres"})
RESTORE_ADVISORY_LOCK = 71403114720480979
_RESTORE_LOCK_EXEMPT_ROLES = frozenset({"backup", "restore"})


def _read_secret_file(path_value: str | None) -> str:
    if not path_value:
        raise DatabaseConfigurationError(
            "PostgreSQL requires DATABASE_PASSWORD_FILE; passwords in DATABASE_URL are refused"
        )
    path = Path(path_value)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError as exc:
        raise DatabaseConfigurationError("PostgreSQL password file is not readable") from exc
    if mode & 0o077:
        raise DatabaseConfigurationError(
            "PostgreSQL password file must not be readable by group or other users"
        )
    try:
        value = path.read_text(encoding="utf-8").rstrip("\r\n")
    except OSError as exc:
        raise DatabaseConfigurationError("PostgreSQL password file is not readable") from exc
    if not value or "\x00" in value or "\n" in value or "\r" in value:
        raise DatabaseConfigurationError("PostgreSQL password file is invalid")
    return value


def resolve_database_url(
    database_url: str,
    *,
    password_file: str | None = None,
) -> URL:
    """Return a SQLAlchemy URL, resolving PostgreSQL password material in memory."""
    try:
        url = make_url(database_url)
    except Exception as exc:
        raise DatabaseConfigurationError("DATABASE_URL is invalid") from exc

    backend = url.get_backend_name()
    if backend == "sqlite":
        return url
    if backend not in _POSTGRES_BACKENDS:
        raise DatabaseConfigurationError(
            "Unsupported database backend; use sqlite or postgresql"
        )
    if url.password is not None:
        raise DatabaseConfigurationError(
            "Credential-bearing PostgreSQL DATABASE_URL values are refused; use DATABASE_PASSWORD_FILE"
        )
    if "application_name" in url.query:
        raise DatabaseConfigurationError(
            "PostgreSQL application_name is managed by ODIN and must not be supplied in DATABASE_URL"
        )
    if not url.username or not url.database:
        raise DatabaseConfigurationError(
            "PostgreSQL DATABASE_URL must include a username and database"
        )
    password = _read_secret_file(password_file or os.getenv("DATABASE_PASSWORD_FILE"))
    return url.set(drivername="postgresql+psycopg", password=password)


def application_name(role: str) -> str:
    try:
        return APPLICATION_NAMES[role]
    except KeyError as exc:
        raise DatabaseConfigurationError(f"Unsupported ODIN database role: {role}") from exc


def _refuse_public_postgres_under_itar(url: URL) -> None:
    """ITAR mode: no engine is built for a PostgreSQL server outside the local network, so
    every ODIN process refuses to start with such a DATABASE_URL (core.itar_database)."""
    from core.itar import ItarOutboundBlocked
    from core.itar_database import enforce_postgres_destination
    try:
        enforce_postgres_destination(url)
    except ItarOutboundBlocked as exc:
        raise DatabaseConfigurationError(str(exc)) from None


def _pin_postgres_connections_under_itar(engine: Engine) -> None:
    """ITAR mode: every connection this engine opens (the first, pooled ones, reconnects)
    goes to an address that was checked for that connection. The one host SQLAlchemy is
    about to hand the driver is looked up once, every address must be on the local network,
    and the first is added as libpq `hostaddr`; libpq then connects to it without a lookup
    of its own and still verifies a TLS certificate against the host name.

    The check sits on this engine's own dialect object, around the one call that reaches the
    driver. That is after every `do_connect` listener has run (so other listeners still run
    and can refuse, and nothing a listener changed escapes the check), and each call works
    on its own copy of the arguments (SQLAlchemy shares one dictionary between all
    connections; it is never changed, so two connections opened at once cannot see each
    other's address). With ITAR mode off nothing is wrapped: the engine is exactly what it
    was (ITAR mode is set in the environment for the process)."""
    from core.itar import is_itar_mode
    if not is_itar_mode():
        return
    dialect = engine.dialect
    driver_connect = dialect.connect

    def _connect_to_the_checked_address(*cargs, **cparams):
        from core.itar_database import pinned_driver_arguments
        return driver_connect(*cargs, **pinned_driver_arguments(cparams))   # raises ItarOutboundBlocked first

    dialect.connect = _connect_to_the_checked_address


# Writers wait this long for SQLite's writer lock before SQLITE_BUSY.
SQLITE_BUSY_TIMEOUT_MS = 5000

# The last two settings have no pragma table function on SQLite 3.51–3.55.
_SQLITE_PRAGMAS = (
    "synchronous", "secure_delete", "legacy_alter_table", "ignore_check_constraints",
    "recursive_triggers", "writable_schema", "trusted_schema", "read_uncommitted",
    "defer_foreign_keys", "automatic_index", "reverse_unordered_selects", "cell_size_check",
    "temp_store", "cache_size", "cache_spill", "checkpoint_fullfsync", "fullfsync",
    "analysis_limit", "threads", "query_only", "foreign_keys", "busy_timeout", "locking_mode",
    "wal_autocheckpoint", "mmap_size",
)
_SQLITE_PRAGMA_QUERY = " UNION ALL ".join(
    f"SELECT * FROM pragma_{name}()" for name in _SQLITE_PRAGMAS[:-2]
)
_SQLITE_LIMITS = {name: value for name, value in vars(sqlite3).items() if name.startswith("SQLITE_LIMIT_")}
_SQLITE_SETTING_NAMES = (*_SQLITE_PRAGMAS, *_SQLITE_LIMITS, "autocommit")
_drop_warnings: dict[str, tuple[float, int]] = {}
_drop_lock = Lock()


def _sqlite_settings(db, cursor):
    rows = cursor.execute(_SQLITE_PRAGMA_QUERY).fetchall()
    if len(rows) != len(_SQLITE_PRAGMAS) - 2:
        raise DatabaseConfigurationError("Incomplete SQLite connection settings")
    (checkpoint,) = cursor.execute("PRAGMA wal_autocheckpoint").fetchall()
    (mmap,) = cursor.execute("PRAGMA mmap_size").fetchall()
    return (*rows, checkpoint, mmap, *(db.getlimit(limit) for limit in _SQLITE_LIMITS.values()),
            getattr(db, "autocommit", None))


def _warn_sqlite_drop(reason: str, detail: str = "") -> None:
    # Only fixed reasons, setting names and exception types may reach this log.
    with _drop_lock:
        now = monotonic()
        last, suppressed = _drop_warnings.get(reason, (-float("inf"), 0))
        if now - last < 60:
            _drop_warnings[reason] = (last, suppressed + 1)
            return
        _drop_warnings[reason] = (now, 0)
    logging.getLogger("odin.database").warning(
        "Dropped SQLite connection because %s%s (%d similar warnings suppressed)",
        reason, detail, suppressed,
    )


def _sqlite_file_database(url: URL) -> bool:
    """Exclude memory and temporary databases using the dialect's URI flag."""
    path = url.database
    if not path or path == ":memory:":
        return False
    if path.startswith("file:") and asbool(url.query.get("uri", False)):
        path = unquote(urlsplit(path).path)
        return path not in ("", ":memory:") and url.query.get("mode") != "memory"
    return True


def _sqlite_file_identity(path: str) -> tuple[int, int]:
    info = os.stat(path)
    return info.st_dev, info.st_ino


def create_database_engine(
    database_url: str | URL,
    *,
    role: str = "api",
    password_file: str | None = None,
    echo: bool = False,
    poolclass=None,
    sqlite_busy_timeout_ms: int = SQLITE_BUSY_TIMEOUT_MS,
) -> Engine:
    """Create a dialect-correct engine without persisting a resolved credential URL."""
    switch = os.getenv("ODIN_SQLITE_POOL", "").lower()
    if switch not in ("", "off"):
        raise DatabaseConfigurationError("ODIN_SQLITE_POOL must be unset, empty or 'off'")
    # Internal callers may reuse an already resolved URL without reading credentials again.
    url = database_url if isinstance(database_url, URL) else resolve_database_url(database_url, password_file=password_file)
    if url.get_backend_name() == "sqlite":
        # Pooled only with the default lock wait: a returned connection gets that wait back as a
        # fixed statement (a PRAGMA takes no bound value). Other waits keep one connection per use.
        pooled = (role == "api" and poolclass is None and switch != "off"
                  and sqlite_busy_timeout_ms == SQLITE_BUSY_TIMEOUT_MS and _sqlite_file_database(url))
        pool_options = dict(pool_size=20, max_overflow=-1) if pooled else {}
        sqlite_engine = create_engine(
            url,
            echo=echo,
            poolclass=QueuePool if pooled else poolclass or NullPool,
            **pool_options,
            connect_args={"check_same_thread": False, "timeout": int(sqlite_busy_timeout_ms) / 1000.0},
        )

        @event.listens_for(sqlite_engine, "connect")
        def _configure_sqlite_connection(dbapi_connection, connection_record):
            # The single source of SQLite connection settings, applied to every
            # new DBAPI connection (ORM and raw) for every role (api, bootstrap,
            # workers). foreign_keys: migrations such as 025 refuse to run without
            # them. journal_mode is persistent per file; asserting it here keeps a
            # copied or restored file from silently running in rollback mode.
            try:
                with closing(dbapi_connection.cursor()) as cursor:
                    if sqlite_busy_timeout_ms == SQLITE_BUSY_TIMEOUT_MS:
                        cursor.execute("PRAGMA busy_timeout=5000")  # = SQLITE_BUSY_TIMEOUT_MS (pinned by test)
                    # Non-default timeouts are bound through sqlite3.connect(timeout=...).
                    cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute("PRAGMA foreign_keys=ON")
                    if pooled:
                        databases = cursor.execute("PRAGMA database_list")
                        path = next((path for _, name, path in databases if name == "main"), None)
                        if not path:
                            raise DatabaseConfigurationError("SQLite connection pooling requires a database file")
                        try:
                            settings = _sqlite_settings(dbapi_connection, cursor)
                        except Exception as exc:
                            raise DatabaseConfigurationError("Could not read SQLite connection settings") from exc
                        connection_record.info.update(
                            sqlite_path=path, sqlite_file=_sqlite_file_identity(path),
                            sqlite_isolation_level=dbapi_connection.isolation_level,
                            sqlite_settings=settings,
                        )
            except BaseException:
                # The record is still being initialized. Close the driver directly.
                dbapi_connection.close()
                raise

        if pooled:
            @event.listens_for(sqlite_engine, "checkout")
            def _check_sqlite_file(dbapi_connection, connection_record, connection_proxy):
                # Restore swaps files only while ODIN is stopped. This limits damage
                # from an unsupported live swap: close idle handles before reconnecting
                # so a late close cannot unlink the new file's WAL and SHM by name.
                # This cannot reach connections checked out during the swap or detect
                # a retargeted symbolic link because SQLite reports the resolved path.
                info = connection_record.info
                try:
                    if _sqlite_file_identity(info["sqlite_path"]) == info["sqlite_file"]:
                        return
                except OSError:
                    pass
                sqlite_engine.pool.dispose()
                raise DisconnectionError("SQLite database file is missing or was replaced")

            @event.listens_for(sqlite_engine, "checkin")
            def _clean_sqlite_connection(dbapi_connection, connection_record):
                # Checkin follows the pool's rollback. Invalidated connections arrive as None.
                if dbapi_connection is None:
                    return
                try:
                    dbapi_connection.isolation_level = connection_record.info["sqlite_isolation_level"]
                    dbapi_connection.row_factory = None
                    dbapi_connection.text_factory = str
                    dbapi_connection.set_progress_handler(None, 0)
                    dbapi_connection.set_trace_callback(None)
                    dbapi_connection.set_authorizer(None)
                    # SQLite ignores interrupt() when idle. While a statement is still
                    # running after rollback, new statements fail with "interrupted",
                    # so the first PRAGMA triggers invalidation instead of reusing a stale snapshot.
                    dbapi_connection.interrupt()
                    # Keep UDFs: modules/jobs/file_print_record.py and modules/jobs/recent_terminal.py
                    # register the same module-level functions again on reuse.
                    with closing(dbapi_connection.cursor()) as cursor:
                        cursor.execute("PRAGMA busy_timeout=5000")  # = SQLITE_BUSY_TIMEOUT_MS, as at connect
                        cursor.execute("PRAGMA query_only=OFF")
                        cursor.execute("PRAGMA foreign_keys=ON")
                        expected = connection_record.info["sqlite_settings"]
                        actual = _sqlite_settings(dbapi_connection, cursor)
                        detail = ""
                        if actual != expected:
                            reason = "settings changed"
                            changed = (name for name, old, new in zip(_SQLITE_SETTING_NAMES, expected, actual)
                                       if old != new)
                            detail = " (" + ", ".join(changed) + ")"
                        elif dbapi_connection.in_transaction:
                            reason = "a transaction was still open"
                        elif any(name not in ("main", "temp") for _, name, _ in cursor.execute("PRAGMA database_list")):
                            reason = "another database was still attached"
                        elif cursor.execute("SELECT 1 FROM sqlite_temp_master LIMIT 1").fetchone() is not None:
                            reason = "a temporary object remained"
                        else:
                            return
                except Exception as exc:
                    connection_record.invalidate(exc)
                    if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                        _warn_sqlite_drop("a statement was still running")
                    else:
                        _warn_sqlite_drop("cleanup failed", f" ({type(exc).__name__})")
                    return
                connection_record.invalidate()
                _warn_sqlite_drop(reason, detail)

        return sqlite_engine
    _refuse_public_postgres_under_itar(url)
    restore_data_directory = os.getenv('ODIN_DATA_DIR', '/data')
    if role not in _RESTORE_LOCK_EXEMPT_ROLES:
        assert_postgres_restore_ready(restore_data_directory)
    pool_options = {} if poolclass is NullPool else dict(pool_size=10, max_overflow=20, pool_timeout=30, pool_recycle=1800)
    engine = create_engine(
        url,
        echo=echo,
        poolclass=poolclass or QueuePool,
        **pool_options,
        # Sessions run in UTC: server-default now() timestamps (audit_logs,
        # legacy spool_usage.used_at) are then UTC, like every naive time ODIN
        # writes and reads (core.db_compat.as_utc_datetime).
        connect_args={"application_name": application_name(role), "options": "-c TimeZone=UTC"},
    )
    engine._odin_restore_barrier_required = role not in _RESTORE_LOCK_EXEMPT_ROLES
    if role not in _RESTORE_LOCK_EXEMPT_ROLES:
        @event.listens_for(engine, "connect")
        def _hold_restore_barrier(dbapi_connection, _connection_record) -> None:
            cursor = None
            refused = None
            try:
                cursor = dbapi_connection.cursor()
                cursor.execute("SET lock_timeout = '5s'")
                cursor.execute("SELECT pg_advisory_lock_shared(%s)", (RESTORE_ADVISORY_LOCK,))
                cursor.execute("SET lock_timeout = 0")
                dbapi_connection.commit()
                assert_postgres_restore_ready(restore_data_directory)
            except BaseException as error:
                refused = error
            finally:
                if cursor is not None:
                    try:
                        cursor.close()
                    except BaseException as error:
                        if refused is None:
                            refused = error
                        refused.cleanup_uncertain = True
            if refused is not None:
                # During connect dispatch the SQLAlchemy record is not fully
                # initialized. Close only this exact received DBAPI owner once;
                # record.invalidate would access uninitialized private state.
                try:
                    dbapi_connection.close()
                except BaseException:
                    refused.cleanup_uncertain = True
                raise refused
        @event.listens_for(engine, "checkout")
        def _recheck_durable_restore(_dbapi_connection, _connection_record, _connection_proxy) -> None:
            # Plain RuntimeError refusal triggers SQLAlchemy single-connection
            # invalidation, unlike DisconnectionError's reconnect retry loop.
            assert_postgres_restore_ready(restore_data_directory)
    _pin_postgres_connections_under_itar(engine)
    return engine


def database_identity(database_url: str) -> dict[str, object]:
    """Return a redacted, artifact-safe database identity."""
    try:
        url = make_url(database_url)
    except Exception as exc:
        raise DatabaseConfigurationError("DATABASE_URL is invalid") from exc
    dialect = url.get_backend_name()
    return {
        "dialect": "postgresql" if dialect in _POSTGRES_BACKENDS else dialect,
        "host": url.host,
        "port": url.port,
        "database": url.database,
    }
