"""Booking, replay and contention through the SQLite and PostgreSQL paths."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from time import monotonic, sleep

import pytest
from fastapi import HTTPException
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core import db_compat, printer_reservations as calendar
from core.registry import registry
from modules.jobs import not_before, scheduler
from modules.jobs.models import Job
from modules.jobs.routes.jobs_lifecycle import MoveJobRequest, move_job, start_job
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
                assert (refused.value.status_code, refused.value.detail) == (
                    400, "Time slot conflicts with job 'Synthetic job 901'")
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
    tomorrow = NOW + timedelta(days=1)
    assert move_job(902, MoveJobRequest(printer_id=9, scheduled_start=tomorrow), ADMIN, farm)["success"]
    add_job(farm, 901, target_filter="9")
    result = scheduler.Scheduler().run(farm, start_date=NOW)
    assert {a.job_id for a in result.assignments} == {13, 901}, result.errors
    first, second = sorted(result.assignments, key=lambda a: a.start_time)
    assert first.printer_id == second.printer_id == 9
    assert first.end_time <= second.start_time
    repaired = farm.get(Job, 13)
    with pytest.raises(HTTPException) as refused:
        move_job(902, MoveJobRequest(printer_id=9, scheduled_start=repaired.scheduled_start), ADMIN, farm)
    assert (refused.value.status_code, refused.value.detail) == (400, "Time slot conflicts with job 'Class Gear'")


@pytest.mark.parametrize("hours,offset,obstacle", [(2, 1, "job"), (2, 2, "job"),
                                                  (2, 1, "reservation"), (None, 1, "reservation")])
def test_immediate_education_transition_records_available_times(farm, monkeypatch, hours, offset, obstacle):
    farm.execute(text("UPDATE education_submissions SET status='pending',approved_printer_id=9 WHERE id=14"))
    farm.execute(text("UPDATE jobs SET status='pending',printer_id=9,quantity=1,duration_hours=:hours WHERE id=13"),
                 {"hours": hours})
    later = NOW + timedelta(hours=offset)
    if obstacle == "job":
        add_job(farm, 901, status="scheduled", printer=9, start=later)
    else:
        monkeypatch.setattr(calendar, "enabled", lambda: True)
        farm.execute(calendar.reservations.insert().values(
            printer_id=9, starts_at=later, ends_at=later + timedelta(hours=1), note="", created_at=NOW))
        farm.commit()
    policy = EducationPolicyService()
    assert not policy.advance_schedule(farm, submission_id=14, job_id=13, printer_id=9, expected_revision=0)
    assert farm.get(Job, 13).status == "pending"
    assert farm.scalar(text("SELECT lifecycle_revision FROM education_submissions WHERE id=14")) == 1
    assert farm.scalar(text("SELECT count(*) FROM education_audit_events")) == 0
    assert policy.advance_schedule(farm, submission_id=14, job_id=13, printer_id=9, expected_revision=1)
    farm.commit()
    booked = farm.get(Job, 13)
    assert booked.status == "scheduled" and calendar.utc(booked.scheduled_start) == NOW
    if hours is None:
        assert booked.scheduled_end is None
    else:
        assert calendar.utc(booked.scheduled_end) == NOW + timedelta(hours=hours)
    assert farm.scalar(text("SELECT lifecycle_revision FROM education_submissions WHERE id=14")) == 2
    assert farm.scalar(text("SELECT count(*) FROM education_audit_events")) == 1


def test_untimed_printing_education_job_leaves_lane_available(farm):
    farm.execute(text("UPDATE education_submissions SET status='scheduled',approved_printer_id=9 WHERE id=14"))
    farm.execute(text("UPDATE jobs SET status='printing',printer_id=9,scheduled_start=NULL,scheduled_end=NULL "
                      "WHERE id=13"))
    add_job(farm, 902, status="scheduled", printer=10, start=START)
    tomorrow = NOW + timedelta(days=1)
    assert move_job(902, MoveJobRequest(printer_id=9, scheduled_start=tomorrow), ADMIN, farm)["success"]
    add_job(farm, 901, target_filter="9")
    result = scheduler.Scheduler().run(farm, start_date=NOW)
    assert [(a.job_id, a.printer_id, calendar.utc(a.start_time)) for a in result.assignments] == [(901, 9, NOW)]


@pytest.mark.parametrize("mapping_edit", [False, True], ids=["refit", "time-edit"])
def test_replacement_slot_locks_before_capacity_reads(farm, mapping_edit):
    from modules.jobs.ams_mapping import lock_mapping_edit
    from modules.jobs.schemas import JobUpdate

    add_job(farm, 902, status="scheduled", printer=9, start=START - timedelta(hours=1))
    job = farm.get(Job, 902)
    statements = []
    event.listen(farm.connection(), "before_cursor_execute",
                 lambda conn, cursor, sql, *args: statements.append(sql.upper().strip()))
    if mapping_edit:
        lock_mapping_edit(farm, job.id, JobUpdate(not_before=NOW))
    assert scheduler.Scheduler().find_replacement_slot(farm, job, NOW)
    if farm.get_bind().dialect.name == "sqlite":
        assert statements[0] == "BEGIN IMMEDIATE"
    else:
        first_table = "FROM JOBS" if mapping_edit else "FROM PRINTERS"
        assert first_table in statements[0] and "FOR UPDATE" in statements[0]


@pytest.mark.parametrize("first", ["move", "start"])
def test_move_and_manual_start_wait_for_same_printer(farm, first):
    original_start = NOW + timedelta(hours=3)
    add_job(farm, 902, status="scheduled", printer=9, start=original_start)
    engine = farm.get_bind()
    postgres = engine.dialect.name == "postgresql"
    held, attempting, release = Event(), Event(), Event()
    pids = {}

    def run(operation):
        with Session(engine) as db:
            conn = db.connection()
            if postgres:
                conn.exec_driver_sql("SET LOCAL lock_timeout = '10s'")
                pids[operation] = conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()

            def on_lock(conn, cursor, sql, *args):
                sql = sql.upper()
                if "FOR UPDATE" in sql or sql == "BEGIN IMMEDIATE":
                    if operation == first:
                        if not held.is_set():
                            assert not postgres or "FROM PRINTERS" in sql
                            held.set()
                            assert release.wait(10)
                    else:
                        attempting.set()

            hook = "after_cursor_execute" if operation == first else "before_cursor_execute"
            event.listen(conn, hook, on_lock)
            if operation == "start":
                return start_job(902, ADMIN, db).status
            if first == "move":
                return move(db)["success"]
            with pytest.raises(HTTPException) as refused:
                move(db)
            assert refused.value.status_code == 409
            return refused.value.detail

    second = "start" if first == "move" else "move"
    with ThreadPoolExecutor(max_workers=2) as pool:
        winner = pool.submit(run, first)
        try:
            assert held.wait(10)
            waiter = pool.submit(run, second)
            assert attempting.wait(10)
            if postgres:
                deadline = monotonic() + 5
                while not farm.scalar(text("SELECT :holder = ANY(pg_blocking_pids(:waiter))"),
                                      {"holder": pids[first], "waiter": pids[second]}):
                    assert monotonic() < deadline, "second operation did not wait for the first"
                    sleep(0.01)
        finally:
            release.set()
        results = {first: winner.result(), second: waiter.result()}
    assert results["start"] == "printing"
    if first == "move":
        assert results["move"] is True
    else:
        assert results["move"] == "Only pending or scheduled jobs can be moved; reset terminal work explicitly"
    job = farm.get(Job, 902)
    assert job.printer_id == 9 and job.status == "printing"
    assert calendar.utc(job.scheduled_start) == (NOW if first == "move" else original_start)


def test_start_next_replays_key_committed_after_initial_read(farm, monkeypatch):
    from core import order_production
    from core.durable_config import insert
    from modules.printers import start_next
    from modules.printers.models import Printer
    from tests.test_contracts.test_completion_summary import request

    add_job(farm, 902, printer=9)
    suggestion = {"job_id": 902, "fingerprint": "a" * 64}
    data = request(suggestion)
    key = start_next.request_key(data.request_id, ADMIN)
    result = {"success": True, "job_id": 902, "state": "dispatched", "request_id": str(data.request_id)}
    engine = farm.get_bind()
    monkeypatch.setattr(start_next, "next_suggestion", lambda *args, **kwargs: suggestion)
    monkeypatch.setattr(start_next, "admission_facts", lambda *args: {})
    monkeypatch.setattr(order_production, "prepare_job_write",
                        lambda *args: pytest.fail("a committed replay tried to prepare another write"))

    @event.listens_for(farm, "after_transaction_end", once=True)
    def commit_other_request(session, transaction):
        with engine.begin() as conn:
            assert insert(conn, key, {"actor": start_next.principal(ADMIN), "printer_id": 9, "result": result})

    assert start_next.start(farm, farm.get(Printer, 9), ADMIN, data) == result


def test_education_start_next_claims_with_a_later_booking(farm, monkeypatch):
    from core import order_production
    from modules.printers import start_next
    from modules.printers.models import Printer
    from tests.test_contracts.test_completion_summary import request

    farm.execute(text("UPDATE education_submissions SET status='pending',approved_printer_id=9 WHERE id=14"))
    farm.execute(text("UPDATE jobs SET status='pending',printer_id=9,quantity=1,duration_hours=2 WHERE id=13"))
    add_job(farm, 901, status="scheduled", printer=9, start=START + timedelta(hours=1))
    suggestion = {"job_id": 13, "fingerprint": "b" * 64}
    data = request(suggestion)
    monkeypatch.setattr(start_next, "next_suggestion", lambda *args, **kwargs: suggestion)
    monkeypatch.setattr(start_next, "admission_facts", lambda *args: {})
    monkeypatch.setattr(start_next, "_finish", lambda db, pid, user, data, key, record, guard: record["result"])
    prepare = order_production.prepare_job_write

    def prepare_claim(db, *args):
        if db.get_bind().dialect.name == "sqlite":
            assert db.connection().connection.driver_connection.in_transaction
        return prepare(db, *args)

    monkeypatch.setattr(order_production, "prepare_job_write", prepare_claim)
    assert start_next.start(farm, farm.get(Printer, 9), ADMIN, data)["state"] == "preparing"
    job = farm.get(Job, 13)
    assert job.status == "scheduled"
    assert (calendar.utc(job.scheduled_start), calendar.utc(job.scheduled_end)) == (NOW, NOW + timedelta(hours=2))
