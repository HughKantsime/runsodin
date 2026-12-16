"""Automatic dispatch uses the physical plate and the normal queue selection."""
import json
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_plate_clear_state import plate_client
from tests.test_contracts.test_plate_clear_confirmation import (
    WRITE, audits, events, finished, floor, print_record, review_db, stored_clear, token_client,
)

CLAIM = ("With automatic dispatch on, confirming the cleared bed releases the next queued job "
         "on printers set to wait. Otherwise it records the cleared bed.")


@pytest.fixture
def queued(plate_client, monkeypatch, tmp_path):
    from core import db as database
    from modules.printers import dispatch
    client, issue, db = plate_client
    monkeypatch.setattr(database, "engine", db.get_bind())
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    db.execute(text("UPDATE printers SET api_type='moonraker', wait_for_plate_clear=TRUE, "
                    "last_seen=CURRENT_TIMESTAMP WHERE id=199"))
    path = tmp_path / 'part.gcode'
    path.write_bytes(b'G90\n')
    db.execute(text("INSERT INTO print_files(id,filename,original_filename,stored_path) "
                    "VALUES(811,'part.gcode','part.gcode',:path)"), {'path': str(path)})
    db.execute(text("INSERT INTO models(id,name,print_file_id) VALUES(812,'Part',811)"))
    db.execute(text("UPDATE print_files SET model_id=812 WHERE id=811"))
    db.execute(text("INSERT INTO jobs(id,model_id,item_name,printer_id,charged_to_org_id,status) "
                    "VALUES(804,812,'Next part',199,1,'scheduled')"))
    from core.scheduler_settings import disable_blackout
    disable_blackout(db)
    db.commit()
    sends = []

    def start(pid, jid):
        # A separate connection must see the committed confirmation before a send.
        with db.get_bind().begin() as conn:
            sends.append((pid, jid, conn.scalar(text("SELECT count(*) FROM audit_logs "
                                                     "WHERE action='printer.plate_clear_confirmed'"))))
            conn.execute(text("UPDATE jobs SET status='printing' WHERE id=:id"), {"id": jid})
        return True, "Print started"

    monkeypatch.setattr(dispatch, "dispatch_job", start)
    return client, issue, db, sends


@pytest.mark.parametrize("source", ["job", "printer", "archived_job", "archived_print"])
@pytest.mark.parametrize("outcome", ["completed", "failed", "cancelled"])
def test_confirmation_releases_the_visible_candidate_once(queued, source, outcome):
    from modules.printers.dispatch import attempt_dispatch
    client, issue, db, sends = queued
    if source.startswith("archived"):
        db.execute(text("UPDATE jobs SET printer_id=199,status=:status,actual_end='2026-01-01' WHERE id=13"),
                   {"status": outcome})
        db.execute(text("UPDATE education_submissions SET archived_at='2026-01-02' WHERE job_id=13"))
        db.commit()
        if source == "archived_print":
            print_record(db, job=13, status=outcome)
    elif source == "printer":
        print_record(db, status=outcome)
    else:
        finished(db, 802, status=outcome)
    assert CLAIM in (Path(__file__).resolve().parents[2] / "FEATURES.md").read_text()
    attempt_dispatch(199)
    assert sends == []
    state = client.get('/printers/199', headers=issue(WRITE)).json()['plate_clear']
    assert state['needed'] and state['releases_job'] == {'id': 804, 'name': 'Next part'}
    if source.startswith("archived"):
        assert state['last_print_ended_at'] is None
    response = client.post('/printers/199/plate-cleared', headers=issue(WRITE),
                           json={'expected_release_job_id': 804})
    assert response.status_code == 200
    client.post('/printers/199/plate-cleared', headers=issue(WRITE))
    assert sends == [(199, 804, 1)]
    if source.startswith("archived"):
        assert events(db) == [] and stored_clear(db).get('print_job_id') is None
        assert set(json.loads(audits(db)[0].details)) <= {'printer_id', 'actor_token_id'}
        assert set(response.json()) == {'success', 'message', 'plate_clear_confirmed_at'}


def reason(db):
    from modules.jobs.models import Job
    from modules.jobs.waiting_reason import add_waiting_reasons
    job = db.get(Job, 804)
    return add_waiting_reasons(db, [job], {"role": "admin", "group_id": 1, "id": 3})[0].waiting_reason


@pytest.mark.parametrize("change", [
    "hold", "cancel", "move", "unassign", "defer", "rename", "delete_printer", "deactivate",
    "setting_off", "automatic_off", "restart", "reservation",
])
def test_queue_edits_and_restart_recompute_the_wait(queued, change, monkeypatch):
    from modules.printers.dispatch import attempt_dispatch
    client, issue, db, sends = queued
    print_record(db)
    attempt_dispatch(199)
    assert sends == [] and reason(db) == {"code": "plate_clear",
        "detail": "Waiting for the plate to be cleared on Synthetic printer."}
    mutations = {
        "hold": "UPDATE jobs SET hold=TRUE WHERE id=804",
        "cancel": "UPDATE jobs SET status='cancelled' WHERE id=804",
        "move": "UPDATE jobs SET printer_id=10 WHERE id=804",
        "unassign": "UPDATE jobs SET printer_id=NULL,status='pending' WHERE id=804",
        "defer": "UPDATE jobs SET not_before='2099-01-01' WHERE id=804",
        "rename": "UPDATE jobs SET item_name='Edited part' WHERE id=804",
        "delete_printer": "DELETE FROM printers WHERE id=199",
        "deactivate": "UPDATE printers SET is_active=FALSE WHERE id=199",
        "setting_off": "UPDATE printers SET wait_for_plate_clear=FALSE WHERE id=199",
    }
    if change in mutations:
        db.execute(text(mutations[change]))
    elif change == "automatic_off":
        monkeypatch.setenv("AUTO_DISPATCH", "false")
    elif change == "reservation":
        from datetime import datetime, timedelta, timezone
        from core import printer_reservations
        monkeypatch.setattr(printer_reservations, "enabled", lambda: True)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.execute(text("INSERT INTO printer_reservations(printer_id,org_id,reserved_for_user_id,starts_at,ends_at,note,created_at) "
                        "VALUES(199,1,1,:start,:end,'Reserved',:start)"), {"start": now - timedelta(hours=1), "end": now + timedelta(hours=1)})
    db.commit()
    if change == "restart":
        db.close()
        db.get_bind().dispose()
    if change == "delete_printer":
        assert db.scalar(text("SELECT printer_id FROM jobs WHERE id=804")) is None
        assert (reason(db) or {}).get("code") != "plate_clear"
        return
    state = client.get('/printers/199', headers=issue(WRITE)).json()['plate_clear']
    if change in ("rename", "restart"):
        assert state['releases_job'] == {"id": 804, "name": "Edited part" if change == "rename" else "Next part"}
    else:
        assert state['has_waiting_job'] is False and state['releases_job'] is None
        assert (reason(db) or {}).get("code") != "plate_clear"
    response = client.post('/printers/199/plate-cleared', headers=issue(WRITE))
    assert response.status_code == 200
    if change in ("rename", "restart"):
        assert sends == [(199, 804, 1)]
    else:
        assert sends == []
    if change == "setting_off":
        # Disabling the gate leaves the saved idle transition eligible for replay.
        from modules.printers.quiet_dispatch import retry_quiet_dispatches
        retry_quiet_dispatches()
        assert sends == [(199, 804, 1)]
    if change == "hold":
        assert reason(db) == {"code": "on_hold"}
    if change == "reservation":
        assert reason(db)['code'] == "printer_reserved"


@pytest.mark.parametrize('printed', [True, False])
def test_idle_starts_normally_with_setting_off_or_a_never_used_bed(queued, printed):
    from modules.printers.dispatch import attempt_dispatch
    client, issue, db, sends = queued
    if printed:
        db.execute(text("UPDATE printers SET wait_for_plate_clear=FALSE WHERE id=199"))
        print_record(db)
    else:
        assert not client.get('/printers/199', headers=issue(WRITE)).json()['plate_clear']['needed']
    attempt_dispatch(199)
    assert sends == [(199, 804, 0)]


def test_committed_confirmation_racing_idle_enters_one_adapter(floor, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from tests.test_contracts.dispatch_test_support import configure_dispatch
    from modules.printers import dispatch

    client, issue, db = floor
    engine, _ = configure_dispatch(db, tmp_path, monkeypatch)
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE printers SET wait_for_plate_clear=TRUE WHERE id=59")
        conn.exec_driver_sql("INSERT INTO print_jobs(printer_id,job_name,status,started_at,ended_at) "
                             "VALUES(59,'Physical print','completed','2026-01-01','2026-01-02')")
    entered, finish = Event(), Event()
    calls = []

    def adapter(job_id, *args, **kwargs):
        calls.append(job_id)
        entered.set()
        assert finish.wait(10)
        return True, "accepted"

    monkeypatch.setattr(dispatch, "_dispatch_moonraker", adapter)
    dispatch.attempt_dispatch(59)
    assert calls == []
    headers = issue(WRITE)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(client.post, '/printers/59/plate-cleared', headers=headers)
        try:
            assert entered.wait(8)
            dispatch.attempt_dispatch(59)
            assert len(calls) == 1
        finally:
            finish.set()
        assert first.result(10).status_code == 200
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status FROM jobs WHERE id=:id"), {"id": calls[0]}).scalar_one() == "printing"


def test_archived_end_is_private_on_card_and_home_assistant(plate_client, monkeypatch):
    from tests.test_contracts.test_plate_clear_state import read
    client, issue, db = plate_client
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    db.execute(text("UPDATE printers SET wait_for_plate_clear=TRUE WHERE id=199"))
    db.execute(text("UPDATE jobs SET printer_id=199,status='completed',actual_end='2026-01-01' WHERE id=13"))
    db.execute(text("UPDATE education_submissions SET archived_at='2026-01-02' WHERE job_id=13"))
    db.commit()
    for surface in ('detail', 'list', 'feed'):
        plate = read(client, issue(['read']), surface)['plate_clear']
        assert plate == {'needed': True, 'last_print_ended_at': None, 'releases_job': None, 'has_waiting_job': False}


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_manual_start_preserves_existing_admission(native_engine, monkeypatch, tmp_path):
    from core import db_compat
    from modules.printers import dispatch
    from tests.test_contracts.dispatch_test_support import configure_dispatch
    from tests.test_contracts.test_education_review_workflow import review_session

    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    with review_session(native_engine) as db:
        engine, _ = configure_dispatch(db, tmp_path, monkeypatch)
        with engine.begin() as conn:
            conn.exec_driver_sql("UPDATE printers SET wait_for_plate_clear=TRUE WHERE id=59")
            conn.exec_driver_sql("INSERT INTO print_jobs(printer_id,job_name,status,started_at,ended_at) "
                                 "VALUES(59,'Previous print','failed','2026-01-01','2026-01-02')")
        monkeypatch.setenv('AUTO_DISPATCH', 'true')
        calls = []
        def adapter(job_id, *args, **kwargs):
            calls.append(job_id)
            return True, 'accepted'
        monkeypatch.setattr(dispatch, '_dispatch_moonraker', adapter)
        dispatch.attempt_dispatch(59)
        assert calls == []
        assert dispatch.dispatch_job(59, 53)[0] and calls == [53]


def test_archiving_the_previous_print_does_not_dirty_a_confirmed_bed(queued):
    client, issue, db, _ = queued
    db.execute(text("UPDATE jobs SET hold=TRUE WHERE id=804"))
    db.execute(text("UPDATE jobs SET printer_id=199,actual_end='2026-01-01',status='completed' WHERE id=13"))
    db.commit()
    headers = issue(WRITE)
    first = client.post('/printers/199/plate-cleared', headers=headers)
    assert first.status_code == 200
    assert [event.job_id for event in events(db)] == [13]
    db.execute(text("UPDATE education_submissions SET archived_at=CURRENT_TIMESTAMP WHERE job_id=13"))
    db.commit()
    plate = client.get('/printers/199', headers=headers).json()['plate_clear']
    assert plate['needed'] is False and plate['last_print_ended_at'] is None
    repeat = client.post('/printers/199/plate-cleared', headers=headers)
    assert repeat.status_code == 200
    assert repeat.json()['plate_clear_confirmed_at'] == first.json()['plate_clear_confirmed_at']
    assert len(audits(db)) == 1 and stored_clear(db) is None
    assert [event.job_id for event in events(db)] == [13]


def test_next_job_facts_identify_the_wait_without_disclosing_a_hidden_candidate(queued):
    from tests.test_contracts.test_plate_clear_state import read
    client, issue, db, _ = queued
    print_record(db)
    facts = read(client, issue(['read']), 'feed')
    assert facts['next_job']['id'] == 804 and facts['next_job']['ready'] is False
    assert facts['plate_clear']['releases_job'] == {'id': 804, 'name': 'Next part'}
    db.execute(text("UPDATE jobs SET charged_to_org_id=2 WHERE id=804"))
    db.commit()
    hidden = read(client, issue(['read:printers', 'read:jobs']), 'detail')['plate_clear']
    assert hidden['needed'] and hidden['has_waiting_job'] and hidden['releases_job'] is None


@pytest.mark.parametrize('change', ['setting_off', 'automatic_off', 'new_end'])
def test_admission_rechecks_confirmation_during_preparation(floor, tmp_path, monkeypatch, change):
    from modules.printers import dispatch, dispatch_acquisition
    from tests.test_contracts.dispatch_test_support import configure_dispatch
    client, issue, db = floor
    engine, _ = configure_dispatch(db, tmp_path, monkeypatch)
    monkeypatch.setenv('AUTO_DISPATCH', 'true')
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE printers SET wait_for_plate_clear=TRUE WHERE id=59")
        conn.exec_driver_sql("INSERT INTO jobs(printer_id,item_name,status,actual_end) "
                             "VALUES(59,'Previous print','completed','2026-01-02')")

    def change_while_checking_readiness(*args):
        if change == 'automatic_off':
            monkeypatch.setenv('AUTO_DISPATCH', 'false')
        else:
            with engine.begin() as conn:
                if change == 'setting_off':
                    conn.exec_driver_sql("UPDATE printers SET wait_for_plate_clear=FALSE WHERE id=59")
                else:
                    conn.exec_driver_sql("INSERT INTO jobs(printer_id,item_name,status,actual_end) "
                                         "VALUES(59,'Later print','failed','2099-01-01')")
        return True

    monkeypatch.setattr(dispatch_acquisition, 'bounded_status_is_idle', change_while_checking_readiness)
    calls = []
    def adapter(*args, **kwargs):
        calls.append(args[0])
        return True, 'accepted'
    monkeypatch.setattr(dispatch, '_dispatch_moonraker', adapter)
    assert client.post('/printers/59/plate-cleared', headers=issue(WRITE)).status_code == 200
    assert calls == []


def test_printer_settings_patch_persists_only_when_supplied(floor):
    client, issue, _ = floor
    headers = issue(WRITE)
    endpoint = '/printers/199'
    assert client.get(endpoint, headers=headers).json()['wait_for_plate_clear'] is False
    for patch, expected in (({'wait_for_plate_clear': True}, True), ({'nickname': 'Bench'}, True),
                            ({'wait_for_plate_clear': False}, False)):
        response = client.patch(endpoint, headers=headers, json=patch)
        assert response.status_code == 200
        assert client.get(endpoint, headers=headers).json()['wait_for_plate_clear'] is expected


def test_changed_scheduled_candidate_requires_fresh_confirmation(queued):
    client, issue, db, sends = queued
    print_record(db)
    db.execute(text("INSERT INTO jobs(id,model_id,item_name,printer_id,charged_to_org_id,status,priority) "
                    "VALUES(805,812,'New head',199,1,'scheduled',1)"))
    db.commit()
    response = client.post('/printers/199/plate-cleared', headers=issue(WRITE),
                           json={'expected_release_job_id': 804})
    assert response.status_code == 409
    assert response.json()['detail']['plate_clear']['releases_job']['id'] == 805
    assert sends == [] and stored_clear(db) is None and not audits(db)


@pytest.mark.parametrize("disable_wait,run_late_task", [(False, False), (True, False), (True, True)])
def test_restart_after_commit_before_the_dispatch_task(queued, monkeypatch, disable_wait, run_late_task):
    from fastapi import BackgroundTasks
    from modules.printers.quiet_dispatch import dispatch_after_idle, retry_quiet_dispatches
    client, issue, db, sends = queued
    print_record(db)
    # The API worker exits after the response commits but before its task runs.
    monkeypatch.setattr(BackgroundTasks, 'add_task', lambda *args, **kwargs: None)
    assert client.post('/printers/199/plate-cleared', headers=issue(WRITE)).status_code == 200
    assert sends == []
    if disable_wait:
        db.execute(text("UPDATE printers SET wait_for_plate_clear=FALSE WHERE id=199"))
        db.commit()
    if run_late_task:
        dispatch_after_idle(199, after_plate_clear=True)
        assert sends == []
    db.close()
    db.get_bind().dispose()
    retry_quiet_dispatches()
    retry_quiet_dispatches()
    assert sends == [(199, 804, 1)]


def test_inactive_printer_confirmation_creates_no_retry(queued, monkeypatch):
    from fastapi import BackgroundTasks
    client, issue, db, sends = queued
    print_record(db)
    db.execute(text("UPDATE printers SET is_active=FALSE WHERE id=199"))
    db.commit()
    tasks = []
    monkeypatch.setattr(BackgroundTasks, 'add_task', lambda *args, **kwargs: tasks.append(args))
    response = client.post('/printers/199/plate-cleared', headers=issue(WRITE))
    assert response.status_code == 200 and response.json()['plate_clear_confirmed_at']
    assert db.scalar(text("SELECT count(*) FROM system_config WHERE key='quiet-dispatch:199'")) == 0
    assert tasks == [] and sends == []


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize("deferral", ["quiet_hours", "not_before"])
def test_plate_clear_retry_after_setting_off_obeys_idle_gates(native_engine, deferral, tmp_path, monkeypatch):
    import asyncio
    from datetime import timedelta
    from fastapi import BackgroundTasks
    from sqlalchemy import select
    from core import db_compat, scheduler_settings
    from core.auto_start_gap import config, marker_key
    from modules.jobs.services import not_before
    from modules.printers import dispatch, quiet_dispatch
    from modules.printers.routes_controls import plate_cleared
    from tests.test_contracts.dispatch_test_support import configure_dispatch
    from tests.test_contracts.test_education_review_workflow import review_session

    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    quiet = deferral == "quiet_hours"
    monkeypatch.setattr(scheduler_settings, "is_in_quiet_hours", lambda *args: quiet)
    with review_session(native_engine) as db:
        configure_dispatch(db, tmp_path, monkeypatch)
        db.execute(text("UPDATE printers SET wait_for_plate_clear=TRUE WHERE id=59"))
        db.execute(text("UPDATE jobs SET status='completed',actual_end='2026-01-01' WHERE id=54"))
        if deferral == "not_before":
            due = not_before.now_utc() + timedelta(hours=1)
            db.execute(text("UPDATE jobs SET not_before=:due WHERE id=53"), {"due": due})
        db.commit()
        calls = []
        def adapter(job_id, *args, **kwargs):
            calls.append(job_id)
            return True, 'accepted'
        monkeypatch.setattr(dispatch, "_dispatch_moonraker", adapter)
        marker = select(config.c.value).where(config.c.key == marker_key(59))
        quiet_dispatch.dispatch_after_idle(59)
        assert db.scalar(marker).get("after_plate_clear") is None
        tasks = BackgroundTasks()
        result = asyncio.run(plate_cleared(59, tasks, {"id": 3, "role": "admin", "group_id": 1}, db))
        assert result["plate_clear_confirmed_at"]
        asyncio.run(tasks())
        assert db.scalar(marker)["after_plate_clear"] is True
        db.execute(text("UPDATE printers SET wait_for_plate_clear=FALSE WHERE id=59"))
        db.commit()
        quiet_dispatch.retry_quiet_dispatches()
        assert calls == []
        if deferral == "not_before":
            ordinary = db.scalar(marker)
            assert ordinary is not None and "after_plate_clear" not in ordinary
            monkeypatch.setattr(not_before, "now_utc", lambda: due)
        quiet = False
        quiet_dispatch.retry_quiet_dispatches()
        quiet_dispatch.retry_quiet_dispatches()
        assert calls == [53] and db.scalar(marker) is None
