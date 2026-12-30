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
from core.job_timeline import for_attempt
from modules.archives import archive
from modules.notifications import event_dispatcher, job_events, job_faults, print_started, services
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
    monkeypatch.setattr(job_timeline, 'now', pending_print_ends.now)
    monkeypatch.setattr(job_faults, 'notify', Mock())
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

    def poll(second, state='printing', name='A.gcode', loop=False, uid=1, error=None, progress=23):
        clock.seconds = second
        if moon:
            reading = moonraker_status(state, name, second + 1)
            if state == 'unknown':
                reading.internal_state = 'UNKNOWN'
            if error:
                reading.error_message = error
        else:
            raw = {'complete': 'FINISHED', 'cancelled': 'STOPPED'}.get(state, state.upper())
            reading = generic_status('prusalink', raw, name, second + 1)
            reading.job_id = uid
        reading.progress_percent = progress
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
                           monitor=monitor, calls=calls, clock=clock, origin=clock.origin, moon=moon, engine=case.engine)


@both_databases
def test_live_loop_recovers_once(lane, caplog):
    caplog.set_level(logging.INFO)
    lane.poll(0, loop=True)
    lane.poll(1, 'paused', loop=True)
    lane.poll(4, loop=True)
    assert not lane.rows()
    job_faults.notify.assert_not_called()
    job_timeline.enqueue.assert_not_called()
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
def test_still_paused_after_recovery(lane):
    order = []
    lane.alerts.side_effect = lambda *args, **kw: order.append('started')
    job_faults.notify.side_effect = lambda pid, kind, *args, **kw: order.append(kind)
    lane.poll(0)
    lane.poll(1, 'paused', error='Filament')
    lane.poll(2, 'paused')
    assert not order
    lane.outage.error = None
    lane.poll(5, 'paused')
    lane.poll(6, 'paused')
    row, = lane.rows()
    assert order == ['started', 'paused']
    assert job_faults.notify.call_args.kwargs['occurred'] == lane.origin + timedelta(seconds=1)
    item, = [call.args[0] for call in job_timeline.enqueue.call_args_list]
    assert item['kind'] == 'paused' and item['resolve_attempt'] == row.id
    assert item['occurred'] == lane.origin + timedelta(seconds=1)
    assert item['context'] == {'filename': 'A.gcode', 'pause_reason': 'Filament' if lane.moon else ''}


@both_databases
@pytest.mark.parametrize('state,second', [('printing', 3), ('printing', 5), ('complete', 3)])
def test_pause_cleared_before_delivery(lane, state, second):
    lane.poll(0)
    lane.poll(1, 'paused')
    job_timeline.for_printer(59, 'runout', code='EMPTY')
    if second < 5:
        lane.poll(second, state)
    lane.outage.error = None
    lane.poll(5, state)
    assert len(lane.starts) == 1
    assert not any(c.args[1] in ('paused', 'runout') for c in job_faults.notify.call_args_list)
    assert not any(c.args[0]['kind'] in ('paused', 'runout') for c in job_timeline.enqueue.call_args_list)


@both_databases
def test_replacement_first_seen_paused(lane):
    lane.poll(0)
    lane.poll(1, 'paused')
    lane.poll(2, 'paused', name='B.gcode', uid=2)
    lane.outage.error = None
    lane.poll(5, 'paused', name='B.gcode', uid=2)
    first, second = lane.rows()
    job_faults.notify.assert_called_once()
    assert job_faults.notify.call_args.kwargs['context']['filename'] == 'B.gcode'
    assert job_timeline.enqueue.call_args.args[0]['resolve_attempt'] == second.id


@both_databases
@pytest.mark.parametrize('lane', ['moonraker'], indirect=True)
def test_filament_sensor_runout_during_stall(lane):
    lane.poll(0)
    lane.monitor._prev_filament_detected = True
    reading = moonraker_status('printing', 'A.gcode', 2)
    reading.filament_detected = False
    lane.clock.seconds = 1
    lane.monitor._process_status(reading)
    job_faults.notify.assert_not_called()
    lane.clock.seconds = 5
    lane.outage.error = None
    lane.monitor._process_status(reading)
    lane.monitor._process_status(reading)
    job_faults.notify.assert_called_once()
    assert job_faults.notify.call_args.args[:2] == (59, 'runout')
    assert job_faults.notify.call_args.kwargs['occurred'] == lane.origin + timedelta(seconds=1)


@both_databases
def test_latest_runout_and_pause_belong_to_replacement(lane):
    lane.poll(0)
    lane.poll(1, 'paused')
    job_timeline.for_printer(59, 'runout', code='OLD')
    lane.poll(2, name='B.gcode', uid=2)
    job_timeline.for_printer(59, 'runout', code='EARLY')
    lane.clock.seconds = 3
    job_timeline.for_printer(59, 'runout', code='EMPTY', detail={'slot': 2})
    lane.poll(4, 'paused', name='B.gcode', uid=2)
    lane.outage.error = None
    lane.poll(10, 'paused', name='B.gcode', uid=2)
    first, second = lane.rows()
    assert [c.args[1] for c in job_faults.notify.call_args_list] == ['runout', 'paused']
    runout, pause = [c.args[0] for c in job_timeline.enqueue.call_args_list]
    assert runout['resolve_attempt'] == pause['resolve_attempt'] == second.id
    assert runout['occurred'] == lane.origin + timedelta(seconds=3)
    assert runout['code'] == 'EMPTY' and runout['detail'] == '{"slot": 2}'
    assert pause['context']['filename'] == 'B.gcode'


@both_databases
@pytest.mark.parametrize('refused', [True, False])
def test_pause_after_untracked_start(lane, refused):
    from core.attempt_start_plan import StartRefused
    lane.outage.error = sqlite3.IntegrityError()
    lane.poll(0)
    lane.poll(1, 'paused')
    if refused:
        lane.outage.error = StartRefused()
    for second in (5, 15, 35, 65, 95):
        lane.poll(second, 'paused')
    assert not lane.rows() and not pending_print_ends.start_pending(59)
    job_faults.notify.assert_called_once()
    assert job_faults.notify.call_args.args[:2] == (59, 'paused')
    assert job_faults.notify.call_args.kwargs['occurred'] == lane.origin + timedelta(seconds=1)


@both_databases
def test_delayed_attention_cannot_claim_next_print(lane, monkeypatch):
    lane.poll(0)
    lane.poll(1, 'paused')
    lane.outage.error = None
    lane.poll(5, 'paused')
    call = job_faults.notify.call_args
    lane.poll(6, 'complete')
    lane.poll(7, name='B.gcode', uid=2)
    assert [row.status for row in lane.rows()] == ['completed', 'running']
    monkeypatch.setattr(job_faults, 'stage', Mock(return_value=None))
    monkeypatch.setattr(job_faults, '_last_logged', {})
    job_faults._notify(*call.args, **call.kwargs)
    job_faults.stage.assert_not_called()


@both_databases
def test_linked_pause_when_timeline_drains_first(lane, monkeypatch):
    from core.registry import registry
    from modules.notifications import alert_dispatcher
    from modules.orders.production import OrderFulfillmentService
    monkeypatch.setitem(registry._providers, 'OrderFulfillmentProvider', OrderFulfillmentService())
    accept = Mock(return_value=(True, 'Accepted'))
    monkeypatch.setattr(dispatch, '_dispatch_moonraker' if lane.moon else '_dispatch_prusalink', accept)
    assert dispatch.dispatch_job(59, 53)[0]
    name = accept.call_args.args[2]
    monkeypatch.setattr(job_timeline, 'for_attempt', for_attempt)
    lane.poll(0, name=name)
    lane.poll(1, 'paused', name=name)
    lane.outage.error = None
    lane.poll(10, 'paused', name=name)
    row, = lane.rows()
    assert row.scheduled_job_id == 53 and lane.alerts.call_count == 1

    # Let history claim the fault before the independent attention worker.
    staged = Mock(return_value=None)
    monkeypatch.setattr(alert_dispatcher, 'stage_alert', staged)
    monkeypatch.setattr(job_faults, '_last_logged', {})
    from sqlalchemy import create_engine
    monkeypatch.setattr('core.database_config.create_database_engine', lambda url, **kw: create_engine(url))
    writer = job_timeline.TimelineWriter(lane.engine.url)
    try:
        for call in job_timeline.enqueue.call_args_list:
            writer.enqueue(call.args[0])
    finally:
        writer.close()
    with lane.engine.connect() as db:
        timeline = db.exec_driver_sql('SELECT kind, occurred_at, print_attempt_uid FROM job_timeline_events '
                                      "WHERE job_id=53 AND kind IN ('started', 'paused') ORDER BY occurred_at").all()
    assert [r.kind for r in timeline] == ['started', 'paused']
    assert as_utc_datetime(timeline[1].occurred_at) == lane.origin + timedelta(seconds=1)
    assert timeline[0].print_attempt_uid == timeline[1].print_attempt_uid
    call = job_faults.notify.call_args
    job_faults._notify(*call.args, **call.kwargs)
    staged.assert_called_once()
    assert staged.call_args.kwargs['job_id'] == 53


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


SHARED = ['octoprint', 'elegoo', 'anycubic_lan', 'ultimaker', 'raise3d', 'elegoo_cc2']


def shared_monitor(lane, protocol):
    from modules.printers.monitors import (
        anycubic_lan_monitor, elegoo_cc2_monitor, elegoo_monitor, octoprint_monitor, raise3d_monitor, ultimaker_monitor,
    )
    from modules.printers.parsing.raise3d import Raise3DState, Raise3DStatus

    with lane.engine.begin() as conn:
        conn.execute(text('UPDATE printers SET api_type=:protocol WHERE id=59'), {'protocol': protocol})
    if protocol == 'elegoo_cc2':
        monitor = elegoo_cc2_monitor.Monitor(59, '127.0.0.1', '')
        monitor.session = SimpleNamespace(client_id='owned')

        def poll(state='PRINTING', name='A.gcode'):
            monitor.lifecycle(state, {'uuid': 'part' if name == 'A.gcode' else name, 'filename': name},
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
        monitor._try_dispatch = Mock()

        def poll(state='PRINTING', name=None):
            uid = name or ''
            name = 'A.gcode' if name is None else name
            if protocol == 'raise3d':
                status = Raise3DStatus(state=Raise3DState[state], internal_state=state, filename=name,
                                       job_id=uid, job_state='completed' if state == 'IDLE' else '')
            else:
                status = generic_status(protocol, state, name, 2)
                if protocol == 'ultimaker' and uid:
                    status.job_uuid = name
                    status.finished = state == 'IDLE'
                if state == 'IDLE':
                    status.progress_percent = 100
            monitor._process_status(status)
    return poll


@both_databases
@pytest.mark.parametrize('lane', ['prusalink'], indirect=True)
@pytest.mark.parametrize('protocol', SHARED)
def test_shared_pause_during_stall(lane, protocol):
    poll = shared_monitor(lane, protocol)
    poll()
    lane.clock.seconds = 1
    poll('PAUSED')
    job_faults.notify.assert_not_called()
    lane.clock.seconds = 5
    lane.outage.error = None
    poll('PAUSED')
    poll('PAUSED')
    row, = lane.rows()
    job_faults.notify.assert_called_once()
    assert job_faults.notify.call_args.args[:2] == (59, 'paused')
    assert job_timeline.enqueue.call_args.args[0]['resolve_attempt'] == row.id


@both_databases
@pytest.mark.parametrize('lane', ['prusalink'], indirect=True)
@pytest.mark.parametrize('protocol', SHARED)
def test_other_shared_monitors(lane, protocol):
    poll = shared_monitor(lane, protocol)
    poll()
    assert not lane.rows()
    lane.clock.seconds = 5
    lane.outage.error = None
    poll()
    row, = lane.rows()
    assert row.id == job_events._active_print_jobs[59]
    assert as_utc_datetime(row.started_at) == lane.origin
    assert len(lane.starts) == 1 and lane.alerts.call_count == 0


@both_databases
@pytest.mark.parametrize('protocol', SHARED)
@pytest.mark.parametrize('lane', ['prusalink'], indirect=True)
def test_shared_sequence(lane, protocol, monkeypatch):
    poll = shared_monitor(lane, protocol)
    terminal = 'IDLE' if protocol in ('raise3d', 'ultimaker', 'octoprint') else 'FINISHED'
    poll('IDLE', '')
    lane.outage.error = None
    poll('PRINTING', 'A.gcode')
    with monkeypatch.context() as patch:
        patch.setattr(job_events, 'job_completed', Mock(side_effect=ConnectionError))
        lane.clock.seconds = 1
        poll(terminal, 'A.gcode')
        lane.clock.seconds = 2
        poll('PRINTING', 'B.gcode')
        lane.clock.seconds = 3
        poll('PAUSED', 'B.gcode')
        lane.clock.seconds = 4
        poll(terminal, 'B.gcode')
        lane.clock.seconds = 5
        poll('PRINTING', 'C.gcode')
        assert pending_print_ends.pending(59)
        assert pending_print_ends.start_pending(59)
        assert len(lane.rows()) == 1
    lane.clock.seconds = 20
    poll('PRINTING', 'C.gcode')
    assert_sequence(lane, [0, 1, 2, 4, 5])


def assert_sequence(lane, seconds):
    rows = lane.rows()
    assert [(r.filename, r.status) for r in rows] == [
        ('A.gcode', 'completed'), ('B.gcode', 'completed'), ('C.gcode', 'running')]
    assert [as_utc_datetime(t) for r in rows for t in (r.started_at, r.ended_at) if t is not None] == [
        lane.origin + timedelta(seconds=i) for i in seconds]
    assert [e.data['print_job_id'] for e in lane.starts] == [r.id for r in rows]
    assert [call.kwargs['metadata']['print_job_id'] for call in lane.alerts.call_args_list] == [r.id for r in rows]


@both_databases
def test_live_loop_sequence(lane, monkeypatch):
    if not lane.moon:
        lane.outage.error = None
    lane.poll(0, loop=True)
    lane.outage.error = None
    with monkeypatch.context() as patch:
        failed = Mock(side_effect=ConnectionError)
        if lane.moon:
            patch.setattr(lane.monitor, '_job_ended', failed)
        else:
            patch.setattr(job_events, 'job_completed', failed)
        lane.poll(5, 'complete', loop=True)
        assert pending_print_ends.pending(59)
        first, = lane.rows()
        dispatch_idle = Mock()
        assert pending_print_ends.defer_dispatch(59, dispatch_idle)
        lane.poll(6, name='B.gcode', uid=2, loop=True, progress=48)
        lane.poll(7, 'paused', name='B.gcode', uid=2, loop=True)
        lane.poll(8, 'complete', name='B.gcode', uid=2, loop=True)
        lane.poll(9, name='C.gcode', uid=3, loop=True, progress=9)
        assert lane.rows() == [first]
        assert failed.call_count == 2
        assert pending_print_ends.start_pending(59)
        job_faults.notify.assert_not_called()
        job_timeline.enqueue.assert_not_called()
    lane.poll(20, name='C.gcode', uid=3, loop=True)
    assert_sequence(lane, [0, 5, 6, 8, 9])
    dispatch_idle.assert_not_called()
    if not lane.moon:
        with lane.engine.connect() as conn:
            assert conn.exec_driver_sql('SELECT job_id FROM print_jobs WHERE printer_id=59 ORDER BY id').scalars().all() == [
                'prusalink_1', 'prusalink_2', 'prusalink_3']


@both_databases
@pytest.mark.parametrize('lane', ['moonraker'], indirect=True)
def test_deferred_education_end_suppresses_dispatch(lane, monkeypatch):
    monkeypatch.setattr(pending_print_ends, 'Thread', lambda target, daemon: SimpleNamespace(start=target))
    lane.poll(0)
    lane.poll(1, 'complete')
    lane.outage.error = None
    with monkeypatch.context() as patch:
        patch.setattr(lane.monitor, '_job_ended', Mock(side_effect=ConnectionError))
        lane.poll(5, 'complete')
    suppressed = Mock(return_value=True)
    monkeypatch.setattr(lane.monitor, '_job_ended', suppressed)
    lane.poll(10, 'complete')
    suppressed.assert_called_once()
    lane.monitor._try_dispatch.assert_not_called()


@both_databases
@pytest.mark.parametrize('lane', ['moonraker'], indirect=True)
def test_deferred_klipper_error_once(lane, monkeypatch):
    lane.poll(0)
    lane.poll(1, 'error', error='A heater fault')
    lane.outage.error = None
    with monkeypatch.context() as patch:
        patch.setattr(lane.monitor, '_job_ended', Mock(side_effect=ConnectionError))
        lane.poll(5, 'error', error='later')
    lane.poll(10, name='B.gcode')
    lane.poll(11, name='B.gcode')
    assert [(row.filename, row.status) for row in lane.rows()] == [('A.gcode', 'failed'), ('B.gcode', 'running')]
    errors = [c.kwargs for c in event_dispatcher.record_error.call_args_list if c.kwargs['error_code'] == 'KLIPPER_ERROR']
    assert errors == [dict(printer_id=59, error_code='KLIPPER_ERROR', error_message='A heater fault',
                           source='klipper', severity='error', create_alert=False, history=True)]


@both_databases
@pytest.mark.parametrize('lane', ['moonraker', 'prusalink'], indirect=True, ids=['moonraker', 'elegoo_cc2'])
def test_unknown_saves_only_confirmed_end(lane):
    if lane.moon:
        def poll(state):
            lane.poll(lane.clock.seconds, state.lower())
    else:
        poll = shared_monitor(lane, 'elegoo_cc2')
    poll('PRINTING')
    lane.clock.seconds = 1
    poll('UNKNOWN')
    lane.clock.seconds = 2
    poll('complete' if lane.moon else 'FINISHED')
    lane.clock.seconds = 5
    lane.outage.error = None
    poll('UNKNOWN')
    row, = lane.rows()
    assert row.status == 'completed'
    assert as_utc_datetime(row.ended_at) == lane.origin + timedelta(seconds=2)


@both_databases
def test_auto_off_rechecks_start_after_reads(lane, monkeypatch):
    check = Mock(side_effect=[False, True])
    monkeypatch.setattr(pending_print_ends, 'start_pending', check)
    assert not smart_plug._auto_off_safe(59)


@both_databases
@pytest.mark.parametrize('lane', ['moonraker'], indirect=True)
@pytest.mark.parametrize('refused', [True, False])
def test_dispatch_after_untracked_start(lane, refused, monkeypatch):
    from core.attempt_start_plan import StartRefused
    from core.economic_source_creation import SourceCreationError
    monkeypatch.setattr(pending_print_ends, 'Thread', lambda target, daemon: SimpleNamespace(start=target))
    lane.outage.error = SourceCreationError()
    lane.poll(0)
    lane.poll(1, 'complete')
    if refused:
        lane.outage.error = StartRefused()
    for second in (5, 15, 35, 65, 95):
        lane.poll(second, 'complete')
    assert len(lane.calls) == (2 if refused else 5)
    assert not pending_print_ends.start_pending(59) and not lane.rows()
    lane.monitor._try_dispatch.assert_called_once()


@both_databases
def test_reserved_resume_refused_by_held_claim(lane, monkeypatch, caplog):
    from core.registry import registry
    from modules.orders.production import OrderFulfillmentService
    monkeypatch.setitem(registry._providers, 'OrderFulfillmentProvider', OrderFulfillmentService())
    accept = Mock(return_value=(True, 'Accepted'))
    monkeypatch.setattr(dispatch, '_dispatch_moonraker' if lane.moon else '_dispatch_prusalink', accept)
    assert dispatch.dispatch_job(59, 53)[0]
    name = accept.call_args.args[2]
    lane.outage.error = None
    lane.poll(0, name=name)
    first, = lane.rows()
    with lane.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE jobs SET status='completed' WHERE id=53")
        assert conn.exec_driver_sql('SELECT COUNT(*) FROM printer_dispatch_claims WHERE printer_id=59').scalar_one() == 1
    if lane.moon:
        lane.monitor._current_job_db_id = None
        assert lane.monitor._job_started(moonraker_status('printing', name)) is None
    else:
        assert job_events.on_print_start(59, name, witnessed=True) is None
    assert 'receipt_bound_resume_refused' in caplog.text
    assert not pending_print_ends.start_pending(59)
    assert lane.rows() == [first] and len(lane.calls) == 2


@pytest.mark.parametrize('printer_id', [59, 59])
def test_pending_boundaries_do_not_leak_between_tests(printer_id):
    # Each case leaves a stalled end and the next start for the same printer.
    assert not pending_print_ends.pending(printer_id)
    assert not pending_print_ends.start_pending(printer_id)
    offline = Mock(side_effect=ConnectionError)
    pending_print_ends.observe(printer_id, 1, offline, offline)
    pending_print_ends.record_start(printer_id, 'B', None, offline, Mock(), Mock())
    assert pending_print_ends.pending(printer_id)
    assert pending_print_ends.start_pending(printer_id)


def test_end_attached_at_removal(monkeypatch):
    finish = Mock()
    lock = pending_print_ends._lock

    class AttachBeforeLock:
        def __enter__(self):
            monkeypatch.setattr(pending_print_ends, '_lock', lock)
            assert pending_print_ends.keep_end(59, finish)
            lock.acquire()

        def __exit__(self, *args):
            lock.release()

    def publish(result):
        monkeypatch.setattr(pending_print_ends, '_lock', AttachBeforeLock())

    pending_print_ends.record_start(59, 'A', None, lambda: SimpleNamespace(id=1), publish, Mock())
    finish.assert_called_once()
    assert finish.call_args.args[0] == 1
    assert not pending_print_ends.start_pending(59)


def test_end_callback_failure_unblocks_queue():
    second = Mock()

    def write():
        def broken(identifier, observed):
            raise RuntimeError()
        assert pending_print_ends.keep_end(59, broken)
        pending_print_ends.record_start(59, 'B', None, lambda: SimpleNamespace(id=2), second, Mock())
        return SimpleNamespace(id=1)

    pending_print_ends.record_start(59, 'A', None, write, Mock(), Mock())
    second.assert_called_once()
    assert not pending_print_ends.start_pending(59)


@both_databases
@pytest.mark.parametrize('lane', ['prusalink'], indirect=True)
@pytest.mark.parametrize('protocol', ['raise3d', 'ultimaker'])
def test_inline_replacement_keeps_first_observation(lane, protocol, monkeypatch):
    poll = shared_monitor(lane, protocol)
    lane.outage.error = None
    poll('PRINTING', 'A.gcode')
    with monkeypatch.context() as patch:
        cancel = Mock(side_effect=ConnectionError)
        patch.setattr(job_events, 'job_cancelled', cancel)
        lane.clock.seconds = 1
        poll('PRINTING', 'B.gcode')
        cancel.assert_called_once()
        assert pending_print_ends.start_pending(59)
        lane.clock.seconds = 2
        poll('IDLE', 'B.gcode')
    lane.clock.seconds = 10
    poll('IDLE', 'B.gcode')
    first, second = lane.rows()
    assert (first.filename, first.status) == ('A.gcode', 'cancelled')
    assert (second.filename, second.status) == ('B.gcode', 'completed')
    assert as_utc_datetime(first.ended_at) == as_utc_datetime(second.started_at) == lane.origin + timedelta(seconds=1)
    assert as_utc_datetime(second.ended_at) == lane.origin + timedelta(seconds=2)
