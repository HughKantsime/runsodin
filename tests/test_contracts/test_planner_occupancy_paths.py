"""Independent writers competing for one printer, with reservations switched off."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from fastapi import HTTPException
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core import db_compat, printer_reservations as calendar
from core.registry import registry
from modules.jobs import not_before, scheduler
from modules.jobs.models import Job
from modules.jobs.routes.jobs_lifecycle import MoveJobRequest, move_job
from modules.organizations.services import EducationPolicyService
from tests.test_contracts.test_cert_D_jobsB_scheduler import START, FixedClock, add_job
from tests.test_contracts.test_education_classes_migration import native_engine
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_idempotency_postgres import pg_engine


pytestmark = pytest.mark.parametrize("native_engine", [
    "sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)
], indirect=True)
ADMIN = {"id": 3, "role": "admin", "group_id": 1}
NOW = calendar.utc(START)


@pytest.fixture
def farm(native_engine, monkeypatch):
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    monkeypatch.setattr(calendar, "enabled", lambda: False)
    monkeypatch.setattr(not_before, "now_utc", lambda: NOW)
    monkeypatch.setattr(scheduler, "datetime", FixedClock)
    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    with review_session(native_engine) as db:
        yield db


def move(db):
    return move_job(902, MoveJobRequest(printer_id=9, scheduled_start=NOW), ADMIN, db)


@pytest.mark.parametrize("first", ["planner", "move"])
def test_timeline_move_and_planner(farm, monkeypatch, first):
    add_job(farm, 901, target_filter="9")
    add_job(farm, 902, status="scheduled", printer=10, start=START + timedelta(hours=4))
    engine = farm.get_bind()
    planner = scheduler.Scheduler()
    paused, resume = Event(), Event()
    # Pause with a provisional fit (move wins), or with an uncommitted assignment
    # (planner wins). Both operations use production transactions on separate connections.
    hook = "_find_best_fit" if first == "move" else "_apply_assignment"
    original = getattr(planner, hook)

    def pause(**kwargs):
        result = original(**kwargs)
        paused.set()
        assert resume.wait(10)
        return result

    monkeypatch.setattr(planner, hook, pause)

    def plan():
        with Session(engine) as db:
            return planner.run(db, start_date=NOW)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(plan)
        try:
            assert paused.wait(10)
            if first == "move":
                assert move(farm)["success"]
            else:
                # Release the planner when the move attempts its first write/lock.
                # Without a lock this is the job UPDATE, after the stale conflict read.
                def contending(conn, cursor, sql, params, context, many):
                    statement = sql.lstrip().upper()
                    if statement.startswith(("UPDATE", "BEGIN IMMEDIATE")) or "FOR UPDATE" in statement:
                        resume.set()

                event.listen(farm.connection(), "before_cursor_execute", contending)
                with pytest.raises(HTTPException) as refused:
                    move(farm)
                expected = {(400, "Time slot conflicts with job 'Synthetic job 901'")}
                if engine.dialect.name == "postgresql":
                    expected.add((409, "The schedule is being updated. Try again in a moment."))
                assert (refused.value.status_code, refused.value.detail) in expected
                farm.rollback()
        finally:
            resume.set()
        result = future.result(timeout=15)
    assert result.success, result.errors
    with Session(engine) as fresh:
        planned, moved = fresh.get(Job, 901), fresh.get(Job, 902)
        if first == "move":
            assert moved.printer_id == 9 and calendar.utc(moved.scheduled_start) == NOW
            assert planned.status == "pending" and not result.assignments
        else:
            assert planned.printer_id == 9 and calendar.utc(planned.scheduled_start) == NOW
            assert moved.printer_id == 10


@pytest.mark.parametrize("caller", ["planner", "direct"])
def test_education_booking_visible_to_next_plan(farm, caller):
    farm.execute(text("UPDATE education_submissions SET status='pending',approved_printer_id=9 WHERE id=14"))
    farm.execute(text("UPDATE jobs SET status='pending',printer_id=9,quantity=2,duration_hours=1,"
                      "hold=FALSE WHERE id=13"))
    farm.commit()
    if caller == "planner":
        result = scheduler.Scheduler().run(farm, start_date=NOW)
        assert [a.job_id for a in result.assignments] == [13], result.errors
        start, end = result.assignments[0].start_time, result.assignments[0].end_time
    else:
        assert EducationPolicyService().advance_schedule(
            farm, submission_id=14, job_id=13, printer_id=9, expected_revision=1)
        farm.commit()
        start, end = NOW, NOW + timedelta(hours=2)
    with Session(farm.get_bind()) as fresh:
        add_job(fresh, 901, target_filter="9")
        result = scheduler.Scheduler().run(fresh, start_date=NOW)
        assert [a.job_id for a in result.assignments] == [901], result.errors
        assert calendar.utc(result.assignments[0].start_time) >= calendar.utc(end)
        booked = fresh.get(Job, 13)
        assert booked.printer_id == 9
        assert (calendar.utc(booked.scheduled_start), calendar.utc(booked.scheduled_end)) == (
            calendar.utc(start), calendar.utc(end))


def test_preexisting_untimed_education_booking(farm):
    farm.execute(text("UPDATE education_submissions SET status='scheduled',approved_printer_id=9 WHERE id=14"))
    farm.execute(text("UPDATE jobs SET status='scheduled',printer_id=9,quantity=1,duration_hours=2,"
                      "hold=FALSE WHERE id=13"))
    add_job(farm, 902, status="scheduled", printer=10, start=START + timedelta(hours=4))
    with pytest.raises(HTTPException) as refused:
        move(farm)
    assert refused.value.status_code == 400
    farm.rollback()
    add_job(farm, 901, target_filter="9")
    result = scheduler.Scheduler().run(farm, start_date=NOW)
    assert {a.job_id for a in result.assignments} == {13, 901}, result.errors
    first, second = sorted(result.assignments, key=lambda a: a.start_time)
    assert first.printer_id == second.printer_id == 9
    assert first.end_time <= second.start_time


def test_immediate_education_transition_requires_a_free_interval(farm):
    farm.execute(text("UPDATE education_submissions SET status='pending',approved_printer_id=9 WHERE id=14"))
    farm.execute(text("UPDATE jobs SET status='pending',printer_id=9,quantity=1,duration_hours=2 WHERE id=13"))
    add_job(farm, 901, status="scheduled", printer=9, start=START + timedelta(hours=1))
    policy = EducationPolicyService()
    assert not policy.advance_schedule(farm, submission_id=14, job_id=13, printer_id=9, expected_revision=1)
    assert farm.get(Job, 13).status == "pending"
    assert farm.scalar(text("SELECT lifecycle_revision FROM education_submissions WHERE id=14")) == 1
    assert farm.scalar(text("SELECT count(*) FROM education_audit_events")) == 0
    # A booking starting at the exact end of this print leaves enough room.
    farm.execute(text("UPDATE jobs SET scheduled_start=:start,scheduled_end=:end WHERE id=901"),
                 {"start": NOW + timedelta(hours=2), "end": NOW + timedelta(hours=3)})
    assert policy.advance_schedule(farm, submission_id=14, job_id=13, printer_id=9, expected_revision=1)
