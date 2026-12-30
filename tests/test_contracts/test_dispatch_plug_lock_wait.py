"""Dispatch and Tasmota admission under real, independently held table locks."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from threading import Barrier, Event, Timer
from time import monotonic

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from license_manager import license_clock
from modules.printers import dispatch, power_fence, quiet_dispatch
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_plug_wake import marker
from tests.test_contracts.test_power_operation_stuck_states import (
    _client, _inert_commands, _refused_power, boot_clock, configured,
)

PG = pytest.param('postgresql', marks=pytest.mark.postgresql)
postgres = pytest.mark.parametrize('native_engine', [PG], indirect=True)
both = pytest.mark.parametrize('native_engine', ['sqlite', PG], indirect=True)
JOURNAL = 'power_target_operations'
MODE = 'SHARE ROW EXCLUSIVE'
SEND_BUSY = 'The database is busy. Send the job again in a moment.'
PLUG_BUSY = 'The database is busy. Try the plug command again in a moment.'
ON = '/printers/59/plug/on'


@contextmanager
def statements(engine):
    sql = []

    def capture(conn, cursor, statement, params, context, many):
        sql.append(' '.join(statement.split()))

    event.listen(engine, 'before_cursor_execute', capture)
    try:
        yield sql
    finally:
        event.remove(engine, 'before_cursor_execute', capture)


@both
def test_statement_sequences(configured, monkeypatch):
    engine, _ = configured
    _inert_commands(monkeypatch)
    # The first licence check of a process saves a clock checkpoint, six statements that depend on
    # what ran before this test. Save it now, outside the counted part.
    license_clock().sample(persist=True)
    with _client(engine) as client:
        with statements(engine) as plug:
            assert client.post(ON).status_code == 200
        with statements(engine) as send:
            assert dispatch.dispatch_job(59, 53) == (True, 'Print started')
    for name, sql in [('dispatch', send), ('plug', plug)]:
        print(engine.dialect.name, name, len(sql))
        if engine.dialect.name == 'sqlite':
            # Ordered statement text, excluding bound values, on 95cd81540, without the checkpoint.
            digest = sha256('\n'.join(sql).encode()).hexdigest()
            assert (len(sql), digest) == {
                'dispatch': (92, 'b7d7a080cf357526dcaa958bd25517d71a4af237a511d8f17c3d4b977494320a'),
                'plug': (326, 'ddeef05b499ac2c59bcbfaa9257d7b356f69b7f2c67913a9d83e780e2474dc4e'),
            }[name]


@contextmanager
def hold(engine, write, release_on=None):
    # Start the timer only when the contender reaches the conflicting statement.
    timer = None
    with engine.connect() as writer:
        writer.exec_driver_sql(write)

        def release(conn, cursor, sql, params, context, many):
            nonlocal timer
            if timer is None and sql.startswith('LOCK TABLE') and release_on in sql:
                timer = Timer(.1, writer.rollback)
                timer.start()

        if release_on:
            event.listen(engine, 'before_cursor_execute', release)
        try:
            yield
        finally:
            if release_on:
                event.remove(engine, 'before_cursor_execute', release)
                assert timer is not None
                timer.join()


@postgres
def test_dispatch_wait_and_refusal(configured, monkeypatch):
    engine, _ = configured
    adapter, plug = _inert_commands(monkeypatch)
    write = 'LOCK TABLE power_target_operations IN SHARE UPDATE EXCLUSIVE MODE'
    with hold(engine, write):
        start = monotonic()
        refused = dispatch.dispatch_job(59, 53)
        assert monotonic() - start < 1.5
        assert refused == (False, SEND_BUSY)
        with engine.connect() as conn:
            assert conn.scalar(text('SELECT status FROM jobs WHERE id=53')) == 'scheduled'
        adapter.assert_not_called()
        plug.assert_not_called()
    with hold(engine, write, JOURNAL):
        assert dispatch.dispatch_job(59, 53) == (True, 'Print started')
    adapter.assert_called_once()


@contextmanager
def generous_wait(engine, monkeypatch):
    """Simultaneous requests must take turns. A slow test machine must not decide that, so the wait is long
    here; its real limit is proven by the wait and refusal tests."""
    from core.bounded_table_lock import lock_tables
    monkeypatch.setitem(lock_tables.__kwdefaults__, 'total_ms', 20_000)

    def longer(connection, record, proxy):
        with connection.cursor() as cursor:
            cursor.execute("SET deadlock_timeout = '60s'")
        connection.commit()

    event.listen(engine, 'checkout', longer)
    try:
        yield
    finally:
        event.remove(engine, 'checkout', longer)
        engine.dispose()


def pairs(function, ids, rounds):
    barrier = Barrier(2, timeout=10)

    def together(pid):
        barrier.wait()
        return function(pid)

    with ThreadPoolExecutor(2) as pool:
        return [result for _ in range(rounds) for result in pool.map(together, ids)]


@postgres
def test_simultaneous_journal_checks(configured, monkeypatch):
    from core.dispatch_target_guard import target_blocker
    engine, key = configured
    with generous_wait(engine, monkeypatch):
        assert pairs(lambda pid: target_blocker(engine, pid, key), (59, 59), 30) == [None] * 60


@postgres
def test_simultaneous_plugs(configured, monkeypatch):
    engine, _ = configured
    _, plug = _inert_commands(monkeypatch)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO printers(id,name,is_active,org_id,api_type,api_host,plug_type,plug_host) "
                          "VALUES(60,'Second',TRUE,1,'moonraker','192.0.2.60','tasmota','192.0.2.14')"))
    with generous_wait(engine, monkeypatch), _client(engine) as client:
        results = pairs(lambda pid: client.post(f'/printers/{pid}/plug/on').status_code, (59, 60), 12)
    assert results == [200] * 24
    assert plug.call_count == 24


@postgres
def test_plug_wait_and_refusal(configured, monkeypatch):
    from secrets import token_urlsafe
    from core.auth import hash_password
    engine, _ = configured
    _, plug = _inert_commands(monkeypatch)
    token = 'odin_' + token_urlsafe(32)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO api_tokens(user_id,name,token_hash,token_prefix,scopes) "
                          "VALUES(3,'caller',:digest,:prefix,'[\"write:printers\"]'),"
                          "(3,'other','unused','unused','[\"read\"]')"),
                     dict(digest=hash_password(token), prefix=token[:10]))
    writes = {
        'printers': 'UPDATE printers SET last_seen=CURRENT_TIMESTAMP WHERE id=9',
        'users': 'UPDATE users SET is_active=TRUE WHERE id=5',
        'token_blacklist': "INSERT INTO token_blacklist(jti,expires_at) VALUES('other','2099-01-01')",
        JOURNAL: 'LOCK TABLE power_target_operations IN SHARE UPDATE EXCLUSIVE MODE',
        'api_tokens': "UPDATE api_tokens SET last_used_at=CURRENT_TIMESTAMP WHERE name='other'",
    }
    with _client(engine) as client:
        for table, write in writes.items():
            if table == 'api_tokens':
                del client.headers['authorization']
                client.headers['X-API-Key'] = token
            plug.reset_mock()
            with hold(engine, write):
                _refused_power(client, 59, 'on', PLUG_BUSY)
                plug.assert_not_called()
                with engine.connect() as conn:
                    assert not conn.scalar(text("SELECT count(*) FROM power_target_operations WHERE state<>'complete'"))
            with hold(engine, write, table):
                assert client.post(ON).status_code == 200, table
                plug.assert_called_once()


@postgres
@pytest.mark.parametrize('sent', [False, True])
def test_refusal_either_side_of_send(configured, monkeypatch, sent):
    from tests.test_contracts.test_power_operation_stuck_states import UNCONFIRMED, POWER_REFUSAL
    engine, _ = configured
    adapter, plug = _inert_commands(monkeypatch)
    with _client(engine) as client, engine.connect() as holder:
        with monkeypatch.context() as patch:
            if sent:
                def after_send(*args, **kwargs):
                    holder.exec_driver_sql('LOCK TABLE power_target_operations IN SHARE UPDATE EXCLUSIVE MODE')
                    return plug.return_value
                patch.setattr(plug, 'side_effect', after_send)
            else:
                confirm = power_fence._confirm

                def before_send(engine, owner, facts, state, revision):
                    ok = confirm(engine, owner, facts, state, revision)
                    if ok and state == 'command_started':
                        holder.exec_driver_sql('UPDATE users SET is_active=TRUE WHERE id=5')
                    return ok
                patch.setattr(power_fence, '_confirm', before_send)
            response = client.post(ON)
            assert response.status_code == 409
            assert plug.call_count == int(sent)
        holder.rollback()
        blockers = client.get('/printers/59/plug/blockers')
        assert blockers.status_code == 200
        if sent:
            assert response.json()['detail'] == POWER_REFUSAL
            assert len(blockers.json()) == 1
            _refused_power(client, 59, 'on')
            assert dispatch.dispatch_job(59, 53) == (False, UNCONFIRMED)
            adapter.assert_not_called()
            plug.assert_called_once()
        else:
            assert response.json()['detail'] == PLUG_BUSY
            assert blockers.json() == []
            with engine.connect() as conn:
                row = conn.execute(text('SELECT state,outcome FROM power_target_operations')).one()
                assert tuple(row) == ('complete', 'not_sent')
            assert client.post(ON).status_code == 200
            assert dispatch.dispatch_job(59, 53) == (True, 'Print started')


@both
def test_busy_replay(configured, monkeypatch):
    from core import power_target_operations as power
    engine, _ = configured
    adapter, plug = _inert_commands(monkeypatch)
    monkeypatch.setenv('AUTO_DISPATCH', 'true')
    history = power._history

    def invalid(conn):
        raise power.PowerStorageError('Invalid journal')

    with monkeypatch.context() as patch:
        patch.setattr(power, '_history', invalid)
        assert dispatch.attempt_dispatch(59) is None
        assert marker(engine) is None

    def busy(conn):
        if engine.dialect.name == 'sqlite':
            conn.exec_driver_sql('PRAGMA busy_timeout=20')
            write = 'BEGIN IMMEDIATE'
        else:
            write = 'LOCK TABLE power_target_operations IN SHARE UPDATE EXCLUSIVE MODE'
        with hold(engine, write):
            history(conn)

    with monkeypatch.context() as patch:
        patch.setattr(power, '_history', busy)
        quiet_dispatch.save_marker(59, after_plate_clear=True, waking_job=53, waking_plug='example')
        waking = marker(engine)
        assert dispatch.attempt_dispatch(59) is False
        assert marker(engine) == waking
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM system_config WHERE key=:key"), {'key': quiet_dispatch.deferred_key(59)})
            conn.execute(text("UPDATE printers SET wait_for_plate_clear=TRUE WHERE id=59"))
        assert dispatch.attempt_dispatch(59, after_plate_clear=True, idle_start=True) is False
        assert marker(engine) is None
        assert dispatch.attempt_dispatch(59, after_plate_clear=True) is False
        saved = marker(engine)
        assert saved['after_plate_clear'] is True
        assert saved and saved['job_id'] is None
        quiet_dispatch.retry_quiet_dispatches()
        assert marker(engine) == saved
        adapter.assert_not_called()
        plug.assert_not_called()
    with engine.begin() as conn:
        conn.execute(text("UPDATE printers SET last_seen=CURRENT_TIMESTAMP WHERE id=59"))
    quiet_dispatch.retry_quiet_dispatches()
    adapter.assert_called_once()
    assert marker(engine) is None
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM jobs WHERE printer_id=59 AND status='printing'")) == 1


@postgres
def test_backup_busy_and_validation_alert(configured, monkeypatch, tmp_path):
    from sqlalchemy.orm import sessionmaker
    from core import db
    from modules.system import postgres_backup_service as service, routes_backup as routes
    from modules.notifications import alert_dispatcher
    engine, _ = configured
    with engine.begin() as conn:
        conn.execute(text('UPDATE users SET group_id=NULL WHERE id=3'))
    monkeypatch.setattr(db, 'SessionLocal', sessionmaker(engine))
    monkeypatch.setattr(alert_dispatcher, 'deliver_staged_alert', lambda *args: None)
    monkeypatch.setenv('ODIN_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(routes.settings, 'database_url', 'postgresql://fixture@localhost/fixture')
    monkeypatch.setattr(routes, '_postgres_maintenance_config', lambda: ('unused', None, 'unused'))
    monkeypatch.setattr(service, 'create_database_engine', lambda *a, **kw: engine)
    monkeypatch.setattr(service, '_run_pg_tool', lambda *args: pytest.fail('unexpected dump'))
    monkeypatch.setattr(routes, 'log_backup_refusal', lambda exc: None)
    alerts = text("SELECT count(*) FROM alerts WHERE title='Database backup failed'")
    with _client(engine) as client:
        client.app.include_router(routes.router, prefix='/api')
        with hold(engine, 'LOCK TABLE power_target_operations IN SHARE UPDATE EXCLUSIVE MODE'):
            response = client.post('/api/backups')
            assert response.status_code == 503, response.text
            assert int(response.headers['retry-after']) > 0
        with engine.begin() as conn:
            assert conn.scalar(alerts) == 0
            conn.exec_driver_sql('CREATE VIEW extra_view AS SELECT 1 AS extra')
        assert client.post('/api/backups').status_code == 500
        with engine.connect() as conn:
            assert conn.scalar(alerts) == 1


@both
def test_bounded_lock(configured):
    from core.bounded_table_lock import lock_tables
    engine, _ = configured
    with engine.begin() as conn:
        if engine.dialect.name == 'sqlite':
            with statements(engine) as sql:
                lock_tables(conn, (JOURNAL,), MODE)
            assert sql == []
            return
        for tables, mode in [((JOURNAL, 'jobs'), MODE), ((JOURNAL,), 'ACCESS EXCLUSIVE')]:
            with pytest.raises(ValueError):
                lock_tables(conn, tables, mode)
        conn.exec_driver_sql("SET LOCAL deadlock_timeout='200ms'")
        for previous in ('0', '2s'):
            conn.exec_driver_sql(f"SET LOCAL lock_timeout='{previous}'")
            applied = []

            def at_lock(conn, cursor, sql, params, context, many):
                if sql.startswith('LOCK TABLE'):
                    applied.append(conn.exec_driver_sql(
                        "SELECT setting FROM pg_settings WHERE name='lock_timeout'").scalar_one())

            event.listen(conn, 'before_cursor_execute', at_lock)
            try:
                with statements(engine) as sql:
                    lock_tables(conn, (JOURNAL, 'printers'), MODE)
            finally:
                event.remove(conn, 'before_cursor_execute', at_lock)
            assert applied == ['100', '100']
            assert conn.exec_driver_sql('SHOW lock_timeout').scalar_one() == previous
            locks = [s.replace('public.', '') for s in sql if s.startswith('LOCK TABLE')]
            assert locks == [f'LOCK TABLE {table} IN {MODE} MODE' for table in (JOURNAL, 'printers')]
        # One table may use what is left of the half second when deadlock_timeout allows it.
        conn.exec_driver_sql("SET LOCAL deadlock_timeout='1s'")
        applied = []
        event.listen(conn, 'before_cursor_execute', at_lock)
        try:
            lock_tables(conn, (JOURNAL,), MODE)
        finally:
            event.remove(conn, 'before_cursor_execute', at_lock)
        assert 250 < int(applied[0]) <= 500


@postgres
def test_staging_validation_scope_and_startup(configured):
    from core.power_target_operations import _AdmissionHistory, _check_history, _history
    engine, _ = configured
    admission = _AdmissionHistory()
    with engine.connect() as conn:
        for _ in range(2):
            with statements(engine) as sql, conn.begin():
                _check_history(conn, admission)
                _check_history(conn, admission)
            locks = [s for s in sql if s.startswith('LOCK TABLE') and JOURNAL in s]
            assert len(locks) == 2
            assert 'NOWAIT' not in locks[0] and 'NOWAIT' in locks[1]
        with statements(engine) as sql, conn.begin():
            _history(conn, startup=True)
        locks = [s for s in sql if s.startswith('LOCK TABLE') and JOURNAL in s]
        assert len(locks) == 1 and 'NOWAIT' in locks[0]


@postgres
def test_lock_cycle(configured):
    from core.bounded_table_lock import lock_tables
    engine, _ = configured
    waiting = Event()

    def admission():
        with engine.begin() as conn:
            def before(conn, cursor, sql, params, context, many):
                if sql.startswith('LOCK TABLE') and 'printers' in sql:
                    waiting.set()
            event.listen(conn, 'before_cursor_execute', before)
            start = monotonic()
            try:
                lock_tables(conn, (JOURNAL, 'printers'), MODE)
            except OperationalError as exc:
                return exc.orig.sqlstate, monotonic() - start

    with ThreadPoolExecutor(1) as pool, engine.begin() as writer:
        writer.exec_driver_sql("SET LOCAL lock_timeout='1500ms'")
        writer.exec_driver_sql("UPDATE printers SET last_seen=CURRENT_TIMESTAMP WHERE id=9")
        attempt = pool.submit(admission)
        assert waiting.wait(5)
        writer.exec_driver_sql("UPDATE power_target_operations SET revision=revision WHERE FALSE")
        state, elapsed = attempt.result(timeout=2)
        assert state == '55P03'
        assert .2 <= elapsed < 1   # before deadlock_timeout (1 s)


def test_busy_error_codes():
    from types import SimpleNamespace
    import sqlite3
    from core.bounded_table_lock import lock_refused

    for state in ('55P03', '40P01'):
        assert lock_refused(OperationalError(None, None, SimpleNamespace(sqlstate=state)))
    for code in (sqlite3.SQLITE_BUSY_SNAPSHOT, sqlite3.SQLITE_LOCKED_SHAREDCACHE):
        assert lock_refused(SimpleNamespace(sqlite_errorcode=code))
    assert not lock_refused(SimpleNamespace(sqlstate='40001'))
    assert not lock_refused(RuntimeError('database is locked'))
