"""Exercise the supervised monitor loop without opening a printer connection."""
import ast
import logging
import sqlite3
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from core import license_lock, license_monitor, monitor_bootstrap
from modules.printers.monitors import moonraker_monitor, octoprint_monitor
from tests.test_contracts.test_bambu_slot_count_and_bed import (
    both_databases, pg_review_db, pg_server, review_db, sqlite_review_db,
)
from tests.test_contracts.test_supervised_orm import main_statements


@both_databases
@pytest.mark.parametrize('case', [
    'add', 'change', 'deactivate', 'remove', 'dead', 'dead_during_error',
    'read_error', 'first_read_error', 'empty', 'shutdown',
])
def test_follow_printer_list(review_db, monkeypatch, caplog, case):
    engine = review_db.get_bind()
    monkeypatch.setattr(octoprint_monitor, 'engine', engine)
    monkeypatch.setattr(license_lock, 'enabled', lambda: False)
    bootstrap = Mock()
    monkeypatch.setattr(monitor_bootstrap, 'bootstrap_monitor_authority', bootstrap)
    log = logging.getLogger(__name__)
    caplog.set_level(logging.INFO, logger=log.name)
    stop = threading.Event()
    sessions = {}
    reads = 0
    clock = Mock()
    clock.monotonic.return_value = 0
    monkeypatch.setattr(license_monitor, 'time', clock)

    def insert(pid):
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO printers(id,name,api_type,api_host,is_active) "
                              "VALUES (:id,:name,'octoprint',:host,TRUE)"),
                         {'id': pid, 'name': f'Fixture {pid}', 'host': f'printer-{pid}.invalid'})

    restarting = case in ('change', 'deactivate', 'remove', 'dead', 'dead_during_error')
    if case != 'empty':
        insert(41)
    if restarting:
        insert(42)

    def factory(pid, name, host, key):
        bootstrap.assert_called_once_with()
        assert pid not in sessions
        assert host == f'printer-{pid}.invalid'
        thread = sessions[pid] = Mock()
        thread.is_alive.return_value = True
        return thread

    def read():
        nonlocal reads
        reads += 1
        if case == 'first_read_error' and reads == 1:
            raise sqlite3.OperationalError('private detail')
        if (case == 'read_error' and reads in (2, 3)) or (case == 'dead_during_error' and reads == 2):
            raise OperationalError(None, None, sqlite3.OperationalError('private detail'))
        return octoprint_monitor._inventory()

    def wait(seconds):
        assert seconds == 10
        for thread in sessions.values():
            thread.start.assert_called_once_with()
            thread.stop.assert_not_called()
        if reads == 1:
            if case in ('first_read_error', 'empty'):
                assert not sessions
                if case == 'empty':
                    insert(41)
            elif restarting:
                assert set(sessions) == {41, 42}
                insert(43)  # Do not start a new session just before a restart.
                if case.startswith('dead'):
                    # The next poll is eligible to restart, even on a failed read.
                    clock.monotonic.return_value = 60
                    sessions[42].is_alive.return_value = False
                else:
                    change = {
                        'change': "UPDATE printers SET api_host='changed.invalid' WHERE id=42",
                        'deactivate': "UPDATE printers SET is_active=FALSE WHERE id=42",
                        'remove': "DELETE FROM printers WHERE id=42",
                    }[case]
                    with engine.begin() as conn:
                        conn.execute(text(change))
            else:
                assert set(sessions) == {41}
                if case == 'shutdown':
                    stop.set()
                else:
                    with engine.begin() as conn:
                        conn.execute(text("UPDATE printers SET name='Renamed' WHERE id=41"))
                    insert(42)
        elif case == 'read_error' and reads < 4:
            assert set(sessions) == {41}
        else:
            assert not restarting, 'expected a return to supervisord'
            assert set(sessions) == ({41, 42} if case in ('add', 'read_error') else {41})
            stop.set()
        return stop.is_set()

    monkeypatch.setattr(stop, 'wait', wait)
    license_monitor.run_monitor_process(engine, read, factory, 'OctoPrint', stop, log)
    bootstrap.assert_called_once_with()
    assert reads == {'shutdown': 1, 'read_error': 4}.get(case, 2)
    assert stop.is_set() == (not restarting)
    for thread in sessions.values():
        thread.stop.assert_called_once_with()
    messages = [r.message for r in caplog.records if r.name == log.name]
    # An ended session logs two lines: the warning naming the printer, then the reason for the restart.
    assert sum('OctoPrint' in m for m in messages) == int(restarting) + int(case.startswith('dead'))
    assert sum('Could not read' in m for m in messages) == int(case.endswith('error'))
    assert all('.invalid' not in m and 'private detail' not in m for m in messages)


@pytest.mark.parametrize('change', [False, True])
def test_dead_session_restart_limit(monkeypatch, caplog, change):
    now = 100
    clock = Mock()
    clock.monotonic.side_effect = lambda: now
    monkeypatch.setattr(license_monitor, 'time', clock)
    stop = threading.Event()
    inventory = {41: ('a', ()), 42: ('b', ())}
    sessions = {pid: Mock() for pid in (41, 42, 43)}

    def wait(seconds):
        nonlocal now
        assert seconds == 10
        assert now < 160
        for session in sessions.values():
            session.stop.assert_not_called()
        if now == 100:
            sessions[41].is_alive.return_value = False
            inventory[43] = ('c', ())
        else:
            sessions[43].start.assert_called_once_with()
            if change:
                inventory[42] = ('changed', ())
        now += seconds
        return False

    monkeypatch.setattr(stop, 'wait', wait)
    log = logging.getLogger(__name__)
    license_monitor.run_legacy(inventory.copy, sessions.__getitem__, 'Example', stop, log)
    assert now == (120 if change else 160)
    for session in sessions.values():
        session.start.assert_called_once_with()
        session.stop.assert_called_once_with()
    warning, = [r.message for r in caplog.records if r.name == log.name and r.levelno == logging.WARNING]
    assert 'Example' in warning and '41' in warning


def test_ended_session_is_named_even_when_the_list_changes_in_the_same_cycle(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    stop = threading.Event()
    inventory = {41: ('a', ()), 42: ('b', ())}
    sessions = {pid: Mock() for pid in (41, 42)}

    def wait(seconds):
        inventory[41] = ('changed', ())  # 41 is checked first; 42 ended in the same cycle
        sessions[42].is_alive.return_value = False
        return False

    monkeypatch.setattr(stop, 'wait', wait)
    log = logging.getLogger(__name__)
    license_monitor.run_legacy(inventory.copy, sessions.__getitem__, 'Example', stop, log)
    for session in sessions.values():
        session.stop.assert_called_once_with()
    mine = [r for r in caplog.records if r.name == log.name]
    warning, = [r.message for r in mine if r.levelno == logging.WARNING]
    assert 'Example' in warning and '42' in warning
    assert any('printer list changed' in r.message for r in mine if r.levelno == logging.INFO)


def test_restart_after_an_ended_session_says_why(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    now = 100
    clock = Mock()
    clock.monotonic.side_effect = lambda: now
    monkeypatch.setattr(license_monitor, 'time', clock)
    stop = threading.Event()
    sessions = {41: Mock(), 42: Mock()}

    def wait(seconds):
        nonlocal now
        sessions[41].is_alive.return_value = False
        now += 60
        return False

    monkeypatch.setattr(stop, 'wait', wait)
    log = logging.getLogger(__name__)
    license_monitor.run_legacy(lambda: {41: ('a', ()), 42: ('b', ())}, sessions.__getitem__, 'Example', stop, log)
    reasons = [r.message for r in caplog.records if r.name == log.name and r.levelno == logging.INFO]
    assert any('Example' in m and 'ended session' in m for m in reasons), reasons


@pytest.mark.parametrize('stop_during_retry', [False, True])
def test_moonraker_session_retry_and_poll_lifetime(monkeypatch, stop_during_retry):
    monitor = Mock()
    monkeypatch.setattr(moonraker_monitor, 'MoonrakerMonitor', Mock(return_value=monitor))
    retrying, retry, polling, finish = (threading.Event() for _ in range(4))
    clock = Mock()

    def sleep(seconds):
        retrying.set()
        retry.wait(5)

    clock.sleep.side_effect = sleep
    monkeypatch.setattr(moonraker_monitor, 'time', clock)
    poll = threading.Thread(target=finish.wait, daemon=True)
    join = poll.join

    def join_poll():
        polling.set()
        join()

    def connect():
        if monitor.connect.call_count == 1:
            return False
        monitor._thread = poll
        poll.start()
        return True

    monitor.connect.side_effect = connect
    monkeypatch.setattr(poll, 'join', join_poll)
    session = moonraker_monitor._MoonrakerSession(41, 'Fixture', 'printer.invalid', 7125, None)
    session.start()
    try:
        assert retrying.wait(5) and session.is_alive()
        clock.sleep.assert_called_once_with(moonraker_monitor.RECONNECT_INTERVAL)
        monitor.connect.assert_called_once_with()
        if stop_during_retry:
            session.stop()
        retry.set()
        if not stop_during_retry:
            assert polling.wait(5) and poll.is_alive() and session.is_alive()
            finish.set()
        session.join(5)
        assert not session.is_alive()
        assert monitor.connect.call_count == (1 if stop_during_retry else 2)
    finally:
        retry.set()
        finish.set()
        session.join(5)
        if poll.is_alive():
            join(5)


def test_lock_on_uses_monitor_loop(monkeypatch):
    monkeypatch.setattr(license_lock, 'enabled', lambda: True)
    bootstrap, loop = Mock(), Mock()
    monkeypatch.setattr(monitor_bootstrap, 'bootstrap_monitor_authority', bootstrap)
    monkeypatch.setattr(license_monitor, 'monitor_loop', loop)
    args = (object(), dict, Mock(), 'Example', threading.Event(), Mock())
    assert license_monitor.run_monitor_process(*args) is loop.return_value
    bootstrap.assert_called_once_with()
    loop.assert_called_once_with(*args)


@pytest.mark.parametrize('kind', ['moonraker', 'prusalink', 'octoprint', 'ultimaker', 'elegoo', 'raise3d'])
def test_supervised_monitor_wiring(kind):
    path = Path(octoprint_monitor.__file__).with_name(f'{kind}_monitor.py')
    statements = list(main_statements(ast.parse(path.read_text())))
    launch, = [s.value for s in statements if isinstance(s, ast.Expr)
               and isinstance(s.value, ast.Call) and ast.unparse(s.value.func) == 'run_monitor_process']
    factory = '_MoonrakerSession' if kind == 'moonraker' else '_session'
    assert [ast.unparse(arg) for arg in launch.args[:3]] == ['engine', '_inventory', factory]
    assert ast.literal_eval(launch.args[3]).lower() == kind
    assert [ast.unparse(arg) for arg in launch.args[4:]] == ['shutdown', 'log']
    assert [ast.unparse(kw) for kw in launch.keywords] == (['authority_ready=True'] if kind == 'moonraker' else [])
