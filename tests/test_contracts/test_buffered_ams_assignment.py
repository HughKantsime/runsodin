"""Buffered Bambu inventory through the real monitor on owned SQLite/PostgreSQL databases."""
import asyncio
import json
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from tests.test_contracts.test_attempt_observed_trays import monitor_database  # noqa: F401
from tests.test_contracts.test_spool_rfid_identity import (
    identity_engine, inventory, postgres_server, seed, rows, sync,
)
from tests.test_contracts.test_tray_identity import USER, assign, confirm, slot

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
    assert answers == ['accepted' if available else 'unavailable']
    assert (daemon_ams.monitor._pending_ams_report is None) == available
    before = bindings(inventory)
    assert before[number - 1] == assigned
    if case == 'bits':
        # Limit LC: a later bit-only report requeues the cached tag for spool 56.
        assert before == [None, 57]
        send(bits='3', step=11)
        assert daemon_ams.monitor._pending_ams_report
    send()
    assert daemon_ams.monitor._pending_ams_report is None
    assert bindings(inventory) == (before if available and case != 'bits' else {
        'empty': [None], 'material': [None], 'move': [None, 56],
        'overwrite': [None, 56], 'bits': [None, 56], 'unload': [None, 56],
    }[case])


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


def test_same_color_swap_before_assignment(daemon_ams, inventory, monkeypatch):
    from modules.inventory.routes.filament_slots import assign_spool_to_slot

    for spool in (56, 57):
        seed(inventory, spool, sealed=False, color_hex='111111')
    send = daemon_ams.send
    send([PLAIN], bits='1')
    assign(inventory)
    send(bits='0', step=11)
    send([PLAIN], bits='1', step=11)
    assert bindings(inventory) == [56]
    departures = []

    def request(pid):
        result = flush(daemon_ams.monitor)
        departures.append((pid, result, bindings(inventory), rows(inventory,
            "SELECT location_printer_id, storage_location FROM spools WHERE id=56")))
        return result

    monkeypatch.setattr(channel, 'request_inventory_flush', request)
    with Session(inventory) as db:
        assign_spool_to_slot(1, 1, 57, USER, db)
    assert departures == [(1, 'accepted', [None], [(None, 'Unlocated (removed from slot)')])]
    assert bindings(inventory) == [57]
    send([PLAIN], bits='1')
    assert bindings(inventory) == [57]
    assert rows(inventory, "SELECT action FROM inventory_repairs WHERE action LIKE 'telemetry.%'") == [
        ('telemetry.relocate',)]


def snapshot(monitor):
    # Locks and events cannot be deep-copied. Check identity and state for both.
    lock, event = monitor._lock, monitor._status_received
    state = vars(monitor).copy()
    if '_live_state_publishers' in state:
        state['_live_state_publishers'] = {
            pid: (id(pub), vars(pub)) for pid, pub in monitor._live_state_publishers.items()}
    return deepcopy(state, {id(lock): lock, id(event): event}), lock.locked(), event.is_set()


@pytest.fixture
def buffered(daemon_ams, inventory, request):
    seed(inventory, sealed=False)
    rack = getattr(request, 'param', None) == 'p3c'
    unit = '33' if rack else '0'
    if rack:
        daemon_ams.monitor.serial = '331fixture'
    daemon_ams.send([PLAIN], unit=unit)
    assign(inventory)
    daemon_ams.send([dict(EMPTY, state=0)], step=11, unit=unit, bits='0')
    if rack:
        # Recognition by serial must not remember the model during a flush.
        daemon_ams.monitor._fresh_model = None
    assert daemon_ams.monitor._pending_ams_report and bindings(inventory)[0] == 56
    return daemon_ams.monitor


def test_no_report_needs_no_connection(daemon_ams, monkeypatch):
    from modules.printers.monitors import mqtt_printer
    monkeypatch.setattr(mqtt_printer, 'get_db', lambda: pytest.fail('unexpected database connection'))
    assert flush(daemon_ams.monitor) == 'accepted'
    assert flush(SimpleNamespace()) == 'unavailable'


@pytest.mark.parametrize('condition', [
    'no_models', 'no_commit', 'rack_evidence', 'unit_reports', 'unknown_rack', 'short_deadline', 'retired',
])
def test_unavailable_preserves_monitor(buffered, condition, monkeypatch):
    from modules.printers.monitors import mqtt_printer
    if condition == 'no_models':
        del buffered._stored_models
    elif condition == 'no_commit':
        del buffered._heartbeat_attention
    elif condition == 'rack_evidence':
        buffered._pending_rack_filaments = {1: PLAIN}
    elif condition == 'unit_reports':
        buffered._pending_unit_reports = {1: PLAIN}
    elif condition == 'unknown_rack':
        buffered._rack_rows_stored = True
        buffered._stored_models = (None, None)
        buffered._reported_model = None
        buffered._state.pop('printer_type', None)
    elif condition == 'retired':
        buffered._connection_retired = True
    else:
        buffered.serial = '331fixture'  # P3C recognition would set _fresh_model on the original.
    monkeypatch.setattr(mqtt_printer, 'get_db', lambda: pytest.fail('unexpected database connection'))
    before = snapshot(buffered)
    assert flush(buffered, 0.9 if condition == 'short_deadline' else 2) == 'unavailable'
    assert snapshot(buffered) == before


def client_flush(monkeypatch, monitor):
    # The sandbox denies AF_UNIX bind. Exercise the real frames over a connected pair.
    client, peer = socket.socketpair()
    replies = []

    class Connected(socket.socket):
        def connect(self, path):
            assert path == channel._path()

        def sendall(self, frame):
            super().sendall(frame)
            replies.append(channel.execute({1: monitor}, channel._read(peer)))
            peer.sendall(json.dumps(replies[-1]).encode() + b'\n')

    with peer, Connected(fileno=client.detach()) as connected, monkeypatch.context() as patch:
        patch.setattr(channel, 'socket', SimpleNamespace(
            AF_UNIX=socket.AF_UNIX, SOCK_STREAM=socket.SOCK_STREAM, socket=lambda *args: connected))
        result = channel.request_inventory_flush(1)
    return result, replies


@pytest.mark.parametrize('buffered', ['standard', 'p3c'], indirect=True)
def test_flush_success_consumes_once(buffered, inventory, daemon_ams, monkeypatch):
    from modules.printers.monitors import ams_inventory

    def publish(*args, **kwargs):
        pytest.fail('a flush must never publish')

    buffered._bambu = SimpleNamespace(_connected=False, _client=SimpleNamespace(publish=publish))
    buffered._transport_offline = True
    buffered._ams_sync_failures = 2
    buffered._ams_dropped_digest = 'older'
    buffered._ams_sync_retry_at = daemon_ams.clock.now + 100
    before = snapshot(buffered)
    assert client_flush(monkeypatch, buffered) == ('accepted', ['accepted'])
    before[0].update(_pending_ams_report=None, _pending_ams_digest=None,
                     _ams_sync_failures=0, _ams_dropped_digest=None, _ams_sync_retry_at=0.0,
                     _last_ams_slot_sync=daemon_ams.clock.now)
    assert snapshot(buffered) == before
    assert bindings(inventory)[0] is None
    monkeypatch.setattr(ams_inventory, 'sync_ams_inventory', lambda *a, **kw: pytest.fail('replayed'))
    daemon_ams.send()


@pytest.mark.parametrize('buffered', ['standard', 'p3c'], indirect=True)
def test_five_failed_flushes_preserve_retry_and_report(buffered, inventory, daemon_ams, monkeypatch):
    from modules.printers.monitors import ams_inventory
    buffered._ams_sync_failures = 2
    buffered._ams_sync_retry_at = daemon_ams.clock.now + 40
    buffered._ams_dropped_digest = 'older'
    original = ams_inventory.sync_ams_inventory
    attempts = []

    def fail_after_writes(*args, **kwargs):
        original(*args, **kwargs)
        attempts.append(True)
        raise RuntimeError('synthetic failure')

    before = snapshot(buffered)
    with monkeypatch.context() as patch:
        patch.setattr(ams_inventory, 'sync_ams_inventory', fail_after_writes)
        for _ in range(5):
            assert flush(buffered) == 'unavailable'
            assert snapshot(buffered) == before
            assert bindings(inventory)[0] == 56
    assert len(attempts) == 5
    daemon_ams.send()
    assert bindings(inventory)[0] is None
    assert buffered._pending_ams_report is None


def test_flush_deadline_expires_after_writes(buffered, inventory, daemon_ams, monkeypatch):
    from modules.printers.monitors import ams_inventory
    original = ams_inventory.sync_ams_inventory
    before = snapshot(buffered)
    earlier = inventory_state(inventory)

    def slow_sync(*args, **kwargs):
        original(*args, **kwargs)
        monkeypatch.setattr(channel, 'time', SimpleNamespace(monotonic=lambda: time.monotonic() + 3))

    monkeypatch.setattr(ams_inventory, 'sync_ams_inventory', slow_sync)
    assert flush(buffered) == 'unavailable'
    assert snapshot(buffered) == before
    assert inventory_state(inventory) == earlier
    daemon_ams.send()
    assert bindings(inventory)[0] is None
    assert buffered._pending_ams_report is None


def test_command_lock_deadline(buffered, monkeypatch):
    with buffered._lock:
        for action in ('flush_inventory', 'light', 'resume', 'skip_objects', 'skip_state'):
            start = time.monotonic()
            message = dict(action=action, printer_id=1, on=True, object_ids=[1], print_job_id=1,
                           deadline=start + 0.05)
            assert channel.execute({1: buffered}, message) == 'unknown'
            assert time.monotonic() - start < 0.5
        start = time.monotonic()
        assert client_flush(monkeypatch, buffered) == ('unavailable', ['unknown'])
        assert time.monotonic() - start < 2.5


def test_busy_database_respects_deadline(buffered, inventory):
    before = snapshot(buffered)
    with inventory.connect() as writer:
        writer.exec_driver_sql('UPDATE printers SET name=name WHERE id=1')
        start = time.monotonic()
        assert flush(buffered) == 'unavailable'
        assert time.monotonic() - start < 2.5
    assert snapshot(buffered) == before


def test_busy_partial_reading_preserves_report(daemon_ams, inventory):
    # Partial RFID readings update the slot before the graph's NOWAIT locks.
    seed(inventory, tag='own-tag', sealed=False)
    daemon_ams.send([dict(PLAIN, tag_uid='own-tag')])
    daemon_ams.send([dict(id='0', tag_uid='own-tag', remain_g=963, tray_weight=1000)], step=11)
    monitor = daemon_ams.monitor
    assert monitor._pending_ams_report
    monitor._ams_sync_failures = 2
    monitor._ams_sync_retry_at = daemon_ams.clock.now + 40
    monitor._ams_dropped_digest = 'older'
    before = snapshot(monitor)
    # Release the row even if a regression leaves the worker blocked.
    with ThreadPoolExecutor(max_workers=1) as worker, inventory.connect() as writer:
        writer.exec_driver_sql('UPDATE filament_slots SET color=color WHERE printer_id=1 AND slot_number=1')
        assert worker.submit(flush, monitor).result(timeout=2.5) == 'unavailable'
        assert snapshot(monitor) == before
    assert 'printer_reading' not in slot(inventory)
    daemon_ams.send()
    assert monitor._pending_ams_report is None
    assert slot(inventory)['printer_reading']['grams'] == 963


def test_flush_uses_fixed_timeout_sql(buffered, inventory, monkeypatch):
    from core.db_utils import _ConnectionAdapter

    # Leave exactly 1375 ms for lock contention, between two SQLite steps.
    monkeypatch.setattr(channel, 'time', SimpleNamespace(monotonic=lambda: 0))
    statements = []
    execute = _ConnectionAdapter.execute

    def capture(conn, statement, parameters=None):
        if 'timeout' in statement and statement != 'PRAGMA busy_timeout=10000':
            statements.append((statement, parameters))
        return execute(conn, statement, parameters)

    monkeypatch.setattr(_ConnectionAdapter, 'execute', capture)
    assert channel.execute({1: buffered}, dict(printer_id=1, action='flush_inventory', deadline=1.875)) == 'accepted'
    if inventory.dialect.name == 'postgresql':
        assert statements == [("SELECT set_config('lock_timeout', ?, true)", ('1375ms',))]
    else:
        assert statements == [('PRAGMA busy_timeout=1250', None)]


def test_wait_limit_applies_only_to_flush(buffered, daemon_ams, monkeypatch):
    from contextlib import nullcontext
    from modules.printers.monitors import ams_inventory, mqtt_printer

    def wait_ms(conn):
        query = "SELECT setting FROM pg_settings WHERE name='lock_timeout'" if conn._postgres else 'PRAGMA busy_timeout'
        return int(conn.execute(query).fetchone()[0])

    waits = []
    sync_inventory = ams_inventory.sync_ams_inventory

    def capture(conn, *args, **kwargs):
        waits.append(wait_ms(conn))
        return sync_inventory(conn, *args, **kwargs)

    monkeypatch.setattr(ams_inventory, 'sync_ams_inventory', capture)
    with mqtt_printer.get_db() as conn:
        normal = wait_ms(conn)
        conn.commit()
        with monkeypatch.context() as patch:
            patch.setattr(mqtt_printer, 'get_db', lambda: nullcontext(conn))
            assert flush(buffered) == 'accepted'
        if conn._postgres:
            assert wait_ms(conn) == normal  # Same connection, after the flush commit.
    daemon_ams.send([PLAIN])
    during_flush, during_heartbeat = waits
    assert 500 <= during_flush <= 1500
    assert during_heartbeat == normal


def test_bit_only_report_before_assignment(daemon_ams, inventory, monkeypatch):
    from modules.inventory.routes.filament_slots import assign_spool_to_slot

    seed(inventory, tag='own-tag', sealed=False)
    seed(inventory, 57, sealed=False)
    seed(inventory, 58, sealed=False)
    daemon_ams.send([dict(PLAIN, tag_uid='own-tag')])
    assign(inventory, 58)
    daemon_ams.send(bits='1', step=11)
    assert daemon_ams.monitor._pending_ams_report and bindings(inventory) == [58]
    flushed = []

    def request(pid):
        result = flush(daemon_ams.monitor)
        flushed.append((pid, result, bindings(inventory)))
        return result

    monkeypatch.setattr(channel, 'request_inventory_flush', request)
    with Session(inventory) as db:
        assign_spool_to_slot(1, 1, 57, USER, db)
    assert flushed == [(1, 'accepted', [56])]
    assert daemon_ams.monitor._pending_ams_report is None and bindings(inventory) == [57]
    daemon_ams.send()
    assert bindings(inventory) == [57]


@pytest.mark.parametrize('sync', ['api'], indirect=True)
@pytest.mark.parametrize('route, target, source, expected', [
    ('assign', 'bambu', 'bambu', [1, 2]),
    ('assign', None, 'moonraker', [1]),
    ('assign', 'moonraker', 'moonraker', []),
    ('assign', 'moonraker', 'Bambu', [2]),
    ('confirm', 'bambu', None, [1]),
    ('agent', 'bambu', 'bambu', [1, 2]),
    ('dry_run', 'bambu', 'bambu', []),
    ('load', 'bambu', None, [1, 2]),
    ('unload', 'bambu', 'bambu', [2]),
    ('scan', 'bambu', 'bambu', [1, 2]),
    ('patch', 'bambu', 'bambu', [1]),
    ('policy_only', 'bambu', 'bambu', []),
    ('put', 'bambu', 'bambu', [1, 2]),
    ('manual', 'bambu', 'bambu', [1, 2]),
])
def test_flush_before_route_lock(inventory, sync, monkeypatch, route, target, source, expected):
    from modules.inventory.routes import filament_slots, spool_ops, spools
    from modules.printers import routes_ams_env, routes_crud, routes_filament_slots as agent
    from modules.printers.telemetry.bambu import ams_configuration, tray_setting

    seed(inventory, sealed=False, tag='own-tag' if route == 'manual' else None)
    sync(PLAIN)
    if route == 'confirm':
        assign(inventory)
        sync(dict(PLAIN, tray_color='FFFFFFFF'))
    else:
        sync(PLAIN, printer=2)
        with inventory.begin() as conn:
            conn.execute(text("UPDATE spools SET location_printer_id=2, location_slot=1, qr_code='roll' WHERE id=56"))
            conn.execute(text('UPDATE filament_slots SET assigned_spool_id=56 WHERE printer_id=2'))
    with inventory.begin() as conn:
        conn.execute(text('UPDATE printers SET api_type=:kind WHERE id=:pid'),
                     [dict(pid=1, kind=target), dict(pid=2, kind=source)])

    trace = []
    request_flush = channel.request_inventory_flush
    main_thread = threading.get_ident()

    def request(pid):
        start = time.monotonic()
        result = request_flush(pid)  # No monitor in the private directory.
        trace.append((pid, result, time.monotonic() - start, threading.get_ident()))
        return result

    def first_write(conn, cursor, statement, parameters, context, executemany):
        sql = statement.strip().upper()
        if sql.startswith(('BEGIN IMMEDIATE', 'UPDATE ', 'INSERT ', 'DELETE ')) or 'FOR UPDATE' in sql:
            trace.append('lock')

    def set_tray(*args):
        trace.append('command')
        return dict(result='success')

    monkeypatch.setattr(channel, 'request_inventory_flush', request)
    monkeypatch.setattr(ams_configuration, 'load_ams_configuration', lambda *a: SimpleNamespace(transport=None))
    monkeypatch.setattr(tray_setting, 'set_tray', set_tray)
    event.listen(inventory, 'before_cursor_execute', first_write)
    try:
        with Session(inventory, autoflush=False) as db:
            if route == 'assign':
                result = filament_slots.assign_spool_to_slot(1, 1, 56, USER, db)
            elif route == 'confirm':
                result = confirm(inventory)
            elif route in ('agent', 'dry_run'):
                body = agent.AssignSpoolRequest(printer_id=1, spool_id=56)
                req = SimpleNamespace(state=SimpleNamespace(dry_run=route == 'dry_run'))
                result = agent.assign_spool_to_slot(body, req, USER, db=db)
            elif route == 'load':
                body = spools.SpoolLoadRequest(printer_id=1, slot_number=1)
                result = spools.load_spool(56, body, USER, db)
            elif route == 'unload':
                result = spools.unload_spool(56, current_user=USER, db=db)
            elif route == 'scan':
                body = spool_ops.ScanAssignRequest(qr_code='roll', printer_id=1, slot=1)
                result = spool_ops.scan_assign_spool(body, USER, db).model_dump()
            elif route in ('patch', 'policy_only'):
                fields = dict(assigned_spool_id=56) if route == 'patch' else {}
                updates = routes_crud.FilamentSlotUpdate(do_not_feed=True, **fields)
                slot = routes_crud.update_filament_slot(1, 1, updates, USER, db)
                assert slot.do_not_feed
            elif route == 'put':
                body = routes_ams_env.AMSSlotConfigRequest(
                    preset_id='PLA', material='PLA', color='111111', spool_id=56,
                    nozzle_temp_min=190, nozzle_temp_max=230)
                result = asyncio.run(routes_ams_env.configure_ams_slot(1, 0, 0, body, USER, db))
            else:
                result = sync(dict(PLAIN, tag_uid='own-tag'))
    finally:
        event.remove(inventory, 'before_cursor_execute', first_write)

    if route == 'dry_run':
        assert result['dry_run'] and trace == []
    else:
        if route not in ('patch', 'policy_only'):
            assert result['success']
        calls = [item for item in trace if isinstance(item, tuple)]
        assert [pid for pid, *_ in calls] == expected
        assert all(answer == 'unavailable' and elapsed < 0.5 for _, answer, elapsed, _ in calls)
        assert trace[:trace.index('lock')] == calls + (['command'] if route == 'put' else [])
        if route == 'put':
            assert all(thread != main_thread for *_, thread in calls)
    location = None if route == 'unload' else 2 if route in ('dry_run', 'policy_only') else 1
    assert rows(inventory, 'SELECT location_printer_id FROM spools WHERE id=56') == [(location,)]


def route_result(route, inventory, sync, observed):
    from fastapi import HTTPException
    from modules.inventory.routes import filament_slots, spool_ops, spools
    from modules.printers import routes_ams_env, routes_crud, routes_filament_slots as agent
    from modules.printers.schemas import FilamentSlotResponse

    try:
        with Session(inventory, autoflush=False) as db:
            if route == 'assign':
                result = filament_slots.assign_spool_to_slot(1, 1, 56, USER, db)
            elif route == 'confirm':
                result = confirm(inventory, observed=observed)
            elif route == 'agent':
                body = agent.AssignSpoolRequest(printer_id=1, spool_id=56)
                req = SimpleNamespace(state=SimpleNamespace(dry_run=False))
                result = agent.assign_spool_to_slot(body, req, USER, db=db)
            elif route == 'load':
                body = spools.SpoolLoadRequest(printer_id=1, slot_number=1)
                result = spools.load_spool(56, body, USER, db)
            elif route == 'unload':
                result = spools.unload_spool(56, current_user=USER, db=db)
            elif route == 'scan':
                body = spool_ops.ScanAssignRequest(qr_code='roll', printer_id=1, slot=1)
                result = spool_ops.scan_assign_spool(body, USER, db).model_dump()
            elif route == 'patch':
                updates = routes_crud.FilamentSlotUpdate(assigned_spool_id=56, do_not_feed=True)
                updated = routes_crud.update_filament_slot(1, 1, updates, USER, db)
                result = FilamentSlotResponse.model_validate(updated).model_dump(
                    exclude={'id', 'loaded_at', 'edited_at', 'observed_state'})
            elif route == 'put':
                body = routes_ams_env.AMSSlotConfigRequest(
                    preset_id='PLA', material='PLA', color='111111', spool_id=56,
                    nozzle_temp_min=190, nozzle_temp_max=230)
                result = asyncio.run(routes_ams_env.configure_ams_slot(1, 0, 0, body, USER, db))
            else:
                assert route == 'manual'
                result = sync(dict(PLAIN, tag_uid='own-tag'))
            return 200, result
    except HTTPException as exc:
        return exc.status_code, exc.detail


@pytest.mark.parametrize('sync', ['api'], indirect=True)
@pytest.mark.parametrize('route, status', [('put', 404), ('manual', 409)])
def test_ams_rejects_foreign_spool_before_flush(inventory, sync, monkeypatch, route, status):
    sync(PLAIN)
    seed(inventory, org=2, tag='own-tag', sealed=False)
    monkeypatch.setattr(channel, 'request_inventory_flush', lambda pid: pytest.fail('unauthorized flush'))
    assert route_result(route, inventory, sync, None)[0] == status


def test_tray_setting_records_slot_created_by_flush(daemon_ams, inventory, monkeypatch):
    from modules.printers import routes_ams_env
    from modules.printers.telemetry.bambu import ams_configuration, tray_setting

    daemon_ams.send([dict(PLAIN, id='1')])
    daemon_ams.send([CHANGED], step=11)
    query = 'SELECT filament_type, color_hex FROM filament_slots WHERE printer_id=1 AND slot_number=1'
    assert rows(inventory, query) == []
    monkeypatch.setattr(channel, 'request_inventory_flush', lambda pid: flush(daemon_ams.monitor))
    monkeypatch.setattr(ams_configuration, 'load_ams_configuration', lambda *a: SimpleNamespace(transport=None))

    def set_tray(*args):
        assert rows(inventory, query) == [('PETG', 'FFFFFF')]
        return dict(result='success')

    monkeypatch.setattr(tray_setting, 'set_tray', set_tray)
    body = routes_ams_env.AMSSlotConfigRequest(
        preset_id='PLA', material='PLA', color='111111', nozzle_temp_min=190, nozzle_temp_max=230)
    with Session(inventory, autoflush=False) as db:
        result = asyncio.run(routes_ams_env.configure_ams_slot(1, 0, 0, body, USER, db))
    assert result['success']
    assert rows(inventory, query) == [('PLA', '111111')]


@pytest.mark.parametrize('sync', ['api'], indirect=True)
@pytest.mark.parametrize('route', ['put', 'agent'])
def test_slot_deleted_during_flush_returns_404(inventory, sync, monkeypatch, route):
    from modules.printers.telemetry.bambu import ams_configuration, tray_setting
    seed(inventory, sealed=False)
    sync(PLAIN)

    def delete_slot(pid):
        with inventory.begin() as conn:
            conn.execute(text('DELETE FROM filament_slots WHERE printer_id=:pid AND slot_number=1'), {'pid': pid})
        return 'accepted'

    monkeypatch.setattr(channel, 'request_inventory_flush', delete_slot)
    monkeypatch.setattr(ams_configuration, 'load_ams_configuration', lambda *a: SimpleNamespace(transport=None))
    monkeypatch.setattr(tray_setting, 'set_tray', lambda *a: pytest.fail('command for deleted slot'))
    assert route_result(route, inventory, sync, None) == (404, 'Filament slot not found')


def inventory_state(inventory):
    slots = [dict(row._mapping) for row in rows(inventory, 'SELECT * FROM filament_slots ORDER BY slot_number')]
    for item in slots:
        item.pop('id')
        item['tray_observation'] = json.loads(item['tray_observation'])
        item['tray_observation'].pop('id')
    spools = [dict(row._mapping) for row in rows(inventory, 'SELECT * FROM spools ORDER BY id')]
    for item in slots + spools:
        for key in list(item):
            if key.endswith('_at'):
                item.pop(key)
    return dict(
        slots=slots, spools=spools,
        readings=rows(inventory, 'SELECT spool_id,kind,printer_id,grams FROM spool_weight_readings ORDER BY id'),
        repairs=rows(inventory, 'SELECT spool_id,actor_id,action,before_json,after_json FROM inventory_repairs ORDER BY spool_id,action'),
        confirmations=rows(inventory, 'SELECT decision,spool_id,previous_spool_id FROM tray_confirmations'),
    )


@pytest.mark.parametrize('sync', ['api'], indirect=True)
@pytest.mark.parametrize('route', ['assign', 'confirm', 'agent', 'load', 'unload', 'scan', 'patch', 'put', 'manual'])
def test_route_matches_heartbeat(daemon_ams, inventory, sync, monkeypatch, route):
    from modules.printers.telemetry.bambu import ams_configuration, tray_setting

    monkeypatch.setattr(ams_configuration, 'load_ams_configuration', lambda *a: SimpleNamespace(transport=None))
    monkeypatch.setattr(tray_setting, 'set_tray', lambda *a: dict(result='success'))

    def run(heartbeat):
        monitor, send = daemon_ams.start()
        seed(inventory, sealed=False, tag='own-tag' if route == 'manual' else None)
        seed(inventory, 57, sealed=False, tag='replacement', filament=4)
        with inventory.begin() as conn:
            conn.execute(text("UPDATE spools SET qr_code='roll' WHERE id=56"))
        send([PLAIN])
        assign(inventory)
        observed = slot(inventory)['observed_state']
        send([dict(CHANGED, tag_uid='replacement', remain=80)], step=11)
        assert monitor._pending_ams_report and bindings(inventory) == [56]
        if heartbeat:
            send()
            assert monitor._pending_ams_report is None and bindings(inventory) == [57]
        calls = []

        def request(pid):
            answer = flush(monitor)
            calls.append((pid, answer, bindings(inventory)))
            return answer

        monkeypatch.setattr(channel, 'request_inventory_flush', request)
        response = route_result(route, inventory, sync, observed)
        # After a heartbeat the departed spool has no source printer to flush on unload.
        assert calls == ([] if heartbeat and route == 'unload' else [(1, 'accepted', [57])])
        assert monitor._pending_ams_report is None
        if route == 'confirm':
            assert response == (409, 'Tray observation changed; refresh before confirming')
        elif route == 'patch':
            assert response[0] == 200 and response[1]['do_not_feed']
        else:
            assert response[0] == 200 and response[1]['success']
        assert bindings(inventory) == ([57] if route in ('unload', 'confirm') else [56])
        state = inventory_state(inventory)
        assert state['readings'] == [(57, 'ams', 1, 800)] and state['repairs']
        return response, state

    expected = run(heartbeat=True)
    with inventory.begin() as conn:
        for table in ('tray_confirmations', 'inventory_repairs', 'spool_weight_readings', 'filament_slots', 'spools'):
            conn.exec_driver_sql(f'DELETE FROM {table}')
    actual = run(heartbeat=False)
    assert actual[0] == expected[0]
    assert actual[1] == expected[1]
