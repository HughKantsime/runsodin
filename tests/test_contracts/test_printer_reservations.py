"""Calendar boundaries, actual selection paths, tenant scope and serialised writes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from core import db_compat, printer_reservations as calendar
from core.db import get_db
from core.dependencies import get_current_user
from core.farm_time import set_farm_timezone
from modules.jobs import not_before
from modules.jobs.models import Job
from modules.jobs.scheduler import Scheduler
from modules.jobs.waiting_reason import add_waiting_reasons
from modules.printers import routes_reservations as routes
from modules.printers.dispatch_loading import _get_next_scheduled_job
from modules.printers.start_next import start
from tests.test_contracts.test_completion_summary import queue
from tests.test_contracts.test_education_classes_migration import native_engine
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_idempotency_postgres import pg_engine
from tests.test_contracts.test_license_user_limits import signed_license

NOW = datetime(2027, 2, 8, 15, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
ADMIN = {"id": 3, "role": "admin", "group_id": None}
both = pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)


@pytest.fixture
def review_db(native_engine, monkeypatch, signed_license):
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    signed_license(tier="enterprise", features=["print_quotas"])
    with review_session(native_engine) as db:
        yield db


def body(start=NOW, end=NOW + HOUR, **kwargs):
    return routes.ReservationInput(starts_at=start, ends_at=end, **kwargs)


@pytest.mark.parametrize("user,org,holder,group,start,end,blocked", [
    (1, 2, 1, None, 0, 1, False), (1, 2, 2, 2, 0, 1, True),
    (None, 2, 1, 2, 0, 1, False), (None, 2, 1, 3, 0, 1, True),
    (None, None, 1, None, 0, 1, True), (None, None, 1, 2, -1, 0, False),
    (None, None, 1, 2, 1, 2, False), (None, None, 1, 2, -1, 0.5, True),
    (None, None, 1, 2, -0.5, None, False), (None, None, 1, 2, 0, None, True),
    (None, None, 1, 2, 1, None, False),
])
def test_holder_and_half_open_edges(user, org, holder, group, start, end, blocked):
    row = SimpleNamespace(reserved_for_user_id=user, org_id=org, starts_at=calendar.utc(NOW), ends_at=calendar.utc(NOW + HOUR))
    assert bool(calendar.reservation_blocks([row], holder, group, NOW + HOUR * start,
                NOW + HOUR * end if end is not None else None)) is blocked


@both
def test_picker_scheduler_wait_and_manual_start(review_db, queue, monkeypatch):
    import core.db
    from modules.jobs.completion_summary import next_suggestion
    db = review_db
    monkeypatch.setattr(core.db, "engine", db.get_bind())
    monkeypatch.setattr(not_before, "now_utc", lambda: calendar.utc(NOW))
    set_farm_timezone(db, "America/New_York")
    queue.gcode_state = "IDLE"
    queue.last_seen = calendar.utc(NOW)
    db.execute(text("UPDATE jobs SET submitted_by=CASE id WHEN 201 THEN 1 ELSE 2 END, "
                    "target_type='specific',target_filter='201' WHERE printer_id=201"))
    db.commit()
    # The first half-hour is free, too short for a known hour-long non-holder.
    routes.create_reservation(201, body(NOW + HOUR/2, NOW + 2*HOUR, reserved_for_user_id=1), db, ADMIN)
    assert next_suggestion(db, queue, at=NOW)["job_id"] == 201
    # An explicit pin still explains the wait before the planner assigns the printer.
    unassigned = db.get(Job, 202)
    unassigned.printer_id = None
    assert add_waiting_reasons(db, [unassigned], ADMIN, now=NOW)[0].waiting_reason["detail"] == "Printer reserved until 12:00"
    request = SimpleNamespace(request_id=uuid4(), bed_clear_confirmed=True, suggested_job_id=202)
    with pytest.raises(HTTPException) as error:
        start(db, queue, ADMIN, request)
    assert (error.value.status_code, error.value.detail) == (409, "This printer is reserved for student until 12:00.")
    unassigned.printer_id = 201
    result = Scheduler().run(db, start_date=NOW)
    assert {a.job_id for a in result.assignments} >= {201, 202, 203}, result.errors
    jobs = {i: db.get(Job, i) for i in (201, 202, 203)}
    assert calendar.utc(jobs[201].scheduled_start) < calendar.utc(NOW + HOUR/2)
    assert all(calendar.utc(jobs[i].scheduled_start) >= calendar.utc(NOW + 2*HOUR) for i in (202, 203))
    assert _get_next_scheduled_job(201, now=NOW)["id"] == 201
    assert _get_next_scheduled_job(201, deferred=True, now=NOW)["id"] in (202, 203)
    assert _get_next_scheduled_job(201, deferred=True, now=NOW + 2*HOUR) is None
    assert add_waiting_reasons(db, [jobs[202]], ADMIN, now=NOW)[0].waiting_reason["detail"] == "Printer reserved until 12:00"
    db.execute(text("UPDATE jobs SET status='printing' WHERE id=201"))
    db.execute(text("UPDATE models SET build_time_hours=NULL WHERE id=201"))
    db.commit()
    assert _get_next_scheduled_job(201, now=NOW)["id"] in (202, 203)
    assert _get_next_scheduled_job(201, now=NOW + HOUR) is None
    assert db.scalar(text("SELECT status FROM jobs WHERE id=201")) == "printing"


@both
def test_new_reservation_displaces_only_waiting_work(review_db, queue):
    from modules.jobs.scheduler_routes import get_timeline
    from modules.jobs.routes.jobs_lifecycle import MoveJobRequest, move_job

    db = review_db
    db.execute(text("UPDATE jobs SET submitted_by=CASE id WHEN 201 THEN 1 ELSE 2 END,"
                    "target_type='specific',target_filter='201' WHERE printer_id=201"))
    db.commit()
    first = Scheduler().run(db, start_date=NOW)
    assert {a.job_id for a in first.assignments} >= {201, 202, 203}
    db.execute(text("UPDATE jobs SET status='printing' WHERE id=203"))
    db.commit()
    original = {i: db.get(Job, i).scheduled_start for i in (201, 202, 203)}
    booking = routes.create_reservation(201, body(NOW, NOW + 5*HOUR, reserved_for_user_id=1, note="Workshop"), db, ADMIN)
    shown = get_timeline(NOW, 1, ADMIN, db)
    assert [(r.id, r.note) for r in shown.reservations] == [(booking["id"], "Workshop")]
    assert not get_timeline(NOW + 5*HOUR, 1, ADMIN, db).reservations
    with pytest.raises(HTTPException) as error:
        move_job(202, MoveJobRequest(printer_id=201, scheduled_start=NOW), ADMIN, db)
    assert error.value.status_code == 409 and "student" in error.value.detail
    db.rollback()
    second = Scheduler().run(db, start_date=NOW)
    assert [a.job_id for a in second.assignments] == [202], second.errors
    assert calendar.utc(db.get(Job, 202).scheduled_start) >= calendar.utc(NOW + 5*HOUR)
    assert all(db.get(Job, i).scheduled_start == original[i] for i in (201, 203))
    assert db.scalar(text("SELECT status FROM jobs WHERE id=203")) == "printing"


@both
def test_routes_scope_tier_audit_and_cancellation(review_db, signed_license):
    from modules.printers.routes import router
    db = review_db
    db.execute(text("UPDATE printers SET shared=TRUE WHERE id=10"))
    db.commit()
    actor = {"id": 5, "role": "operator", "group_id": 2}
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: actor
    client = TestClient(app)
    url = "/printers/10/reservations"
    payload = body(reserved_for_user_id=5, note="Class").model_dump(mode="json")
    params = {"from": NOW.isoformat(), "to": (NOW+HOUR).isoformat()}
    directory = "/printers/reservations"
    assert client.post("/printers/9/reservations", json=payload).status_code == 404
    for invalid in ({"reserved_for_user_id": 1}, {"reserved_for_user_id": None, "org_id": 1}, {"reserved_for_user_id": None}):
        assert client.post(url, json=payload | invalid).status_code == 403
    for invalid in ({"ends_at": NOW.isoformat()}, {"ends_at": (NOW+15*24*HOUR).isoformat()}, {"note": "x"*121}):
        assert client.post(url, json=payload | invalid).status_code == 422
    actor["_token_scopes"] = ["read:printers"]
    assert client.post(url, json=payload).status_code == 403
    del actor["_token_scopes"]
    saved = client.post(url, json=payload)
    assert saved.status_code == 201, saved.text
    cancel = f"{directory}/{saved.json()['id']}"
    assert client.post(url, json=payload).status_code == 409
    routes.create_reservation(9, body(org_id=1), db, ADMIN)
    actor.update(id=1, role="viewer", group_id=2)
    listed = client.get(directory, params=params)
    assert listed.status_code == 200, listed.text
    assert [(r["printer_id"], r["note"], r["can_cancel"]) for r in listed.json()] == [(10, "Class", False)]
    assert client.post(url, json=payload).status_code == client.delete(cancel).status_code == 403
    actor.update(id=5)
    assert client.delete(cancel).status_code == 200
    assert client.delete(cancel).status_code == 200
    assert client.get(directory, params=params).json() == []
    assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='printer.reservation_cancelled'")) == 1
    assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='printer.reservation_created'")) == 2
    signed_license(tier="community", features=[])
    assert client.get(directory, params=params).status_code == 403


@both
def test_concurrent_overlap_and_adjacent_windows(review_db):
    engine = review_db.get_bind()
    barrier = Barrier(2)
    def reserve(_):
        with Session(engine) as db:
            barrier.wait(timeout=10)
            try:
                routes.create_reservation(9, body(), db, ADMIN)
                return 201
            except HTTPException as exc:
                return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, range(2))) == [201, 409]
    routes.create_reservation(9, body(NOW+HOUR, NOW+2*HOUR), review_db, ADMIN)
    assert review_db.scalar(text("SELECT count(*) FROM printer_reservations")) == 2


@both
def test_cleanup_and_retention(review_db):
    db = review_db
    db.execute(text("INSERT INTO printers(id,name) VALUES(100,'Calendar fixture')"))
    db.execute(text("INSERT INTO groups(id,name,is_org) VALUES(300,'Calendar group',TRUE)"))
    db.commit()
    routes.create_reservation(9, body(reserved_for_user_id=4), db, ADMIN)
    routes.create_reservation(100, body(org_id=300), db, ADMIN)
    routes.create_reservation(10, body(), db, ADMIN)
    for table, ident in (("users", 4), ("groups", 300), ("printers", 100)):
        if table == "printers":
            routes.create_reservation(100, body(), db, ADMIN)
        db.execute(text(f"DELETE FROM {table} WHERE id=:id"), {"id": ident})
        db.commit()
    assert db.scalars(text("SELECT printer_id FROM printer_reservations")).all() == [10]
    assert calendar.prune(db, NOW + 30*24*HOUR) == 0
    assert calendar.prune(db, NOW + 31*24*HOUR) == 1
    assert db.scalar(text("SELECT count(*) FROM printer_reservations")) == 0
    # A creator can reserve for someone else. Removing the creator cleans up that row, too.
    actor = {"id": 5, "group_id": 2, "role": "admin"}
    db.execute(text("UPDATE printers SET shared=TRUE WHERE id=9"))
    routes.create_reservation(9, body(), db, actor)
    db.execute(text("DELETE FROM users WHERE id=5"))
    db.commit()
    assert db.scalar(text("SELECT count(*) FROM printer_reservations")) == 0
