"""Print starts under live contention, with disposable databases and no printer I/O."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from threading import Event, Timer
from time import monotonic, time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from core import attempt_start_observation, db_utils, event_bus, events, job_timeline
from core.attempt_start_transaction import start_transaction
from core.datetime_wire import to_storage_utc
from modules.notifications import job_events, services
from modules.printers.adapters.moonraker import MoonrakerStatus
from modules.printers.monitors import live_state, moonraker_monitor
from tests.test_contracts.dispatch_test_support import configure_dispatch
from tests.test_contracts.test_bambu_slot_count_and_bed import (
    both_databases, pg_review_db, pg_server, review_db, sqlite_review_db,
)
from tests.test_contracts.test_monitor_restart_reconciliation_postgres import creators

postgres = pytest.mark.parametrize('review_db', [
    pytest.param('pg_review_db', marks=pytest.mark.postgresql),
], indirect=True)
DISPATCH = ('dispatch_attempt_receipts', 'education_cost_center_printers', 'education_cost_centers',
            'education_monitor_claims', 'education_submissions', 'printer_dispatch_claims')
MATERIAL = ('filament_slots', 'print_files', 'spools')
CURRENCY = 'finance_currency_settings'


@pytest.fixture
def case(review_db, tmp_path, monkeypatch):
    engine, source = configure_dispatch(review_db, tmp_path, monkeypatch)
    monkeypatch.setattr(db_utils, 'engine', engine)
    monkeypatch.setattr(moonraker_monitor, 'engine', engine)
    monkeypatch.setattr(job_events, '_active_print_jobs', {})
    bus, cancel, timeline = Mock(), Mock(), Mock()
    for module in (job_events, event_bus):
        monkeypatch.setattr(module, 'get_event_bus', lambda: bus)
    for module in (job_events, services):
        monkeypatch.setattr(module, 'cancel_bed_cooled_monitor', cancel)
    monkeypatch.setattr(job_timeline, 'for_attempt', timeline)
    monkeypatch.setattr(job_timeline, 'close_pause_episode', Mock())
    monkeypatch.setattr(live_state, 'observe_status', Mock())
    monitor = moonraker_monitor.MoonrakerMonitor(59, 'Fixture', '127.0.0.1')
    monitor._prev_state = 'IDLE'
    monitor._first_look_open = False
    monitor._last_heartbeat = time()
    monitor._try_auto_link = Mock()
    monitor._update_progress = Mock()
    attempts = []
    original = attempt_start_observation.observe_start

    def observe(conn, **kwargs):
        attempts.append((dict(kwargs['physical_values']), kwargs['witnessed']))
        return original(conn, **kwargs)

    monkeypatch.setattr(attempt_start_observation, 'observe_start', observe)
    status = MoonrakerStatus(internal_state='RUNNING', filename='gear.gcode', total_duration=1)

    def start(path='moonraker'):
        if path == 'moonraker':
            monitor._job_started(status)
            return monitor._current_job_db_id
        job_events.on_print_start(59, status.filename, witnessed=True)
        return job_events._active_print_jobs.get(59)

    def rows():
        with engine.connect() as conn:
            return conn.exec_driver_sql('SELECT id, started_at, job_id FROM print_jobs WHERE printer_id=59').all()

    return SimpleNamespace(engine=engine, source=source, start=start, rows=rows, attempts=attempts,
                           monitor=monitor, status=status, bus=bus, cancel=cancel, timeline=timeline)


@pytest.fixture
def priced(case, creators, monkeypatch):
    """Only an order with a complete material plan reaches the currency fence."""
    from core.registry import registry
    from modules.orders.production import OrderFulfillmentService
    from modules.orders.routes.orders_crud import router
    from modules.printers import dispatch

    client, auth, _, _ = creators
    client.app.include_router(router, prefix='/api')
    monkeypatch.setitem(registry._providers, 'OrderFulfillmentProvider', OrderFulfillmentService())
    with case.engine.begin() as db:
        db.exec_driver_sql("UPDATE models SET quantity_per_bed=1,build_time_hours=1,default_filament_type='PLA' WHERE id=51")
        db.exec_driver_sql("INSERT INTO products(id,name,org_id,price) VALUES(101,'Gear',1,20)")
        db.exec_driver_sql('INSERT INTO product_components(product_id,model_id,quantity_needed) VALUES(101,51,1)')
        db.exec_driver_sql("INSERT INTO filament_library(id,brand,name,material,color_hex) VALUES(80,'Fixture','Gear','PLA','ffffff')")
        db.exec_driver_sql("INSERT INTO spools(id,filament_id,org_id,status) VALUES(81,80,1,'active')")
        db.exec_driver_sql('UPDATE filament_slots SET assigned_spool_id=81 WHERE printer_id=59')
    order = client.post('/api/orders', headers=auth(), json={
        'order_number': 'Gear', 'items': [{'product_id': 101, 'quantity': 1, 'unit_price': 20}]})
    assert order.status_code == 200
    order_id = order.json()['id']
    assert client.post(f'/api/orders/{order_id}/schedule', headers=auth()).status_code == 200
    with case.engine.begin() as db:
        job = db.execute(text('SELECT j.id FROM jobs j JOIN order_items i ON i.id=j.order_item_id '
                              'WHERE i.order_id=:id'), {'id': order_id}).scalar_one()
        db.execute(text('UPDATE jobs SET printer_id=59,print_file_id=52,payload_sha256=:sha,plate_index=0 WHERE id=:id'),
                   {'sha': sha256(case.source.read_bytes()).hexdigest(), 'id': job})

    def send(jid, path, name, creds, **kwargs):
        case.status.filename = name
        return True, 'Accepted'

    monkeypatch.setattr(dispatch, '_dispatch_moonraker', send)
    assert dispatch.dispatch_job(59, job)[0]
    return case


def write(writer, table):
    # Real DML takes ROW EXCLUSIVE even without creating a fictitious claim.
    writer.exec_driver_sql(f'INSERT INTO {table} SELECT * FROM {table} WHERE FALSE')


@contextmanager
def held(engine, table, seconds=None):
    with engine.connect() as writer:
        if table == 'printers':
            writer.exec_driver_sql('SELECT 1 FROM printers WHERE id=59 FOR UPDATE')
        else:
            write(writer, table)
        timer = Timer(seconds, writer.rollback) if seconds else None

        def release_later(conn, cursor, sql, params, context, many):
            # Count from the first wait, not from the set-up: a slow machine may need the whole time before it.
            if timer.ident is None and (sql.startswith('LOCK TABLE') or 'FOR UPDATE' in sql):
                timer.start()

        if timer:
            event.listen(engine, 'before_cursor_execute', release_later)
        try:
            yield
        finally:
            if timer:
                event.remove(engine, 'before_cursor_execute', release_later)
                if timer.ident is None:
                    writer.rollback()
                else:
                    timer.join()


@postgres
@pytest.mark.parametrize('table', [*DISPATCH, *MATERIAL, CURRENCY])
def test_short_write_waits_once(case, table, request):
    if table == CURRENCY:
        request.getfixturevalue('priced')
    locks = []
    with case.engine.connect() as writer:
        write(writer, table)
        timer = Timer(.1, writer.rollback)

        def capture(conn, cursor, sql, params, context, many):
            if sql.startswith('LOCK TABLE'):
                locks.append(sql)
                if f'public.{table} ' in sql and timer.ident is None:
                    timer.start()

        event.listen(case.engine, 'before_cursor_execute', capture)
        try:
            assert case.start()
            assert timer.ident is not None and not writer.in_transaction()
        finally:
            event.remove(case.engine, 'before_cursor_execute', capture)
            if timer.ident is not None:
                timer.join()
    assert len(case.attempts) == len(case.rows()) == 1
    expected = DISPATCH + MATERIAL + ((CURRENCY,) if table == CURRENCY else ())
    assert locks == [f'LOCK TABLE public.{name} IN SHARE MODE' for name in expected]


@postgres
@pytest.mark.parametrize('path', ['moonraker', 'events'])
@pytest.mark.parametrize('table', ['spools', 'printers'])
def test_retries_keep_first_observation(case, path, table, caplog):
    with held(case.engine, table, 1):
        identifier = case.start(path)
    assert identifier and 1 < len(case.attempts) <= 5
    first, witnessed = case.attempts[0]
    assert witnessed and all(attempt == (first, True) for attempt in case.attempts)
    row, = case.rows()
    assert row.id == identifier and to_storage_utc(row.started_at) == to_storage_utc(first['started_at'])
    if path == 'moonraker':
        assert row.job_id == first['job_id'] and row.job_id.startswith('mk_')
        case.monitor._try_auto_link.assert_called_once()
    with case.engine.connect() as conn:
        marker = conn.exec_driver_sql("SELECT occurred_at FROM printer_pause_log WHERE kind='started' AND printer_id=59").scalar_one()
        assert to_storage_utc(marker) == to_storage_utc(first['started_at'])
    case.cancel.assert_called_once_with(59)
    case.timeline.assert_called_once_with(identifier, 'started')
    case.bus.publish.assert_called_once()
    published = case.bus.publish.call_args.args[0]
    assert published.event_type == events.JOB_STARTED and published.data['witnessed'] is True
    warnings = [r.getMessage() for r in caplog.records if r.levelname == 'WARNING' and '55P03' in r.getMessage()]
    assert len(warnings) == len(case.attempts) - 1
    for number, message in enumerate(warnings, 1):
        assert '59' in message and f'try {number}' in message
        assert 'Fixture' not in message and 'gear.gcode' not in message


@postgres
@pytest.mark.parametrize('path', ['moonraker', 'events'])
def test_persistent_writer_gives_up_and_monitor_continues(case, path, caplog):
    with held(case.engine, 'printer_dispatch_claims'):
        before = monotonic()
        if path == 'moonraker':
            case.monitor._process_status_locked(case.status)
            assert case.monitor._prev_state == 'RUNNING' and case.monitor._current_job_db_id is None
        else:
            assert case.start(path) is None
        assert monotonic() - before < 10
    assert len(case.attempts) == 5 and not case.rows()
    assert sum('Failed to record job start' in r.getMessage() for r in caplog.records if r.levelname == 'ERROR') == 1
    case.bus.publish.assert_not_called()
    assert case.start(path)


@postgres
def test_writer_survives_lock_cycle(case, caplog):
    reached = Event()

    def at_spools(conn, cursor, sql, params, context, many):
        if sql.startswith('LOCK TABLE') and 'spools' in sql:
            reached.set()

    event.listen(case.engine, 'before_cursor_execute', at_spools)
    try:
        with ThreadPoolExecutor(1) as pool:
            with case.engine.begin() as writer:
                writer.exec_driver_sql("SET LOCAL lock_timeout='2s'")
                write(writer, 'spools')
                start = pool.submit(case.start)
                assert reached.wait(5)
                write(writer, 'printer_dispatch_claims')
            assert start.result(timeout=10)
    finally:
        event.remove(case.engine, 'before_cursor_execute', at_spools)
    assert len(case.attempts) > 1 and len(case.rows()) == 1
    assert '55P03' in caplog.text and '40P01' not in caplog.text


def refusal(state='55P03'):
    error = RuntimeError('refused')
    error.sqlstate = state
    return error


def test_refusal_chain_and_cycles():
    import sqlite3
    from core.bounded_table_lock import is_lock_refusal, lock_refused

    busy = sqlite3.OperationalError('database is locked')
    busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
    wrapped = OperationalError(None, None, busy)
    assert lock_refused(wrapped) and not is_lock_refusal(wrapped)
    outer = RuntimeError()
    outer.__context__ = OperationalError(None, None, refusal('40P01'))
    assert is_lock_refusal(outer) and not lock_refused(outer)
    outer.__cause__ = refusal('40001')
    outer.__cause__.__context__ = outer
    assert not is_lock_refusal(outer)


@both_databases
@pytest.mark.parametrize('path', ['moonraker', 'events'])
def test_other_errors_commit_and_delivery_are_never_retried(case, monkeypatch, path):
    import sqlite3
    from core import attempt_start_transaction as transactions

    monkeypatch.setattr(transactions, 'sleep', lambda _: pytest.fail('unexpected retry'))
    busy = sqlite3.OperationalError('database is locked')
    busy.sqlite_errorcode = sqlite3.SQLITE_LOCKED
    errors = [refusal('40001'), busy]
    if case.engine.dialect.name == 'sqlite':
        errors.append(refusal())  # Even a wrapped PostgreSQL failure cannot restart a SQLite write.
    for error in errors:
        with monkeypatch.context() as patch:
            observe = Mock(side_effect=error)
            patch.setattr(attempt_start_observation, 'observe_start', observe)
            assert case.start(path) is None
            observe.assert_called_once()
    assert not case.rows()

    def fail_commit(conn):
        raise refusal()

    with monkeypatch.context() as patch:
        if path == 'events':
            patch.setattr(db_utils._ConnectionAdapter, 'commit', fail_commit)
        else:
            event.listen(case.engine, 'commit', fail_commit)
        try:
            assert case.start(path) is None
        finally:
            if path == 'moonraker':
                event.remove(case.engine, 'commit', fail_commit)
    assert len(case.attempts) == 1 and not case.rows()
    case.cancel.assert_not_called()
    case.cancel.side_effect = refusal()
    assert case.start(path) is None
    assert len(case.attempts) == 2 and len(case.rows()) == 1
    case.cancel.assert_called_once()
    case.bus.publish.assert_not_called()


@postgres
@pytest.mark.parametrize('path', ['moonraker', 'events'])
def test_suppressed_refusal_uses_fresh_transaction(case, monkeypatch, path, caplog):
    from core import attempt_start_transaction as transactions
    from core.dispatch_observation_executor import TransactionView

    record = attempt_start_observation.observe_start
    ids, pauses = [], []

    def refuse(conn, **kwargs):
        ids.append(TransactionView(conn).execute(text('SELECT txid_current()')).scalar_one())
        if len(ids) < 5:
            try:
                raise refusal('40P01')
            except RuntimeError:
                raise ValueError('unavailable') from None
        return record(conn, **kwargs)

    def pause(seconds):
        assert case.engine.pool.checkedout() == 0
        pauses.append(seconds)

    monkeypatch.setattr(attempt_start_observation, 'observe_start', refuse)
    monkeypatch.setattr(transactions, 'sleep', pause)
    assert case.start(path)
    assert len(set(ids)) == 5 and len(case.rows()) == 1
    assert pauses == [.25, .5, 1, 1.5]
    assert caplog.text.count('40P01') == 4


@postgres
@pytest.mark.parametrize('elapsed', [7.9, 0])
def test_deadline_before_and_after_sleep(case, monkeypatch, elapsed, caplog):
    from core import attempt_start_transaction as transactions

    clock = Mock(side_effect=[0, elapsed, 8.01])
    pause = Mock()
    observe = Mock(side_effect=refusal())
    monkeypatch.setattr(transactions, 'monotonic', clock)
    monkeypatch.setattr(transactions, 'sleep', pause)
    monkeypatch.setattr(attempt_start_observation, 'observe_start', observe)
    assert case.start() is None
    observe.assert_called_once()
    assert pause.call_count == (0 if elapsed else 1)
    assert not any(r.levelname == 'WARNING' for r in caplog.records)


@postgres
def test_timeout_cap_and_rollback(review_db):
    from core.bounded_table_lock import lock_tables
    engine = review_db.get_bind()
    timeout = "SELECT setting::int FROM pg_settings WHERE name='lock_timeout'"
    with engine.connect() as conn:
        original = conn.exec_driver_sql(timeout).scalar_one()
        conn.rollback()
        for tables, mode in [(('spools',), 'SHARE ROW EXCLUSIVE'), (('printers',), 'SHARE')]:
            with pytest.raises(ValueError):
                lock_tables(conn, tables, mode)
        for initial, expected in [(0, 2000), (9000, 2000), (37, 37)]:
            applied = []

            def at_lock(conn, cursor, sql, params, context, many):
                if sql.startswith('LOCK TABLE'):
                    applied.append(conn.exec_driver_sql(timeout).scalar_one())

            event.listen(conn, 'before_cursor_execute', at_lock)
            try:
                conn.exec_driver_sql(f"SET LOCAL lock_timeout='{initial}ms'")
                with start_transaction(conn) as scope:
                    scope.fence_dispatch_membership(conn)
                    assert conn.exec_driver_sql(timeout).scalar_one() == expected
                assert len(applied) == 2 and all(0 < ms <= min(500, expected) for ms in applied)
            finally:
                event.remove(conn, 'before_cursor_execute', at_lock)
                conn.rollback()

            with held(engine, 'printer_dispatch_claims'):
                conn.exec_driver_sql(f"SET LOCAL lock_timeout='{initial}ms'")
                with pytest.raises(OperationalError) as error:
                    with start_transaction(conn) as scope:
                        scope.fence_dispatch_membership(conn)
                assert error.value.orig.sqlstate == '55P03'
                assert conn.exec_driver_sql(timeout).scalar_one() == initial
                conn.rollback()
                assert conn.exec_driver_sql(timeout).scalar_one() == original
                conn.rollback()


def test_sqlite_writer_statements(priced):
    statements = []

    def capture(conn, cursor, sql, params, context, many):
        if 'WHERE 0' in sql or sql.startswith('LOCK TABLE') or 'lock_timeout' in sql:
            statements.append(sql)

    event.listen(priced.engine, 'before_cursor_execute', capture)
    try:
        assert priced.start()
    finally:
        event.remove(priced.engine, 'before_cursor_execute', capture)
    assert statements == [
        'UPDATE printer_dispatch_claims SET token=token WHERE 0',
        'UPDATE spools SET id=id WHERE 0',
        'UPDATE finance_currency_settings SET currency=currency WHERE 0',
    ]
