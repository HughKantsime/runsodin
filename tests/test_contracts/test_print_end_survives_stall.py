"""Terminal observations under real write contention, with no printer or provider I/O."""
import logging
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text

from core import db_utils, event_bus, job_timeline, pending_print_ends
from core.db_compat import as_utc_datetime
from modules.archives import archive
from modules.notifications import alert_dispatch, event_dispatcher, job_events
from modules.printers import dispatch, quiet_dispatch
from modules.printers.monitors import mqtt_printer, prusalink_monitor
from tests.test_contracts.test_ams_print_total import attempt, start
from tests.test_contracts.test_attempt_observed_trays import monitor_database
from tests.test_contracts.test_monitor_restart_reconciliation import OUTCOMES, ams_report, generic_status, packet
from tests.test_contracts.test_spool_rfid_identity import identity_engine, inventory, postgres_server, rows

both = pytest.mark.parametrize('identity_engine', [
    'sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql),
], indirect=True)


@pytest.fixture
def case(attempt, monkeypatch):
    monkeypatch.setattr(pending_print_ends, '_pending', {})
    engine = attempt
    # The raw connection helper normally reinstates a ten-second busy wait.
    execute = db_utils._ConnectionAdapter.execute

    def short_wait(self, statement, parameters=None):
        if statement == 'PRAGMA busy_timeout=10000':
            statement = 'PRAGMA busy_timeout=15'
        return execute(self, statement, parameters)

    monkeypatch.setattr(db_utils._ConnectionAdapter, 'execute', short_wait)

    @event.listens_for(engine, 'checkout')
    def timeout(raw, *unused):
        if engine.dialect.name == 'postgresql':
            raw.execute("SET lock_timeout='25ms'")
            raw.commit()
        else:
            raw.execute('PRAGMA busy_timeout=15')
            raw.execute('PRAGMA foreign_keys=ON')

    weights = start(engine, weights=(10,), mapping=(0,))
    observed = datetime.now(timezone.utc).replace(microsecond=0)
    with engine.begin() as conn:
        conn.execute(text("UPDATE print_jobs SET started_at=:at,filament_used_g=10 WHERE id=129"),
                     {'at': observed - timedelta(seconds=120)})
    bus = event_bus.InMemoryEventBus()
    # Standalone monitors do not install the API archive subscriber.
    monkeypatch.setattr(event_bus, 'get_event_bus', lambda: bus)
    monkeypatch.setattr(job_events, 'get_event_bus', lambda: bus)
    monkeypatch.setattr(job_events, '_active_print_jobs', {1: 129})
    monkeypatch.setattr(job_events, '_education_policy', lambda: None)
    alerts = Mock()
    for module in (job_events, alert_dispatch):
        monkeypatch.setattr(module, 'dispatch_alert', alerts)
        monkeypatch.setattr(module, '_start_bed_cooled_monitor', Mock())
    for module in (job_events, event_dispatcher):
        monkeypatch.setattr(module, 'record_error', Mock())
        monkeypatch.setattr(module, 'increment_care_counters', Mock())
    monkeypatch.setattr(job_timeline, 'close_pause_episode', Mock())
    monkeypatch.setattr(prusalink_monitor, 'engine', engine)
    monkeypatch.setattr(mqtt_printer, 'mqtt_republish', None)
    monkeypatch.setattr(mqtt_printer, 'ws_push', Mock())
    prusa = prusalink_monitor.PrusaLinkMonitorThread(1, 'Test', '127.0.0.1')
    prusa._issue_clear_pending = False
    prusa._known_state_seen = True
    prusa._last_state = 'PRINTING'
    prusa._try_dispatch = Mock()
    monitor = mqtt_printer.PrinterMonitor(1, 'Test', '127.0.0.1', 'synthetic', '')
    monitor._last_gcode_state = 'RUNNING'
    monitor._current_job_id, monitor._linked_job_id = 129, 87
    monitor._start_spool_weights = weights
    monitor._camera_discovered = True
    monitor._try_dispatch = monitor._trigger_reschedule = Mock()
    prusa._last_heartbeat = monitor._last_heartbeat = monitor._last_progress_update = monitor._last_spool_check = time.time()
    clock = SimpleNamespace(seconds=0, observed=observed)
    monkeypatch.setattr(pending_print_ends, 'monotonic', lambda: clock.seconds)
    wall = Mock(wraps=datetime)
    wall.now.side_effect = lambda zone: clock.observed + timedelta(seconds=clock.seconds)
    monkeypatch.setattr(pending_print_ends, 'datetime', wall)
    return SimpleNamespace(db=engine, monitor=monitor, prusa=prusa, alerts=alerts, clock=clock)


@contextmanager
def stalled(case):
    with case.db.connect() as writer:
        writer.exec_driver_sql('UPDATE print_jobs SET id=id WHERE id=129')
        yield


def status(case):
    return rows(case.db, 'SELECT status FROM print_jobs WHERE id=129')[0][0]


def poll(case, state='IDLE'):
    case.prusa._process_status(generic_status('prusalink', state, 'Part', 120))


def finish(case, result):
    if result == 'completed':
        job_events.on_print_complete(1, 'Part', 120, 10)
    elif result == 'cancelled':
        job_events.on_print_cancelled(1, 'Part')
    else:
        job_events.on_print_failed(1, 'Part', 'Filament jam')


def assert_end(case, expected):
    physical, ended, linked, actual, duration = rows(case.db,
        'SELECT p.status,p.ended_at,j.status,j.actual_end,p.print_duration_seconds '
        'FROM print_jobs p JOIN jobs j ON j.id=p.scheduled_job_id WHERE p.id=129')[0]
    assert physical == linked == expected
    assert as_utc_datetime(ended) == as_utc_datetime(actual) == case.clock.observed
    assert duration is None or duration == 120
    archived, seconds = rows(case.db,
        'SELECT status,actual_duration_seconds FROM print_archives WHERE print_job_id=129')[0]
    assert archived == expected and seconds == 120
    assert rows(case.db, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(11, 10)]
    assert case.alerts.call_count == 1
    assert rows(case.db, 'SELECT filament_used_g FROM print_jobs WHERE id=129') == [(10,)]


@both
@pytest.mark.parametrize('result', ['completed', 'failed', 'cancelled'])
def test_ordinary_end_is_archived_in_the_monitor(case, result):
    # No API archive subscriber here: the released code left this to the next restart.
    finish(case, result)
    assert_end(case, result)
    assert archive.recover_missing_archives()['attempted'] == 0


@both
@pytest.mark.parametrize('state,error,expected', OUTCOMES)
@pytest.mark.parametrize('path', ['shared', 'bambu'])
def test_end_survives_lock(case, state, error, expected, path, caplog):
    caplog.set_level(logging.INFO)
    if expected == 'completed':
        with case.db.begin() as conn:
            conn.exec_driver_sql('UPDATE print_jobs SET filament_used_g=NULL WHERE id=129')
    with stalled(case):
        if path == 'shared':
            finish(case, expected)
        else:
            packet(case.monitor, gcode_state=state, subtask_name='Part', print_error=error, ams=ams_report(79))
            packet(case.monitor, gcode_state=state, print_error=0, ams=ams_report(30))
        assert status(case) == 'running'
    case.clock.seconds = 4
    if path == 'shared':
        poll(case)
    else:
        packet(case.monitor, gcode_state='IDLE')
    assert status(case) == 'running'
    case.clock.seconds = 5
    for _ in range(2):
        if path == 'shared':
            poll(case)
        else:
            packet(case.monitor, gcode_state='IDLE')
    assert_end(case, expected)
    assert caplog.messages.count('Print end on printer 1 could not be saved yet; will retry') == 1
    assert caplog.messages.count('Print end on printer 1 saved') == 1


@both
@pytest.mark.parametrize('bambu', [False, True])
@pytest.mark.parametrize('still_locked', [False, True])
def test_next_start_cannot_take_the_old_row(case, bambu, still_locked):
    def begin():
        if bambu:
            packet(case.monitor, gcode_state='RUNNING', subtask_name='Part')
        else:
            job_events.on_print_start(1, 'Part', witnessed=True)

    with stalled(case):
        if bambu:
            packet(case.monitor, gcode_state='FAILED', print_error=7, subtask_name='Part')
        else:
            finish(case, 'failed')
        if still_locked:
            begin()
            assert status(case) == 'running'
            assert (case.monitor._current_job_id if bambu else job_events._active_print_jobs.get(1)) is None
    if still_locked:
        case.clock.seconds += 10
    begin()
    assert status(case) == 'failed'
    current = case.monitor._current_job_id if bambu else job_events._active_print_jobs[1]
    assert current and current != 129
    assert rows(case.db, "SELECT id FROM print_jobs WHERE status='running'") == [(current,)]


@both
def test_dispatch_waits(case, monkeypatch):
    from core import dispatch_claims
    retired = []
    retire = dispatch_claims.retire_observed_terminal

    def record_attempt(engine, **kwargs):
        retired.append((status(case), kwargs['print_job_id']))
        return retire(engine, **kwargs)

    monkeypatch.setattr(dispatch_claims, 'retire_observed_terminal', record_attempt)
    sent = Event()
    send = Mock(side_effect=lambda pid: sent.set())
    monkeypatch.setattr(dispatch, 'attempt_dispatch', send)
    monkeypatch.setattr(quiet_dispatch, 'auto_dispatch_enabled', lambda: True)
    with stalled(case):
        finish(case, 'completed')
    quiet_dispatch.dispatch_after_idle(1)
    send.assert_not_called()
    case.clock.seconds = 5
    poll(case)
    assert status(case) == 'completed'
    assert sent.wait(2)
    send.assert_called_once_with(1)
    assert retired == [('running', 129), ('completed', 129)]


@both
def test_clean_stop_retries_without_waiting(case):
    from modules.printers.monitors.mqtt_monitor import MQTTMonitorDaemon
    with stalled(case):
        packet(case.monitor, gcode_state='FINISH', subtask_name='Part')
    MQTTMonitorDaemon.stop(SimpleNamespace(monitors={}))
    assert status(case) == 'completed'


@both
def test_prusalink_loop(case, monkeypatch):
    monitor = case.prusa
    monitor._discover_and_save_camera = Mock()
    monitor.client.get_status = lambda: generic_status('prusalink', 'FINISHED', 'Part', 120)
    with stalled(case):
        monkeypatch.setattr(prusalink_monitor, 'time', SimpleNamespace(
            time=time.time, sleep=lambda _: setattr(monitor, '_running', False)))
        monitor.run()
    assert status(case) == 'running'
    case.clock.seconds = 5
    monitor._running = True
    monitor.run()
    assert status(case) == 'completed'


def test_all_shared_monitors_retry():
    monitors = Path(prusalink_monitor.__file__).parent
    callers = [p for p in monitors.glob('*.py') if '.on_print_' in p.read_text()]
    assert len(callers) >= 6
    assert [p.name for p in callers if 'pending_print_ends.retry(' not in p.read_text()] == []


@both
@pytest.mark.parametrize('path', ['shared', 'bambu'])
def test_commit_then_delivery_error_is_final(case, path, monkeypatch):
    from core import committed_terminal_events
    from modules.printers import committed_terminal_events as mqtt_events

    target = committed_terminal_events if path == 'shared' else mqtt_events
    published = target.publish_committed_completion

    database = mqtt_printer.get_db

    def interrupt(*args, **kwargs):
        published(*args, **kwargs)
        if path == 'bambu':
            # Even the first independent check of the commit can fail.
            monkeypatch.setattr(mqtt_printer, 'get_db', Mock(side_effect=ConnectionError()))
        raise ConnectionError('interrupted after commit')

    monkeypatch.setattr(target, 'publish_committed_completion', interrupt)
    archive_calls = Mock(wraps=archive.create_print_archive)
    monkeypatch.setattr(archive, 'create_print_archive', archive_calls)
    write = Mock(wraps=job_events.job_completed if path == 'shared' else mqtt_printer.record_job_ended)
    if path == 'shared':
        monkeypatch.setattr(job_events, 'job_completed', write)
        finish(case, 'completed')
    else:
        monkeypatch.setattr(mqtt_printer, 'record_job_ended', write)
        packet(case.monitor, gcode_state='FINISH', subtask_name='Part', ams=ams_report(79))
    assert pending_print_ends.pending(1) == (path == 'bambu')
    monkeypatch.setattr(mqtt_printer, 'get_db', database)
    case.clock.seconds += 60
    if path == 'shared':
        poll(case)
    else:
        packet(case.monitor, gcode_state='IDLE')
    assert status(case) == 'completed'
    assert write.call_count == archive_calls.call_count == case.alerts.call_count == 1
    assert not pending_print_ends.pending(1)


@both
@pytest.mark.parametrize('permanent', [False, True])
def test_retry_budget_and_backoff(case, permanent, monkeypatch, caplog):
    original = job_events.prepare_print_job_write
    attempts = []

    def broken(conn, identifier):
        attempts.append(case.clock.seconds)
        if permanent:
            conn.execute('INSERT INTO print_jobs(id,printer_id) VALUES(129,1)')
        if case.db.dialect.name == 'postgresql':
            import psycopg
            raise psycopg.OperationalError('unavailable')
        raise sqlite3.OperationalError('unavailable')

    monkeypatch.setattr(job_events, 'prepare_print_job_write', broken)
    finish(case, 'completed')
    for second in (4, 5, 14, 15, 34, 35, 64, 65, 94, 95, 125):
        case.clock.seconds = second
        poll(case)
    assert attempts == [0, 5, 15, 35, 65] + ([] if permanent else [95, 125])
    assert pending_print_ends.pending(1) is not permanent
    messages = [r for r in caplog.records if r.name == pending_print_ends.__name__]
    assert [r.levelname for r in messages] == ['WARNING'] + (['ERROR'] if permanent else [])
    monkeypatch.setattr(job_events, 'prepare_print_job_write', original)
    case.clock.seconds += 30
    poll(case)
    assert status(case) == ('running' if permanent else 'completed')


@both
@pytest.mark.parametrize('refused', [False, True])
def test_education_policy_owns_retry_and_may_leave_running(case, refused, monkeypatch):
    from modules.organizations.services import EducationPolicyService
    policy = EducationPolicyService()
    observe = Mock(wraps=policy.terminal_monitor_observation)
    monkeypatch.setattr(policy, 'terminal_monitor_observation', observe)
    monkeypatch.setattr(job_events, '_education_policy', lambda: policy)
    with case.db.begin() as conn:
        for statement in (
            "INSERT INTO groups(id,name,is_org) VALUES(1,'School',TRUE)",
            "INSERT INTO users(id,username,email,password_hash,role,is_active,group_id) "
            "VALUES(1,'student','student@example.test','fixture','viewer',TRUE,1)",
            "INSERT INTO education_cost_centers(id,org_id,name_key,code_key,display_name,code,state,revision,created_by) "
            "VALUES(7,1,'engineering','eng','Engineering','ENG','active',1,1)",
            "INSERT INTO education_upload_operations(operation_id,org_id,user_id,state,reserved_bytes,accounted_bytes,"
            "expected_bytes,expected_hash,reservation_released_at) VALUES('upload',1,1,'committed',1,1,1,'test',CURRENT_TIMESTAMP)",
            "INSERT INTO models(id,name,category,org_id) VALUES(12,'Class Gear','Education Submission',1)",
            "INSERT INTO education_submissions(id,org_id,operation_id,job_id,print_file_id,model_id,cost_center_id,"
            "submitted_by,status,lifecycle_revision,approved_printer_id,approved_by) "
            "VALUES(14,1,'upload',87,8,12,7,1,'printing',3,1,1)",
            "INSERT INTO education_monitor_claims(claim_id,org_id,submission_id,job_id,printer_id,authority_revision,"
            "token_digest,state) VALUES('class',1,14,87,1,3,'synthetic','running')",
        ):
            conn.execute(text(statement))
        if refused:
            conn.execute(text('UPDATE print_jobs SET filename=:a,job_name=:b WHERE id=129'),
                         {'a': 'odin-' + 'a'*32, 'b': 'odin-' + 'b'*32})
    with stalled(case):
        finish(case, 'completed')
    assert pending_print_ends.pending(1) is not refused
    for _ in range(2):
        case.clock.seconds += 5
        poll(case)
    assert observe.call_count == (1 if refused else 2)
    assert status(case) == ('running' if refused else 'completed')
    assert rows(case.db, 'SELECT status FROM education_submissions') == [('printing' if refused else 'completed',)]
    assert not pending_print_ends.pending(1)
    case.alerts.assert_not_called()


@both
def test_pending_print_cannot_be_updated_or_reclassified(case, monkeypatch):
    with stalled(case):
        finish(case, 'failed')
    pause = Mock()
    monkeypatch.setattr(job_timeline, 'for_printer', pause)
    job_events.on_progress_update(1, 99)
    job_events.on_print_paused(1)
    job_events.on_print_resumed(1)
    assert not job_events.on_print_name_learned(1, None, 'Next', replace='Part')
    assert job_events.reconcile_unconfirmed_end(1, None, unknown=True)
    job_events.on_print_cancelled(1)
    pause.assert_not_called()
    assert rows(case.db, 'SELECT job_name,progress_percent FROM print_jobs WHERE id=129')[0][1] != 99
    case.clock.seconds += 5
    poll(case)
    assert status(case) == 'failed'
    assert 'Filament jam' in case.alerts.call_args.kwargs['message']
