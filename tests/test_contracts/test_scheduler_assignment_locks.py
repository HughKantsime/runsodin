"""B194 concurrent planning and editing through independent PostgreSQL sessions."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from time import monotonic

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from modules.jobs import not_before, scheduler
from tests.test_contracts.test_cert_D_jobsB_scheduler import FixedClock
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_session


pytestmark = [pytest.mark.postgresql, pytest.mark.parametrize("native_engine", ["postgresql"], indirect=True)]
START = datetime(2026, 12, 1, 12)


@pytest.fixture
def farm(native_engine, monkeypatch):
    monkeypatch.delenv("ODIN_LICENSE_FLEET_LOCK_ENABLED", raising=False)
    monkeypatch.setattr(scheduler, "datetime", FixedClock)
    monkeypatch.setattr(not_before, "now_utc", lambda: START)
    with review_session(native_engine) as db:
        yield db


def queued(db, jid, pid, priority, *, quantity=1):
    db.execute(text("INSERT INTO jobs(id,item_name,status,hold,quantity,duration_hours,priority,"
                    "charged_to_user_id,charged_to_org_id,target_type,target_filter) "
                    "VALUES (:id,'Pending print','pending',FALSE,:qty,1,:priority,3,1,'specific',:target)"),
               {"id": jid, "qty": quantity, "priority": priority, "target": str(pid)})


def test_planners_take_printers_in_opposite_order(farm):
    # Each transaction has its own newly queued pair. Both first assignments
    # must hold their printer while each run attempts the other printer.
    second_fit, before_commit = Barrier(2, timeout=10), Barrier(2, timeout=10)
    engine = farm.get_bind()

    def run_pair(jid, first, second):
        with Session(engine) as db:
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            queued(db, jid, first, 1)
            queued(db, jid + 1, second, 2)
            planner = scheduler.Scheduler()
            find_fit, finish = planner._find_best_fit, planner._finish_run

            def fit(**kwargs):
                result = find_fit(**kwargs)
                if kwargs["job"].id == jid + 1:
                    second_fit.wait()
                return result

            def finish_together(*args, **kwargs):
                before_commit.wait()
                return finish(*args, **kwargs)

            planner._find_best_fit, planner._finish_run = fit, finish_together
            return planner.run(db, start_date=START)

    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = [pool.submit(run_pair, 901, 9, 10), pool.submit(run_pair, 903, 10, 9)]
        for run, jid in zip(runs, (901, 903), strict=True):
            result = run.result(timeout=25)
            assert result.success and [a.job_id for a in result.assignments] == [jid]
            assert result.waiting_reasons == {jid + 1: scheduler.SKIP_MESSAGES["printer_busy"]}
    retry = scheduler.Scheduler().run(farm, start_date=START)
    assert retry.success and {a.job_id for a in retry.assignments} == {902, 904}
    rows = farm.execute(text("SELECT printer_id,id,scheduled_start,scheduled_end FROM jobs "
                             "WHERE id BETWEEN 901 AND 904 AND status='scheduled' ORDER BY printer_id,scheduled_start")).all()
    assert [(pid, jid) for pid, jid, _, _ in rows] == [(9, 901), (9, 904), (10, 903), (10, 902)]
    for first, second in ((rows[0], rows[1]), (rows[2], rows[3])):
        assert first.scheduled_start < first.scheduled_end <= second.scheduled_start < second.scheduled_end


def test_schedule_edit_conflict_and_skipped_job_edit_during_plan(farm, monkeypatch):
    from core import db as core_db
    from core.dependencies import get_current_user
    from modules.jobs.routes import jobs_crud

    engine = farm.get_bind()
    monkeypatch.setattr(core_db, "engine", engine)
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService
    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    app = FastAPI()
    app.include_router(jobs_crud.router)

    def request_db():
        with Session(engine) as db:
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            yield db

    app.dependency_overrides[core_db.get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: {"id": 3, "group_id": 1, "role": "admin"}
    client = TestClient(app)
    queued(farm, 901, 9, 1, quantity=None)
    queued(farm, 902, 9, 2)
    queued(farm, 903, 9, 3)
    farm.execute(text("UPDATE jobs SET status='scheduled',printer_id=9,scheduled_start=:start,"
                      "scheduled_end=:end WHERE id=903"), {"start": START, "end": START + timedelta(hours=1)})
    farm.commit()
    booking = text("SELECT status,printer_id,scheduled_start,scheduled_end,not_before FROM jobs WHERE id=903")
    before = farm.execute(booking).one()
    later = {"not_before": (START + timedelta(hours=3)).isoformat()}
    planner = scheduler.Scheduler()
    apply = planner._apply_assignment

    def edit_while_open(**kwargs):
        apply(**kwargs)
        started = monotonic()
        response = client.patch("/jobs/903", json=later)
        assert monotonic() - started < 1
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "The schedule is being updated. Try again in a moment."
        assert farm.execute(booking).one() == before
        # The planner visited 901 and refused it before assigning 902.
        response = client.patch("/jobs/901", json={"not_before": later["not_before"]})
        assert response.status_code == 200, response.text

    monkeypatch.setattr(planner, "_apply_assignment", edit_while_open)
    result = planner.run(farm, start_date=START)
    assert [a.job_id for a in result.assignments] == [902] and result.skipped_count == 1
    assert farm.scalar(text("SELECT not_before FROM jobs WHERE id=901")) == START + timedelta(hours=3)
    response = client.patch("/jobs/903", json=later)
    assert response.status_code == 200 and response.json()["scheduled_start"] == later["not_before"]


def test_edit_during_fit_invalidates_estimate_and_busy_alert_does_not_wait(farm, monkeypatch):
    queued(farm, 901, 9, 1, quantity=None)
    queued(farm, 902, 9, 2)
    farm.commit()
    planner = scheduler.Scheduler()
    find_fit = planner._find_best_fit
    with Session(farm.get_bind()) as editor:
        editor.execute(text("SELECT id FROM jobs WHERE id=901 FOR UPDATE"))
        farm.execute(text("SET LOCAL lock_timeout = '2s'"))

        def change_estimate(**kwargs):
            fit = find_fit(**kwargs)
            with Session(farm.get_bind()) as other:
                other.execute(text("SET LOCAL lock_timeout = '2s'"))
                other.execute(text("UPDATE jobs SET duration_hours=3 WHERE id=902"))
                other.commit()
            return fit

        monkeypatch.setattr(planner, "_find_best_fit", change_estimate)
        result = planner.run(farm, start_date=START)
        assert result.success and result.scheduled_count == 0 and result.skipped_count == 2
        assert result.waiting_reasons[902] == scheduler.SKIP_MESSAGES["current_state_changed"]
        # The editor still owns 901 while the planner finalizes skipped alerts.
        assert farm.scalar(text("SELECT count(*) FROM alerts WHERE job_id=901")) == 0
    retry = scheduler.Scheduler().run(farm, start_date=START)
    [assignment] = retry.assignments
    assert assignment.job_id == 902 and assignment.end_time - assignment.start_time == timedelta(hours=3)
