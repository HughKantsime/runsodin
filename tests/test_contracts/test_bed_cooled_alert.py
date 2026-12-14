"""Bed checks use the committed terminal outcome and fresh printer telemetry."""
from threading import Event
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest
from sqlalchemy import text

from core.base import AlertSeverity, AlertType
from core.db_compat import as_utc_datetime
from core.monitor_observations import persist
from core.printer_presence import bed_reading, record_online_heartbeat
from modules.notifications import alert_dispatch
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_monitor_restart_reconciliation import (
    ago, generic, manual_bambu, moonraker, moonraker_status, packet,
)


@pytest.fixture
def waits(moonraker, monkeypatch):
    """Run only the bed worker on demand, with a controllable 30-second tick."""
    workers = []
    def make_event():
        flag = Mock(wraps=Event())
        flag.wait.side_effect = lambda seconds: flag.is_set()
        return flag
    def make_thread(*, target, **kwargs):
        return SimpleNamespace(start=lambda: workers.append(target))
    monkeypatch.setattr(alert_dispatch, 'threading', SimpleNamespace(Event=make_event, Thread=make_thread))
    monkeypatch.setattr(alert_dispatch, '_bed_cooled_monitors', {})
    monkeypatch.setattr(alert_dispatch, 'engine', moonraker.engine)
    dispatch = alert_dispatch.dispatch_alert
    send = Mock()
    monkeypatch.setattr(alert_dispatch, 'dispatch_alert', send)
    def report(temp, age=0):
        with moonraker.engine.begin() as db:
            db.execute(text('UPDATE printers SET bed_temp=:temp,last_seen=:seen WHERE id=59'),
                       {'temp': temp, 'seen': ago(age)})
            record_online_heartbeat(db, 59, bed=bed_reading(temp, age))
    return SimpleNamespace(workers=workers, send=send, report=report, active=alert_dispatch._bed_cooled_monitors,
                           dispatch=dispatch)


def test_watched_completion_checks_saved_threshold_and_returns_after_one_alert(moonraker, waits):
    with moonraker.engine.begin() as db:
        db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,threshold_value) VALUES(1,'bed_cooled',35)"))
    monitor = moonraker.monitor()
    monitor._process_status(moonraker_status('printing', total=2))
    attempt = monitor._current_job_db_id
    monitor._process_status(moonraker_status('complete'))
    assert moonraker.state(attempt)[0] == 'completed'
    assert moonraker.seen.alerts == [AlertType.PRINT_COMPLETE]
    worker, = waits.workers
    ticks = iter([39, 35, 34])
    def tick(seconds):
        assert seconds == 30
        waits.report(next(ticks))
        return False
    waits.active[59].wait.side_effect = tick
    worker()
    waits.send.assert_called_once_with(
        alert_type=AlertType.BED_COOLED, severity=AlertSeverity.INFO, printer_id=59,
        title='Bed Cooled: Synthetic', pending_claim=ANY)
    with moonraker.engine.begin() as db:
        assert waits.send.call_args.kwargs['pending_claim'](db) == (
            'Bed Cooled: Synthetic', 'Bed temperature dropped to 34°C — safe to remove print', None)
    assert not waits.active


@pytest.mark.parametrize('outcome', ['cancelled', 'error'])
def test_unsuccessful_print_does_not_arm(moonraker, waits, outcome):
    monitor = moonraker.monitor()
    monitor._process_status(moonraker_status('printing', total=2))
    monitor._process_status(moonraker_status(outcome))
    assert not waits.workers


def test_unwatched_completion_does_not_arm(moonraker, waits):
    attempt = moonraker.row(started=7200, job=53)
    moonraker.seen_printer(3600)
    moonraker.monitor()._process_status(moonraker_status('complete', total=5400))
    assert moonraker.state(attempt)[0] == 'completed'
    assert not waits.workers


def finish_print(moonraker, temp=None):
    monitor = moonraker.monitor()
    monitor._process_status(moonraker_status('printing', total=2))
    status = moonraker_status('complete')
    if temp is not None:
        status.raw_data['heater_bed'] = {'temperature': temp}
    monitor._last_heartbeat = 0
    monitor._process_status(status)
    return monitor


def test_heartbeat_without_bed_reading_does_not_refresh_cached_temperature(moonraker, waits):
    waits.report(25, age=180)
    finish_print(moonraker)
    with moonraker.engine.connect() as db:
        assert db.execute(text("SELECT bed_temp,gcode_state FROM printers WHERE id=59")).one() == (25, 'COMPLETE')
    waits.workers[0]()
    waits.send.assert_not_called()


@pytest.mark.parametrize('when', ['before', 'during', 'at_end'])
def test_cool_reading_must_follow_completion(moonraker, waits, when):
    if when == 'before':
        waits.report(25)
    monitor = moonraker.monitor()
    monitor._process_status(moonraker_status('printing', total=2))
    attempt = monitor._current_job_db_id
    if when == 'during':
        waits.report(25)
    monitor._last_heartbeat = 0
    monitor._process_status(moonraker_status('complete'))
    if when == 'at_end':
        ended = as_utc_datetime(moonraker.state(attempt)[1]).timestamp()
        waits.report(25)
        with moonraker.engine.begin() as db:
            record_online_heartbeat(db, 59, bed={'temperature': 25, 'at': ended})
    flag = waits.active[59]
    waits.workers[0]()
    waits.send.assert_not_called()
    assert flag.wait.call_count == 240


@pytest.mark.parametrize('newer', [True, False])
def test_bed_claim_rechecks_latest_and_only_one_worker_sends(moonraker, waits, review_db, monkeypatch, newer):
    from tests.test_contracts.test_queue_maintenance_external_alerts import _patch_delivery, _set_prefs
    _patch_delivery(monkeypatch, moonraker.engine)
    _set_prefs(review_db, 1, 'bed_cooled')
    finish_print(moonraker)
    waits.report(25)
    with moonraker.engine.connect() as db:
        attempt = db.execute(text('SELECT id FROM print_jobs WHERE printer_id=59')).scalar_one()

    def handover(**kwargs):
        if newer:
            moonraker.row(started=0)
        return waits.dispatch(**kwargs)

    waits.send.side_effect = handover
    waits.workers[0]()
    waits.send.assert_called_once()
    if not newer:
        # A separate process has no local record of the first send.
        waits.report(24)
        alert_dispatch._start_bed_cooled_monitor(59, 'Synthetic', attempt)
        waits.workers[1]()
    count = review_db.execute(text("SELECT count(*) FROM alerts WHERE alert_type='bed_cooled' AND user_id=1")).scalar_one()
    assert count == (0 if newer else 1)
    marker = review_db.execute(text(
        "SELECT value FROM system_config WHERE key='printer.bed_cooled_fired.59'"
    )).scalar_one_or_none()
    assert (None if marker is None else int(marker)) == (None if newer else attempt)


def test_bed_warms_at_claim_then_cools_again(moonraker, waits, review_db, monkeypatch):
    from tests.test_contracts.test_queue_maintenance_external_alerts import _patch_delivery, _set_prefs
    _patch_delivery(monkeypatch, moonraker.engine)
    _set_prefs(review_db, 1, 'bed_cooled')
    review_db.execute(text("UPDATE alert_preferences SET threshold_value=35 WHERE alert_type='bed_cooled'"))
    review_db.commit()
    finish_print(moonraker)
    flag = waits.active[59]
    ticks = iter([34, 30])

    def tick(seconds):
        assert waits.active[59] is flag
        waits.report(next(ticks))
        return False

    def recheck(**kwargs):
        if waits.send.call_count == 1:
            waits.report(36)
        return waits.dispatch(**kwargs)

    flag.wait.side_effect = tick
    waits.send.side_effect = recheck
    waits.workers[0]()
    messages = review_db.execute(text("SELECT message FROM alerts WHERE alert_type='bed_cooled'")).scalars().all()
    assert messages == ['Bed temperature dropped to 30°C — safe to remove print']
    assert flag.wait.call_count == 2
    assert not waits.active


def test_fresh_active_state_at_claim_retires_watch(moonraker, waits):
    finish_print(moonraker)
    waits.report(34)
    flag = waits.active[59]

    def recheck(**kwargs):
        with moonraker.engine.begin() as db:
            persist(db, 59, 'PREPARE')
        return waits.dispatch(**kwargs)

    waits.send.side_effect = recheck
    waits.workers[0]()
    waits.send.assert_called_once()
    assert flag.wait.call_count == 1
    assert not waits.active


def test_bed_claim_rolls_back_with_failed_alert(moonraker, waits, monkeypatch):
    from modules.notifications import recipient_policy
    finish_print(moonraker)
    waits.report(25)
    waits.workers[0]()
    waits.send.assert_called_once()
    options = waits.send.call_args.kwargs
    with monkeypatch.context() as patch:
        patch.setattr(recipient_policy, 'resolve_alert_scope', Mock(side_effect=RuntimeError('staging failed')))
        with pytest.raises(RuntimeError, match='staging failed'):
            waits.dispatch(**options)
    with moonraker.engine.begin() as db:
        assert options['pending_claim'](db) is not None
        assert options['pending_claim'](db) is None


def test_real_cool_reading_after_missing_temperature_releases_wait(moonraker, waits):
    waits.report(25, age=180)
    monitor = finish_print(moonraker)
    def tick(seconds):
        if flag.wait.call_count == 2:
            status = moonraker_status('complete')
            status.raw_data['heater_bed'] = {'temperature': 25}
            monitor._last_heartbeat = 0
            monitor._process_status(status)
        return False
    flag = waits.active[59]
    flag.wait.side_effect = tick
    waits.workers[0]()
    assert flag.wait.call_count == 2
    waits.send.assert_called_once()


def test_prepare_between_heartbeats_retires_remote_wait(moonraker, waits):
    finish_print(moonraker, 25)
    with moonraker.engine.begin() as db:
        persist(db, 59, 'PREPARE')
    waits.workers[0]()
    waits.send.assert_not_called()
    assert not waits.active


@pytest.mark.parametrize('state', ['PREPARE', 'RUNNING', 'PRINTING', 'PAUSE', 'PAUSED'])
def test_active_state_permanently_retires_wait(moonraker, waits, state):
    finish_print(moonraker, 25)
    with moonraker.engine.begin() as db:
        db.execute(text("UPDATE printers SET gcode_state=:state WHERE id=59"), {'state': state})
        persist(db, 59, state)
    flag = waits.active[59]
    waits.workers[0]()
    waits.send.assert_not_called()
    assert flag.wait.call_count == 1
    assert not waits.active


@pytest.mark.parametrize('stale_live', [False, True])
def test_stale_active_state_keeps_wait_for_next_reading(moonraker, waits, stale_live):
    finish_print(moonraker)
    with moonraker.engine.begin() as db:
        db.execute(text("UPDATE printers SET gcode_state='PRINTING' WHERE id=59"))
        if stale_live:
            persist(db, 59, 'RUNNING', report_age_seconds=10)
    flag = waits.active[59]
    def tick(seconds):
        if flag.wait.call_count == 2:
            waits.report(25)
        return False
    flag.wait.side_effect = tick
    waits.workers[0]()
    waits.send.assert_called_once()
    assert flag.wait.call_count == 2


@pytest.mark.parametrize('status', ['running', 'completed', 'failed', 'cancelled'])
def test_newer_print_in_another_process_retires_wait(moonraker, waits, status):
    finish_print(moonraker, 25)
    newer = moonraker.row(started=0)
    with moonraker.engine.begin() as db:
        db.execute(text("UPDATE print_jobs SET status=:status WHERE id=:id"), {'id': newer, 'status': status})
    waits.workers[0]()
    waits.send.assert_not_called()
    assert not waits.active


@pytest.mark.parametrize('temp,age', [(None, 0), (25, 91), (40, 0)])
def test_unusable_or_warm_reading_times_out(moonraker, waits, temp, age):
    finish_print(moonraker)
    waits.report(temp, age)
    flag = waits.active[59]
    waits.workers[0]()
    assert flag.wait.call_count == 240
    waits.send.assert_not_called()
    assert not waits.active


def test_new_wait_replaces_old_even_during_a_read(moonraker, waits):
    finish_print(moonraker, 32)
    old = waits.active[59]
    def replace(seconds):
        newer = moonraker.row(started=0)
        with moonraker.engine.begin() as db:
            db.execute(text("UPDATE print_jobs SET status='completed', ended_at=CURRENT_TIMESTAMP WHERE id=:id"),
                       {'id': newer})
        alert_dispatch._start_bed_cooled_monitor(59, 'New', newer)
        return False
    old.wait.side_effect = replace
    waits.workers[0]()
    old.set.assert_called_once()
    waits.send.assert_not_called()
    waits.report(32)
    waits.workers[1]()
    assert waits.send.call_count == 1
    assert waits.send.call_args.kwargs['title'] == 'Bed Cooled: New'


def test_next_print_cancels_wait_even_if_start_alert_is_off(moonraker, waits):
    finish_print(moonraker, 32)
    moonraker.monitor()._process_status(moonraker_status('printing', total=2))
    assert not waits.active
    waits.workers[0]()
    waits.send.assert_not_called()


def test_bambu_completion_still_starts_bed_check(manual_bambu, monkeypatch):
    start = Mock()
    monkeypatch.setattr(alert_dispatch, '_start_bed_cooled_monitor', start)
    monitor = manual_bambu.monitor()
    packet(monitor, gcode_state='RUNNING', subtask_name=manual_bambu.name, gcode_file='manual.gcode')
    sample = bed_reading(25)
    packet(monitor, gcode_state='FINISH', subtask_name=manual_bambu.name, gcode_file='manual.gcode')
    start.assert_called_once_with(59, 'Synthetic', manual_bambu.identifier, ANY)
    assert sample['at'] <= start.call_args.args[3]


@pytest.mark.parametrize('generic', ['elegoo'], indirect=True)
def test_shared_completion_keeps_precise_bed_watch_boundary(generic, monkeypatch):
    from modules.notifications import job_events
    start = Mock()
    monkeypatch.setattr(job_events, '_start_bed_cooled_monitor', start)
    monitor = generic.monitor()
    monitor._process_status(generic.status('PRINTING'))
    sample = bed_reading(25)
    monitor._process_status(generic.status('FINISHED'))
    start.assert_called_once()
    assert sample['at'] <= start.call_args.args[3]


def test_bambu_prepare_cancels_local_wait_before_heartbeat(manual_bambu, monkeypatch):
    flag = Mock()
    monkeypatch.setattr(alert_dispatch, '_bed_cooled_monitors', {59: flag})
    packet(manual_bambu.monitor(), gcode_state='PREPARE')
    flag.set.assert_called_once()
    assert not alert_dispatch._bed_cooled_monitors


def test_bambu_delta_does_not_refresh_cached_temperature(manual_bambu):
    from core.printer_presence import bed_reading_key
    from core.system_config_values import read_config_mapping
    monitor = manual_bambu.monitor()
    packet(monitor, bed_temper=26)
    monitor._last_heartbeat = 0
    packet(monitor, nozzle_temper=28)
    with manual_bambu.engine.connect() as db:
        sample = read_config_mapping(db, bed_reading_key(59))
    assert sample['temperature'] == 26
    monitor._last_heartbeat = 0
    packet(monitor, nozzle_temper=27)
    with manual_bambu.engine.connect() as db:
        assert read_config_mapping(db, bed_reading_key(59)) == sample
