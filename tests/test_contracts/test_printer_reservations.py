"""Calendar boundaries, actual selection paths, tenant scope and serialised writes."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import AsyncMock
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


def test_end_clock_uses_the_farm_date_when_utc_passes_midnight():
    from zoneinfo import ZoneInfo
    now = datetime(2026, 12, 9, 23, 30, tzinfo=timezone.utc)
    row = SimpleNamespace(ends_at=datetime(2026, 12, 10, 1))
    assert calendar.end_clock(row, ZoneInfo("America/New_York"), now) == "20:00"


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
def test_new_reservation_displaces_only_waiting_work(review_db, queue, monkeypatch):
    from modules.jobs.scheduler_routes import get_timeline
    from modules.jobs.routes.jobs_lifecycle import MoveJobRequest, move_job

    db = review_db
    set_farm_timezone(db, "UTC")
    monkeypatch.setattr(not_before, "now_utc", lambda: calendar.utc(NOW - 24*HOUR))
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
    assert (error.value.status_code, error.value.detail) == (409, "This printer is reserved for student until Mon Feb 8, 20:00.")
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
    hidden = routes.create_reservation(9, body(org_id=1), db, ADMIN)
    hidden_response = client.delete(f"{directory}/{hidden['id']}")
    missing_response = client.delete(f"{directory}/999999")
    assert hidden_response.status_code == missing_response.status_code == 404
    assert hidden_response.json() == missing_response.json() == {"detail": "Reservation not found."}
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
def test_maintenance_access_and_license_changes(review_db, signed_license):
    from modules.jobs.scheduler_routes import get_timeline

    db = review_db
    signed_license(tier="education", features=["print_quotas"])
    person = routes.create_reservation(9, body(reserved_for_user_id=1), db, ADMIN)
    org = routes.create_reservation(9, body(NOW+HOUR, NOW+2*HOUR, org_id=1), db, ADMIN)
    assert get_timeline(NOW, 1, ADMIN, db).reservations_mode == "all"

    signed_license(tier="pro", features=["maintenance"])
    with pytest.raises(HTTPException) as error:
        routes.create_reservation(9, body(), db, {"id": 1, "role": "operator", "group_id": 1})
    assert error.value.status_code == 403
    db.rollback()
    for holder in ({"reserved_for_user_id": 1}, {"org_id": 1}):
        with pytest.raises(HTTPException) as error:
            routes.create_reservation(9, body(**holder), db, ADMIN)
        assert error.value.status_code == 403
        assert error.value.headers["X-ODIN-License-Feature"] == "print_quotas"
    assert calendar.windows(db, [9], NOW) == {}
    for hidden in (person, org):
        with pytest.raises(HTTPException) as error:
            routes.cancel_reservation(hidden["id"], db, ADMIN)
        assert error.value.status_code == 404

    saved = routes.create_reservation(9, body(note="Service"), db, ADMIN)
    assert saved["holder"] == "maintenance"
    assert routes.list_reservations(NOW, NOW+2*HOUR, db, ADMIN) == [saved]
    timeline = get_timeline(NOW, 1, ADMIN, db)
    assert timeline.reservations_enabled and timeline.reservations_mode == "maintenance"
    assert [row.id for row in timeline.reservations] == [saved["id"]]

    signed_license(tier="community", features=[])
    assert not calendar.enabled()
    assert calendar.windows(db, [9], NOW) == {}
    assert calendar.calendar(db, [9], NOW, NOW+2*HOUR, ADMIN) == []
    timeline = get_timeline(NOW, 1, ADMIN, db)
    assert not timeline.reservations_enabled and timeline.reservations_mode is None and not timeline.reservations
    with pytest.raises(HTTPException) as error:
        routes.cancel_reservation(saved["id"], db, ADMIN)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        routes.create_reservation(9, body(), db, ADMIN)
    assert error.value.status_code == 403
    signed_license(tier="pro", features=["maintenance"])
    assert routes.list_reservations(NOW, NOW+2*HOUR, db, ADMIN) == [saved]
    assert routes.cancel_reservation(saved["id"], db, ADMIN) == {"status": "cancelled"}
    assert not calendar.windows(db, [9], NOW)
    signed_license(tier="enterprise", features=[])
    assert [row.id for row in calendar.windows(db, [9], NOW)[9]] == [person["id"], org["id"]]


@both
def test_maintenance_blocks_planning_automatic_and_person_starts(review_db, queue, signed_license, monkeypatch):
    db = review_db
    signed_license(tier="pro", features=["maintenance"])
    set_farm_timezone(db, "UTC")
    monkeypatch.setattr(not_before, "now_utc", lambda: calendar.utc(NOW))
    queue.gcode_state = "IDLE"
    queue.last_seen = calendar.utc(NOW)
    db.execute(text("UPDATE jobs SET target_type='specific',target_filter='201' WHERE printer_id=201"))
    db.commit()
    routes.create_reservation(201, body(), db, ADMIN)
    request = SimpleNamespace(request_id=uuid4(), bed_clear_confirmed=True, suggested_job_id=202)
    with pytest.raises(HTTPException) as error:
        start(db, queue, ADMIN, request)
    assert (error.value.status_code, error.value.detail) == (409, "This printer is reserved for maintenance until 16:00.")
    result = Scheduler().run(db, start_date=NOW)
    assert {a.job_id for a in result.assignments} >= {201, 202, 203}, result.errors
    assert all(calendar.utc(db.get(Job, i).scheduled_start) >= calendar.utc(NOW+HOUR) for i in (201, 202, 203))
    assert add_waiting_reasons(db, [db.get(Job, 202)], ADMIN, now=NOW)[0].waiting_reason["code"] == "printer_reserved"
    with db.get_bind().connect() as conn:
        assert _get_next_scheduled_job(201, now=NOW, connection=conn) is None
        assert _get_next_scheduled_job(201, now=NOW, connection=conn, deferred=True)
        assert _get_next_scheduled_job(201, now=NOW+HOUR, connection=conn)
        signed_license(tier="community", features=[])
        assert _get_next_scheduled_job(201, now=NOW, connection=conn)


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
def test_holder_group_and_printer_cascades(review_db):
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


@both
@pytest.mark.parametrize("transfer", [1, 3], ids=["holder", "creator"])
def test_transfer_does_not_grant_cancel(review_db, transfer):
    db = review_db
    db.execute(text("UPDATE printers SET shared=TRUE WHERE id=9"))
    saved = routes.create_reservation(9, body(reserved_for_user_id=1), db, ADMIN)
    db.execute(text("UPDATE users SET group_id=2 WHERE id=:id"), {"id": transfer})
    db.commit()
    foreign = {"id": 5, "role": "admin", "group_id": 2}
    assert not calendar.calendar(db, [9], NOW, NOW+HOUR, foreign)[0]["can_cancel"]
    with pytest.raises(HTTPException) as refused:
        routes.cancel_reservation(saved["id"], db, foreign)
    assert refused.value.status_code == 403
    assert routes.cancel_reservation(saved["id"], db, {"id": 2, "role": "admin", "group_id": 1})


@both
def test_booking_org_can_cancel_on_another_orgs_shared_printer(review_db):
    db = review_db
    db.execute(text("UPDATE printers SET shared=TRUE WHERE id=9"))
    saved = routes.create_reservation(9, body(org_id=2), db, ADMIN)
    assert routes.cancel_reservation(saved["id"], db, {"id": 5, "role": "admin", "group_id": 2}) == {"status": "cancelled"}


@both
@pytest.mark.parametrize("erase", [False, True], ids=["delete", "erase"])
def test_removing_creator_keeps_other_holders_booking(review_db, erase):
    from modules.organizations.gdpr_erasure import erase_user_data_sync
    db = review_db
    db.execute(text("UPDATE users SET role='admin' WHERE id=4"))
    creator = {"id": 4, "role": "admin", "group_id": 1}
    saved = routes.create_reservation(9, body(reserved_for_user_id=1), db, creator)
    routes.create_reservation(10, body(reserved_for_user_id=4), db, ADMIN)
    if erase:
        erase_user_data_sync(4, ADMIN, db)
    else:
        db.execute(text("DELETE FROM users WHERE id=4"))
        db.commit()
    assert db.execute(text("SELECT id,created_by,reserved_for_user_id FROM printer_reservations")).all() == [(saved["id"], None, 1)]
    assert not calendar.calendar(db, [9], NOW, NOW+HOUR, {"role": "viewer"})[0]["can_cancel"]
    assert routes.cancel_reservation(saved["id"], db, ADMIN)


@both
def test_housekeeping_preserves_ended_and_cancelled_reservations(review_db, monkeypatch, caplog, tmp_path):
    from core import app_maintenance
    from sqlalchemy.orm import sessionmaker
    db = review_db
    past = datetime.now(timezone.utc) - timedelta(days=40)
    ended = routes.create_reservation(9, body(past, past+HOUR), db, ADMIN)
    future = datetime.now(timezone.utc) + timedelta(days=7)
    cancelled = routes.create_reservation(9, body(future, future+HOUR), db, ADMIN)
    routes.cancel_reservation(cancelled["id"], db, ADMIN)
    db.execute(calendar.reservations.update().where(calendar.reservations.c.id == cancelled["id"]).values(
        created_at=calendar.utc(past-HOUR), cancelled_at=calendar.utc(past)))
    db.commit()
    monkeypatch.setattr("core.db.SessionLocal", sessionmaker(bind=db.get_bind()))
    monkeypatch.setattr("modules.models_library.plate_cache.cache_root", lambda: tmp_path)
    caplog.set_level("INFO", logger="odin.api")
    monkeypatch.setattr(app_maintenance.asyncio, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError]))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(app_maintenance._periodic_cleanup())
    assert "Periodic cleanup completed" in caplog.text
    rows = db.execute(text("SELECT id,cancelled_at FROM printer_reservations ORDER BY id")).all()
    assert [(row.id, row.cancelled_at is not None) for row in rows] == [(ended["id"], False), (cancelled["id"], True)]


@both
@pytest.mark.parametrize("holder", ["student", "maintenance"])
def test_dispatch_admission_refuses_overnight_booking(review_db, queue, monkeypatch, signed_license, holder):
    from modules.printers import dispatch
    from modules.printers.dispatch_admission import _check_attempt
    from modules.printers.dispatch_loading import _load_job
    db = review_db
    set_farm_timezone(db, "America/New_York")
    # 23:30 and 01:30 on different local dates, both on Tuesday in UTC.
    at = NOW + 13.5*HOUR
    monkeypatch.setattr(not_before, "now_utc", lambda: calendar.utc(at))
    if holder == "maintenance":
        signed_license(tier="pro", features=["maintenance"])
    routes.create_reservation(201, body(at, at+2*HOUR, reserved_for_user_id=1 if holder == "student" else None), db, ADMIN)
    with db.get_bind().connect() as conn:
        job = _load_job(202, connection=conn)
    marker = dispatch._automatic.set("idle" if holder == "maintenance" else None)
    try:
        result = _check_attempt(db.get_bind(), token="a"*32, job=job,
            creds={"api_type": "moonraker", "ip": "127.0.0.1", "is_active": True}, key=b"x"*32,
            payload_sha256="a"*64, transport_filename="queue.gcode", power_accepted=True, already_admitted=False)
    finally:
        dispatch._automatic.reset(marker)
    assert not result.admitted
    assert result.reason == f"This printer is reserved for {holder} until Tue Feb 9, 01:30."
    assert add_waiting_reasons(db, [db.get(Job, 202)], ADMIN, now=at)[0].waiting_reason["detail"] == "Printer reserved until Tue Feb 9, 01:30"


@both
def test_unpinned_job_skipped_only_for_reservation(review_db, queue):
    from modules.jobs.scheduler import SchedulerConfig, SKIP_MESSAGES
    db = review_db
    set_farm_timezone(db, "UTC")
    db.execute(text("UPDATE printers SET is_active=FALSE WHERE id<>201"))
    db.execute(text("UPDATE jobs SET printer_id=NULL,submitted_by=2 WHERE id IN (201,202,203)"))
    db.execute(text("UPDATE jobs SET duration_hours=48 WHERE id=203"))
    routes.create_reservation(201, body(NOW, NOW+24*HOUR, reserved_for_user_id=1), db, ADMIN)
    result = Scheduler(SchedulerConfig(horizon_days=1)).run(db, start_date=NOW)
    assert result.waiting_reasons[202] == "Printer reserved until Tue Feb 9, 15:00"
    assert result.waiting_reasons[203] == SKIP_MESSAGES["no_fit"]
    job = db.get(Job, 202)
    assert job.printer_id is None
    assert add_waiting_reasons(db, [job], ADMIN, now=NOW)[0].waiting_reason["detail"] == result.waiting_reasons[202]
    db.execute(text("INSERT INTO printers(id,name,api_type,is_active) VALUES(205,'Available','moonraker',TRUE)"))
    assert add_waiting_reasons(db, [job], ADMIN, now=NOW)[0].waiting_reason is None


@both
def test_concurrent_authenticated_http_overlap(review_db, monkeypatch):
    from core.auth import create_access_token
    app = FastAPI()
    app.include_router(routes.router)
    engine = review_db.get_bind()

    def request_session():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = request_session
    headers = {"Authorization": "Bearer " + create_access_token({"sub": "admin", "role": "admin"})}
    payload = body(org_id=1).model_dump(mode="json")
    barrier = Barrier(2)

    lock_printer = routes.lock_printer

    def simultaneous_lock(*args):
        barrier.wait(timeout=10)
        return lock_printer(*args)

    monkeypatch.setattr(routes, "lock_printer", simultaneous_lock)

    def reserve(_):
        with TestClient(app, raise_server_exceptions=False) as client:
            return client.post("/printers/9/reservations", headers=headers, json=payload).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, range(2))) == [201, 409]
    assert review_db.scalars(text("SELECT created_by FROM printer_reservations")).all() == [3]


@both
def test_timeline_joins_a_queue_job_to_its_latest_print_on_both_databases(review_db, queue, monkeypatch):
    from modules.jobs.scheduler_routes import get_timeline

    db = review_db
    set_farm_timezone(db, "UTC")
    monkeypatch.setattr(not_before, "now_utc", lambda: calendar.utc(NOW - 24*HOUR))
    db.execute(text("UPDATE jobs SET target_type='specific',target_filter='201' WHERE printer_id=201"))
    db.commit()
    Scheduler().run(db, start_date=NOW)
    db.execute(text("UPDATE jobs SET status='printing' WHERE id=203"))
    for name, start, end, status, remaining in (("first try", NOW, NOW + HOUR / 2, "failed", None),
                                                 ("second try", NOW + HOUR, None, "running", 30)):
        db.execute(text("INSERT INTO print_jobs (printer_id, job_name, started_at, ended_at, status, remaining_minutes,"
                        " scheduled_job_id) VALUES (201, :name, :start, :end, :status, :remaining, 203)"),
                   {"name": name, "start": calendar.utc(start), "end": end and calendar.utc(end),
                    "status": status, "remaining": remaining})
    db.commit()
    failed, running = db.execute(text("SELECT id FROM print_jobs WHERE scheduled_job_id=203 ORDER BY id")).scalars()
    slots = [s for s in get_timeline(NOW, 1, ADMIN, db).slots if s.printer_id == 201 and not s.is_setup]
    joined = [s for s in slots if s.job_id == 203]
    assert [(s.mqtt_job_id, calendar.utc(s.start)) for s in joined] == [(running, calendar.utc(NOW + HOUR))]
    assert [s.mqtt_job_id for s in slots if s.job_id is None] == [failed]
