"""Job start times through the real API, planner, and simulated dispatch boundary."""
import asyncio
import json
from unittest.mock import AsyncMock
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from core import job_timeline
from core.farm_time import set_farm_timezone
from modules.jobs import not_before
from modules.printers.dispatch_start_gates import PERSON_START_GATES, person_start_refusal
from tests.test_contracts.test_archive_reprint_behavior import reprint_client
from tests.test_contracts.test_cert_D_jobsC_wire import wire_client
from tests.test_contracts.test_deploy_dispatch_freeze import dispatch_case, window, assert_unstarted
from tests.test_contracts.test_education_review_workflow import review_db


@pytest.mark.parametrize("value,blocked,label", [
    (None, False, None), ("2026-03-08T06:30:00Z", False, "Sun Mar 8, 01:30"),
    ("2026-03-08T07:00:00+00:00", False, "Sun Mar 8, 03:00"),
    ("2026-03-08T08:30:00+01:00", True, "Sun Mar 8, 03:30"),
])
def test_shared_gate(review_db, value, blocked, label):
    set_farm_timezone(review_db, "America/New_York")
    review_db.flush()
    assert not_before.blocks(value, datetime(2026, 3, 8, 7)) is blocked
    if label:
        assert not_before.message(value, review_db) == "Set to start after " + label


@pytest.fixture
def now(monkeypatch):
    fixed = datetime(2026, 12, 1, 12)
    monkeypatch.setattr(not_before, "now_utc", lambda: fixed)
    return fixed


@pytest.mark.parametrize("entry", ["start", "move", "dispatch", "start-next"])
@pytest.mark.parametrize("days", [None, -1, 1])
def test_start_paths(dispatch_case, now, monkeypatch, entry, days):
    from modules.jobs.completion_summary import eligible
    from modules.jobs.models import Job
    from modules.printers import dispatch
    from modules.printers.models import Printer

    engine, client = dispatch_case
    when = None if days is None else now + timedelta(days=days)
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET not_before=:when, quantity=1 WHERE id=53"), {"when": when})
    blocked = days == 1
    calls = []
    monkeypatch.setattr(dispatch, "_dispatch_moonraker", lambda *a: (calls.append(True) or True, "Accepted"))
    with Session(engine) as db:
        label = not_before.message(when, db) if blocked else None
        assert eligible(db, db.get(Job, 53), db.get(Printer, 59), now) is (not blocked)
    if entry == "move":
        response = client.patch("/api/jobs/53/move", json={"printer_id": 59, "scheduled_start": now.isoformat()})
        assert response.status_code == (422 if blocked else 200), response.text
        if blocked:
            assert response.json()["detail"] == label
    elif entry == "start-next":
        response = client.post("/api/printers/59/start-next?wait=true", json={
            "suggested_job_id": 53, "suggestion_fingerprint": "f" * 64,
            "request_id": str(uuid4()), "bed_clear_confirmed": True})
        assert response.status_code == 200, response.text
        assert response.json()["success"] is (not blocked), response.text
        if blocked:
            assert (response.json()["code"], response.json()["message"]) == ("not_before", label)
    else:
        path = "start" if entry == "start" else "dispatch?wait=true"
        response = client.post("/api/jobs/53/" + path)
        assert response.status_code == ((409 if entry == "start" else 400) if blocked else 200), response.text
        if blocked:
            assert response.json()["detail"] == "not_before: " + label
    assert len(calls) == int(not blocked and entry in ("dispatch", "start-next"))


@pytest.mark.parametrize("during_preparation", [False, True])
def test_staged_dispatch_records_refusal(dispatch_case, now, monkeypatch, during_preparation):
    from modules.printers import dispatch, dispatch_acquisition, dispatch_background, start_next

    engine, client = dispatch_case
    def delay(*args):
        with engine.begin() as conn:
            conn.execute(text("UPDATE jobs SET not_before=:d WHERE id=53"), {"d": now + timedelta(minutes=8)})
        return True
    if during_preparation:
        monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", delay)
    else:
        delay()
    monkeypatch.setattr(dispatch, "_dispatch_moonraker", lambda *a: pytest.fail("Unexpected printer command"))
    response = client.post("/api/jobs/53/dispatch")
    assert response.status_code in (200, 202, 400), response.text
    assert dispatch_background.drain(5)
    job_timeline._writer.close()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT code FROM job_timeline_events WHERE job_id=53 AND kind='gate_refused'")).one() == ("NOT_BEFORE",)
        result = start_next.load(conn, dispatch_background.result_key(53))
    progress = client.get("/api/jobs/53/dispatch-status", params={"attempt_id": result["attempt_id"]}).json()
    assert progress["phase"] == "refused"
    assert progress["message"].startswith("not_before: Set to start after ")
    assert_unstarted(engine)


@pytest.mark.parametrize("delta", [None, -1, 1])
def test_idle_retry_respects_start(dispatch_case, monkeypatch, delta):
    from modules.printers import dispatch, quiet_dispatch

    engine, _ = dispatch_case
    clock = [datetime(2026, 12, 1, 12)]
    monkeypatch.setattr(not_before, "now_utc", lambda: clock[0])
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='completed' WHERE id=54"))
        conn.execute(text("UPDATE jobs SET status='scheduled',not_before=:d WHERE id=53"),
                     {"d": clock[0] + timedelta(minutes=delta) if delta else None})
    calls = []
    monkeypatch.setattr(dispatch, "_dispatch_moonraker", lambda *a: (calls.append(True) or True, "Accepted"))
    def marked():
        with engine.connect() as conn:
            return conn.execute(text("SELECT COUNT(*) FROM system_config WHERE key='quiet-dispatch:59'")).scalar_one()
    quiet_dispatch.dispatch_after_idle(59)
    if delta == 1:
        assert not calls and marked()
        quiet_dispatch.retry_quiet_dispatches()
        assert not calls and marked()
        clock[0] += timedelta(minutes=1)
        quiet_dispatch.retry_quiet_dispatches()
    assert calls == [True] and not marked()


BLOCKED_HEAD_VALUES = {"hold": (True, False), "not_before": (False, True)}


def test_dispatch_gate_cases_cover_all_person_start_gates():
    assert set(PERSON_START_GATES) == set(BLOCKED_HEAD_VALUES)


@pytest.mark.parametrize("gate", PERSON_START_GATES)
def test_auto_dispatch_skips_blocked_head_then_starts_it(dispatch_case, now, monkeypatch, gate):
    from modules.printers import dispatch

    engine, _ = dispatch_case
    held, delayed = BLOCKED_HEAD_VALUES[gate]
    later = now + timedelta(minutes=30)
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    monkeypatch.setattr(dispatch, "_dispatch_moonraker", lambda *args: (True, "Accepted"))
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='scheduled', priority=id-52 WHERE id IN (53,54)"))
        conn.execute(text("UPDATE jobs SET hold=:held, not_before=:start WHERE id=53"),
                     {"held": held, "start": later if delayed else None})
        snapshot = text("SELECT * FROM jobs WHERE id=53")
        before = conn.execute(snapshot).one()
        assert person_start_refusal(before._mapping, now) == gate

    started, reason = dispatch.dispatch_job(59, 53)
    assert not started
    assert ("job is held" if held else "not_before: Set to start after") in reason
    dispatch.attempt_dispatch(59)
    with engine.begin() as conn:
        assert conn.execute(text("SELECT status FROM jobs WHERE id=54")).scalar_one() == "printing"
        assert conn.execute(snapshot).one() == before
        conn.execute(text("UPDATE jobs SET status='completed' WHERE id=54"))
        conn.execute(text("DELETE FROM printer_dispatch_claims WHERE job_id=54"))
        conn.execute(text("UPDATE jobs SET hold=FALSE WHERE id=53"))
    monkeypatch.setattr(not_before, "now_utc", lambda: later)
    dispatch.attempt_dispatch(59)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT status FROM jobs WHERE id=53")).scalar_one() == "printing"


def test_refused_dispatch_with_a_future_job_is_not_retried(dispatch_case, now, monkeypatch):
    from modules.printers import dispatch, quiet_dispatch

    engine, _ = dispatch_case
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='scheduled' WHERE id IN (53, 54)"))
        conn.execute(text("UPDATE jobs SET not_before=:later WHERE id=53"), {"later": now + timedelta(hours=1)})
    attempts = []

    def refuse(printer_id, job_id):
        attempts.append((printer_id, job_id))
        return False, "Insufficient filament"

    monkeypatch.setattr(dispatch, "dispatch_job", refuse)
    quiet_dispatch.dispatch_after_idle(59)
    with engine.connect() as conn:
        marker = conn.execute(text("SELECT key FROM system_config WHERE key='quiet-dispatch:59'")).first()
    quiet_dispatch.retry_quiet_dispatches()
    assert attempts == [(59, 54)]
    assert marker is None


@pytest.mark.parametrize("reason", ["Printer is busy", "Insufficient filament"])
def test_auto_dispatch_keeps_head_on_transient_refusal(dispatch_case, monkeypatch, reason):
    from modules.printers import dispatch

    engine, _ = dispatch_case
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='scheduled', priority=id-52 WHERE id IN (53,54)"))
    attempts = []
    def refuse(pid, jid):
        attempts.append(jid)
        return False, reason
    monkeypatch.setattr(dispatch, "dispatch_job", refuse)
    dispatch.attempt_dispatch(59)
    dispatch.attempt_dispatch(59)
    assert attempts == [53, 53]


@pytest.fixture
def booked_jobs(wire_client, now, monkeypatch):
    from core.scheduler_settings import disable_blackout

    client, _, db = wire_client
    monkeypatch.delenv("AUTO_DISPATCH", raising=False)
    disable_blackout(db)
    set_farm_timezone(db, "UTC")
    # An ad hoc job followed by a fixed booking on the same printer.
    for jid, hour in [(201, 12), (202, 15)]:
        db.execute(text("UPDATE jobs SET status='scheduled', printer_id=9, duration_hours=1, "
                        "scheduled_start=:start, scheduled_end=:end, not_before=:start WHERE id=:id"),
                   {"id": jid, "start": now.replace(hour=hour), "end": now.replace(hour=hour+1)})
    db.commit()
    return client, db


@pytest.mark.parametrize("attended, earliest, expected", [
    (False, "2026-12-01T12:01:00", "2026-12-01T12:15:00"),
    (True, "2026-12-01T13:01:00", "2026-12-01T16:30:00"),
    (False, "2026-12-09T12:00:00", None),
])
def test_later_start_refits_only_the_edited_booking(booked_jobs, now, attended, earliest, expected):
    from core.attended_hours import set_attended_hours

    client, db = booked_jobs
    if attended:
        # At 13:15 nobody is present. At 14:00 there is room to print,
        # but no time to clear the bed before the fixed 15:00 booking.
        set_attended_hours(db, {"enabled": True, "weekly": {"tue": [["14:00", "18:00"]]},
                                "bed_clear_minutes": 5}, now=now)
        db.execute(text("UPDATE printers SET bed_clear_minutes=30 WHERE id=9"))
        db.commit()
    other = text("SELECT * FROM jobs WHERE id=202")
    before = db.execute(other).one()
    db.execute(text("UPDATE jobs SET not_before=NULL WHERE id=201"))
    db.commit()
    response = client.patch("/jobs/201", json={"not_before": earliest})
    assert response.status_code == 200, response.text
    job = response.json()
    assert job["not_before"] == earliest
    assert job["status"] == ("scheduled" if expected else "pending")
    assert job["printer_id"] == (9 if expected else None)
    assert job["scheduled_start"] == expected
    end = (datetime.fromisoformat(expected) + timedelta(hours=1)).isoformat() if expected else None
    assert job["scheduled_end"] == end
    timeline = client.get("/timeline", params={"start_date": now.isoformat(), "days": 1})
    assert timeline.status_code == 200, timeline.text
    slots = {s["job_id"]: s for s in timeline.json()["slots"]}
    if expected:
        assert (slots[201]["start"], slots[201]["end"]) == (expected, end)
    else:
        assert 201 not in slots
    assert db.execute(other).one() == before
    event = db.execute(text("SELECT data FROM ws_events WHERE event_type='job_schedule_changed'")).scalar_one()
    assert json.loads(event) == {"type": "job_schedule_changed", "data": {"job_id": 201}, "_audience": {"org_id": 1, "printer_id": 9}}


@pytest.mark.parametrize("job_org, printer_org, shared, expected_groups", [
    (1, 1, True, {1}), (None, 1, False, {1}), (None, 1, True, {1, 2}),
    (None, None, False, {1, 2}), (2, 1, False, set()),
])
def test_schedule_event_reaches_timeline_readers(booked_jobs, wire_client, now, monkeypatch,
                                                job_org, printer_org, shared, expected_groups):
    from core import db as core_db
    from core.app_websocket import ConnectionManager
    from sqlalchemy.orm import sessionmaker

    client, identity, db = wire_client
    monkeypatch.setattr(core_db, "SessionLocal", sessionmaker(db.get_bind()))
    db.execute(text("INSERT INTO printers(id,name,is_active,org_id,shared) VALUES (12,'Timeline',TRUE,:org,:shared)"),
               {"org": printer_org, "shared": shared})
    db.execute(text("UPDATE jobs SET printer_id=12, charged_to_org_id=:org WHERE id=201"), {"org": job_org})
    db.execute(text("INSERT INTO system_config (key,value) VALUES ('rbac_permissions',:value)"),
               {"value": json.dumps({"page_access": {"timeline": ["operator"]}})})
    db.commit()

    manager = ConnectionManager()
    expected = []
    for uid, role, group in [(3, "operator", 1), (5, "operator", 2), (1, "viewer", 1), (4, "admin", None)]:
        identity.update(id=uid, role=role, group_id=group)
        timeline = client.get("/timeline", params={"start_date": now.isoformat(), "days": 1})
        if role == "viewer":
            assert timeline.status_code == 403
            visible = False
        else:
            assert timeline.status_code == 200
            visible = any(slot["job_id"] == 201 for slot in timeline.json()["slots"])
        assert visible == (role == "admin" or role == "operator" and group in expected_groups)
        manager.active.append((AsyncMock(), {**identity, "_license_allowed": True}))
        expected.append(visible)

    # Exercise a move as well as returns to pending, which clear the printer assignment.
    earliest = "2026-12-01T14:00:00" if shared else "2026-12-09T12:00:00"
    response = client.patch("/jobs/201", json={"not_before": earliest})
    assert response.status_code == 200, response.text
    event = json.loads(db.execute(text("SELECT data FROM ws_events WHERE event_type='job_schedule_changed'")).scalar_one())
    asyncio.run(manager.broadcast(event))
    for (socket, _), visible in zip(manager.active, expected, strict=True):
        if visible:
            socket.send_json.assert_awaited_once_with({"type": "job_schedule_changed", "data": {"job_id": 201}})
        else:
            socket.send_json.assert_not_awaited()


@pytest.mark.parametrize("earliest,action,new_start", [
    ("2026-12-01T12:01:00", "job.schedule_moved", "2026-12-01T12:15:00"),
    ("2026-12-09T12:00:00", "job.returned_to_queue", None),
    ("2026-12-01T11:00:00", None, None),
])
def test_schedule_edit_audits_editing_user(booked_jobs, wire_client, earliest, action, new_start):
    from core.audit_actor import RequestAuditScope, bind_verified_actor
    from core.db import get_db

    client, identity, db = wire_client

    def request_db():
        with Session(db.get_bind()) as session:
            scope = RequestAuditScope(None)
            scope.register(session)
            bind_verified_actor(session, {**identity, "username": "admin"}, "session_jwt")
            try:
                yield session
            finally:
                scope.clear()

    client.app.dependency_overrides[get_db] = request_db
    response = client.patch("/jobs/201", json={"not_before": earliest})
    assert response.status_code == 200, response.text
    rows = db.execute(text("SELECT action,actor_user_id,CAST(details AS TEXT) AS details FROM audit_logs WHERE entity_type='job' AND entity_id=201")).all()
    assert [(r.action, r.actor_user_id) for r in rows] == ([(action, identity["id"])] if action else [])
    if action:
        assert json.loads(rows[0].details) == {
            "old_start": "2026-12-01T12:00:00", "old_printer_id": 9,
            "new_start": new_start, "new_printer_id": 9 if new_start else None,
        }


@pytest.mark.parametrize("earliest", ["2026-12-01T12:01:00", "2026-12-09T12:00:00"])
def test_failed_schedule_audit_rolls_back_booking(booked_jobs, earliest):
    from core.models import AuditLog
    from sqlalchemy import event

    client, db = booked_jobs
    booking = text("SELECT status,printer_id,scheduled_start,scheduled_end,not_before FROM jobs WHERE id=201")
    before = db.execute(booking).one()

    def reject_audit(mapper, connection, entry):
        if entry.action in ("job.schedule_moved", "job.returned_to_queue"):
            raise RuntimeError("audit unavailable")

    event.listen(AuditLog, "before_insert", reject_audit)
    try:
        assert client.patch("/jobs/201", json={"not_before": earliest}).status_code == 500
    finally:
        event.remove(AuditLog, "before_insert", reject_audit)
    assert db.execute(booking).one() == before
    assert db.execute(text("SELECT count(*) FROM ws_events WHERE event_type='job_schedule_changed'")).scalar_one() == 0


def test_refit_capacity_tracks_end_of_manual_booking(booked_jobs, now):
    from modules.jobs.scheduler import PrinterState, Scheduler, SchedulerConfig
    from modules.printers.models import Printer

    _, db = booked_jobs
    db.execute(text("UPDATE jobs SET scheduled_end=:end WHERE id=202"), {"end": now.replace(hour=17, minute=7)})
    state = PrinterState(db.get(Printer, 9))
    planner = Scheduler(SchedulerConfig.from_saved_settings(db))
    occupied = planner._booked_capacity(db, {9: state}, now, now, 96, [], exclude_job=201)
    assert state.last_end_slot == max(slot for pid, slot in occupied if pid == 9) + 1 == 21


def test_clear_time_starts_at_the_exact_end_of_an_existing_booking(booked_jobs, now):
    from core.attended_hours import set_attended_hours

    client, db = booked_jobs
    set_attended_hours(db, {"enabled": True, "weekly": {"tue": [["12:00", "18:00"]]},
                            "bed_clear_minutes": 5}, now=now)
    db.execute(text("UPDATE jobs SET scheduled_start=:start, scheduled_end=:end WHERE id=202"),
               {"start": now.replace(hour=15, minute=7), "end": now.replace(hour=16, minute=7)})
    db.commit()
    response = client.patch("/jobs/201", json={"not_before": "2026-12-01T15:15:00"})
    assert response.status_code == 200, response.text
    assert response.json()["scheduled_start"] == "2026-12-01T16:15:00"


def test_full_printer_returns_job_to_queue_with_its_pin(booked_jobs, now):
    client, db = booked_jobs
    db.execute(text("UPDATE jobs SET target_type='specific', target_filter='9' WHERE id=201"))
    db.execute(text("UPDATE jobs SET duration_hours=192, scheduled_end=:end WHERE id=202"),
               {"end": now + timedelta(days=8, hours=3)})
    db.commit()
    response = client.patch("/jobs/201", json={"due_date": "2026-12-01T17:05:00", "hold_start_until_due": True})
    assert response.status_code == 200, response.text
    job = response.json()
    assert job["not_before"] == "2026-12-01T16:00:00"
    assert (job["status"], job["printer_id"], job["pinned_printer_id"]) == ("pending", None, 9)
    assert job["scheduled_start"] is None and job["scheduled_end"] is None


@pytest.mark.parametrize("earliest", [None, "2026-12-01T11:00:00", "2026-12-01T13:00:00"])
def test_earlier_or_cleared_start_keeps_booking(booked_jobs, earliest):
    client, db = booked_jobs
    # Include an old booking left behind by a later start set before this fix.
    db.execute(text("UPDATE jobs SET not_before='2026-12-01 14:00:00' WHERE id=201"))
    db.commit()
    response = client.patch("/jobs/201", json={"not_before": earliest})
    assert response.status_code == 200, response.text
    job = response.json()
    assert (job["not_before"], job["printer_id"], job["scheduled_start"], job["scheduled_end"]) == (
        earliest, 9, "2026-12-01T12:00:00", "2026-12-01T13:00:00")
    assert db.execute(text("SELECT count(*) FROM ws_events WHERE event_type='job_schedule_changed'")).scalar_one() == 0


def test_deferred_and_due_lookups_accept_the_same_stored_path(dispatch_case, now, tmp_path):
    from modules.printers.dispatch_loading import _get_next_scheduled_job

    engine, _ = dispatch_case
    later = now + timedelta(minutes=1)
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='completed' WHERE id=54"))
        conn.execute(text("UPDATE jobs SET status='scheduled', not_before=:later WHERE id=53"), {"later": later})
        conn.execute(text("UPDATE print_files SET stored_path=:path"), {"path": str(tmp_path / "unmounted.gcode")})
    due = _get_next_scheduled_job(59, now=later)
    assert due["id"] == 53
    assert _get_next_scheduled_job(59, deferred=True, now=now) == due


def test_finish_by_and_printer_override(wire_client, now):
    client, identity, db = wire_client
    identity["role"] = "admin"
    for minutes in (-1, 121, 2.5):
        assert client.patch("/printers/9", json={"bed_clear_minutes": minutes}).status_code == 422
    db.execute(text("UPDATE models SET build_time_hours=1.5 WHERE id=101"))
    db.commit()
    body = {"item_name": "Scheduled job", "model_id": 101, "quantity": 2, "printer_id": 9,
            "due_date": "2026-12-03T17:00:00-05:00", "hold_start_until_due": True}
    for minutes, expected in [(20, "18:40"), (0, "19:00"), (None, "18:55")]:
        response = client.patch("/printers/9", json={"bed_clear_minutes": minutes})
        assert response.status_code == 200, response.text
        assert response.json()["bed_clear_minutes"] == minutes
        for path, payload in [("/jobs", body), ("/jobs/bulk", [body])]:
            response = client.post(path, json=payload)
            assert response.status_code == 201, response.text
            job = response.json()[0] if path.endswith("bulk") else response.json()
            assert job["not_before"] == "2026-12-03T" + expected + ":00"
            assert job["due_date"] == "2026-12-03T22:00:00" and "hold_start_until_due" not in job
    path = f"/jobs/{job['id']}"
    updated = client.patch(path, json={"due_date": "2026-12-04", "duration_hours": 2})
    assert updated.json()["not_before"] == job["not_before"]
    updated = client.patch(path, json={"due_date": "2026-12-04", "hold_start_until_due": True})
    assert updated.json()["not_before"] == "2026-12-03T19:55:00"
    assert client.patch(path, json={"due_date": now.isoformat(), "hold_start_until_due": True}).json()["not_before"] is None
    for bad in [{"hold_start_until_due": True}, {"hold_start_until_due": True, "due_date": None},
                {**body, "not_before": None}, {"not_before": (now + timedelta(days=366)).isoformat()},
                {"hold_start_until_due": True, "due_date": (now + timedelta(days=367)).isoformat()}]:
        assert client.patch(path, json=bad).status_code == 422
        assert client.post("/jobs", json={"item_name": "Invalid", **bad}).status_code == 422
    exact = (now + timedelta(days=365)).isoformat()
    assert client.patch(path, json={"not_before": exact}).json()["not_before"] == exact
    identity.update(_auth_kind="user_api_token", _token_scopes=["read:jobs", "read:printers"])
    assert client.patch(path, json={"not_before": None}).status_code == 403
    assert client.patch("/printers/9", json={"bed_clear_minutes": 7}).status_code == 403


def test_waiting_reason_order(wire_client, now):
    from modules.jobs.models import Job
    from modules.jobs.waiting_reason import add_waiting_reasons

    _, actor, db = wire_client
    for status, held, reason in [("submitted", True, "awaiting_approval"), ("scheduled", True, "on_hold"),
                                 ("pending", False, "scheduled_later"), ("scheduled", False, "scheduled_later")]:
        db.execute(text("UPDATE jobs SET status=:s, hold=:h, printer_id=9, not_before=:t WHERE id=201"),
                   {"s": status, "h": held, "t": now + timedelta(hours=1)})
        db.expire_all()
        job = db.get(Job, 201)
        add_waiting_reasons(db, [job], actor, now=now)
        assert job.waiting_reason["code"] == reason
        if reason == "scheduled_later":
            assert job.waiting_reason["until"] == job.not_before


@pytest.mark.parametrize("other", ["ready", "also_held", "already_printing", "removed"])
def test_idle_marker_only_for_an_idle_printer_waiting_on_time(dispatch_case, now, monkeypatch, other):
    from modules.printers import dispatch, quiet_dispatch

    engine, _ = dispatch_case
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='scheduled', priority=1, not_before=:d WHERE id=53"),
                     {"d": now + timedelta(days=1)})
        if other == "also_held":
            conn.execute(text("UPDATE jobs SET hold=TRUE WHERE id=53"))
        if other == "removed":
            conn.execute(text("UPDATE jobs SET status='cancelled' WHERE id=53"))
        state = {"ready": "scheduled", "already_printing": "printing"}.get(other, "completed")
        conn.execute(text("UPDATE jobs SET status=:s WHERE id=54"), {"s": state})
    calls = []
    monkeypatch.setattr(dispatch, "dispatch_job", lambda pid, jid: (calls.append(jid) or True, "Accepted"))
    quiet_dispatch.save_marker(59)
    quiet_dispatch.dispatch_after_idle(59)
    assert calls == ([54] if other == "ready" else [])
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM system_config WHERE key='quiet-dispatch:59'")).scalar_one() == 0


def test_suggestion_offers_next_eligible_job(dispatch_case, now):
    from modules.jobs.completion_summary import next_suggestion
    from modules.printers.models import Printer

    engine, _ = dispatch_case
    with Session(engine) as db:
        actor = {"role": "admin", "group_id": 1, "id": 3}
        db.execute(text("UPDATE jobs SET status='pending', quantity=1, priority=id-52 WHERE id IN (53,54)"))
        db.execute(text("UPDATE jobs SET not_before=:d WHERE id=53"), {"d": now + timedelta(minutes=1)})
        db.commit()
        printer = db.get(Printer, 59)
        def suggested(at):
            return next_suggestion(db, printer, actor=actor, visible=lambda job: job.id in (53, 54),
                                   at=at.replace(tzinfo=timezone.utc))["job_id"]
        assert suggested(now) == 54
        assert suggested(now + timedelta(minutes=1)) == 53
