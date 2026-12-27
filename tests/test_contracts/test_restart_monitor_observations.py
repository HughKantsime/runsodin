"""Cross-process evidence expiry and throttled explicit-state polling writes."""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from core import monitor_observations as evidence
from modules.printers.monitors.live_state import observe_status


@pytest.fixture
def store(monkeypatch):
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE system_config(key TEXT PRIMARY KEY,value TEXT)'))
    clock = [100.0]
    monkeypatch.setattr(evidence, 'time', SimpleNamespace(time=lambda: clock[0]))
    yield engine, clock
    engine.dispose()


def test_postboot_and_expiry_required_even_when_a_row_exists(store):
    engine, clock = store
    with engine.begin() as conn:
        evidence.persist(conn, 9, 'RUNNING')
        assert evidence.live_state(conn, 9, 101) is None
        assert evidence.live_state(conn, 9, 99) == 'RUNNING'
        clock[0] += 61
        assert evidence.live_state(conn, 9, 99) is None


def test_retained_or_old_report_cannot_refresh_state(store):
    engine, clock = store
    with engine.begin() as conn:
        evidence.persist(conn, 9, 'RUNNING')
        clock[0] = 161
        evidence.persist(conn, 9, 'RUNNING', retained=True)
        evidence.persist(conn, 9, 'RUNNING', report_age_seconds=61)
        evidence.persist(conn, 9, None)
        assert evidence.live_state(conn, 9, 99) is None


@pytest.mark.parametrize('protocol,raw', [
    ('moonraker', {'print_stats': {'state': 'printing'}}),
    ('prusalink', {'printer': {'state': 'PRINTING'}}),
    ('prusalink', {'state': {'flags': {'printing': True}}}),
    ('elegoo', {'Status': {'PrintInfo': {'Status': 8}}}),
    ('elegoo', {'Data': {'Status': {'CurrentStatus': [1]}}}),
])
def test_explicit_monitor_state_is_shared_but_partial_reports_do_not_refresh(store, protocol, raw):
    engine, clock = store
    observe_status(engine, 9, SimpleNamespace(raw_data=raw, internal_state='PRINTING'), protocol)
    with engine.connect() as conn:
        assert evidence.live_state(conn, 9, 99) == 'PRINTING'
    clock[0] = 161
    observe_status(engine, 9, SimpleNamespace(raw_data={}, internal_state='PRINTING'), protocol)
    with engine.connect() as conn:
        assert evidence.live_state(conn, 9, 99) is None


def test_invalid_cache_is_not_authority(store):
    engine, _ = store
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO system_config VALUES('printer.live_state.9','not-json')"))
        assert evidence.live_state(conn, 9, 99) is None


@pytest.mark.parametrize('protocol', ['moonraker', 'prusalink', 'elegoo'])
def test_malformed_partial_packet_does_not_interrupt_lifecycle(store, protocol):
    engine, _ = store
    raw = {'Status': [], 'Data': None, 'printer': None, 'state': 'unknown', 'print_stats': []}
    observe_status(engine, 9, SimpleNamespace(raw_data=raw, internal_state='PRINTING'), protocol)
    with engine.connect() as conn:
        assert evidence.live_state(conn, 9, 99) is None


@pytest.mark.parametrize('dbapi', [False, True])
def test_publisher_throttles_per_printer_but_state_changes_write_immediately(store, dbapi):
    from contextlib import contextmanager
    engine, clock = store
    writes = []
    @contextmanager
    def connect():
        writes.append(clock[0])
        if dbapi:
            conn = engine.raw_connection()
            try:
                yield conn
            finally:
                conn.close()
        else:
            with engine.begin() as conn:
                yield conn
    first, second = evidence.ObservationPublisher(), evidence.ObservationPublisher()
    for tick in range(61):
        clock[0] = 100 + tick
        first.publish(connect, 9, 'RUNNING', dbapi=dbapi)
    assert writes == [100, 115, 130, 145, 160]
    clock[0] = 161
    second.publish(connect, 10, 'RUNNING', dbapi=dbapi)
    first.publish(connect, 9, 'PAUSE', dbapi=dbapi)
    first.publish(connect, 9, 'pause', dbapi=dbapi)
    assert writes == [100, 115, 130, 145, 160, 161, 161]
    with engine.connect() as conn:
        assert evidence.live_state(conn, 9, 99) == 'PAUSE'
        assert evidence.live_state(conn, 10, 99) == 'RUNNING'


@pytest.mark.parametrize('dbapi', [False, True])
def test_failed_commit_does_not_throttle_retry(store, dbapi):
    from contextlib import contextmanager
    engine, _ = store
    publisher = evidence.ObservationPublisher()
    @contextmanager
    def fail_commit():
        with engine.begin() as conn:
            class FailedCommit:
                def execute(self, *args):
                    return conn.connection.execute(*args)
                def commit(self):
                    raise RuntimeError('synthetic commit failure')
            yield FailedCommit() if dbapi else conn
            raise RuntimeError('synthetic commit failure')
    with pytest.raises(RuntimeError, match='synthetic commit failure'):
        publisher.publish(fail_commit, 9, 'RUNNING', dbapi=dbapi)
    with engine.connect() as conn:
        assert evidence.live_state(conn, 9, 99) is None
    publisher.publish(engine.begin, 9, 'RUNNING')
    with engine.connect() as conn:
        assert evidence.live_state(conn, 9, 99) == 'RUNNING'


@pytest.mark.parametrize('protocol,raw', [
    ('moonraker', {'print_stats': {'state': 'printing'}}),
    ('prusalink', {'printer': {'state': 'PRINTING'}}),
    ('elegoo', {'Status': {'CurrentStatus': [1]}}),
])
def test_polling_monitor_throttle_does_not_delay_state_change(store, protocol, raw):
    import json
    engine, clock = store
    owner = SimpleNamespace()
    status = SimpleNamespace(raw_data=raw, internal_state='PRINTING')
    for tick in range(30):
        clock[0] = 100 + tick
        observe_status(engine, 9, status, protocol, owner=owner)
    with engine.connect() as conn:
        cached = json.loads(conn.execute(text('SELECT value FROM system_config')).scalar_one())
        assert cached['at'] == 115
    status.internal_state = 'PAUSE'
    if protocol == 'moonraker':
        raw['print_stats']['state'] = 'paused'
    observe_status(engine, 9, status, protocol, owner=owner)
    with engine.connect() as conn:
        assert evidence.live_state(conn, 9, 99) in ('PAUSE', 'PAUSED')


def test_monotonic_gap_breaks_a_watch_even_when_wall_time_barely_moves(store, monkeypatch):
    engine, clock = store
    ticks = iter([10, 40, 70.001])
    monkeypatch.setattr(evidence, 'monotonic', lambda: next(ticks))
    source = evidence.ObservationPublisher()

    def publish():
        source.publish(engine.begin, 9, 'IDLE', idle_target='printer')
        with engine.connect() as conn:
            return evidence.watch_id(conn, 9)

    first = publish()
    clock[0] += 1
    assert first and publish() == first
    clock[0] += 1
    second = publish()
    assert second and second != first
    with engine.connect() as conn:
        assert not evidence.watched_idle(conn, 9, 'printer', 'IDLE', 101, 102)
        assert evidence.watched_idle(conn, 9, 'printer', 'IDLE', 102, 102)


@pytest.mark.parametrize('field,value', [
    ('at', 101), ('at', 69), ('at', True), ('since', 101), ('since', True),
    ('id', None), ('id', ''), ('id', 1), ('target', 'another'),
])
def test_bad_or_expired_idle_watch_refuses(store, field, value):
    import json
    engine, _ = store
    report = {'state': 'IDLE', 'at': 100, 'watch': {'id': 'first', 'target': 'printer', 'since': 60}}
    if field == 'at':
        report[field] = value
    else:
        report['watch'][field] = value
    with engine.begin() as conn:
        conn.execute(text('INSERT INTO system_config(key,value) VALUES(:key,:value)'),
                     {'key': evidence.cache_key(9), 'value': json.dumps(report)})
        assert not evidence.watched_idle(conn, 9, 'printer', 'IDLE', 90, 100)
        if field == 'at' and value == 69:
            assert evidence.live_state(conn, 9, 60) == 'IDLE'  # Other consumers still have 60 seconds.


def test_late_interruption_cannot_clobber_a_replacement_monitor(store):
    engine, clock = store
    old, new = evidence.ObservationPublisher(), evidence.ObservationPublisher()
    old.publish(engine.begin, 9, 'IDLE', idle_target='printer')
    with engine.connect() as conn:
        previous = evidence.watch_id(conn, 9)
    clock[0] += 1
    new.publish(engine.begin, 9, 'IDLE', idle_target='printer')
    old.interrupt()
    with engine.connect() as conn:
        assert evidence.watched_idle(conn, 9, 'printer', 'IDLE', 101, 101)
        assert not evidence.watched_idle(conn, 9, 'printer', 'IDLE', 101, 101, expected_id=previous)


def test_sdcp_disconnect_callback_does_no_database_work_and_reconnect_writes_immediately(store):
    from modules.printers.monitors.elegoo_monitor import ElegooMonitorThread
    from modules.printers.monitors.live_state import publisher

    engine, clock = store
    monitor = ElegooMonitorThread(9, 'Test', 'printer.test')
    connections = []

    def connect():
        connections.append(clock[0])
        return engine.begin()

    source = publisher(monitor, 9)
    source.publish(connect, 9, 'IDLE', idle_target='printer')
    monitor.client.on_disconnect()
    assert connections == [100]
    clock[0] += 1
    source.publish(connect, 9, 'IDLE', idle_target='printer')
    assert connections == [100, 101]
    with engine.connect() as conn:
        assert not evidence.watched_idle(conn, 9, 'printer', 'IDLE', 100, 101)
        assert evidence.watched_idle(conn, 9, 'printer', 'IDLE', 101, 101)


def test_interruption_without_database_access_starts_a_new_watch_immediately(store):
    engine, clock = store
    source = evidence.ObservationPublisher()

    def connect():
        if clock[0] == 101:
            raise RuntimeError('database unavailable')
        return engine.begin()

    source.publish(connect, 9, 'IDLE', idle_target='printer')
    clock[0] = 101
    source.interrupt()
    clock[0] = 102
    source.publish(connect, 9, 'IDLE', idle_target='printer')
    with engine.connect() as conn:
        assert not evidence.watched_idle(conn, 9, 'printer', 'IDLE', 100, 102)
        assert evidence.watched_idle(conn, 9, 'printer', 'IDLE', 102, 102)


def test_mqtt_reset_only_clears_memory(monkeypatch):
    from unittest.mock import Mock
    from modules.printers.monitors import live_state, mqtt_printer

    get_db = Mock()
    monkeypatch.setattr(mqtt_printer, 'get_db', get_db)
    monitor = SimpleNamespace(printer_id=9, _connection_generation=2, _display_session='old',
                              _feeding_slot=2, _display_facts={'feeding_slot': {'value': 2}})
    live_state.reset_mqtt(monitor)
    get_db.assert_not_called()
    assert monitor._display_session is None and monitor._feeding_slot is None
    assert monitor._display_facts == {}


def test_empty_session_replaces_slot_with_status_and_does_no_later_sql(store):
    import json
    from contextlib import closing
    from modules.printers.monitors.mqtt_status import _commit_heartbeat

    engine, _ = store
    monitor = SimpleNamespace(printer_id=9, _display_session='new', _display_facts={})
    with closing(engine.raw_connection()) as conn:
        conn.execute('CREATE TABLE printers(id INTEGER, created_at TEXT, gcode_state TEXT)')
        conn.execute("INSERT INTO printers VALUES(9, 'fixture', 'OFFLINE')")
        conn.execute("INSERT INTO system_config VALUES('printer.display_facts.9', 'old')")
        conn.commit()
        statements = []
        conn.driver_connection.set_trace_callback(lambda sql: statements.append(sql.split()[0]))
        conn.execute("UPDATE printers SET gcode_state='IDLE'")
        _commit_heartbeat(monitor, conn, SimpleNamespace())
        assert statements.index('INSERT') < statements.index('COMMIT')
        entry = json.loads(conn.execute('SELECT value FROM system_config').fetchone()[0])
        assert entry['session'] == 'new' and entry['facts'] == {}
        statements.clear()
        _commit_heartbeat(monitor, conn, SimpleNamespace())
        assert not statements
        conn.driver_connection.set_trace_callback(None)


@pytest.mark.parametrize('action', ['stop', 'disconnect', 'failed_poll', 'mqtt_disconnect'])
def test_watch_interruption_statement_count(store, monkeypatch, action):
    from contextlib import closing
    from modules.printers.monitors import live_state, prusalink_monitor
    from modules.printers.monitors.elegoo_monitor import ElegooMonitorThread

    engine, _ = store
    owner = (ElegooMonitorThread(9, 'Test', 'printer.test') if action == 'disconnect'
             else prusalink_monitor.PrusaLinkMonitorThread(9, 'Test', 'printer.test'))
    source = live_state.publisher(owner, 9)
    source.publish(engine.begin, 9, 'IDLE', idle_target='printer')
    statements = []
    with closing(engine.raw_connection()) as conn:
        conn.driver_connection.set_trace_callback(lambda sql: statements.append(sql.split()[0]))
        if action == 'stop':
            owner.stop()
        elif action == 'disconnect':
            owner.client.disconnect()
        elif action == 'mqtt_disconnect':
            owner._connection_generation = 2
            runtime = SimpleNamespace(get_db=lambda: closing(engine.raw_connection()))
            live_state.invalidate_mqtt(owner, runtime)
        else:
            def fail():
                owner._running = False
                raise ConnectionError()
            monkeypatch.setattr(owner, '_discover_and_save_camera', lambda: None)
            monkeypatch.setattr(owner.client, 'get_status', fail)
            monkeypatch.setattr(prusalink_monitor, 'time', SimpleNamespace(sleep=lambda _: None))
            owner.run()
            assert owner._consecutive_failures == 1
        conn.driver_connection.set_trace_callback(None)
    # MQTT already cleared attention and wrote UNKNOWN before idle starts existed.
    expected = ['DELETE', 'INSERT'] if action == 'mqtt_disconnect' else []
    assert [s for s in statements if s not in ('BEGIN', 'COMMIT', 'ROLLBACK')] == expected
    assert source._watch is None


@pytest.mark.parametrize('device_age,expected', [(None, 80), (5, 80), (25, 75)])
def test_mqtt_watch_counts_time_before_publication(store, monkeypatch, device_age, expected):
    import json
    from contextlib import closing
    from modules.printers.monitors import live_state

    engine, clock = store
    monkeypatch.setattr(live_state, 'time', evidence.time)
    runtime = SimpleNamespace(get_db=lambda: closing(engine.raw_connection()))
    monitor = SimpleNamespace(printer_id=9, _connection_generation=1, _live_mqtt_generation=1)
    status = SimpleNamespace(mqtt_retained=False, mqtt_received_at=80, report_age_seconds=device_age)
    live_state.observe_mqtt(monitor, status, {'gcode_state': 'IDLE', 'print_error': 0}, runtime)
    with engine.connect() as conn:
        row = json.loads(conn.scalar(text('SELECT value FROM system_config')))
        assert row['at'] == expected
        assert evidence.watched_idle(conn, 9, row['watch']['target'], 'IDLE', clock[0], clock[0])
        assert not evidence.watched_idle(conn, 9, row['watch']['target'], 'IDLE', clock[0], expected + 30.01)
