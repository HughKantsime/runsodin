"""Klipper terminal observations under write contention. No device or delivery I/O."""
from datetime import timedelta
from threading import Event, Thread
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from core import license_monitor, pending_print_ends
from core.db_compat import as_utc_datetime
from core.registry import registry
from modules.notifications import event_dispatcher, job_events, services
from modules.printers.monitors import live_state, moonraker_monitor as moon
from tests.test_contracts.test_monitor_restart_reconciliation import MOONRAKER_OUTCOMES, moonraker_status
from tests.test_contracts.test_print_end_survives_stall import (
    assert_end, attempt, both, case, identity_engine, inventory, monitor_database, postgres_server,
    rows, stalled, status,
)
from tests.test_contracts.test_spool_rfid_identity import advance_sequences


@pytest.fixture
def klipper(case, monkeypatch):
    monkeypatch.setattr(pending_print_ends, '_starts', {})
    monkeypatch.setattr(moon, 'engine', case.db)
    monkeypatch.setattr(live_state, 'observe_status', Mock())
    monkeypatch.setattr(event_dispatcher, 'dispatch_alert', case.alerts)
    monkeypatch.setattr(services, 'start_bed_cooled_monitor', Mock())
    monkeypatch.setattr(services, 'cancel_bed_cooled_monitor', Mock())
    with case.db.begin() as conn:
        conn.execute(text("UPDATE printers SET api_type='moonraker',last_seen=:at WHERE id=1"),
                     {'at': case.clock.observed})
        conn.execute(text("UPDATE print_jobs SET filename='Part',filament_used_g=NULL WHERE id=129"))
        conn.execute(text('UPDATE spools SET location_printer_id=NULL WHERE id<>11'))
        advance_sequences(conn, 'jobs', 'print_jobs')
    monitor = moon.MoonrakerMonitor(1, 'Test', '127.0.0.1')
    monitor.printer = SimpleNamespace(get_job_history=Mock(return_value=[]), is_kobra_s1=False)
    monitor._issue_clear_pending = monitor._first_look_open = False
    monitor._last_heartbeat = time.time()
    monitor._prev_state = 'RUNNING'
    monitor._current_job_db_id = 129
    monitor._last_filename = 'Part'
    monitor._try_auto_link = Mock()
    monitor._try_dispatch = Mock()
    # Run dispatch synchronously so a negative assertion cannot race its worker.
    def thread(target, daemon):
        return SimpleNamespace(start=target)
    monkeypatch.setattr(moon, 'threading', SimpleNamespace(Thread=thread))
    monkeypatch.setattr(pending_print_ends, 'Thread', thread)

    def poll(second, state='standby', name='', elapsed=1):
        case.clock.seconds = second
        reading = moonraker_status(state, name, elapsed)
        reading.filament_used_mm = 3356  # 10 g
        reading.error_message = 'Heater fault' if state == 'error' else ''
        monitor._process_status(reading)
        return reading

    case.poll = poll
    case.monitor = monitor
    return case


@both
@pytest.mark.parametrize('raw,expected', MOONRAKER_OUTCOMES)
def test_locked_end_keeps_first_reading(klipper, raw, expected):
    case = klipper
    monitor = case.monitor
    with stalled(case):
        reading = case.poll(0, raw, 'Part', 120)
    reading.filament_used_mm = 0
    reading.error_message = ''
    assert monitor._current_job_db_id is None
    assert monitor._prev_state == ('FAILED' if raw == 'error' else 'IDLE')
    case.poll(4)
    assert status(case) == 'running' and pending_print_ends.pending(1)
    monitor._try_dispatch.assert_not_called()
    case.poll(5)
    case.poll(35)
    assert_end(case, expected)
    assert rows(case.db, 'SELECT print_job_id FROM print_archives') == [(129,)]
    assert 'Part' in case.alerts.call_args.kwargs['title']
    monitor._try_dispatch.assert_called_once()
    assert services.start_bed_cooled_monitor.call_count == int(expected == 'completed')
    assert event_dispatcher.increment_care_counters.call_count == int(expected == 'completed')
    errors = [call.kwargs['error_message'] for call in event_dispatcher.record_error.call_args_list
              if call.kwargs['error_code'] == 'KLIPPER_ERROR']
    assert errors == (['Heater fault'] if raw == 'error' else [])


@both
@pytest.mark.parametrize('name', ['Part', 'Next'])
def test_next_print_waits_for_its_own_row(klipper, name):
    case = klipper
    with stalled(case):
        case.poll(0, 'cancelled', 'Part')
        case.poll(1, 'printing', name)
        assert pending_print_ends.start_pending(1)
    case.poll(11, 'printing', name)
    case.monitor._try_dispatch.assert_not_called()
    case.poll(20, 'complete', name)
    prints = rows(case.db, 'SELECT filename,status,started_at,ended_at FROM print_jobs ORDER BY id')
    assert [(p[0], p[1]) for p in prints] == [('Part', 'cancelled'), (name, 'completed')]
    assert [as_utc_datetime(t) for p in prints for t in p[2:]] == [
        case.clock.observed + timedelta(seconds=s) for s in (-120, 0, 1, 20)]
    case.monitor._try_dispatch.assert_called_once()


@both
def test_lost_end_response_does_not_repeat_delivery(klipper, monkeypatch):
    case = klipper
    end = case.monitor._job_ended
    def lost(*args, **kwargs):
        end(*args, **kwargs)
        raise ConnectionError('end committed, response lost')

    with monkeypatch.context() as failure:
        failure.setattr(case.monitor, '_job_ended', lost)
        # The immediate independent read also fails.
        failure.setattr(pending_print_ends, '_running', Mock(side_effect=ConnectionError))
        case.poll(0, 'complete', 'Part')
        assert pending_print_ends.pending(1)
    case.poll(5)
    assert not pending_print_ends.pending(1)
    assert_end(case, 'completed')
    assert rows(case.db, 'SELECT remaining_weight_g FROM spools WHERE id=11') == [(990,)]


@both
@pytest.mark.parametrize('raw', ['cancelled', 'standby'])
@pytest.mark.parametrize('delayed', [False, True])
def test_education_decision_is_final(klipper, monkeypatch, raw, delayed):
    case = klipper
    policy = Mock()
    policy.classify_monitor_observation.return_value = {'education_owned': True}
    policy.terminal_monitor_observation.return_value = {'education_owned': True, 'authorized': False}
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', policy)
    if delayed:
        policy.classify_monitor_observation.side_effect = [ConnectionError(), {'education_owned': True}]
    case.poll(0, raw, 'Part')
    assert pending_print_ends.pending(1) == delayed
    case.poll(5)
    case.poll(60)
    assert not pending_print_ends.pending(1)
    assert status(case) == 'running'
    assert case.monitor._current_job_db_id == (129 if raw == 'standby' and not delayed else None)
    assert policy.classify_monitor_observation.call_count == 1 + int(delayed)
    if raw == 'standby':
        policy.terminal_monitor_observation.assert_not_called()
    else:
        assert policy.terminal_monitor_observation.call_args.kwargs['terminal_status'] == 'cancelled'
    case.monitor._try_dispatch.assert_not_called()


@both
@pytest.mark.parametrize('state', ['complete', 'printing'])
def test_reconnect_leaves_pending_end_alone(klipper, monkeypatch, state):
    case = klipper
    monitor = case.monitor
    with stalled(case):
        case.poll(0, 'cancelled', 'Part')
    monitor._recover_after_reconnect()
    monitor._known_state_seen = False
    monitor._adopt_unwatched_end = Mock(wraps=monitor._adopt_unwatched_end)
    monkeypatch.setattr(job_events, 'reconcile_unconfirmed_end', Mock())
    case.poll(1, state, 'Part')
    case.poll(5, state, 'Part')
    monitor._adopt_unwatched_end.assert_not_called()
    job_events.reconcile_unconfirmed_end.assert_not_called()
    assert status(case) == 'cancelled'
    assert case.alerts.call_count == 1
    assert rows(case.db, "SELECT filename FROM print_jobs WHERE status='running'") == (
        [('Part',)] if state == 'printing' else [])


@both
@pytest.mark.parametrize('history', [False, True])
def test_first_look_keeps_its_time_and_bed_rules(klipper, history):
    case = klipper
    monitor = case.monitor
    monitor._recover_after_reconnect()
    start = case.clock.observed - timedelta(hours=3)
    with case.db.begin() as conn:
        conn.execute(text('UPDATE print_jobs SET started_at=:at WHERE id=129'), {'at': start})
        conn.execute(text('UPDATE printers SET last_seen=:at WHERE id=1'), {'at': start})
    if history:
        monitor.printer.get_job_history.return_value = [
            dict(filename='Part', status='completed', start_time=start.timestamp(),
                 end_time=start.timestamp() + 3600, print_duration=3500)]
    with stalled(case):
        case.poll(0, 'complete', 'Part', 3700)
    assert pending_print_ends.pending(1)
    monitor.printer.get_job_history.return_value = []
    monitor._current_job_db_id, monitor._last_filename, monitor._unwatched_row = 456, 'Later', None
    case.clock.seconds = 5
    assert pending_print_ends.retry(1)
    assert (monitor._current_job_db_id, monitor._last_filename, monitor._unwatched_row) == (456, 'Later', None)
    assert 'Part' in case.alerts.call_args.kwargs['title']
    result, ended, duration = rows(case.db, 'SELECT status,ended_at,print_duration_seconds FROM print_jobs')[0]
    assert result == 'completed'
    assert as_utc_datetime(ended) == start + timedelta(seconds=3600 if history else 3700)
    assert duration == (3500 if history else 3700)
    monitor.printer.get_job_history.assert_called_once()
    services.start_bed_cooled_monitor.assert_not_called()


@both
def test_offline_retries_only_when_due(klipper, monkeypatch):
    case = klipper
    monitor = case.monitor
    with stalled(case):
        case.poll(0, 'complete', 'Part')
    monitor._running = True
    monitor.printer.connect = Mock(return_value=False)
    monitor._connection_failed = Mock()
    def sleep(_):
        assert not monitor._status_lock._is_owned()
        if case.clock.seconds == 4:
            assert status(case) == 'running'
        case.clock.seconds += 1
        if case.clock.seconds == 7:
            monitor._running = False
    monkeypatch.setattr(moon, 'time', SimpleNamespace(sleep=sleep))
    monitor._handle_disconnect()
    assert_end(case, 'completed')


@both
@pytest.mark.parametrize('duration,expected', [(120, 'completed'), (0, 'cancelled')])
def test_s1_standby_then_complete(klipper, duration, expected):
    case = klipper
    case.monitor.printer.is_kobra_s1 = True
    case.poll(0, 'stopping', 'Part')
    with stalled(case):
        case.poll(0, 'standby', 'Part', duration)
    case.poll(5, 'complete', 'Part', 120)
    assert_end(case, expected)


@both
def test_five_errors_release_the_next_print_without_dispatch(klipper, monkeypatch, caplog):
    case = klipper
    attempts = []
    def broken(*args):
        attempts.append(case.clock.seconds)
        raise ValueError('permanent')
    with monkeypatch.context() as failure:
        failure.setattr(moon, 'prepare_print_job_write', broken)
        case.poll(0, 'complete', 'Part')
        for second in (4, 5, 14, 15, 34, 35, 64, 65, 95):
            case.poll(second)
    assert attempts == [0, 5, 15, 35, 65]
    assert len([r for r in caplog.records if r.levelname == 'ERROR']) == 1
    assert not pending_print_ends.pending(1)
    case.monitor._try_dispatch.assert_not_called()
    case.poll(96, 'printing', 'Next')
    assert rows(case.db, "SELECT filename FROM print_jobs WHERE status='running'") == [('Next',)]


@both
def test_clean_shutdown_flushes_the_end(klipper, monkeypatch):
    case = klipper
    with stalled(case):
        case.poll(0, 'complete', 'Part')
    monkeypatch.setattr(pending_print_ends, 'Thread', Thread)
    monkeypatch.setattr(license_monitor.license_lock, 'enabled', lambda: False)
    stop = Event()
    stop.set()
    license_monitor.run_monitor_process(case.db, None, None, 'Moonraker', stop, authority_ready=True)
    assert_end(case, 'completed')
    case.monitor._try_dispatch.assert_not_called()
