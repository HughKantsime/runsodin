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
from modules.printers.monitors import octoprint_monitor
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
    assert sum('OctoPrint' in m for m in messages) == int(restarting)
    assert sum('Could not read' in m for m in messages) == int(case.endswith('error'))
    assert all('.invalid' not in m and 'private detail' not in m for m in messages)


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
