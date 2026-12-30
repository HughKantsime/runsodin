"""Short transaction-local waits for power operations and print starts."""
import sqlite3
import time

from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

_TABLES = {
    'SHARE ROW EXCLUSIVE': frozenset({'power_target_operations', 'printers', 'users', 'api_tokens', 'token_blacklist'}),
    'SHARE': frozenset({
        'dispatch_attempt_receipts', 'education_cost_center_printers', 'education_cost_centers',
        'education_monitor_claims', 'education_submissions', 'printer_dispatch_claims',
        'filament_slots', 'print_files', 'spools', 'finance_currency_settings',
    }),
}


def _refusal_state(error):
    driver = getattr(error, 'orig', error)
    state = getattr(driver, 'sqlstate', None) or getattr(driver, 'pgcode', None)
    return state if state in ('55P03', '40P01') else None


def lock_refusal_state(exc):
    """A suppressed driver exception (raise ... from None) still has context."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        state = _refusal_state(exc)
        if state:
            return state
        exc = exc.__cause__ if exc.__cause__ is not None else exc.__context__
    return None


def is_lock_refusal(exc):
    """Only PostgreSQL refusals qualify for a print-start retry."""
    return lock_refusal_state(exc) is not None


def lock_refused(error):
    if _refusal_state(error):
        return True
    # Extended SQLite result codes keep the primary code in the low byte.
    driver = getattr(error, 'orig', error)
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
    if mode not in _TABLES or not tables or not _TABLES[mode].issuperset(tables):
        raise ValueError('Unsupported table lock')

    deadline = time.monotonic() + total_ms / 1000
    previous_ms, deadlock_ms = execute(
        "SELECT setting::int, (SELECT setting::int FROM pg_settings WHERE name='deadlock_timeout') "
        "FROM pg_settings WHERE name='lock_timeout'"
    ).fetchone()
    limit = min(deadlock_ms // 2, previous_ms or total_ms)
    setting = "SELECT set_config('lock_timeout', %s, true)"
    for table in tables:
        left = int((deadline - time.monotonic()) * 1000)
        # Well under deadlock_timeout, so a cycle ends in a refusal of this request, never in a deadlock error.
        wait = max(1, min(limit, left))
        execute(setting, (f'{wait}ms',))
        execute(f'LOCK TABLE public.{table} IN {mode} MODE')
    execute(setting, (f'{previous_ms}ms',))
