"""Short transaction-local waits for the power journal and plug admission."""
import sqlite3
import time

from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

_TABLES = frozenset({'power_target_operations', 'printers', 'users', 'api_tokens', 'token_blacklist'})


def lock_refused(error):
    driver = getattr(error, 'orig', error)
    state = getattr(driver, 'sqlstate', None) or getattr(driver, 'pgcode', None)
    if state in ('55P03', '40P01'):
        return True
    # Extended SQLite result codes keep the primary code in the low byte.
    code = getattr(driver, 'sqlite_errorcode', None)
    return isinstance(code, int) and code & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def lock_tables(executor, tables, mode, *, total_ms=500):
    """Lock in caller order. On refusal PostgreSQL aborts the transaction."""
    if isinstance(executor, Session):
        if executor.get_bind().dialect.name != 'postgresql':
            return
        executor = executor.connection()
    if isinstance(executor, Connection):
        if executor.dialect.name != 'postgresql':
            return
        execute = executor.exec_driver_sql
    else:
        # The journal also accepts an existing DBAPI transaction.
        raw = getattr(executor, '_connection', executor)
        driver = getattr(raw, 'driver_connection', raw)
        if not hasattr(driver, 'info'):
            return
        execute = driver.execute
    tables = tuple(tables)
    if mode != 'SHARE ROW EXCLUSIVE' or not tables or not _TABLES.issuperset(tables):
        raise ValueError('Unsupported power table lock')

    deadline = time.monotonic() + total_ms / 1000
    previous, deadlock_ms = execute(
        "SELECT current_setting('lock_timeout'), setting::int FROM pg_settings WHERE name='deadlock_timeout'"
    ).fetchone()
    setting = "SELECT set_config('lock_timeout', %s, true)"
    for table in tables:
        left = int((deadline - time.monotonic()) * 1000)
        # Well under deadlock_timeout, so a cycle ends in a refusal of this request, never in a deadlock error.
        wait = max(1, min(deadlock_ms // 2, left))
        execute(setting, (f'{wait}ms',))
        execute(f'LOCK TABLE public.{table} IN {mode} MODE')
    execute(setting, (previous,))
