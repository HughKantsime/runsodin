"""Buffered Bambu inventory through the real monitor on owned SQLite/PostgreSQL databases."""
import asyncio
import json
import socket
import tempfile
import threading
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_attempt_observed_trays import monitor_database  # noqa: F401
from tests.test_contracts.test_spool_rfid_identity import (
    identity_engine, inventory, postgres_server, seed, rows, sync,
)
from tests.test_contracts.test_tray_identity import USER, assign, confirm

from modules.printers import monitor_commands as channel

pytestmark = pytest.mark.parametrize('identity_engine', [
    'sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql),
], indirect=True)

PLAIN = dict(id='0', tray_type='PLA', tray_color='111111FF')
TAGGED = dict(PLAIN, id='1', tag_uid='own-tag')
CHANGED = dict(PLAIN, tray_type='PETG', tray_color='FFFFFFFF')
EMPTY = dict(id='0', tray_type='')


@pytest.fixture
def daemon_ams(inventory, monkeypatch):
    """Like test_daemon_ams_inventory, with a dialect-aware DBAPI connection and movable clock."""
    monkeypatch.setattr("core.inventory_events.publish_changes", lambda changes: None)
    monkeypatch.setattr("core.spool_weight_changes._dispatch", lambda changes: None)
    from core.db_compat import as_utc_datetime
    from modules.printers.monitors import mqtt_printer
    # Shift only the monitor, leaving SQL CURRENT_TIMESTAMP and the API clock together.
    clock = SimpleNamespace(now=as_utc_datetime(rows(inventory, 'SELECT CURRENT_TIMESTAMP')[0][0]).timestamp())
    monkeypatch.setattr(mqtt_printer, 'time', SimpleNamespace(time=lambda: clock.now))
    monkeypatch.setattr(mqtt_printer, 'mqtt_republish', None)
    monkeypatch.setattr(mqtt_printer, 'ws_push', lambda *a, **kw: None)

    def start(pid=1):
        monitor = mqtt_printer.PrinterMonitor(pid, 'Synthetic', '127.0.0.1', 'fixture', '')
        monitor._camera_discovered = True
        monitor._on_state_change = monitor._update_progress = lambda *a, **kw: None

        def send(trays=None, *, step=61, bits=None, unit='0', retained=False, receipt=True, **fields):
            clock.now += step
            packet = dict(gcode_state='IDLE', **fields)
            if trays is not None:
                packet['ams'] = {'ams': [{'id': unit, 'tray': trays}]}
            if bits is not None:
                packet.setdefault('ams', {})['tray_exist_bits'] = bits
            monitor._on_status(SimpleNamespace(raw_data={'print': packet}, mqtt_retained=retained,
                                               mqtt_received_at=clock.now if receipt else None))
            assert not getattr(monitor, '_ams_sync_failures', 0)
            if step >= 60 and (trays is not None or bits is not None):
                assert monitor._last_ams_slot_sync == clock.now

        return monitor, send

    monitor, send = start()
    return SimpleNamespace(clock=clock, start=start, monitor=monitor, send=send)



@pytest.fixture(autouse=True)
def private_channel(monkeypatch):
    with tempfile.TemporaryDirectory(dir='/tmp') as directory:
        monkeypatch.setenv('ODIN_MONITOR_COMMAND_DIR', directory)
        yield


def flush(monitor, seconds=2):
    return channel.execute({1: monitor}, dict(printer_id=1, action='flush_inventory',
                                              deadline=time.monotonic() + seconds))


def bindings(engine):
    return [row[0] for row in rows(engine, 'SELECT assigned_spool_id FROM filament_slots ORDER BY slot_number')]


@pytest.mark.parametrize('available', [True, False])
@pytest.mark.parametrize('case', ['empty', 'material', 'move', 'overwrite', 'bits', 'unload'])
def test_buffered_assignment(daemon_ams, inventory, case, available, monkeypatch):
    seed(inventory, tag='own-tag', sealed=False)
    seed(inventory, 57, sealed=False)
    send = daemon_ams.send
    initial, stale, number, assigned = [PLAIN], [EMPTY if case == 'empty' else CHANGED], 1, 57
    if case == 'move':
        initial, stale, assigned = [PLAIN, dict(PLAIN, id='1')], [TAGGED], 56
    elif case in ('overwrite', 'bits', 'unload'):
        initial, stale, number = [PLAIN, TAGGED], [TAGGED], 2
        if case == 'unload':
            assigned = None
    send(initial)
    send(stale, step=11)
    assert daemon_ams.monitor._pending_ams_report
    from modules.inventory.routes.filament_slots import assign_spool_to_slot
    from modules.inventory.routes.spools import unload_spool
    answers = []

    def request(pid):
        assert pid == 1
        answers.append(flush(daemon_ams.monitor if available else None))
        return answers[-1]

    monkeypatch.setattr(channel, 'request_inventory_flush', request)
    with Session(inventory) as db:
        if assigned is None:
            unload_spool(56, current_user=USER, db=db)
        else:
            assign_spool_to_slot(1, number, assigned, USER, db)
    before = bindings(inventory)
    assert before[number - 1] == assigned
    if case == 'bits':
        send(bits='3', step=11)
    send()
    assert daemon_ams.monitor._pending_ams_report is None
    assert bindings(inventory) == (before if available else {
        'empty': [None], 'material': [None], 'move': [None, 56],
        'overwrite': [None, 56], 'bits': [None, 56], 'unload': [None, 56],
    }[case])
    assert answers == ['accepted' if available else 'unavailable']


def test_statement_counts(daemon_ams, inventory, monkeypatch):
    from core.db_utils import _ConnectionAdapter
    from modules.printers.monitors import ams_inventory
    daemon_ams.send([PLAIN])
    statements, syncs = [], []
    execute, original = _ConnectionAdapter.execute, ams_inventory.sync_ams_inventory

    def count(connection, sql, *params):
        statements.append(sql.split()[0])
        return execute(connection, sql, *params)

    def counted(*args, **kwargs):
        start = len(statements)
        result = original(*args, **kwargs)
        syncs.append(len(statements) - start)
        return result

    monkeypatch.setattr(_ConnectionAdapter, 'execute', count)
    monkeypatch.setattr(ams_inventory, 'sync_ams_inventory', counted)
    daemon_ams.send()
    healthy = len(statements)
    statements.clear()
    daemon_ams.send([PLAIN])
    expected = (8, 25, [16]) if inventory.dialect.name == 'postgresql' else (10, 28, [17])
    assert (healthy, len(statements), syncs) == expected
