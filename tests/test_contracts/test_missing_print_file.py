"""A missing print file must not keep other work from an idle printer."""
import hashlib
import time

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from modules.printers import dispatch
from tests.test_contracts.test_deploy_dispatch_freeze import dispatch_case, review_db, window

MESSAGE = "The print file for this job is missing. Upload it again and add a new job."


@pytest.fixture
def queue(dispatch_case, tmp_path, monkeypatch):
    from core.dependencies import get_current_user
    from modules.notifications import alert_dispatcher
    engine, client = dispatch_case
    client.app.dependency_overrides[get_current_user] = lambda: {'role': 'admin', 'id': 3, 'group_id': 1}
    path = tmp_path / 'private-part.gcode'
    monkeypatch.setenv('AUTO_DISPATCH', 'true')
    monkeypatch.setenv('PRINT_FILE_STORAGE_ROOT', str(tmp_path))
    monkeypatch.setattr(alert_dispatcher, 'deliver_staged_alert', lambda *args: None)
    sent = []
    monkeypatch.setattr(dispatch, '_dispatch_moonraker',
                        lambda jid, *args, **kwargs: (sent.append(jid) or True, 'Started'))
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO print_files(id,model_id,filename,stored_path,org_id) "
                          "VALUES(55,51,'part.gcode',:path,1)"), {'path': str(path)})
        conn.execute(text("UPDATE models SET print_file_id=52 WHERE id=51"))
        conn.execute(text("UPDATE jobs SET status='scheduled',print_file_id=55,priority=1,payload_sha256=:hash,"
                          "plate_index=0 WHERE id=53"), {'hash': hashlib.sha256(b'G90\n').hexdigest()})
    return engine, client, path, sent


def test_missing_head_sends_second_job(queue):
    engine, _, _, sent = queue
    dispatch.attempt_dispatch(59)
    assert sent == [54]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT id,status FROM jobs WHERE printer_id=59 ORDER BY id")).all() == [
            (53, 'scheduled'), (54, 'printing')]


def observe_attempts(monkeypatch):
    attempts = []
    send = dispatch.dispatch_job

    def observed(pid, jid):
        assert jid not in attempts
        attempts.append(jid)
        return send(pid, jid)

    monkeypatch.setattr(dispatch, 'dispatch_job', observed)
    return attempts


def test_two_missing_then_good_in_priority_order(queue, monkeypatch):
    engine, _, _, sent = queue
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO jobs(id,model_id,item_name,status,printer_id,charged_to_org_id,print_file_id,priority) "
                          "VALUES(56,51,'Second','scheduled',59,1,55,2)"))
    attempts = observe_attempts(monkeypatch)
    dispatch.attempt_dispatch(59)
    assert attempts == [53, 56, 54]
    assert sent == [54]


def test_missing_education_head_and_missing_generic_fallback(queue, monkeypatch):
    engine, _, path, sent = queue
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='scheduled',printer_id=59,hold=FALSE,priority=1,"
                          "queue_position=1 WHERE id=13"))
        conn.execute(text("UPDATE education_submissions SET status='scheduled',approved_printer_id=59 WHERE job_id=13"))
        conn.execute(text("UPDATE print_files SET stored_path=:path WHERE id=11"),
                     {'path': str(path.with_suffix('.3mf'))})
    attempts = observe_attempts(monkeypatch)
    dispatch.attempt_dispatch(59)
    assert attempts == [13, 53, 54] and sent == [54]


def test_all_missing_bounded_each_pass_then_restored(queue, monkeypatch):
    engine, _, path, sent = queue
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET print_file_id=55 WHERE id=54"))
        before = conn.execute(text("SELECT * FROM jobs WHERE printer_id=59 ORDER BY id")).all()
    attempts = observe_attempts(monkeypatch)
    for _ in range(4):
        attempts.clear()
        dispatch.attempt_dispatch(59)
        assert attempts == [53, 54] and not sent
        with engine.begin() as conn:
            conn.execute(text("UPDATE alerts SET is_read=TRUE,is_dismissed=TRUE WHERE job_id=53"))
    with engine.connect() as conn:
        assert conn.execute(text("SELECT * FROM jobs WHERE printer_id=59 ORDER BY id")).all() == before
        assert conn.execute(text("SELECT message FROM alerts WHERE job_id=53")).all() == [(MESSAGE,)]
    path.write_bytes(b'G90\n')
    attempts.clear()
    dispatch.attempt_dispatch(59)
    assert attempts == sent == [53]


@pytest.mark.parametrize('kind', ['empty', 'directory'])
def test_empty_path_or_non_file_also_records_refusal(queue, kind):
    engine, _, path, sent = queue
    with engine.begin() as conn:
        conn.execute(text("UPDATE print_files SET stored_path=:path WHERE id=55"),
                     {'path': '' if kind == 'empty' else str(path.parent)})
    dispatch.attempt_dispatch(59)
    assert sent == [54]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT message FROM alerts WHERE job_id=53")).scalar_one() == MESSAGE


def test_missing_storage_folder_suppresses_all_job_alerts(queue, monkeypatch):
    engine, _, path, sent = queue
    folder = path.parent / 'unmounted'
    monkeypatch.setenv('PRINT_FILE_STORAGE_ROOT', str(folder))
    with engine.begin() as conn:
        conn.execute(text("UPDATE print_files SET stored_path=:path WHERE id IN (52,55)"),
                     {'path': str(folder / path.name)})
        conn.execute(text("UPDATE jobs SET charged_to_user_id=3 WHERE id=54"))
    dispatch.attempt_dispatch(59)
    assert not sent
    with engine.connect() as conn:
        assert not conn.execute(text("SELECT 1 FROM alerts WHERE job_id IN (53,54)")).first()


@pytest.mark.parametrize('error', [PermissionError, OSError])
def test_storage_errors_hold_the_queue_without_exposing_the_path(queue, monkeypatch, error):
    import os
    _, _, path, sent = queue
    stat = os.stat

    def unavailable(name, *args, **kwargs):
        if name == str(path):
            raise error(str(path))
        return stat(name, *args, **kwargs)

    monkeypatch.setattr(os, 'stat', unavailable)
    success, message = dispatch.dispatch_job(59, 53)
    assert not success and str(path) not in message and message != MESSAGE
    attempts = observe_attempts(monkeypatch)
    dispatch.attempt_dispatch(59)
    assert attempts == [53] and not sent


def test_other_refusal_stops_before_next_job(queue, monkeypatch):
    engine, _, path, sent = queue
    path.write_bytes(b'G90\n')
    with engine.begin() as conn:
        conn.execute(text("UPDATE print_files SET compatible_api_types='bambu' WHERE id=55"))
    attempts = observe_attempts(monkeypatch)
    dispatch.attempt_dispatch(59)
    assert attempts == [53] and not sent


def test_fallback_filament_hold_stops_before_a_third_job(queue, monkeypatch):
    from modules.printers.filament_check import write_settings
    from tests.test_contracts.test_home_assistant_status_next import _load, _spool
    engine, _, _, sent = queue
    with Session(engine) as db:
        _spool(db, 1, 1)
        _load(db, 59, 1, 1)
        write_settings(db, mode='hold')
        db.execute(text("UPDATE jobs SET quantity=1 WHERE id=54"))
        db.execute(text("UPDATE print_files SET filaments_json=:f WHERE id=52"),
                   {'f': '[{"slot":1,"type":"PLA","used_grams":50}]'})
        db.execute(text("INSERT INTO jobs(id,model_id,item_name,status,printer_id,charged_to_org_id,priority) "
                        "VALUES(56,51,'Third','scheduled',59,1,5)"))
        db.commit()
    attempts = observe_attempts(monkeypatch)
    dispatch.attempt_dispatch(59)
    assert attempts == [53, 54] and not sent
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM audit_logs WHERE action='job.filament_hold' AND entity_id=54"))


def test_deferred_fallback_keeps_idle_retry(queue):
    from modules.printers.quiet_dispatch import dispatch_after_idle, retry_quiet_dispatches
    engine, _, _, sent = queue
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET not_before='2099-01-01' WHERE id=54"))
    dispatch_after_idle(59)
    assert not sent
    with engine.begin() as conn:
        assert conn.scalar(text("SELECT count(*) FROM system_config WHERE key='quiet-dispatch:59'"))
        conn.execute(text("UPDATE jobs SET not_before=NULL WHERE id=54"))
    retry_quiet_dispatches()
    assert sent == [54]


def test_quiet_hours_begin_between_attempts(queue, monkeypatch):
    from core import scheduler_settings
    _, _, _, sent = queue
    attempts = observe_attempts(monkeypatch)
    monkeypatch.setattr(scheduler_settings, 'is_in_quiet_hours', lambda *args: bool(attempts))
    assert dispatch.attempt_dispatch(59) is False
    assert attempts == [53] and not sent


@pytest.mark.parametrize('gate', ['quiet', 'plate', 'stagger', 'uncertain'])
def test_automatic_gates_still_block(queue, monkeypatch, gate):
    from core import auto_start_gap, dispatch_claims, scheduler_settings
    engine, _, _, sent = queue
    if gate == 'quiet':
        monkeypatch.setattr(scheduler_settings, 'is_in_quiet_hours', lambda *args: True)
    elif gate == 'plate':
        from modules.printers.models import Printer
        from modules.printers.plate_clear import plate_clear_states
        with Session(engine) as db:
            db.execute(text("UPDATE printers SET wait_for_plate_clear=TRUE WHERE id=59"))
            db.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at,ended_at) "
                            "VALUES(59,'Finished','completed','2026-01-01','2026-01-02')"))
            db.commit()
            state = plate_clear_states(db, [db.get(Printer, 59)], {'id': 3, 'role': 'admin', 'group_id': 1})[59]
            assert state['releases_job']['id'] == 54
    elif gate == 'stagger':
        with Session(engine) as db:
            auto_start_gap.set_gap_seconds(db, 120)
            db.commit()
        assert auto_start_gap.record_start(engine, automatic=False)
    else:
        claim = dispatch_claims.acquire(engine, 59, 53, 'a'*64, 'b'*64, 'c'*64, 1)
        assert claim.status == 'acquired'
        with engine.begin() as conn:
            conn.execute(text("UPDATE printer_dispatch_claims SET state='uncertain' WHERE job_id=53"))
    attempts = observe_attempts(monkeypatch)
    outcome = dispatch.attempt_dispatch(59)
    assert not sent
    assert attempts == ([] if gate in ('quiet', 'plate') else [53, 54])
    if gate != 'uncertain':
        assert outcome is False
    with engine.connect() as conn:
        if gate == 'stagger':
            assert auto_start_gap.staggered_jobs(conn, [59]) == {auto_start_gap.marker_key(59): 54}
        if gate == 'uncertain':
            assert conn.execute(text("SELECT job_id,state FROM printer_dispatch_claims")).all() == [(53, 'uncertain')]


@pytest.mark.parametrize('query,status', [('', 'scheduled'), ('?wait=true', 'pending')])
def test_manual_response_saved_reason_alert_and_audit_are_private(queue, query, status):
    engine, client, path, sent = queue
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status=:status WHERE id=53"), {'status': status})
    response = client.post('/api/jobs/53/dispatch' + query)
    assert response.status_code == 400
    assert response.json() == {'detail': MESSAGE}
    assert not sent
    with Session(engine) as db:
        deadline = time.monotonic() + 5
        while not db.scalar(text("SELECT count(*) FROM job_timeline_events WHERE job_id=53 AND code='PRINT_FILE_MISSING'")):
            assert time.monotonic() < deadline
            time.sleep(.02)
        job = client.get('/api/jobs/53').json()
        assert job['waiting_reason']['code'] == 'dispatch_refused'
        assert job['waiting_reason']['detail'] == MESSAGE
        assert job['print_file_missing'] is True
        assert str(path) not in str(job)
        alerts = db.execute(text("SELECT * FROM alerts WHERE job_id=53")).mappings().all()
        assert len(alerts) == 1 and alerts[0]['message'] == MESSAGE
        assert str(path) not in str(alerts)
        if not query:
            assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='job.dispatch_requested' AND entity_id=53"))
        for statement in ("SELECT * FROM audit_logs", "SELECT * FROM jobs WHERE id=53",
                          "SELECT * FROM job_timeline_events WHERE job_id=53",
                          "SELECT * FROM system_config WHERE key='dispatch_result:53'"):
            assert str(path) not in str(db.execute(text(statement)).mappings().all())
    listed = client.get('/api/jobs?printer_id=59').json()
    assert next(row for row in listed if row['id'] == 53)['waiting_reason'] == job['waiting_reason']
    assert str(path) not in str(listed)
    path.write_bytes(b'G90\n')
    restored = client.get('/api/jobs/53').json()
    assert 'print_file_missing' not in restored
    assert restored['waiting_reason'] != job['waiting_reason']
