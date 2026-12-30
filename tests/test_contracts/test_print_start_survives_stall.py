"""Start observations across database outages. Only disposable databases and local telemetry."""
from datetime import datetime, timedelta, timezone
import logging
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text

from core import attempt_start_observation, attempt_start_transaction, db_utils, event_bus, events, job_timeline, pending_print_ends
from core.db_compat import as_utc_datetime
from modules.archives import archive
from modules.notifications import event_dispatcher, job_events, print_started, services
from modules.printers import dispatch, quiet_dispatch, smart_plug
from modules.printers.monitors import moonraker_monitor, prusalink_monitor
from tests.test_contracts.test_monitor_restart_reconciliation import generic_status, moonraker_status
from tests.test_contracts.test_print_start_lock_wait import (
    both_databases, case, held, pg_review_db, pg_server, review_db, sqlite_review_db,
)


@pytest.fixture(params=['prusalink', 'moonraker'])
def lane(case, request, monkeypatch):
    moon = request.param == 'moonraker'
    clock = SimpleNamespace(seconds=0, origin=datetime.now(timezone.utc).replace(microsecond=0))
    wall = Mock(wraps=datetime)
    wall.now.side_effect = lambda zone: clock.origin + timedelta(seconds=clock.seconds)
    monkeypatch.setattr(pending_print_ends, 'datetime', wall)
    monkeypatch.setattr(pending_print_ends, 'monotonic', lambda: clock.seconds)
    monkeypatch.setattr(pending_print_ends, '_pending', {})
    monkeypatch.setattr(job_timeline, 'for_printer', Mock())
    monkeypatch.setattr(job_timeline, 'enqueue', Mock())
    monkeypatch.setattr(archive, 'create_print_archive', Mock())
    for module in (event_dispatcher, job_events):
        for name in ('record_error', 'increment_care_counters', 'dispatch_alert'):
            monkeypatch.setattr(module, name, Mock())
    monkeypatch.setattr(services, 'start_bed_cooled_monitor', Mock())
    monkeypatch.setattr(job_events, '_start_bed_cooled_monitor', Mock())
    monkeypatch.setattr(job_events, '_last_committed_progress', {})
    bus = event_bus.InMemoryEventBus()
    starts, alerts = [], Mock()
    monkeypatch.setattr(event_bus, 'get_event_bus', lambda: bus)
    monkeypatch.setattr(job_events, 'get_event_bus', lambda: bus)
    monkeypatch.setattr(print_started, 'dispatch_alert', alerts)
    services.register_start_alert(bus)
    bus.subscribe(events.JOB_STARTED, starts.append)
    with case.engine.begin() as conn:
        conn.execute(text('UPDATE printers SET api_type=:protocol,last_seen=CURRENT_TIMESTAMP WHERE id=59'),
                     {'protocol': request.param})
    if moon:
        monitor = case.monitor
        del monitor._update_progress
        monitor.printer = SimpleNamespace(get_job_history=lambda limit: [])
        monitor._observe_control = Mock()
        module = moonraker_monitor
    else:
        monitor = prusalink_monitor.PrusaLinkMonitorThread(59, 'Fixture', '127.0.0.1')
        monitor._discover_and_save_camera = Mock()
        monitor._last_state = 'IDLE'
        monitor._start_witnessed = monitor._known_state_seen = True
        module = prusalink_monitor
    monitor._issue_clear_pending = False
    monitor._last_heartbeat = time.time()
    monitor._try_dispatch = Mock()
    monkeypatch.setattr(module, 'time', SimpleNamespace(time=time.time, sleep=lambda _: setattr(monitor, '_running', False)))

    def poll(second, state='printing', name='A.gcode', loop=False, uid=1):
        clock.seconds = second
        if moon:
            reading = moonraker_status(state, name, second + 1)
        else:
            raw = {'complete': 'FINISHED', 'cancelled': 'STOPPED'}.get(state, state.upper())
            reading = generic_status('prusalink', raw, name, second + 1)
            reading.job_id = uid
        reading.progress_percent = 23
        if not loop:
            monitor._process_status(reading)
            return
        monitor._running = True
        if moon:
            monitor.printer.get_status = lambda: reading
            monitor._poll_loop()
        else:
            monitor.client.get_status = lambda: reading
            monitor.run()
        assert monitor._consecutive_failures == 0

    def rows():
        with case.engine.connect() as conn:
            return conn.exec_driver_sql('SELECT id,filename,status,started_at,ended_at,progress_percent,scheduled_job_id '
                                        'FROM print_jobs WHERE printer_id=59 ORDER BY id').all()

    observe = attempt_start_observation.observe_start
    calls = []
    outage = SimpleNamespace(error=ConnectionError())

    def attempt(conn, **kwargs):
        calls.append((clock.seconds, kwargs))
        if outage.error:
            raise outage.error
        return observe(conn, **kwargs)

    monkeypatch.setattr(attempt_start_observation, 'observe_start', attempt)
    return SimpleNamespace(poll=poll, rows=rows, starts=starts, alerts=alerts, outage=outage,
                           calls=calls, clock=clock, origin=clock.origin, moon=moon, engine=case.engine)


@both_databases
def test_live_loop_recovers_once(lane, caplog):
    caplog.set_level(logging.INFO)
    lane.poll(0, loop=True)
    lane.poll(1, 'paused', loop=True)
    lane.poll(4, loop=True)
    assert not lane.rows()
    job_timeline.for_printer.assert_not_called()
    lane.outage.error = None
    for second in (180, 181):
        lane.poll(second, loop=True)
    row, = lane.rows()
    assert as_utc_datetime(row.started_at) == lane.origin
    assert row.progress_percent == 23 and row.status == 'running'
    assert [second for second, _ in lane.calls] == [0, 180]
    assert all(k['witnessed'] and k['observed_elapsed'] == 1 for _, k in lane.calls)
    assert len(lane.starts) == lane.alerts.call_count == 1
    assert lane.starts[0].data['print_job_id'] == row.id
    assert caplog.messages.count('Print start on printer 59 could not be saved yet; will retry') == 1
    assert caplog.messages.count('Print start on printer 59 saved') == 1


@both_databases
def test_dispatched_job(lane, monkeypatch):
    from core.registry import registry
    from modules.orders.production import OrderFulfillmentService
    monkeypatch.setitem(registry._providers, 'OrderFulfillmentProvider', OrderFulfillmentService())
    names = []

    def accept(job_id, path, name, creds, **options):
        names.append(name)
        return True, 'Accepted'

    monkeypatch.setattr(dispatch, '_dispatch_moonraker' if lane.moon else '_dispatch_prusalink', accept)
    assert dispatch.dispatch_job(59, 53)[0]
    lane.poll(0, name=names[0])
    lane.outage.error = None
    lane.poll(10, name=names[0])
    row, = lane.rows()
    assert row.scheduled_job_id == 53
    with lane.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT observed_print_job_id FROM dispatch_attempt_receipts').scalar_one() == row.id


@both_databases
@pytest.mark.parametrize('state,result', [('complete', 'completed'), ('error', 'failed'), ('cancelled', 'cancelled')])
def test_end_before_recovery(lane, state, result):
    lane.poll(0)
    lane.poll(3, state)
    lane.outage.error = None
    lane.poll(30, state)
    row, = lane.rows()
    assert row.status == result
    assert as_utc_datetime(row.started_at) == lane.origin
    assert as_utc_datetime(row.ended_at) == lane.origin + timedelta(seconds=3)
    assert len(lane.starts) == lane.alerts.call_count == 1


@both_databases
@pytest.mark.parametrize('state', ['printing', 'paused'])
def test_replacement_before_recovery(lane, state):
    lane.poll(0)
    lane.poll(2, state, name='B.gcode', uid=2)
    lane.outage.error = None
    lane.poll(10, name='B.gcode', uid=2)
    first, second = lane.rows()
    assert (first.filename, first.status, first.ended_at) == ('A.gcode', 'cancelled', None)
    assert (second.filename, second.status) == ('B.gcode', 'running')
    assert as_utc_datetime(second.started_at) == lane.origin + timedelta(seconds=2)


@both_databases
def test_lost_commit_answer(lane, monkeypatch):
    lane.outage.error = None
    original = attempt_start_transaction.retry_start_transaction

    def interrupted(*args):
        original(*args)
        raise ConnectionError()

    with monkeypatch.context() as patch:
        patch.setattr(attempt_start_transaction, 'retry_start_transaction', interrupted)
        lane.poll(0)
    lane.poll(360)
    row, = lane.rows()
    assert len(lane.starts) == lane.alerts.call_count == 1
    assert lane.starts[0].data['print_job_id'] == row.id
    assert row.progress_percent == 23


@both_databases
@pytest.mark.parametrize('name', ['odin-' + 'a' * 32 + '.gcode', 'odin-dispatch-reserved.gcode'])
def test_policy_refusal_is_final(lane, name):
    from core.attempt_start_plan import ReservedResumeRefused, StartRefused
    lane.outage.error = ReservedResumeRefused() if 'dispatch' in name else StartRefused()
    lane.poll(0, name=name)
    lane.outage.error = None
    lane.poll(60, name=name)
    assert len(lane.calls) == 1 and not lane.rows()
    assert smart_plug._auto_off_safe(59)


@both_databases
def test_busy_despite_idle_heartbeat(lane, monkeypatch):
    assert smart_plug._auto_off_safe(59)
    lane.poll(0)
    from modules.printers.dispatch_orchestration import _dispatch_claimed
    assert dispatch.attempt_dispatch(59) is False
    source = dispatch._automatic.set('idle')
    try:
        # Another task can observe a start after automatic selection, before the claim.
        ok, reason = _dispatch_claimed({'id': 53, 'printer_id': 59}, None, None, None, None, None, None)
        assert not ok and 'already printing' in reason
    finally:
        dispatch._automatic.reset(source)
    attempt = Mock()
    monkeypatch.setattr(dispatch, 'attempt_dispatch', attempt)
    quiet_dispatch.dispatch_after_idle(59)
    attempt.assert_not_called()
    assert not smart_plug._auto_off_safe(59)


@both_databases
def test_budget(lane):
    lane.outage.error = sqlite3.IntegrityError()
    for second in (0, 4, 5, 14, 15, 34, 35, 64, 65, 95, 125):
        lane.poll(second)
    assert [second for second, _ in lane.calls] == [0, 5, 15, 35, 65]
    assert smart_plug._auto_off_safe(59)


@both_databases
@pytest.mark.parametrize('confirmed', [True, False])
def test_replacement_on_recovery_poll(lane, confirmed):
    lane.poll(0)
    if confirmed:
        lane.poll(2, 'complete')
    lane.outage.error = None
    lane.poll(5, name='Next.gcode', uid=2)
    first, second = lane.rows()
    assert first.status == ('completed' if confirmed else 'cancelled')
    assert (second.filename, second.status) == ('Next.gcode', 'running')
    assert as_utc_datetime(second.started_at) == lane.origin + timedelta(seconds=5)


@both_databases
def test_new_print_after_confirmed_end_during_outage(lane):
    lane.poll(0)
    lane.poll(1, 'cancelled')
    lane.poll(2, uid=2)
    lane.poll(3, 'complete', uid=2)
    lane.outage.error = None
    lane.poll(10, 'complete', uid=2)
    first, second = lane.rows()
    assert (first.status, second.status) == ('cancelled', 'completed')
    assert [as_utc_datetime(value) for row in (first, second) for value in (row.started_at, row.ended_at)] == [
        lane.origin + timedelta(seconds=i) for i in range(4)]


@both_databases
def test_actual_write_contention(lane, monkeypatch):
    lane.outage.error = None
    monkeypatch.setattr(attempt_start_transaction, 'sleep', lambda _: None)
    execute = db_utils._ConnectionAdapter.execute

    def short_wait(conn, sql, parameters=None):
        if sql == 'PRAGMA busy_timeout=10000':
            sql = 'PRAGMA busy_timeout=15'
        return execute(conn, sql, parameters)

    monkeypatch.setattr(db_utils._ConnectionAdapter, 'execute', short_wait)

    @event.listens_for(lane.engine, 'checkout')
    def timeout(raw, *unused):
        if lane.engine.dialect.name == 'postgresql':
            raw.execute("SET lock_timeout='25ms'")
            raw.commit()
        else:
            raw.execute('PRAGMA busy_timeout=15')

    with held(lane.engine, 'printer_dispatch_claims'):
        lane.poll(0)
        assert not lane.rows()
    lane.poll(5, 'complete')
    row, = lane.rows()
    assert row.status == 'completed'
    assert as_utc_datetime(row.started_at) == lane.origin
    assert as_utc_datetime(row.ended_at) == lane.origin + timedelta(seconds=5)


@both_databases
def test_connection_failure_keeps_retrying(lane):
    for second in (0, 5, 15, 35, 65, 95, 125):
        lane.poll(second)
    lane.outage.error = None
    lane.poll(155)
    assert len(lane.calls) == 8 and len(lane.rows()) == 1


@both_databases
@pytest.mark.parametrize('lane', ['prusalink'], indirect=True)
@pytest.mark.parametrize('protocol', ['octoprint', 'elegoo', 'anycubic_lan', 'ultimaker', 'raise3d', 'elegoo_cc2'])
def test_other_shared_monitors(lane, protocol):
    from modules.printers.monitors import (
        anycubic_lan_monitor, elegoo_cc2_monitor, elegoo_monitor, octoprint_monitor, raise3d_monitor, ultimaker_monitor,
    )
    from modules.printers.parsing.raise3d import Raise3DState, Raise3DStatus

    with lane.engine.begin() as conn:
        conn.execute(text('UPDATE printers SET api_type=:protocol WHERE id=59'), {'protocol': protocol})
    if protocol == 'elegoo_cc2':
        monitor = elegoo_cc2_monitor.Monitor(59, '127.0.0.1', '')
        monitor.session = SimpleNamespace(client_id='owned')
        def poll():
            monitor.lifecycle('PRINTING', {'uuid': 'part', 'filename': 'A.gcode'},
                              {'total_layers': 123, 'elapsed_seconds': 2}, [])
    else:
        make = {'octoprint': octoprint_monitor.OctoPrintMonitorThread,
                'elegoo': elegoo_monitor.ElegooMonitorThread,
                'anycubic_lan': anycubic_lan_monitor.AnycubicLANMonitorThread,
                'ultimaker': ultimaker_monitor.UltimakerMonitorThread,
                'raise3d': raise3d_monitor.Raise3DMonitorThread}[protocol]
        monitor = make(59, 'Fixture', '127.0.0.1')
        monitor._issue_clear_pending = False
        monitor._last_heartbeat = time.time()
        if protocol == 'raise3d':
            status = Raise3DStatus(state=Raise3DState.PRINTING, internal_state='PRINTING', filename='A.gcode')
        else:
            status = generic_status(protocol, 'PRINTING', 'A.gcode', 2)
        def poll():
            monitor._process_status(status)
    poll()
    assert not lane.rows()
    lane.clock.seconds = 5
    lane.outage.error = None
    poll()
    row, = lane.rows()
    assert row.id == job_events._active_print_jobs[59]
    assert as_utc_datetime(row.started_at) == lane.origin
    assert len(lane.starts) == 1 and lane.alerts.call_count == 0
