"""Independent pause writes, transactional starts and delayed attention delivery."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError

from core import db
from core.attempt_start_observation import observe_start
from core.job_timeline import PAUSE_LOG_PROCESS, utc
from modules.jobs.routes.presets import get_print_job
from modules.notifications import alert_dispatcher, job_faults
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_monitor_restart_reconciliation import manual_bambu, moonraker, moonraker_status, packet

START = datetime(2026, 11, 1, tzinfo=timezone.utc)
RESERVED = 'odin-' + 'a' * 32 + '.3mf'
ACTOR = {'id': 3, 'role': 'admin', 'group_id': 1}


@pytest.fixture
def lane(review_db, monkeypatch):
    monkeypatch.setattr(db, 'engine', review_db.get_bind())
    monkeypatch.setattr(job_faults, '_last_logged', {})
    delivery = Mock()
    monkeypatch.setattr(alert_dispatcher, '_deliver_staged_alert', delivery)
    return delivery


def log(db):
    return db.execute(text("SELECT printer_id,kind,gap_before FROM printer_pause_log ORDER BY id")).all()


def finish(db, record, seconds=60):
    db.execute(text("UPDATE print_jobs SET status='completed',ended_at=:end WHERE id=:id"),
               {'end': START + timedelta(seconds=seconds), 'id': record.id})
    db.commit()


def test_mapping_repeats_and_first_observation_per_printer(review_db, lane):
    for kind in ('runout', 'hms', 'resumed', 'resumed', 'started', 'resumed', 'paused', 'paused',
                 'resumed', 'resumed', 'completed', 'cancelled', 'failed'):
        job_faults._notify(9, kind, None, occurred=START)
    job_faults._notify(10, 'resumed', None)
    assert log(review_db) == [(9, 'resumed', 0), (9, 'started', 0), (9, 'paused', 0),
                              (9, 'resumed', 0), (9, 'ended', 0), (9, 'ended', 0),
                              (9, 'ended', 0), (10, 'resumed', 0)]
    assert review_db.execute(text('SELECT DISTINCT print_job_id,process FROM printer_pause_log')).one() == (
        None, PAUSE_LOG_PROCESS)
    for at, in review_db.execute(text('SELECT occurred_at FROM printer_pause_log WHERE printer_id=9')):
        assert utc(at) == START


def test_failed_write_leaves_alert_and_forces_next_marker(review_db, lane, caplog):
    record = observe(review_db)
    review_db.commit()
    job_faults._notify(9, 'resumed', None, occurred=START)
    engine = review_db.get_bind()

    def fail(conn, cursor, statement, *args):
        if statement.startswith('INSERT INTO printer_pause_log'):
            raise RuntimeError('private detail')

    event.listen(engine, 'before_cursor_execute', fail)
    try:
        job_faults._notify(9, 'paused', None, occurred=START + timedelta(seconds=20))
    finally:
        event.remove(engine, 'before_cursor_execute', fail)
    lane.assert_called_once()
    assert 'RuntimeError' in caplog.text and 'private detail' not in caplog.text
    job_faults._notify(9, 'resumed', None, occurred=START + timedelta(seconds=21))
    finish(review_db, record)
    assert log(review_db) == [(9, 'started', 0), (9, 'resumed', 0), (9, 'resumed', 1)]
    assert get_print_job(record.id, review_db, ACTOR)['paused_seconds'] is None


def test_failed_alert_cannot_roll_back_log(review_db, lane, monkeypatch):
    stage = Mock(side_effect=RuntimeError())
    monkeypatch.setattr(job_faults, 'stage', stage)
    job_faults._notify(9, 'paused', None)
    stage.assert_called_once()
    assert log(review_db) == [(9, 'paused', 0)]


@pytest.mark.parametrize('names', [[RESERVED], ['one', 'two'], []])
def test_alert_early_returns_keep_observation(review_db, lane, names, monkeypatch):
    for name in names:
        review_db.execute(text("INSERT INTO print_jobs(printer_id,status,filename,started_at) VALUES(9,'running',:name,CURRENT_TIMESTAMP)"),
                          {'name': name})
    review_db.commit()
    stage = Mock()
    monkeypatch.setattr(job_faults, 'stage', stage)
    printer = 9 if names else 999
    job_faults._notify(printer, 'paused', None)
    stage.assert_not_called()
    assert log(review_db) == [(printer, 'paused', 0)]


def test_telemetry_submits_without_sql(monkeypatch):
    worker, engine = Mock(), Mock()
    monkeypatch.setattr(job_faults, '_worker', worker)
    monkeypatch.setattr(db, 'current_engine', engine)
    assert job_faults.notify(9, 'paused', occurred=START)
    worker.submit.assert_called_once_with(job_faults._notify, 9, 'paused', None, occurred=START, context=None)
    engine.assert_not_called()


def observe(db, *, witnessed=True, elapsed=None, name='part.gcode', source='moonraker-first-start'):
    return observe_start(db.connection(), printer_id=9, protocol='moonraker', filename=name, job_name=name,
                         physical_values={'started_at': START.isoformat()}, source=source, witnessed=witnessed,
                         allow_physical_resume=True, observed_elapsed=elapsed)


@pytest.mark.parametrize('name', ['part.gcode', RESERVED])
def test_witnessed_hand_start_is_atomic(review_db, name, monkeypatch):
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService
    monkeypatch.setitem(registry._providers, 'EducationPolicyProvider', EducationPolicyService())
    result = observe(review_db, name=name)
    assert result.fresh and result.linked_job_id is None
    assert log(review_db) == [(9, 'started', 0)]
    row = review_db.execute(text('SELECT started_at,occurred_at,print_job_id,process '
                                 'FROM print_jobs CROSS JOIN printer_pause_log')).one()
    assert row.print_job_id == result.id and row.process == PAUSE_LOG_PROCESS
    assert utc(row.started_at) == utc(row.occurred_at) == START
    review_db.rollback()
    assert log(review_db) == []
    assert not review_db.execute(text('SELECT id FROM print_jobs')).first()


def test_continuation_and_mid_print_adoptions_have_no_marker(review_db):
    adopted = observe(review_db, witnessed=False, elapsed=3600)
    assert adopted.fresh
    continued = observe(review_db)
    assert not continued.fresh and continued.id == adopted.id
    assert observe(review_db, name='other.gcode', witnessed=False, source='bambu-operator-first-seen-mid-print').fresh
    assert log(review_db) == []


def test_invalid_timer_does_not_abort_start_or_claim_coverage(review_db):
    assert observe(review_db, elapsed='invalid').fresh
    assert log(review_db) == []


def test_missing_log_does_not_abort_start_but_fails_read(review_db):
    review_db.execute(text('DROP TABLE printer_pause_log'))
    result = observe(review_db)
    review_db.commit()
    assert review_db.scalar(text('SELECT id FROM print_jobs')) == result.id
    with pytest.raises(OperationalError, match='no such table: printer_pause_log'):
        get_print_job(result.id, review_db, ACTOR)


@pytest.mark.parametrize('witnessed,expected', [(False, []), (True, [(9, 'started', 0)])])
def test_monitor_hand_start_dbapi_path(review_db, lane, monkeypatch, witnessed, expected):
    from core import db_utils
    from modules.notifications import job_events
    monkeypatch.setattr(db_utils, 'engine', review_db.get_bind())
    monkeypatch.setattr(job_events, 'get_event_bus', Mock())
    monkeypatch.setattr(job_events, 'cancel_bed_cooled_monitor', Mock())
    assert job_events.job_started(9, 'part.gcode', observed_elapsed=0, witnessed=witnessed)
    assert log(review_db) == expected


def test_first_observation_twenty_minutes_in_is_known(review_db, lane):
    record = observe(review_db)
    review_db.commit()
    job_faults._notify(9, 'resumed', None, occurred=START + timedelta(minutes=20))
    finish(review_db, record, seconds=1300)
    assert log(review_db) == [(9, 'started', 0), (9, 'resumed', 0)]
    assert get_print_job(record.id, review_db, ACTOR)['paused_seconds'] == 0


def test_late_observations_bypass_repeat_filter(review_db, lane):
    record = observe(review_db)
    review_db.commit()
    job_faults._notify(9, 'resumed', None, occurred=START + timedelta(seconds=22))
    job_faults._notify(9, 'paused', None, occurred=START + timedelta(seconds=10))
    # A second older resume would normally be skipped after a resume.
    job_faults._notify(9, 'resumed', None, occurred=START + timedelta(seconds=5))
    finish(review_db, record)
    assert log(review_db) == [(9, 'started', 0), (9, 'resumed', 0), (9, 'paused', 0), (9, 'resumed', 0)]
    assert get_print_job(record.id, review_db, ACTOR)['paused_seconds'] == 12


@pytest.mark.parametrize('pause_committed', [False, True])
def test_resume_drained_after_terminal_commit_updates_print_record(review_db, lane, monkeypatch, pause_committed):
    record = observe(review_db)
    review_db.commit()
    if pause_committed:
        job_faults._notify(9, 'paused', None, occurred=START + timedelta(seconds=10))
    release = Event()
    with ThreadPoolExecutor(max_workers=1) as worker:
        monkeypatch.setattr(job_faults, '_worker', worker)
        worker.submit(release.wait, 30)
        try:
            if not pause_committed:
                assert job_faults.notify(9, 'paused', occurred=START + timedelta(seconds=10))
            assert job_faults.notify(9, 'resumed', occurred=START + timedelta(seconds=22))
            finish(review_db, record)
            changes = review_db.scalar(text('SELECT total_changes()'))
            before = get_print_job(record.id, review_db, ACTOR)['paused_seconds']
            assert review_db.scalar(text('SELECT total_changes()')) == changes
            if pause_committed:
                assert before == 50
            stored = review_db.execute(text('SELECT * FROM print_jobs WHERE id=:id'), {'id': record.id}).one()
            assert {'paused_seconds', 'paused_since'}.isdisjoint(stored._mapping)
            review_db.rollback()
        finally:
            release.set()
    assert get_print_job(record.id, review_db, ACTOR)['paused_seconds'] == 12


@pytest.mark.parametrize('witnessed,elapsed,known', [
    (False, 30, False), (True, 30, True), (True, 120, True), (True, 121, False), (True, 3600, False)])
def test_moonraker_start_or_first_look(moonraker, review_db, monkeypatch, witnessed, elapsed, known):
    monkeypatch.setattr(job_faults, 'notify', Mock())
    monitor = moonraker.monitor()
    if witnessed:
        monitor._process_status(moonraker_status('complete', filename=''))
    monitor._process_status(moonraker_status('printing', total=elapsed))
    assert monitor._current_job_db_id
    assert log(review_db) == ([(59, 'started', 0)] if known else [])
    row = get_print_job(monitor._current_job_db_id, review_db, ACTOR)
    assert row['paused_seconds'] == (0 if known else None)
    assert row['paused_since'] is None


@pytest.mark.parametrize('witnessed', [True, False])
def test_bambu_start_or_first_look(manual_bambu, review_db, monkeypatch, witnessed):
    monkeypatch.setattr(job_faults, 'notify', Mock())
    review_db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE id=:id"),
                      {'id': manual_bambu.identifier})
    review_db.commit()
    monitor = manual_bambu.monitor()
    if witnessed:
        packet(monitor, gcode_state='IDLE')
    packet(monitor, gcode_state='RUNNING', subtask_name='new.gcode')
    assert monitor._current_job_id and monitor._current_job_id != manual_bambu.identifier
    assert log(review_db) == ([(59, 'started', 0)] if witnessed else [])


def test_observations_carry_odins_clock_and_only_the_timeline_sends_them(monkeypatch):
    """The repeat filter relies on send order being time order: no sender may pass a printer's clock."""
    import pathlib
    from core import job_timeline
    backend = pathlib.Path(job_timeline.__file__).resolve().parents[1]
    senders = sorted(str(path.relative_to(backend)) for path in backend.rglob('*.py')
                     if 'preserved' not in str(path) and path.name != 'job_faults.py'
                     and 'job_faults import notify' in path.read_text())
    assert senders == ['core/job_timeline.py']
    fixed = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
    seen = []
    monkeypatch.setattr(job_timeline, 'now', lambda: fixed)
    monkeypatch.setattr(job_faults, 'notify', lambda printer, kind, code=None, *, occurred=None, context=None:
                        seen.append((kind, occurred)) or True)
    monkeypatch.setattr(job_timeline, 'enqueue', lambda item: True)
    job_timeline.for_printer(7, 'paused')
    job_timeline.close_pause_episode(7)
    assert [kind for kind, _ in seen] == ['paused', 'resumed']
    assert all(utc(at) == fixed for _, at in seen)

