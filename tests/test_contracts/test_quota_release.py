"""Job count follows queue admission, physical starts and the farm's calendar."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from core import quota
from core.errors import OdinError
from core.farm_time import set_farm_timezone
from modules.jobs.state_machine import transition_job
from tests.test_contracts.test_job_approval_notification_behavior import approval_client, review_db, signed_license
from tests.test_contracts.test_education_classes import attach, setup
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine


def units(db, owner=1):
    return db.execute(text("SELECT jobs_used FROM quota_usage WHERE user_id=:u"), {"u": owner}).scalar_one()


@pytest.fixture
def queue(approval_client):
    from modules.jobs.routes import jobs_agent
    client, actor = approval_client
    client.app.include_router(jobs_agent.router, prefix="/api/v1")
    actor.update(role="admin", quota_jobs=5)
    return client, actor


@pytest.mark.parametrize("action", ["cancel", "reject", "delete", "bulk-cancel", "bulk-delete"])
def test_queue_exit_returns_only_its_own_unit(queue, review_db, action):
    client, actor = queue
    actor["role"] = "viewer" if action == "reject" else "admin"
    ids = []
    for _ in range(2):
        response = client.post("/api/v1/jobs", json={"item_name": "Bracket"})
        assert response.status_code == 201, response.text
        ids.append(response.json()["id"])
    actor["role"] = "admin"
    assert units(review_db) == 2
    jid = ids[0]
    if action.startswith("bulk-"):
        response = client.post("/api/v1/jobs/bulk-update", json={"action": action[5:], "job_ids": [jid]})
        assert response.json()["affected"] == 1
    elif action == "delete":
        assert client.delete(f"/api/v1/jobs/{jid}").status_code == 204
    else:
        response = client.post(f"/api/v1/jobs/{jid}/{action}", json={"reason": "Revise the print"})
        assert response.status_code == 200, response.text
    quota.release_job_quota(review_db, jid)
    assert units(review_db) == 1


def test_batch_cancel_two_of_three(queue, review_db):
    client, _ = queue
    review_db.execute(text("INSERT INTO printers(id,name,is_active,org_id) "
                           "VALUES (21,'P1',TRUE,1),(22,'P2',TRUE,1),(23,'P3',TRUE,1)"))
    review_db.commit()
    response = client.post("/api/v1/jobs/batch", json={"item_name": "Cover", "printer_ids": [21, 22, 23]})
    assert response.status_code == 200, response.text
    first_two = [job["id"] for job in response.json()[:2]]
    assert units(review_db) == 3
    for expected in (2, 0):
        response = client.post("/api/v1/jobs/bulk-update", json={"action": "cancel", "job_ids": first_two})
        assert response.json()["affected"] == expected
        assert units(review_db) == 1


def admitted(db, status="pending", actor=None):
    actor = actor or {"id": 1, "quota_jobs": 1}
    jid = db.scalar(text("INSERT INTO jobs(item_name,status,submitted_by) "
                         "VALUES ('Test part',:status,1) RETURNING id"), {"status": status})
    quota.remember_job_charge(db, quota.charge_job_quota(db, actor), [jid])
    return jid


@pytest.mark.parametrize("outcome", ["cancelled", "failed", "completed"])
def test_started_job_stays_charged_through_reset_and_delete(review_db, outcome):
    from modules.jobs.services import deleting_job_links
    db = review_db
    jid = admitted(db)
    assert transition_job(db, jid, "printing", "operator")
    assert transition_job(db, jid, outcome, "monitor")
    assert transition_job(db, jid, "pending", "operator")
    with deleting_job_links(db, [jid]):
        db.execute(text("DELETE FROM jobs WHERE id=:id"), {"id": jid})
    assert units(db) == 1


def test_observed_attempt_protects_scheduled_job(review_db):
    db = review_db
    jid = admitted(db, "scheduled")
    db.execute(text("INSERT INTO print_jobs(printer_id,filename,started_at,status,scheduled_job_id) "
                    "VALUES (9,'part.3mf',CURRENT_TIMESTAMP,'running',:id)"), {"id": jid})
    assert transition_job(db, jid, "cancelled", "operator")
    assert units(db) == 1


def test_accepted_dispatch_stays_charged_before_first_observation(review_db):
    db = review_db
    jid = admitted(db, "scheduled")
    db.execute(text("INSERT INTO printer_dispatch_claims(printer_id,job_id,physical_key,configuration_key,"
                    "payload_sha256,token,state) VALUES (9,:id,:hash,:hash,:hash,:token,'accepted')"),
               {"id": jid, "hash": "a" * 64, "token": "b" * 32})
    assert transition_job(db, jid, "cancelled", "operator")
    assert units(db) == 1
    db.execute(text("DELETE FROM printer_dispatch_claims WHERE job_id=:id"), {"id": jid})
    quota.release_job_quota(db, jid)
    assert units(db) == 1


def test_floor_and_unlimited_release(review_db):
    db = review_db
    unlimited = admitted(db, actor={"id": 1})
    quota.release_job_quota(db, unlimited)
    assert db.scalar(text("SELECT count(*) FROM quota_usage")) == 0
    limited = admitted(db)
    quota.release_job_quota(db, unlimited)
    assert units(db) == 1
    db.execute(text("UPDATE quota_usage SET jobs_used=0"))
    quota.release_job_quota(db, limited)
    assert units(db) == 0


@pytest.mark.parametrize("period,before,after", [
    ("daily", "2026-06-30", "2026-07-01"),
    ("weekly", "2026-W26", "2026-W27"),
    ("monthly", "2026-06", "2026-07"),
    ("semester", "2026-S1", "2026-S2"),
])
def test_local_boundary(review_db, period, before, after):
    set_farm_timezone(review_db, "America/New_York")
    review_db.flush()
    day = 29 if period == "weekly" else 1
    month = 6 if period == "weekly" else 7
    run = quota.sqlalchemy_runner(review_db)
    assert quota._farm_period_key(run, period, now=datetime(2026, month, day, 3, 59)) == before
    assert quota._farm_period_key(run, period, now=datetime(2026, month, day, 4, tzinfo=timezone.utc)) == after


def test_release_uses_original_period_after_clock_and_settings_change(review_db, monkeypatch):
    class Clock(datetime):
        instant = datetime(2026, 7, 1, 3, 59, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.instant

    db = review_db
    monkeypatch.setattr(quota, "datetime", Clock)
    set_farm_timezone(db, "America/New_York")
    db.flush()
    actor = {"id": 1, "quota_jobs": 3, "quota_period": "daily"}
    first = admitted(db, actor=actor)
    Clock.instant = datetime(2026, 7, 1, 4, tzinfo=timezone.utc)
    set_farm_timezone(db, "UTC")
    db.flush()
    admitted(db, actor={"id": 1, "quota_jobs": 1, "quota_period": "weekly"})
    assert transition_job(db, first, "cancelled", "operator")
    assert dict(db.execute(text("SELECT period_key,jobs_used FROM quota_usage")).all()) == {
        "2026-06-30": 0, "2026-W27": 1,
    }


def test_invalid_update_and_legacy_monthly_read(queue, review_db):
    from modules.organizations.routes_sessions import router
    client, actor = queue
    client.app.include_router(router, prefix="/api/v1")
    response = client.put("/api/v1/admin/quotas/1", json={"quota_period": "fortnightly"})
    assert response.status_code == 422
    review_db.execute(text("UPDATE users SET quota_period='fortnightly' WHERE id=1"))
    review_db.commit()
    actor["quota_period"] = review_db.scalar(text("SELECT quota_period FROM users WHERE id=1"))
    usage = client.get("/api/v1/quotas").json()
    assert usage["period_key"] == quota._farm_period_key(quota.sqlalchemy_runner(review_db), "monthly")


@pytest.mark.parametrize("exit_state,reopen,actor", [
    ("cancelled", "pending", "operator"), ("rejected", "submitted", "approval"),
])
def test_reopening_competes_for_a_new_slot(review_db, exit_state, reopen, actor):
    db = review_db
    db.execute(text("UPDATE users SET quota_jobs=1 WHERE id=1"))
    jid = admitted(db, "submitted")
    assert transition_job(db, jid, exit_state, actor)
    other = admitted(db)
    db.commit()
    with pytest.raises(OdinError) as refusal:
        transition_job(db, jid, reopen, actor)
    assert refusal.value.status == 429
    db.rollback()
    assert db.scalar(text("SELECT status FROM jobs WHERE id=:id"), {"id": jid}) == exit_state
    assert transition_job(db, other, "cancelled", "operator")
    assert transition_job(db, jid, reopen, actor)
    assert units(db) == 1
    assert transition_job(db, jid, exit_state, actor)
    assert units(db) == 0


def test_org_deletion_refunds_only_waiting_jobs_and_rolls_back(review_db):
    from modules.jobs.services import delete_org_jobs
    db = review_db
    actor = {"id": 1, "quota_jobs": 2}
    queued, started = [admitted(db, actor=actor) for _ in range(2)]
    db.execute(text("UPDATE jobs SET charged_to_org_id=2 WHERE id IN (:queued,:started)"),
               {"queued": queued, "started": started})
    assert transition_job(db, started, "printing", "operator")
    db.commit()
    assert delete_org_jobs(db, 2) == 2
    assert units(db) == 1
    db.rollback()
    assert units(db) == 2
    assert delete_org_jobs(db, 2) == 2
    assert units(db) == 1


def test_all_job_deletions_use_the_refund_boundary():
    import ast
    from tests.test_contracts import job_census
    root = Path(__file__).resolve().parents[2]
    _, deletes, _ = job_census.scan()
    assert deletes
    for site in deletes:
        tree = ast.parse((root / site.path).read_text())
        function = next(node for node in ast.walk(tree) if getattr(node, "name", None) == site.site)
        guarded = [n for n in ast.walk(function) if isinstance(n, ast.With) and any(
            isinstance(item.context_expr, ast.Call) and ast.unparse(item.context_expr.func) == "deleting_job_links"
            for item in n.items)]
        lines = [site.line]
        if site.site == "run_retention_cleanup":
            # Retention builds the DELETE before the guard, then executes the bound statement inside it.
            assignment = next(n for n in ast.walk(function) if isinstance(n, ast.Assign) and n.lineno == site.line)
            variable = assignment.targets[0].id
            lines = [n.lineno for n in ast.walk(function)
                     if isinstance(n, ast.Name) and n.id == variable and isinstance(n.ctx, ast.Load)]
        assert lines and all(any(g.lineno <= line <= g.end_lineno for g in guarded) for line in lines), site


def test_census_of_queue_cancellation_and_rejection_transitions():
    from modules.jobs.state_machine import TRANSITIONS
    queued = {"pending", "scheduled", "submitted"}
    exits = {(actor, target) for actor, rules in TRANSITIONS.items() for target, sources in rules.items()
             if target in ("cancelled", "rejected") and sources & queued}
    # Monitor cancellation reports a physical print. The other three refund eligible admissions.
    assert exits == {("operator", "cancelled"), ("monitor", "cancelled"),
                     ("approval", "rejected"), ("education", "rejected")}


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)],
                         indirect=True)
def test_concurrent_cancel_and_create_one_slot(native_engine):
    from tests.test_contracts.test_education_review_workflow import review_session
    with review_session(native_engine) as db:
        original = admitted(db)
        db.commit()
    gate = Barrier(2)

    def cancel():
        with Session(native_engine) as db:
            gate.wait()
            assert transition_job(db, original, "cancelled", "operator")
            db.commit()

    def create():
        with Session(native_engine) as db:
            gate.wait()
            try:
                admitted(db)
                db.commit()
                return True
            except OdinError as exc:
                assert exc.status == 429
                return False

    with ThreadPoolExecutor(2) as pool:
        cancelled = pool.submit(cancel)
        accepted = pool.submit(create).result()
        cancelled.result()
    with Session(native_engine) as db:
        assert units(db) == int(accepted)
        if not accepted:
            admitted(db)
        assert units(db) == 1
