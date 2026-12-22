"""Local weekly printer hours across planning, automatic dispatch and manual choices."""
from datetime import datetime, timedelta, timezone
from importlib import import_module
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from core import printer_availability as availability
from core.db import get_db
from core.dependencies import get_current_user
from core.farm_time import set_farm_timezone
from core.models import AuditLog
from core.printer_reservations import utc
from core.weekly_windows import DAYS, weekly_intervals
from modules.jobs import not_before
from modules.jobs.models import Job
from modules.jobs.scheduler import Scheduler
from modules.jobs.scheduler_routes import get_timeline
from modules.jobs.waiting_reason import add_waiting_reasons
from modules.printers import dispatch, start_next
from modules.printers.dispatch_loading import _get_next_scheduled_job, _load_job
from tests.test_contracts.test_completion_summary import advice, queue, request
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_db, review_session

NOW = datetime(2027, 2, 8, 15, tzinfo=timezone.utc)  # Monday
HOUR = timedelta(hours=1)
ADMIN = {"id": 3, "role": "admin", "group_id": None}
HOURS = {"enabled": True, "weekly": {"mon": [["16:00", "18:00"]]}}
NOTICE = "Outside this printer's available hours (Mon 16:00-18:00)."


@pytest.mark.parametrize("bad", [
    {"weekly": {"mon": [["10:00", "11:00"]] * 5}},
    {"weekly": {"fri": [["24:00", "25:00"]]}},
    {"weekly": {"sat": [["18:00", "08:00"]]}},
    {"enabled": True}, {"weekly": {"day": []}}, {"unknown": True},
    {"runs_past_end": 1}, {"enabled": "yes"}, {"weekly": {"mon": None}},
])
def test_validation(bad):
    with pytest.raises(ValueError):
        availability.validate(bad)


def test_whole_windows_and_next_fit():
    weekly = availability.validate({"weekly": {
        "mon": [["20:00", "24:00"], ["16:00", "17:00"]],
        "tue": [["00:00", "06:00"]],
    }})["weekly"]
    intervals = weekly_intervals(weekly, NOW, NOW + 8*24*HOUR, timezone.utc)
    schedule = availability.Schedule(intervals, False, weekly)
    denied = availability.refusal
    assert denied(schedule, NOW, NOW + 2*HOUR) == availability.Refusal("outside_available_hours", NOW + 5*HOUR)
    assert denied(schedule, NOW, None).until == NOW + HOUR
    assert denied(schedule, NOW + HOUR, NOW + 2*HOUR) is None
    assert denied(schedule, NOW + 2*HOUR, None).until == NOW + 5*HOUR
    assert denied(schedule, NOW + 5*HOUR, NOW + 15*HOUR) is None
    assert denied(schedule, NOW + 6*HOUR, NOW + 16*HOUR).until == NOW + (7*24+5)*HOUR
    assert denied(schedule, NOW + 6*HOUR, NOW + 17*HOUR) == availability.Refusal("longer_than_available_hours", None)
    assert denied(schedule, NOW + 6*HOUR, None) is None
    overnight = availability.Schedule(intervals, True, weekly)
    assert denied(overnight, NOW + HOUR, NOW + 40*HOUR) is None
    assert denied(overnight, NOW, NOW + 40*HOUR).until == NOW + HOUR
    assert availability.state(schedule, NOW + 9*HOUR) == {"available": True, "until": NOW + 15*HOUR}
    assert availability.state(schedule, NOW) == {"available": False, "until": NOW + HOUR}
    assert availability.summary({d: [["08:00", "18:00"]] for d in DAYS[:5]}) == "Mon-Fri 08:00-18:00"


@pytest.mark.parametrize("zone,day,opening,closing", [
    ("America/New_York", "2027-03-14", "06:30", "07:30"),
    ("America/New_York", "2027-11-07", "05:30", "08:30"),
    ("Europe/Berlin", "2027-03-28", "00:30", "01:30"),
    ("Europe/Berlin", "2027-10-31", "23:30", "02:30"),
])
def test_wall_clock(zone, day, opening, closing):
    midnight = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    spans = weekly_intervals({"sun": [["01:30", "03:30"]]}, midnight, midnight + 24*HOUR, ZoneInfo(zone))
    start, end = spans[0]
    assert (start.strftime("%H:%M"), end.strftime("%H:%M")) == (opening, closing)
    assert end - start == (HOUR if "-03-" in day else 3*HOUR)


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_empty_bootstrap_and_printer_cascade(native_engine):
    migration = import_module("core.schema.migrations.105_printer_availability")
    with review_session(native_engine) as db:
        migration.validate(db.connection())
        db.execute(text("INSERT INTO printers(id,name) VALUES (401,'New')"))
        availability.save(db, 401, HOURS, 3)
        assert availability.read(db, 401)["enabled"]
        db.execute(text("DELETE FROM printers WHERE id=401"))
        assert not db.scalar(text("SELECT count(*) FROM printer_availability"))


def client(db, actor):
    from modules.printers.routes import router
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: actor
    return TestClient(app)


def test_permissions_audit_and_bulk_read(review_db, tier_license):
    db = review_db
    for tier in ("education", "enterprise", "pro"):
        assert "printer_availability" in tier_license(tier).effective_features()
    db.execute(text("UPDATE printers SET slot_count=4"))
    set_farm_timezone(db, "America/New_York")
    db.commit()
    actor = dict(ADMIN, role="viewer", group_id=1)
    api = client(db, actor)
    url = "/printers/9/availability"
    defaults = {"weekly": {d: [] for d in DAYS}, "enabled": False, "runs_past_end": False,
                "licensed": True, "timezone": "America/New_York"}
    assert api.get(url).json() == defaults
    actor.update(role="operator")
    assert api.put(url, json=HOURS).status_code == 403
    actor.update(role="admin", group_id=2)
    assert api.get(url).status_code == api.put(url, json=HOURS).status_code == 404
    actor.update(group_id=1)
    actor["_token_scopes"] = ["read:jobs"]
    assert api.get(url).status_code == 403
    actor["_token_scopes"] = ["read:printers"]
    assert api.get(url).status_code == 200
    assert api.put(url, json=HOURS).status_code == 403
    del actor["_token_scopes"]
    assert api.put(url, json=HOURS | {"extra": 3}).status_code == 422
    assert api.put(url, json={"enabled": True}).json()["detail"] == "Add at least one time, or switch available hours off."
    assert api.put(url, json=HOURS).json() == defaults | availability.validate(HOURS)
    audit = db.query(AuditLog).filter_by(action="printer.availability_updated").one()
    assert (audit.entity_id, audit.details) == (9, {"enabled": True})
    availability.save(db, 10, HOURS, 3)
    db.commit()
    reads = []

    @event.listens_for(db.get_bind(), "before_cursor_execute")
    def count(conn, cursor, statement, *args):
        if "FROM printer_availability" in statement:
            reads.append(statement)

    printers = api.get("/printers").json()
    assert len(reads) == 1
    assert {p["id"] for p in printers if p["availability"]} == {9, 10}
    assert api.get("/printers/9").json()["availability"] == next(p["availability"] for p in printers if p["id"] == 9)
    tier_license(None)
    assert not api.get(url).json()["licensed"]
    assert api.put(url, json=HOURS).status_code == 403
    assert all(p["availability"] is None for p in api.get("/printers").json())


@pytest.fixture
def farm(review_db, queue, tier_license, monkeypatch):
    tier_license("pro")
    monkeypatch.setattr(not_before, "now_utc", lambda: utc(NOW))
    db = review_db
    set_farm_timezone(db, "UTC")
    db.execute(text("UPDATE printers SET is_active=FALSE WHERE id<>201"))
    db.execute(text("UPDATE jobs SET hold=TRUE WHERE id IN (201,203)"))
    db.execute(text("UPDATE jobs SET colors_required=NULL, duration_hours=1, target_type='specific', "
                    "target_filter='201' WHERE id=202"))
    db.commit()
    return db


@pytest.mark.parametrize("mode,duration,offset", [
    ("hours", 2, 1), ("hours", 3, None), ("overnight", 4, 1), ("none", 3, 0), ("community", 3, 0),
])
def test_planning(farm, tier_license, mode, duration, offset):
    db = farm
    job = db.get(Job, 202)
    job.duration_hours = duration
    if mode != "none":
        availability.save(db, 201, HOURS | {"runs_past_end": mode == "overnight"}, 3)
    db.commit()
    if mode == "community":
        tier_license(None)
    planner = Scheduler()
    result = planner.run(db, NOW)
    if offset is None:
        assert not result.assignments
        assert result.skip_details[job.id]["reason"] == "longer_than_available_hours"
        assert result.waiting_reasons[job.id] == "Longer than the printer's available hours"
        assert add_waiting_reasons(db, [job], ADMIN, NOW)[0].waiting_reason["code"] == "longer_than_available_hours"
    else:
        assignment, = result.assignments
        assert assignment.start_time == NOW + offset*HOUR
        assert assignment.end_time == NOW + (offset+duration)*HOUR
        assert planner.find_replacement_slot(db, job, NOW)["start_time"] == assignment.start_time


def test_waiting_reason_mixed_and_private(farm):
    db = farm
    availability.save(db, 201, HOURS, 3)
    db.execute(text("INSERT INTO printers(id,name,is_active,api_type) VALUES(205,'Short',TRUE,'moonraker')"))
    availability.save(db, 205, {"enabled": True, "weekly": {"mon": [["15:00", "15:30"]]}}, 3)
    job = db.get(Job, 202)
    job.printer_id = job.target_filter = None
    db.commit()
    assert add_waiting_reasons(db, [job], ADMIN, NOW)[0].waiting_reason == {
        "code": "outside_available_hours", "until": NOW + HOUR, "detail": "Printer available from 16:00"}
    restricted = dict(ADMIN, _token_scopes=["read:jobs"], _auth_kind="user_api_token")
    assert add_waiting_reasons(db, [job], restricted, NOW)[0].waiting_reason == {"code": "outside_available_hours"}
    availability.save(db, 205, {}, 3)
    assert add_waiting_reasons(db, [job], ADMIN, NOW)[0].waiting_reason is None


def test_delayed_automatic_start(farm, monkeypatch):
    from modules.printers.dispatch_admission import _check_attempt
    db = farm
    availability.save(db, 201, HOURS, 3)
    db.commit()
    assert Scheduler().run(db, NOW).assignments[0].start_time == NOW + HOUR
    late = NOW + 2.5*HOUR
    monkeypatch.setattr(not_before, "now_utc", lambda: utc(late))
    with db.get_bind().connect() as conn:
        job = _load_job(202, connection=conn)
        assert _get_next_scheduled_job(201, now=NOW+HOUR, connection=conn)["id"] == 202
        assert _get_next_scheduled_job(201, now=late, connection=conn) is None
        assert _get_next_scheduled_job(201, now=late, deferred=True, connection=conn)["id"] == 202
    marker = dispatch._automatic.set("idle")
    try:
        result = _check_attempt(db.get_bind(), token="a"*32, job=job,
            creds={"api_type": "moonraker", "ip": "127.0.0.1", "is_active": True}, key=b"x"*32,
            payload_sha256="a"*64, transport_filename="queue.gcode", power_accepted=True, already_admitted=False)
    finally:
        dispatch._automatic.reset(marker)
    assert not result.admitted and result.reason == NOTICE
    assert db.scalar(text("SELECT status FROM jobs WHERE id=202")) == "scheduled"
    replanned = Scheduler().run(db, late)
    assert replanned.assignments[0].start_time == NOW + (7*24+1)*HOUR


def test_person_can_start_with_notice(farm, queue, monkeypatch):
    availability.save(farm, 201, HOURS, 3)
    farm.commit()
    suggestion = advice(farm, queue, at=NOW)
    assert suggestion["availability_notice"] == NOTICE
    monkeypatch.setattr(dispatch, "dispatch_job", lambda *args: (True, "Accepted"))
    data = request(suggestion)
    result = start_next.start(farm, queue, ADMIN, data)
    assert result["success"] and result["availability_notice"] == NOTICE
    assert start_next.start(farm, queue, ADMIN, data) == result


def test_manual_move_and_timeline(farm):
    from modules.jobs.routes.jobs_lifecycle import move_job, MoveJobRequest
    availability.save(farm, 201, HOURS, 3)
    farm.commit()
    result = move_job(202, MoveJobRequest(printer_id=201, scheduled_start=NOW), ADMIN, farm)
    assert result["success"] and result["availability_notice"] == NOTICE
    timeline = get_timeline(NOW, 1, ADMIN, farm)
    assert [(w.printer_id, w.starts_at, w.ends_at) for w in timeline.unavailable] == [
        (201, NOW, NOW + HOUR), (201, NOW + 3*HOUR, NOW + 24*HOUR)]


def test_plan_batches_hours_and_respects_setup(farm):
    db = farm
    db.execute(text("UPDATE jobs SET hold=FALSE, colors_required='black' WHERE printer_id=201"))
    availability.save(db, 201, {"enabled": True, "weekly": {"mon": [["15:00", "16:00"], ["17:00", "21:00"]]}}, 3)
    db.commit()
    reads = []

    @event.listens_for(db.get_bind(), "before_cursor_execute")
    def count(conn, cursor, statement, *args):
        if "FROM printer_availability" in statement:
            reads.append(statement)

    result = Scheduler().run(db, NOW)
    assert len(reads) == 1
    assert result.scheduled_count == 3
    assert result.assignments[0].start_time == NOW + 2.25*HOUR


def test_continuous_week_has_no_closing_time(farm):
    availability.save(farm, 201, {"enabled": True, "weekly": {d: [["00:00", "24:00"]] for d in DAYS}}, 3)
    schedule = availability.load(farm, [201], NOW, NOW, "UTC")[201]
    # The planner can round the search start up while checking a booking due now.
    assert availability.state(schedule, NOW - HOUR/4) == {"available": True, "until": None}
    assert availability.refusal(schedule, NOW, NOW + timedelta(days=21)) is None


def test_backup_requires_hours_only_after_migration(tmp_path):
    from sqlalchemy import create_engine
    from core.schema import bootstrap_database
    from modules.system import backup_service as backup
    migration = import_module("core.schema.migrations.105_printer_availability")
    path = tmp_path / "hours.db"
    engine = create_engine(f"sqlite:///{path}")
    try:
        assert migration.MIGRATION_ID in bootstrap_database(engine)["applied"]
        backup.validate_database(path)
        with engine.begin() as db:
            availability.hours.drop(db)
        with pytest.raises(backup.BackupValidationError, match="available hours"):
            backup.validate_database(path)
        with engine.begin() as db:
            db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
        backup.validate_database(path)
        assert bootstrap_database(engine)["applied"] == [migration.MIGRATION_ID]
        assert not bootstrap_database(engine)["applied"]
    finally:
        engine.dispose()
