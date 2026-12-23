"""RaiseTouch replays through the real print lifecycle, SQLite and fleet loop."""
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from core import crypto
from modules.printers.monitors import raise3d_monitor as module
from tests.support.octoprint_http import Reply
from tests.support.raise3d_http import HOST, JOB, STATE, SYSTEM, raise_http, replay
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


def test_guided_diagnostic_only_reads_identity(world, monkeypatch):
    from modules.system import troubleshooting
    from modules.printers.models import Printer
    monkeypatch.setattr(troubleshooting, 'safe_destination', lambda host: (HOST, None))
    result = troubleshooting.printer_checks(world.db.get(Printer, 501))
    assert result['checks'][-1]['status'] == 'pass'
    assert [r.path for r in world.http.requests] == ['/v1/login', SYSTEM]
    assert 'synthetic-session-value' not in repr(result)


def test_recovery_after_connection_test_retries_identity_and_dual_nozzle(world):
    from modules.printers.adapters.raise3d import test_connection
    assert test_connection(HOST, 'abc')['success']
    world.http.now += 15
    world.run(3)
    assert world.row().gcode_state == 'PRINTING'
    assert world.http.requests[-1].path == '/v1/printer/nozzle2'
    assert world.db.scalar(text('SELECT version FROM printer_firmware WHERE printer_id=501')) == '1.2'
    slots = world.db.scalars(text("SELECT value FROM system_config WHERE key LIKE 'cc2_wire:%'")).all()
    assert len(slots) == 1 and 'synthetic-session-value' not in repr(slots)


def test_error_fails_active_print_and_records_history(world):
    world.run(2, lambda _: world.report('error', None))
    assert world.row().gcode_state == 'ERROR'
    assert [job.status for job in world.jobs()] == ['failed']
    assert world.db.scalar(text("SELECT COUNT(*) FROM hms_error_history WHERE printer_id=501 AND source='raise3d'")) == 1
