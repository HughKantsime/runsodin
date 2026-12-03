"""Job start times through the real API, planner, and simulated dispatch boundary."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from core import job_timeline
from core.farm_time import set_farm_timezone
from modules.jobs import not_before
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


@pytest.mark.parametrize("path", ["/jobs", "/jobs/bulk"])
@pytest.mark.parametrize("seconds_until_start", [1, 60])
def test_due_hold_creation_matches_base_row(wire_client, monkeypatch, now, path, seconds_until_start):
    from core import economic_identity
    from modules.jobs.routes import jobs_crud
    from sqlalchemy import event
    from uuid import UUID

    client, identity, db = wire_client
    identity["role"] = "admin"
    db.execute(text("UPDATE models SET build_time_hours=1.5, color_requirements='{}' WHERE id=101"))
    db.execute(text("UPDATE printers SET bed_clear_minutes=20 WHERE id=9"))
    db.commit()
    # Reproduce the base row with deterministic generated values. Allow two seconds
    # for staging, so one case crosses the earliest-start instant before admission.
    clock = now
    monkeypatch.setattr(not_before, "now_utc", lambda: clock)
    monkeypatch.setattr(economic_identity, "uuid4", lambda: UUID(int=1))
    @event.listens_for(db.get_bind(), "checkout")
    def freeze_sql_clock(raw, *_):
        raw.create_function("current_timestamp", 0, lambda: clock.isoformat(sep=" "))

    stage = jobs_crud._stage_prospective_queue_job
    def stage_then_tick(*args):
        nonlocal clock
        result = stage(*args)
        clock = now + timedelta(seconds=2)
        return result
    monkeypatch.setattr(jobs_crud, "_stage_prospective_queue_job", stage_then_tick)
    earliest = now + timedelta(seconds=seconds_until_start)
    due = earliest + timedelta(hours=3, minutes=20)
    body = {"item_name": "Held print", "model_id": 101, "quantity": 2, "printer_id": 9,
            "due_date": due.isoformat(), "hold_start_until_due": True}
    bulk = path.endswith("bulk")
    response = client.post(path, json=[body] if bulk else body)
    assert response.status_code == 201, response.text
    job = response.json()[0] if bulk else response.json()
    actual = db.execute(text("SELECT * FROM jobs WHERE id=:id"), {"id": job["id"]}).mappings().one()
    # Non-null columns captured from the single and bulk routes at f4e2c135.
    # SELECT * ensures unexpected values in any other stored field fail too.
    expected = {
        "id": 218, "item_name": "Held print", "model_id": 101, "quantity": 2, "priority": 3,
        "status": "pending", "target_type": "specific", "target_filter": "9", "required_tags": "[]",
        "hold": 0, "is_locked": 0, "is_favorite": 0, "quantity_on_bed": 1,
        "charged_to_user_id": 3, "charged_to_org_id": 1, "economic_uid": str(UUID(int=1)),
        "estimated_cost": 4.61, "suggested_price": 6.91, "due_date": due.isoformat(sep=" ", timespec="microseconds"),
        "created_at": "2026-12-01 12:00:00", "updated_at": "2026-12-01 12:00:00",
    }
    if seconds_until_start == 60:
        expected.update(not_before="2026-12-01 12:01:00.000000", updated_at="2026-12-01 12:00:02")
    assert {key: value for key, value in actual.items() if value is not None} == expected
