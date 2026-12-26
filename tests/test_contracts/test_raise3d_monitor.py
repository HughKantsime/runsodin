"""RaiseTouch replays through the real print lifecycle, SQLite and fleet loop."""
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from sqlalchemy import text

from core import crypto
from modules.printers.monitors import raise3d_monitor as module
from tests.support.octoprint_http import Reply
from tests.support.raise3d_http import HOST, JOB, LOGIN, STATE, SYSTEM, raise_http, replay
from tests.test_contracts.test_cert_A_harness import bind_engine, fernet_env, review_db  # noqa: F401


@pytest.fixture
def world(review_db, fernet_env, raise_http, monkeypatch):
    from modules.notifications import job_events
    from modules.printers.monitors import live_state
    engine = review_db.get_bind()
    bind_engine(monkeypatch, engine)
    review_db.execute(text(
        "INSERT INTO printers(id,name,model,is_active,api_type,api_host,api_key,org_id,shared,gcode_state,slot_count,"
        "tags,timelapse_enabled,camera_enabled) VALUES "
        "(501,'Fixture',NULL,1,'raise3d',:host,:key,1,0,'IDLE',1,'[]',0,1)"),
        {'host': HOST, 'key': crypto.encrypt('abc')})
    review_db.commit()
    http = raise_http
    events, states = [], []
    monkeypatch.setattr(module, 'ws_push', lambda kind, payload: events.append(payload))
    monkeypatch.setattr(module, 'republish_telemetry', lambda *args: None)
    monkeypatch.setattr(job_events, '_active_print_jobs', {})
    monkeypatch.setattr(live_state, 'publisher', lambda *args: SimpleNamespace(
        publish=lambda begin, pid, state, **kw: states.append(state)))
    monkeypatch.setattr(module.monitor_events(), 'discover_camera', lambda *a: pytest.fail('camera discovery'))

    def restart():
        job_events._active_print_jobs.clear()
        _, args = module._inventory()[501]
        return module._session(501, *args)

    monitor = restart()

    def run(count, after=lambda poll: None):
        polls = 0

        def sleep(seconds):
            nonlocal polls
            assert seconds == 10
            polls += 1
            http.now += seconds
            after(polls)
            if polls >= count:
                monitor._running = False
        monkeypatch.setattr(module, 'time', SimpleNamespace(time=lambda: http.now, sleep=sleep))
        monitor._running = True
        monitor.run()

    def row():
        with engine.connect() as conn:
            return conn.execute(text('SELECT gcode_state, print_stage, last_seen, camera_url, nozzle_temp, bed_temp '
                                     'FROM printers WHERE id=501')).one()

    def jobs():
        with engine.connect() as conn:
            return conn.execute(text('SELECT status, progress_percent, job_id FROM print_jobs '
                                     'WHERE printer_id=501 ORDER BY id')).all()

    def report(running, job, **extra):
        http.routes['GET', STATE] = Reply(200, {'status': 1, 'data': {'running_status': running}})
        data = {'job_id': 43, 'file_name': 'gear.gcode', 'job_status': job, **extra} if job else None
        http.routes['GET', JOB] = Reply(200, {'status': 1, 'data': data})

    return SimpleNamespace(db=review_db, engine=engine, http=http, events=events, states=states, restart=restart,
                           run=run, jobs=jobs, row=row, report=report, monitor=monitor)


def test_start_progress_completion_telemetry_and_no_camera(world):
    def after(poll):
        if poll == 1:
            world.report('running', 'running', print_progress=81)
        if poll == 2:
            replay(world.http, 'completed')
    world.run(4, after)
    assert world.jobs() == [('completed', 81, 'raise3d_43')]
    row = world.row()
    assert row[:2] == ('IDLE', 'Finished') and row.last_seen and row.camera_url is None
    assert (row.nozzle_temp, row.bed_temp) == (214, 59)
    assert world.db.execute(text('SELECT nozzle_temp,bed_temp,nozzle_target,bed_target FROM printer_telemetry '
                                 'WHERE printer_id=501')).all() == [(214, 59, 215, 60)]
    assert world.db.scalar(text('SELECT version FROM printer_firmware WHERE printer_id=501')) == '1.2'
    assert world.events[0] == dict(printer_id=501, state='PRINTING', progress=42, remaining_min=14,
                                   nozzle_temp=214, nozzle_target=215, bed_temp=59, bed_target=60,
                                   current_layer=None, total_layers=None, fan_speed=None)
    assert world.events[-1]['progress'] is None
    assert world.states == ['PRINTING', 'PRINTING', 'IDLE', 'IDLE']
    assert all(r.method == 'GET' and 'camera' not in r.path for r in world.http.requests)


def test_stopped_job_is_cancelled(world):
    world.run(2, lambda _: world.report('idle', 'stopped'))
    assert world.jobs() == [('cancelled', 42, 'raise3d_43')]


def test_unknown_never_starts_or_finishes_a_job(world):
    world.report('busy', None)
    world.run(1)
    assert world.row().gcode_state == 'UNKNOWN' and not world.row().last_seen
    assert not world.jobs() and not world.states and not world.events
    world.report('running', 'running')
    world.run(2, lambda _: world.report('idle', 'running'))
    assert world.jobs()[0].status == 'running'
    assert world.states == ['PRINTING'] and world.row().gcode_state == 'UNKNOWN'


def test_three_failed_polls_then_recovery(world):
    world.http.routes['GET', STATE] = TimeoutError()
    readings = []

    def after(poll):
        readings.append(world.row().gcode_state)
        if poll == 3:
            replay(world.http, 'running')
    world.run(4, after)
    assert readings == ['IDLE', 'IDLE', 'OFFLINE', 'PRINTING']
    assert world.row().last_seen and len(world.jobs()) == 1


@pytest.mark.parametrize("path", [LOGIN, SYSTEM, STATE])
def test_connection_issue_survives_login_lease_and_unknown_state(world, path):
    accepted = world.http.routes['GET', path]
    world.http.routes['GET', path] = Reply(200, {'status': 0}) if path == LOGIN else Reply(401, {})
    issues = []
    logins = []

    def after(poll):
        issues.append(world.db.scalar(text('SELECT connection_issue FROM printers WHERE id=501')))
        logins.append(sum(r.path == LOGIN for r in world.http.requests))
        if poll == 1:
            world.http.routes['GET', path] = accepted
            world.report('busy', None)
        if poll == 4:
            replay(world.http, 'running')

    world.run(5, after)
    assert issues == ['auth', 'auth', 'auth', 'auth', None]
    # A refusal after a successful identity read retries the cached session once.
    initial = 2 if path == STATE else 1
    assert logins == [initial] * 3 + [initial + 1] * 2
    assert world.row().gcode_state == 'PRINTING'


@pytest.mark.parametrize("path", [STATE, JOB])
def test_connection_issue_clears_on_unreachable_read(world, path):
    world.db.execute(text("UPDATE printers SET connection_issue='auth' WHERE id=501"))
    world.db.commit()
    world.http.routes['GET', path] = TimeoutError()
    world.run(1)
    assert world.db.scalar(text('SELECT connection_issue FROM printers WHERE id=501')) is None


def test_raise3d_healthy_polls_skip_connection_issue(world, monkeypatch):
    issues = Mock(wraps=module.connection_issue)
    monkeypatch.setattr(module, 'connection_issue', issues)

    def after(poll):
        if poll == 4:
            world.http.routes['GET', STATE] = Reply(401, {})
        if poll in (5, 6):
            world.http.now += 30  # let the failed sign-in lease expire
        if poll == 6:
            replay(world.http, 'running')

    world.run(10, after)
    assert world.states == ['PRINTING'] * 8
    assert issues.mock_calls == [call.clear(501), call.on_failure(501, 'auth'),
                                 call.on_failure(501, 'auth'), call.clear(501)]


def test_raise3d_retries_failed_clear_once(world, monkeypatch):
    world.db.execute(text("UPDATE printers SET connection_issue='auth' WHERE id=501"))
    world.db.commit()
    get_db = Mock(side_effect=[RuntimeError(), module.connection_issue.get_db()])
    monkeypatch.setattr(module.connection_issue, 'get_db', get_db)
    issues = []
    world.run(3, lambda _: issues.append(world.db.scalar(text('SELECT connection_issue FROM printers WHERE id=501'))))
    assert world.states == ['PRINTING'] * 3
    assert issues == ['auth', None, None]
    assert get_db.call_count == 2


def test_fresh_session_refusal_stays_offline_until_a_reading(world):
    world.http.routes['GET', SYSTEM] = Reply(401, {})
    readings = []
    logins = []

    def after(poll):
        readings.append(world.row().gcode_state)
        logins.append(sum(r.path == LOGIN for r in world.http.requests))
        if poll == 6:
            replay(world.http, 'running')

    world.run(7, after)
    assert logins == [1, 1, 1, 2, 2, 2, 3]
    assert readings == ['IDLE', 'IDLE', 'OFFLINE', 'OFFLINE', 'OFFLINE', 'OFFLINE', 'PRINTING']
    assert world.states == ['PRINTING']


def test_job_error_cannot_end_a_running_print(world):
    world.run(1)
    world.report('idle', None)
    world.http.routes['GET', JOB] = Reply(200, {'status': 0, 'error': {'code': 500}})
    world.run(1)
    assert world.row().gcode_state == 'UNKNOWN'
    assert world.jobs() == [('running', 42, 'raise3d_43')]


def test_partial_polls_clear_stale_temperatures_without_going_offline(world):
    world.run(1)
    assert (world.row().bed_temp, world.row().nozzle_temp) == (59, 214)
    world.http.routes['GET', '/v1/printer/basic'] = Reply(404, {})
    world.http.routes['GET', '/v1/printer/nozzle1'] = Reply(200, {'status': 0})
    world.run(3)
    assert world.row().gcode_state == 'PRINTING'
    assert world.row().bed_temp is world.row().nozzle_temp is None
    assert world.events[-1]['bed_target'] is world.events[-1]['nozzle_target'] is None
    world.http.routes['GET', JOB] = TimeoutError()
    world.run(3)
    assert world.row().gcode_state == 'UNKNOWN'
    assert world.jobs()[0].status == 'running'


@pytest.mark.parametrize('first', ['paused', 'running', 'completed', 'stopped'])
def test_restart_reconciles_the_same_physical_job(world, first):
    world.run(1)
    world.http.now += 31
    restarted = world.restart()
    world.report('idle' if first == 'stopped' else first, first)
    restarted._process_status(restarted.client.get_status())
    if first in ('paused', 'running'):
        world.report('running', 'running', print_progress=65)
        restarted._process_status(restarted.client.get_status())
        replay(world.http, 'completed')
        restarted._process_status(restarted.client.get_status())
    assert [j.status for j in world.jobs()] == ['cancelled' if first == 'stopped' else 'completed']


@pytest.mark.parametrize('case', ['null', '404', 'error', 'no_reported_id', 'no_stored_id', 'different_id'])
def test_restart_closes_unconfirmed_print_without_a_terminal_event(world, monkeypatch, case):
    from core import events
    from core.event_bus import get_event_bus
    from core.restart_questions import ENDED_UNKNOWN
    if case == 'no_stored_id':
        world.report('running', 'running', job_id=None)
    world.run(1)
    assert world.jobs()[0].status == 'running'
    restarted = world.restart()
    published = []
    monkeypatch.setattr(get_event_bus(), 'publish', lambda event: published.append(event.event_type))
    world.report('error' if case == 'error' else 'idle', None)
    if case == '404':
        world.http.routes['GET', JOB] = Reply(404, {})
    elif case in ('no_reported_id', 'no_stored_id', 'different_id'):
        job_id = {'no_reported_id': None, 'no_stored_id': 43, 'different_id': 44}[case]
        world.report('idle', 'completed', job_id=job_id)
    restarted._process_status(restarted.client.get_status())
    assert world.row().gcode_state == ('ERROR' if case == 'error' else 'IDLE')
    assert world.db.execute(text('SELECT status,ended_at,error_code FROM print_jobs WHERE printer_id=501')).one() == (
        'cancelled', None, ENDED_UNKNOWN)
    assert not {events.JOB_COMPLETED, events.JOB_FAILED, events.JOB_CANCELLED}.intersection(published)
    if case == 'error':
        assert world.db.scalar(text("SELECT COUNT(*) FROM hms_error_history WHERE printer_id=501 AND source='raise3d'")) == 1


def test_first_idle_without_running_print_leaves_history_alone(world):
    world.report('idle', None)
    world.run(1)
    assert world.row().gcode_state == 'IDLE' and world.row().last_seen
    assert not world.jobs()
    assert not world.db.scalar(text("SELECT COUNT(*) FROM system_config WHERE key LIKE 'restart_print:%'"))


def test_other_job_cannot_prove_success_after_a_gap(world):
    world.run(2, lambda _: world.report('completed', 'completed', job_id=44))
    assert world.jobs()[0].status == 'cancelled'


def test_retirement_ignores_late_readings(world):
    world.monitor.stop()
    world.monitor._process_status(world.monitor.client.get_status())
    assert not world.jobs() and not world.events


@pytest.mark.parametrize('allowed', [False, True])
def test_license_loop_only_starts_allowed_printers(world, monkeypatch, allowed):
    from core import license_monitor, license_lock
    stop = threading.Event()
    started = []
    monkeypatch.setattr(license_lock, 'enabled', lambda: True)
    monkeypatch.setattr('core.monitor_bootstrap.bootstrap_monitor_authority', lambda: None)
    monkeypatch.setattr(license_monitor.Retirement, 'start', lambda self, stop: self)
    monkeypatch.setattr(license_monitor.Retirement, 'current', lambda self: object())
    monkeypatch.setattr(license_lock, 'printer_allowed', lambda policy, pid, mode: allowed and pid == 501 and mode == 'M')
    monkeypatch.setattr(module.Raise3DMonitorThread, 'start', lambda self: started.append(self))
    monkeypatch.setattr(stop, 'wait', lambda seconds: stop.set())
    license_monitor.run_monitor_process(world.engine, module._inventory, module._session,
                                        module.start_raise3d_monitors, 'Raise3D', stop)
    assert [thread.printer_id for thread in started] == ([501] if allowed else [])
    assert all(thread._retired for thread in started)
    assert not world.http.requests


def diagnostic(world, monkeypatch):
    from modules.system import troubleshooting
    from modules.printers.models import Printer
    monkeypatch.setattr(troubleshooting, 'safe_destination', lambda host: (HOST, None))
    return troubleshooting.printer_checks(world.db.get(Printer, 501))


@pytest.mark.parametrize('case', ['firmware', 'job_id', 'envelope', 'state'])
def test_echoed_credentials_never_leave_the_adapter(world, monkeypatch, case):
    from modules.printers.adapters.raise3d import test_connection
    password = 'busy'
    session = '87'
    world.db.execute(text('UPDATE printers SET api_key=:key WHERE id=501'), {'key': crypto.encrypt(password)})
    world.db.commit()
    world.monitor.client = module.Raise3DPrinter(HOST, api_key=password)
    world.http.routes['GET', LOGIN] = Reply(200, {'status': 1, 'data': {'token': session}})
    if case == 'firmware':
        world.http.routes['GET', SYSTEM] = Reply(200, {'status': 1, 'data': {'firmware_version': 'busy'}})
    elif case == 'job_id':
        world.report('running', 'running', job_id=int(session))
    elif case == 'envelope':
        world.http.routes['GET', STATE] = Reply(200, {'status': int(session), 'error': {'code': session}})
    else:
        world.report(password, 'running')

    connection = test_connection(HOST, password)
    assert connection['success'] == (case != 'firmware')
    status = world.monitor.client.get_status()
    if case == 'envelope':
        assert status.state == module.Raise3DState.DISCONNECTED
        world.run(3)
        assert world.row().gcode_state == 'OFFLINE'
    else:
        assert status.internal_state == ('PRINTING' if case == 'firmware' else 'UNKNOWN')
        world.run(1)
    report = diagnostic(world, monkeypatch)['checks']
    reads = report[-1]['details']['raise3d_reads']
    assert reads['/printer/runningstatus']['http'] == 200
    versions = world.db.scalars(text('SELECT version FROM printer_firmware WHERE printer_id=501')).all()
    if case == 'firmware':
        assert not versions
    else:
        assert not world.jobs()
    for private in (password, session):
        assert private not in repr((status, connection, versions, world.jobs(), report, world.events))


@pytest.mark.parametrize('echo', [False, True])
def test_guided_diagnostic_includes_only_safe_read_shapes(world, monkeypatch, echo):
    world.http.routes['GET', SYSTEM] = Reply(200, {'status': 1, 'data': {
        'machine_name': 'Private machine', 'machine_ip': HOST, 'Serial_number': 'PrivateSerial',
        'firmware_version': 'PrivateVersion', 'token': 'synthetic-session-value' if echo else 'PrivateSession', 'nozzies_num': 2,
        'flag': True, 'extra': {'address': HOST}, 'empty': None, 'items': ['Private item']}})
    world.report('busy', 'running', print_progress=63.5, job_id='PrivateJob')
    result = diagnostic(world, monkeypatch)
    last = result['checks'][-1]
    assert last['status'] == ('fail' if echo else 'pass')
    reads = last['details']['raise3d_reads']
    assert [r.path for r in world.http.requests] == [LOGIN, SYSTEM, STATE, JOB, '/v1/printer/basic', '/v1/printer/nozzle1']
    assert all(r.method == 'GET' for r in world.http.requests)
    assert reads['/printer/system'] == {'http': 200, 'envelope_status': 1, 'data': 'object', 'keys': {
        'Serial_number': 'string', 'empty': 'null', 'extra': 'object', 'firmware_version': 'string',
        'flag': 'boolean', 'items': 'array', 'machine_ip': 'string', 'machine_name': 'string',
        'nozzies_num': 'number', 'token': 'string'}}
    assert reads['/printer/runningstatus']['running_status'] == 'busy'
    job = reads['/job/currentjob']
    assert job['keys']['file_name'] == 'string' and job['job_status'] == 'running'
    assert job['print_progress'] == 'above 1 to 100'
    for private in ('Private', HOST, 'synthetic-session-value', 'gear.gcode', '63.5'):
        assert private not in json.dumps(result)


def test_guided_diagnostic_keeps_reading_after_missing_job(world, monkeypatch):
    world.http.routes['GET', JOB] = Reply(404, {'status': 0, 'error': {'code': '404'}, 'data': None})
    last = diagnostic(world, monkeypatch)['checks'][-1]
    assert last['status'] == 'pass'
    reads = last['details']['raise3d_reads']
    assert reads['/job/currentjob'] == {'http': 404, 'envelope_status': 0, 'error_code': '404', 'data': 'null', 'keys': {}}
    assert reads['/printer/nozzle1']['keys']['nozzle_cur_temp'] == 'number'


@pytest.mark.parametrize('path,count', [(LOGIN, 1), (SYSTEM, 2), (STATE, 3), (JOB, 4)])
def test_guided_diagnostic_stops_at_first_silent_read(world, monkeypatch, path, count):
    world.http.routes['GET', path] = TimeoutError('private reply')
    last = diagnostic(world, monkeypatch)['checks'][-1]
    assert last['status'] == 'fail' and 'private reply' not in repr(last)
    assert len(world.http.requests) == count
    reads = last['details']['raise3d_reads']
    assert len(reads) == 5
    answered = max(0, count - 2)
    assert [r['http'] for r in reads.values()] == [200] * answered + ['no answer'] * (5 - answered)


def test_first_poll_after_connection_test_reads_identity_and_dual_nozzle(world):
    from modules.printers.adapters.raise3d import test_connection
    assert test_connection(HOST, 'abc')['success']
    world.run(1)
    assert world.row().gcode_state == 'PRINTING'
    assert world.http.requests[-1].path == '/v1/printer/nozzle2'
    assert world.db.scalar(text('SELECT version FROM printer_firmware WHERE printer_id=501')) == '1.2'
    slots = world.db.scalars(text("SELECT value FROM system_config WHERE key LIKE 'raise3d_login:%'")).all()
    assert len(slots) == 1 and 'synthetic-session-value' not in repr(slots)
    assert not world.db.scalar(text("SELECT COUNT(*) FROM system_config WHERE key LIKE 'cc2_wire:%'"))


def test_error_fails_active_print_and_records_history(world):
    world.run(2, lambda _: world.report('error', None))
    assert world.row().gcode_state == 'ERROR'
    assert [job.status for job in world.jobs()] == ['failed']
    assert world.db.scalar(text("SELECT COUNT(*) FROM hms_error_history WHERE printer_id=501 AND source='raise3d'")) == 1
