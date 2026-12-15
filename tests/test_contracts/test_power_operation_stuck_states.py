"""B235. Exercise the 027 journal through the fence, never by seeding its rows."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from threading import Barrier
from datetime import datetime, timedelta
from functools import partial
import multiprocessing
import os
import signal
import socket
import time
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from tests.test_contracts.dispatch_test_support import configure_dispatch
from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers
from tests.test_contracts.test_dispatch_recovery_actions import ATTEST
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_session


PLUG = '192.0.2.13'
ON_REPLY = b'HTTP/1.1 200 OK\r\nContent-Length: 14\r\n\r\n{"POWER":"ON"}'
POWER_REFUSAL = 'Power command was refused or its outcome is uncertain; reconcile before retrying.'
UNCONFIRMED = ("The outcome of an earlier smart plug command is unknown. "
               "Print starts and manual plug control for this printer are paused until this is resolved.")
PLUG_ONLY = ("The outcome of an earlier smart plug command is unknown. "
             "Manual control of this plug is paused until this is resolved.")


def _client(engine):
    from core.app_errors import register_error_handlers
    from core.db import get_db
    from modules.jobs.routes import dispatch_status, jobs_lifecycle
    from modules.printers import routes_crud, routes_dispatch_recovery, routes_smart_plug

    def database():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_db] = database
    for module in (routes_smart_plug, routes_dispatch_recovery, routes_crud, jobs_lifecycle, dispatch_status):
        app.include_router(module.router)
    return TestClient(app, headers=interactive_headers())


def _child_engine(url):
    from core import db, db_compat
    from modules.printers import smart_plug
    engine = db.engine = smart_plug.engine = create_engine(url)
    db_compat.IS_SQLITE = engine.dialect.name == 'sqlite'
    db_compat.IS_POSTGRES = not db_compat.IS_SQLITE
    if db_compat.IS_SQLITE:
        event.listen(engine, 'connect', lambda raw, _: raw.execute('PRAGMA foreign_keys=ON'))
    return engine


def _worker(channel, sender, config, deadline):
    # Only substitute the connection. The real spawned HTTP worker writes the
    # request and reads the reply through urllib, without opening a TCP socket.
    from http.client import HTTPConnection
    from modules.printers.plug_power_acquisition import _http_power_worker
    HTTPConnection.connect = lambda connection: setattr(connection, 'sock', channel)
    _http_power_worker(sender, config, deadline)


def _owner(url, fault, channel):
    from core.schema.bootstrap import configure_orm
    from modules.printers import plug_power_acquisition as workers, power_fence
    engine = _child_engine(url)
    configure_orm()
    workers._http_power_worker = partial(_worker, channel)
    confirm = power_fence._confirm
    transition = power_fence._stage_transition

    def crash():
        os.kill(os.getpid(), signal.SIGKILL)
        # The request thread must not advance the journal while the OS
        # delivers the signal to the process.
        signal.pause()

    def after_commit(engine, owner, facts, state, revision):
        confirmed = confirm(engine, owner, facts, state, revision)
        if confirmed and state == 'preparing':
            if fault == 'after_stage':
                crash()
            if fault == 'drift':
                with engine.begin() as conn:
                    conn.execute(text('UPDATE printers SET plug_cooldown_minutes=17 WHERE id=59'))
        return confirmed

    def before_transition(conn, owner, revision, state, target, **kwargs):
        if (fault, target) in (('after_reply', 'release_pending'), ('after_release', 'complete')):
            crash()
        return transition(conn, owner, revision, state, target, **kwargs)

    power_fence._confirm = after_commit
    power_fence._stage_transition = before_transition
    with _client(engine) as client:
        _refused_power(client, 59, 'on', POWER_REFUSAL)
    engine.dispose()


def _read_on(device):
    request = b''
    while b'\r\n\r\n' not in request:
        chunk = device.recv(4096)
        assert chunk
        request += chunk
    assert request.startswith(b'GET /cm?cmnd=Power%20ON HTTP/1.1\r\n')
    assert f'Host: {PLUG}\r\n'.encode() in request
    assert request.count(b'\r\n\r\n') == 1


def _reproduce(engine, fault):
    context = multiprocessing.get_context('spawn')
    device, channel = socket.socketpair()
    with device, channel:
        device.settimeout(35)
        process = context.Process(target=_owner, args=(engine.url, fault, channel))
        process.start()
        channel.close()
        try:
            if fault not in ('after_stage', 'drift'):
                _read_on(device)
                if fault != 'lost_reply':
                    device.sendall(ON_REPLY)
                device.shutdown(socket.SHUT_WR)
            process.join(40)
            assert process.exitcode == (-signal.SIGKILL if fault.startswith('after_') else 0)
            assert device.recv(1) == b''  # No retries, or no request at all.
        finally:
            if process.is_alive():
                process.kill()
                process.join()


def _journal(engine):
    with engine.connect() as conn:
        return conn.execute(text('SELECT * FROM power_target_operations')).mappings().one()


def _restart(url):
    from core.schema import bootstrap_database
    from core.dispatch_claims import retire_observed_terminal
    from core.dispatch_target_guard import unresolved_target
    from modules.printers import dispatch_background, quiet_dispatch
    engine = _child_engine(url)
    before = _journal(engine)
    with _advance_database(engine, 36):
        bootstrap_database(engine)
        dispatch_background.startup()
    quiet_dispatch.retry_quiet_dispatches()
    assert retire_observed_terminal(engine, printer_id=59) == 'retained'
    blocked = before['state'] in ('command_started', 'cleanup_uncertain')
    assert (_journal(engine)['state'] != 'complete') == blocked
    assert unresolved_target(engine, 59, before['target_key']) == blocked
    engine.dispose()


@contextmanager
def _week_later(engine):
    # Advance the clocks used by admission without rewriting immutable timestamps.
    wall, monotonic = time.time, time.monotonic
    week = timedelta(days=7)

    def advance(conn, cursor, sql, params, context, many):
        if sql.lstrip().upper().startswith('SELECT'):
            if conn.dialect.name == 'sqlite':
                sql = sql.replace(",'now')", ",'now','+7 days')")
            else:
                sql = sql.replace('pg_catalog.clock_timestamp()', 'clock_timestamp()')
                sql = sql.replace('clock_timestamp()', "(clock_timestamp() + interval '7 days')")
        return sql, params

    clock = ("SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')" if engine.dialect.name == 'sqlite'
             else 'SELECT clock_timestamp()')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(time, 'time', lambda: wall() + week.total_seconds())
        patch.setattr(time, 'monotonic', lambda: monotonic() + week.total_seconds())
        event.listen(engine, 'before_cursor_execute', advance, retval=True)
        try:
            with engine.connect() as conn:
                now = datetime.fromisoformat(str(conn.exec_driver_sql(clock).scalar_one()))
            assert abs(now.timestamp() - time.time()) < 5
            assert now - datetime.fromisoformat(str(_journal(engine)['changed_at'])) >= week
            yield
        finally:
            event.remove(engine, 'before_cursor_execute', advance)


def _refused_power(client, printer, action, detail=UNCONFIRMED):
    response = client.post(f'/printers/{printer}/plug/{action}')
    assert response.status_code == 409, response.text
    assert response.json()['detail'] == detail


def _refused_dispatch(client, job=53, query=''):
    response = client.post(f'/jobs/{job}/dispatch{query}')
    assert response.status_code == 400, response.text
    assert response.json()['detail'] == UNCONFIRMED
    # The Jobs screen checks this before showing the original 400 detail.
    status = client.get(f'/jobs/{job}/dispatch-status')
    assert status.status_code == 200
    assert status.json() == dict(job_id=job, phase='unconfirmed', retry_blocked=True, observation=None)


def _recovery(client, engine):
    path = '/printers/59/dispatch-recovery'
    with engine.connect() as conn:
        audits = conn.scalar(text('SELECT count(*) FROM audit_logs'))
        assert conn.scalar(text('SELECT count(*) FROM printer_dispatch_claims WHERE printer_id=59')) == 0
    response = client.get(path)
    assert response.status_code == 200
    evidence = response.json()
    assert evidence['state'] == 'investigation_required'
    assert evidence['blockers'] == ['evidence_authority_unavailable']
    assert evidence['actions'] == dict(hold=False, reconcile_retain=False, release=False)
    assert not evidence['release_available'] and evidence['restart_question'] is None
    assert 'attempt_handle' not in evidence and 'snapshot_handle' not in evidence
    # With no claim, even well-formed stale expectations cannot start a decision.
    handles = dict(attempt_handle='dr1.' + 'a' * 64, snapshot_handle='ds1.' + 'b' * 64)
    for action, body in (
        ('hold', dict(reason_category='investigation')),
        ('reconcile-retain', dict(reason_category='investigation', education_action='none')),
        ('release', dict(reason_category='verified_no_pending_dispatch', attestation=ATTEST)),
    ):
        response = client.post(path + '/' + action, json=handles | body)
        assert response.status_code == 409, response.text
        assert response.json()['detail']['code'] == 'attempt_changed'
    assert client.post(path + '/restart-question', json=dict(question_id='a' * 32, answer='same')).status_code == 409
    assert client.post(path + '/resolve', json={}).status_code == 404
    with engine.connect() as conn:
        assert conn.scalar(text('SELECT count(*) FROM audit_logs')) == audits
        assert conn.scalar(text('SELECT count(*) FROM dispatch_recovery_history')) == 0


@pytest.fixture
def configured(native_engine, tmp_path, monkeypatch):
    from core import auth, db_compat
    from modules.printers.services import configured_identity

    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    monkeypatch.setattr(db_compat, 'IS_POSTGRES', native_engine.dialect.name == 'postgresql')
    with review_session(native_engine) as db:
        engine, _ = configure_dispatch(db, tmp_path, monkeypatch)
    monkeypatch.setenv('JWT_SECRET_KEY', auth.SECRET_KEY)  # Same synthetic identity across spawns.
    with engine.begin() as conn:
        conn.execute(text("UPDATE printers SET plug_type='tasmota',plug_host=:host,plug_auto_on=TRUE,"
                          "plug_cooldown_minutes=5 WHERE id=59"), dict(host=PLUG))
        target = configured_identity(59, conn).target_key
    return engine, target


def _start_again(engine):
    restart = multiprocessing.get_context('spawn').Process(target=_restart, args=(engine.url,))
    restart.start()
    restart.join(90)
    if restart.is_alive():
        restart.kill()
        restart.join()
    assert restart.exitcode == 0


@pytest.mark.parametrize('fault,state,revision,outcome', [
    ('lost_reply', 'cleanup_uncertain', 2, None),
    ('after_reply', 'command_started', 1, None),
])
def test_retained_power_operation(configured, monkeypatch, fault, state, revision, outcome):
    from core.dispatch_target_guard import unresolved_target
    from modules.printers import dispatch, plug_power_acquisition as workers, power_fence
    from modules.printers.services import configured_identity
    engine, target = configured
    _reproduce(engine, fault)
    before = _journal(engine)
    assert (before['printer_id'], before['target_key'], before['purpose']) == (59, target, 'manual_on')
    assert (before['state'], before['revision'], before['outcome']) == (state, revision, outcome)
    assert before['cleanup_reason'] == ('command_uncertain' if state == 'cleanup_uncertain' else None)
    assert before['command_started_at'] is not None
    _start_again(engine)
    assert _journal(engine) == before

    adapter = Mock(return_value=(True, 'Synthetic accepted'))
    monkeypatch.setattr(dispatch, '_dispatch_moonraker', adapter)
    device, channel = socket.socketpair()
    with device, channel, _week_later(engine), _client(engine) as client:
        device.settimeout(5)
        channel.settimeout(5)
        monkeypatch.setattr(workers, '_http_power_worker', partial(_worker, channel))
        power = Mock(wraps=workers.bounded_power_on)
        monkeypatch.setattr(workers, 'bounded_power_on', power)
        assert unresolved_target(engine, 59, target)
        assert _journal(engine) == before
        _refused_power(client, 59, 'on')
        _refused_power(client, 59, 'off')
        _refused_dispatch(client)
        _refused_dispatch(client, query='?wait=true')
        _recovery(client, engine)
        assert _journal(engine) == before

        path = '/printers/59/plug'
        assert client.put(path, json={'host': '192.0.2.14'}).status_code == 200
        assert client.get(path).json()['host'] == '192.0.2.14'
        _refused_power(client, 59, 'on')
        _refused_dispatch(client)
        assert client.delete(path).status_code == 200
        assert not client.get(path).json()['configured']
        _refused_dispatch(client)
        assert _journal(engine) == before
        assert client.delete('/printers/59').status_code == 204
        assert client.get(path).status_code == 404
        assert _journal(engine) == before

        # The old mapping is gone, so duplicate live configurations cannot mask
        # the difference between target exclusion and destination uniqueness.
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO printers(id,name,is_active,org_id,api_type,api_host) "
                              "VALUES(60,'Replacement',TRUE,1,'moonraker','127.0.0.1')"))
            conn.execute(text('UPDATE jobs SET printer_id=60 WHERE id=54'))
            assert configured_identity(60, conn).target_key == target
        assert client.put('/printers/60/plug', json=dict(type='tasmota', host='192.0.2.14')).status_code == 200
        _refused_power(client, 60, 'on')
        _refused_dispatch(client, 54)
        with engine.begin() as conn:
            conn.execute(text("UPDATE printers SET api_host='192.0.2.60' WHERE id=60"))
            other = configured_identity(60, conn).target_key
        assert not unresolved_target(engine, 60, other)
        assert client.put('/printers/60/plug', json=dict(host=PLUG, auto_on=True)).status_code == 200
        assert power_fence._destination(client.get('/printers/60/plug').json()) == before['destination_key']
        stage = Mock(wraps=power_fence._stage_operation)
        monkeypatch.setattr(power_fence, '_stage_operation', stage)
        _refused_power(client, 60, 'on', PLUG_ONLY)
        _refused_power(client, 60, 'off', PLUG_ONLY)
        stage.assert_not_called()  # Destination is checked before inserting.
        power.assert_not_called()
        adapter.assert_not_called()

        # Dispatch uses a separate automatic ON path that does not stage a 027 row.
        device.sendall(ON_REPLY)
        response = client.post('/jobs/54/dispatch?wait=true')
        assert response.status_code == 200, response.text
        _read_on(device)
        power.assert_called_once()
        adapter.assert_called_once()
        assert adapter.call_args.args[0] == 54
        assert _journal(engine) == before


@contextmanager
def _advance_database(engine, seconds):
    # Advance only journal reads of the database clock, not request deadlines,
    # credentials, subprocess timeouts or the stored immutable timestamps.
    def advance(conn, cursor, sql, params, context, many):
        if sql == "SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')":
            sql = sql[:-1] + f",'{seconds:+d} seconds')"
        elif sql == 'SELECT pg_catalog.clock_timestamp()':
            sql += f" + interval '{seconds} seconds'"
        return sql, params

    event.listen(engine, 'before_cursor_execute', advance, retval=True)
    try:
        yield
    finally:
        event.remove(engine, 'before_cursor_execute', advance)


def _audit(engine, phase):
    with engine.connect() as conn:
        row = conn.execute(text("SELECT entity_id,actor_user_id,actor_auth_kind,details FROM audit_logs "
                                "WHERE action='power_operation_closed'")).one()
    assert tuple(row[:3]) == (59, None, None)
    details = json.loads(row.details) if isinstance(row.details, str) else row.details
    assert details['actor'] == 'system' and details['from_state'] == phase and details['reason']


def _inert_commands(monkeypatch):
    from modules.printers import dispatch, plug_power_acquisition as workers
    adapter = Mock(return_value=(True, 'Synthetic accepted'))
    monkeypatch.setattr(dispatch, '_dispatch_moonraker', adapter)
    power = Mock(return_value=workers.PowerAttempt('accepted', True, True, True, True, False))
    monkeypatch.setattr(workers, 'bounded_power_on', power)
    return adapter, power


@pytest.mark.parametrize('fault,phase,outcome', [
    ('after_stage', 'preparing', 'not_sent'),
    ('after_release', 'release_pending', 'on_observed'),
    ('drift', 'preparing', 'not_sent'),
])
def test_restart_and_new_commands(configured, monkeypatch, fault, phase, outcome):
    engine, target = configured
    _reproduce(engine, fault)
    before = _journal(engine)
    assert before['target_key'] == target
    if fault == 'drift':
        assert before['state'] == 'complete' and before['outcome'] == 'not_sent'
        with engine.connect() as conn:
            assert conn.scalar(text('SELECT plug_cooldown_minutes FROM printers WHERE id=59')) == 17
        _audit(engine, phase)
    else:
        assert before['state'] == phase
    _start_again(engine)
    row = _journal(engine)
    assert (row['state'], row['outcome'], row['cleanup_reason']) == ('complete', outcome, None)
    assert (row['command_started_at'] is None) == (outcome == 'not_sent')
    _audit(engine, phase)
    adapter, power = _inert_commands(monkeypatch)
    with _client(engine) as client:
        response = client.post('/printers/59/plug/on')
        assert response.status_code == 200 and response.json()['power_state'] is True, response.text
        response = client.post('/jobs/53/dispatch?wait=true')
        assert response.status_code == 200, response.text
    assert power.call_count == 2
    adapter.assert_called_once()


@pytest.mark.parametrize('path', ['dispatch', 'plug', 'destination'])
def test_lazy_close_without_restart(configured, monkeypatch, path):
    engine, _ = configured
    _reproduce(engine, 'after_stage')
    adapter, power = _inert_commands(monkeypatch)
    with _advance_database(engine, 36), _client(engine) as client:
        if path == 'dispatch':
            response = client.post('/jobs/53/dispatch?wait=true')
            adapter.assert_called_once()
        elif path == 'plug':
            response = client.post('/printers/59/plug/on')
        else:
            with engine.begin() as conn:
                conn.execute(text("UPDATE printers SET plug_type=NULL WHERE id=59"))
                conn.execute(text("INSERT INTO printers(id,name,is_active,org_id,api_type,api_host,plug_type,plug_host) "
                                  "VALUES(60,'Replacement',TRUE,1,'moonraker','192.0.2.60','tasmota',:host)"),
                             {'host': PLUG})
            response = client.post('/printers/60/plug/on')
        assert response.status_code == 200, response.text
    power.assert_called_once()
    _audit(engine, 'preparing')


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
def test_busy_power_history_refuses_dispatch_and_manual_plug(configured, monkeypatch, caplog):
    from core import power_target_operations as power
    from sqlalchemy.exc import OperationalError
    engine, _ = configured
    _reproduce(engine, 'after_stage')
    before = _journal(engine)
    adapter, plug = _inert_commands(monkeypatch)
    history = power._history
    failures = []

    def busy_history(conn):
        # Dispatch takes a separate write lock to retire old claims first.
        # Contend only when the guard tries to lock the power journal.
        conn.exec_driver_sql('PRAGMA busy_timeout=50')
        with engine.connect() as writer:
            writer.exec_driver_sql('BEGIN IMMEDIATE')
            try:
                history(conn)
            except OperationalError as exc:
                failures.append(exc.orig.sqlite_errorname)
                raise

    monkeypatch.setattr(power, '_history', busy_history)
    with _advance_database(engine, 36), _client(engine) as client:
        response = client.post('/jobs/53/dispatch?wait=true')
        assert response.status_code == 400, response.text
        assert response.json()['detail'] == (
            'An unresolved dispatch claim or sender blocks dispatch; reconcile before retrying')
        _refused_power(client, 59, 'on', POWER_REFUSAL)
    assert failures == ['SQLITE_BUSY', 'SQLITE_BUSY']
    assert caplog.messages.count('Smart plug history could not be checked.') == 2
    assert 'database is locked' not in caplog.text
    assert _journal(engine) == before
    adapter.assert_not_called()
    plug.assert_not_called()


def test_live_owner_loses_cas_and_replay_is_refused(configured, monkeypatch):
    from core.power_target_operations import settle
    from modules.printers import plug_power_acquisition as workers, power_fence
    engine, _ = configured
    confirm = power_fence._confirm
    transitions = Mock(wraps=power_fence._stage_transition)
    results = []

    def pause(bound, owner, facts, state, revision):
        confirmed = confirm(bound, owner, facts, state, revision)
        if state == 'preparing':
            results.append(settle(bound))
            with _advance_database(bound, 36):
                results.append(settle(bound))
        return confirmed

    monkeypatch.setattr(power_fence, '_confirm', pause)
    monkeypatch.setattr(power_fence, '_stage_transition', transitions)
    headers = {'X-Power-Request-Nonce': 'b' * 32}
    device, channel = socket.socketpair()
    with device, channel, _client(engine) as client:
        monkeypatch.setattr(workers, '_http_power_worker', partial(_worker, channel))
        device.settimeout(5)
        device.sendall(ON_REPLY)
        for _ in range(2):
            assert client.post('/printers/59/plug/on', headers=headers).status_code == 409
        assert results == [0, 1]
        assert [call.args[4] for call in transitions.call_args_list] == ['command_started']
        assert _journal(engine)['outcome'] == 'not_sent'
        device.setblocking(False)
        with pytest.raises(BlockingIOError):
            device.recv(1)
        # Prove this same socket receives the next, independently authorized command.
        monkeypatch.setattr(power_fence, '_confirm', confirm)
        assert client.post('/printers/59/plug/on').status_code == 200
        channel.close()
        device.settimeout(5)
        _read_on(device)
        assert device.recv(1) == b''
    _audit(engine, 'preparing')


def test_two_workers_close_only_once(configured):
    from core.power_target_operations import settle
    engine, _ = configured
    _reproduce(engine, 'after_release')
    barrier = Barrier(2)

    def run():
        barrier.wait(timeout=10)
        return settle(engine)

    with _advance_database(engine, 36), ThreadPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(run) for _ in range(2)]
        assert sorted(worker.result() for worker in workers) == [0, 1]
    assert _journal(engine)['outcome'] == 'on_observed'
    _audit(engine, 'release_pending')
