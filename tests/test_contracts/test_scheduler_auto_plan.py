"""The automatic planner uses the same guarded scheduling transaction as Run Scheduler."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from time import perf_counter
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core import deploy_freeze
from core.attended_hours import set_attended_hours
from core.base import AlertType
from modules.jobs import not_before, scheduler
from modules.notifications.models import AlertPreference
from tests.test_contracts.test_attended_hours import _config_client
from tests.test_contracts.test_scheduler_job_order import native_engine, pg_engine, review_db


def client(db, role="admin", group=None):
    return _config_client(db, {"id": 3, "role": role, "group_id": group, "is_active": True})


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_setting_and_downgrade(review_db, tier_license):
    admin = client(review_db)
    key = "scheduler_auto_plan"
    tier_license(None)
    assert admin.get("/api/config").json()[key] is False
    denied = admin.put("/api/config", json={key: True})
    assert denied.status_code == 403 and denied.headers["X-ODIN-License-Feature"] == "auto_planning"
    assert admin.put("/api/config", json={key: "false"}).status_code == 422
    for tier in ("pro", "enterprise", "education"):
        assert "auto_planning" in tier_license(tier).effective_features()
        for actor in (client(review_db, "viewer"), client(review_db, "admin", 1)):
            assert actor.put("/api/config", json={key: True}).status_code == 403
        assert admin.put("/api/config", json={key: True}).status_code == 200
    tier_license(None)
    assert admin.put("/api/config", json={key: True, "auto_start_gap_seconds": 20}).status_code == 200
    assert admin.get("/api/config").json()[key] is True
    assert key in str(review_db.execute(text(
        "SELECT details FROM audit_logs WHERE action='config.updated' ORDER BY id DESC LIMIT 1")).scalar_one())
    assert admin.put("/api/config", json={key: False}).status_code == 200
    assert admin.get("/api/config").json()[key] is False


def add_jobs(db, first=901, count=1):
    db.execute(text("INSERT INTO jobs(id,item_name,status,charged_to_org_id,quantity,duration_hours,hold) "
                    "VALUES(:id,'Part','pending',1,1,1,FALSE)"), [{"id": i} for i in range(first, first+count)])
    db.commit()


@pytest.fixture
def farm(review_db, pro_license, monkeypatch):
    from modules.jobs import auto_plan
    from modules.notifications import alert_dispatcher
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: True)
    monkeypatch.setattr(deploy_freeze, "active", lambda: None)
    monkeypatch.setattr(auto_plan, "planner", auto_plan.Planner())
    assert client(review_db).put("/api/config", json={"scheduler_auto_plan": True}).status_code == 200
    add_jobs(review_db)
    return auto_plan.planner, review_db


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_gates_and_eligible_only(farm, monkeypatch, tier_license):
    planner, db = farm
    run = Mock(wraps=scheduler.run_scheduler)
    monkeypatch.setattr(scheduler, "run_scheduler", run)
    admin = client(db)
    admin.put("/api/config", json={"scheduler_auto_plan": False})
    planner.tick(db)
    admin.put("/api/config", json={"scheduler_auto_plan": True})
    tier_license(None)
    planner.tick(db)
    tier_license("pro")
    with monkeypatch.context() as patch:
        patch.setattr(deploy_freeze, "active", lambda: {})
        planner.tick(db)
    add_jobs(db, 902)
    now = not_before.now_utc()
    db.execute(text("UPDATE jobs SET hold=TRUE WHERE id=901"))
    db.execute(text("UPDATE jobs SET not_before=:later WHERE id=902"), {"later": now + timedelta(minutes=1)})
    db.commit()
    planner.tick(db, now)
    run.assert_not_called()
    assert admin.get("/api/config").json()["scheduler_auto_plan_last_check"]
    add_jobs(db, 903)
    planner.tick(db, now)
    assert run.call_count == 1
    assert db.execute(text("SELECT id,status FROM jobs ORDER BY id")).all() == [
        (13, "submitted"), (901, "pending"), (902, "pending"), (903, "scheduled")]
    assert "automatic" in db.execute(text("SELECT notes FROM scheduler_runs")).scalar_one().lower()
    planner.tick(db, now + timedelta(minutes=1))
    assert run.call_count == 2
    assert db.execute(text("SELECT status FROM jobs WHERE id=902")).scalar_one() == "scheduled"


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_offline_limit_change_replans_without_waiting_for_retry(farm):
    planner, db = farm
    now = not_before.now_utc()
    db.execute(text("UPDATE printers SET last_seen=:seen"), {"seen": now - timedelta(hours=73)})
    db.commit()
    admin = client(db)
    assert admin.put("/api/config", json={"scheduler_skip_offline_hours": 72}).status_code == 200
    planner.tick(db, now)
    previous = planner.previous
    status = text("SELECT status FROM jobs WHERE id=901")
    assert db.execute(status).scalar_one() == "pending"
    assert admin.put("/api/config", json={"scheduler_skip_offline_hours": 96}).status_code == 200
    planner.tick(db, now + timedelta(minutes=1))
    assert planner.previous != previous
    assert db.execute(status).scalar_one() == "scheduled"


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize("kind,auto_on", [("tasmota", False), (None, True)], ids=["plug_auto_on", "plug_type"])
def test_plug_change_replans_before_retry(farm, kind, auto_on):
    from modules.jobs.auto_plan import fingerprint
    planner, db = farm
    now = not_before.now_utc()
    db.execute(text("UPDATE printers SET last_seen=:seen"), {"seen": now - timedelta(hours=100)})
    db.execute(text("UPDATE printers SET plug_type=:kind, plug_auto_on=:enabled WHERE id=9"),
               {"kind": kind, "enabled": auto_on})
    db.commit()
    assert client(db).put("/api/config", json={"scheduler_skip_offline_hours": 72}).status_code == 200
    planner.tick(db, now)
    assert db.execute(text("SELECT status FROM jobs WHERE id=901")).scalar_one() == "pending"
    before = fingerprint(db, now)
    assert before is not None and before == planner.previous

    db.execute(text("UPDATE printers SET plug_type='tasmota', plug_auto_on=TRUE WHERE id=9"))
    db.commit()
    assert fingerprint(db, now) != before
    planner.tick(db, now + timedelta(minutes=1))
    assert db.execute(text("SELECT status,printer_id FROM jobs WHERE id=901")).one() == ("scheduled", 9)


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_changed_inputs_and_fallback(farm, monkeypatch):
    planner, db = farm
    run = Mock(wraps=scheduler.run_scheduler)
    monkeypatch.setattr(scheduler, "run_scheduler", run)
    now = not_before.now_utc()
    db.execute(text("UPDATE jobs SET quantity=NULL WHERE id=901"))
    db.execute(text("UPDATE printers SET gcode_state='RUNNING' WHERE id=9"))
    db.execute(text("INSERT INTO jobs(id,item_name,status,hold,quantity,not_before) "
                    "VALUES(902,'Part','pending',FALSE,NULL,:due)"), {"due": now + timedelta(minutes=13)})
    db.commit()
    for minute in range(10):
        planner.tick(db, now + timedelta(minutes=minute))
    assert run.call_count == 1
    for minute, change in enumerate([
        "UPDATE printers SET gcode_state='IDLE' WHERE id=9",
        "UPDATE filament_slots SET spoolman_spool_id=41 WHERE printer_id=9",
        "UPDATE jobs SET priority=1 WHERE id=901",
        None,  # Job 902 becomes due without any new database writes.
    ], 10):
        if change:
            db.execute(text(change))
            db.commit()
        planner.tick(db, now + timedelta(minutes=minute))
        assert run.call_count == minute - 8
    set_attended_hours(db, {"enabled": True}, now=now)
    db.commit()
    for minute in range(14, 29):
        planner.tick(db, now + timedelta(minutes=minute))
    assert run.call_count == 6
    planner.tick(db, now + timedelta(minutes=29))
    assert run.call_count == 7
    assert db.execute(text("SELECT count(*) FROM scheduler_runs")).scalar_one() == 0


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_reported_nozzle_change_replans_before_the_retry_interval(farm):
    from modules.jobs.auto_plan import fingerprint
    planner, db = farm
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES(901,'Bracket',1)"))
    db.execute(text("INSERT INTO print_files(filename,model_id,org_id,printer_model,nozzle_diameter) "
                    "VALUES('bracket.3mf',901,1,'P1S',0.4)"))
    db.execute(text("UPDATE jobs SET model_id=901 WHERE id=901"))
    db.execute(text("UPDATE printers SET is_active=FALSE WHERE id<>9"))
    now = not_before.now_utc()

    def report(size):
        db.execute(text("UPDATE printers SET installed_nozzles=:rows WHERE id=9"),
                   {"rows": json.dumps([{"side": "single", "diameter": size}])})
        db.commit()

    report(0.6)
    planner.tick(db, now)
    assert db.execute(text("SELECT status FROM jobs WHERE id=901")).scalar_one() == "pending"
    before = fingerprint(db, now)
    assert before is not None and before == planner.previous
    report(0.4)
    assert fingerprint(db, now) != before
    planner.tick(db, now + timedelta(minutes=1))
    assert db.execute(text("SELECT status,printer_id FROM jobs WHERE id=901")).one() == ("scheduled", 9)


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_booking_reservation_and_tray_inputs(farm, monkeypatch):
    planner, db = farm
    run = Mock()
    monkeypatch.setattr(scheduler, "run_scheduler", run)
    now = not_before.now_utc()
    planner.tick(db, now)
    for index, statement in enumerate([
        "INSERT INTO printer_reservations(printer_id,starts_at,ends_at,note,created_at) "
        "VALUES(9,:start,:end,'',:start)",
        "UPDATE printer_reservations SET cancelled_at=:start",
        "INSERT INTO jobs(id,item_name,status,printer_id,scheduled_start,scheduled_end) "
        "VALUES(903,'Booked','scheduled',9,:start,:end)",
        "UPDATE jobs SET status='printing' WHERE id=903",
        "UPDATE jobs SET status='completed' WHERE id=903",
        """UPDATE filament_slots SET tray_observation='{"observed":{"tag":"new"},"remaining": 90}'""",
    ], 2):
        db.execute(text(statement), {"start": now, "end": now + timedelta(hours=1)})
        db.commit()
        planner.tick(db, now)
        planner.tick(db, now)
        assert run.call_count == index
    db.execute(text("""UPDATE filament_slots SET tray_observation='{"observed":{"tag":"new"},"remaining": 89}'"""))
    db.commit()
    planner.tick(db, now)
    assert run.call_count == 7


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_skip_history_read_unread_changed_and_replanned(farm):
    planner, db = farm
    db.add(AlertPreference(user_id=3, alert_type=AlertType.QUEUE_SKIPPED, in_app=True, email=False, browser_push=False))
    db.execute(text("UPDATE jobs SET quantity=NULL,charged_to_user_id=3 WHERE id=901"))
    db.commit()
    now = not_before.now_utc()

    def alerts():
        return db.execute(text("SELECT count(*) FROM alerts WHERE job_id=901 AND alert_type='queue_skipped'")).scalar_one()

    for minute in range(100):
        planner.tick(db, now + timedelta(minutes=minute))
        assert alerts() == 1
        if minute == 16:
            db.execute(text("UPDATE alerts SET is_read=TRUE"))
            db.commit()
    scheduler.run_scheduler(db)  # The manual path still repeats a read alert.
    assert alerts() == 2
    for active, count in [(False, 3), (True, 4)]:
        db.execute(text("UPDATE printers SET is_active=:active"), {"active": active})
        db.commit()
        planner.tick(db, now + timedelta(minutes=100 + int(active)))
        assert alerts() == count
    db.execute(text("UPDATE jobs SET quantity=1 WHERE id=901"))
    db.commit()
    planner.tick(db, now + timedelta(minutes=102))
    assert db.execute(text("SELECT status FROM jobs WHERE id=901")).scalar_one() == "scheduled"
    db.execute(text("UPDATE jobs SET scheduled_start=:old,quantity=NULL WHERE id=901"), {"old": now - timedelta(days=1)})
    add_jobs(db, 902)
    db.execute(text("UPDATE jobs SET quantity=NULL WHERE id=902"))
    db.commit()
    planner.tick(db, now + timedelta(minutes=103))
    assert alerts() == 5
    assert db.execute(text("SELECT scheduled_count FROM scheduler_runs ORDER BY id")).scalars().all() == [0, 1, 0]


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_skip_without_in_app_history_is_staged_once(farm, monkeypatch):
    from modules.notifications import alert_dispatcher
    planner, db = farm
    db.add(AlertPreference(user_id=3, alert_type=AlertType.QUEUE_SKIPPED, in_app=False, email=True, browser_push=False))
    db.execute(text("UPDATE jobs SET quantity=NULL,charged_to_user_id=3 WHERE id=901"))
    db.commit()
    staged = []
    monkeypatch.setattr(alert_dispatcher, "deliver_staged_alert", lambda db, plan: staged.append(plan) if plan else None)
    now = not_before.now_utc()
    for minute in (0, 15, 30, 1500):
        planner.tick(db, now + timedelta(minutes=minute))
    assert len(staged) == 1
    # Holding the job while another one is planned is not a new reason.
    for hold, minute in ((True, 1501), (False, 1502)):
        db.execute(text("UPDATE jobs SET hold=:hold WHERE id=901"), {"hold": hold})
        add_jobs(db, 400 + minute)
        planner.tick(db, now + timedelta(minutes=minute))
    assert len(staged) == 1


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_an_old_in_app_alert_does_not_hide_a_returning_reason(farm, monkeypatch):
    """The owner turns in-app alerts off; the reason changes by email only, then comes back."""
    from modules.notifications import alert_dispatcher
    planner, db = farm
    db.add(AlertPreference(user_id=3, alert_type=AlertType.QUEUE_SKIPPED, in_app=True, email=True, browser_push=False))
    db.execute(text("UPDATE jobs SET quantity=NULL,charged_to_user_id=3 WHERE id=901"))
    db.commit()
    staged = []
    monkeypatch.setattr(alert_dispatcher, "deliver_staged_alert", lambda db, plan: staged.append(plan) if plan else None)
    now = not_before.now_utc()
    planner.tick(db, now)
    db.execute(text("UPDATE alert_preferences SET in_app=FALSE"))
    for minute, active in enumerate((False, True, True), 1):
        db.execute(text("UPDATE printers SET is_active=:active"), {"active": active})
        db.commit()
        planner.tick(db, now + timedelta(minutes=20 * minute))
    assert len(staged) == 3


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_a_waiting_manual_run_holds_no_transaction(farm):
    _, db = farm
    db.execute(text("UPDATE jobs SET item_name='Edited' WHERE id=901"))
    scheduler._run_lock.acquire()
    with ThreadPoolExecutor(1) as pool, Session(db.get_bind()) as other:
        waiting = pool.submit(scheduler.run_scheduler, db)
        try:
            for _ in range(100):
                seen = other.execute(text("SELECT item_name FROM jobs WHERE id=901")).scalar_one()
                other.rollback()
                if seen == "Edited":
                    break
                Event().wait(.02)
        finally:
            scheduler._run_lock.release()  # Always let the pool finish.
        assert waiting.result(timeout=10).scheduled_count == 1
        assert seen == "Edited", "The waiting run still holds its transaction"


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_loop_recovers_and_logs_type_only(farm, monkeypatch, caplog):
    from core import db as database
    from modules.jobs import auto_plan
    planner, db = farm
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(db.get_bind()))
    original = scheduler.run_scheduler
    calls = []

    def fail_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("private marker")
        return original(*args, **kwargs)

    waits = []

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(scheduler, "run_scheduler", fail_once)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(asyncio.wait_for(auto_plan.run(), timeout=5))
    assert waits == [60, 60]
    assert "RuntimeError" in caplog.text and "private marker" not in caplog.text
    assert db.execute(text("SELECT status FROM jobs WHERE id=901")).scalar_one() == "scheduled"


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize("manual_first", [True, False])
def test_concurrent_runs_make_one_booking(farm, monkeypatch, manual_first):
    planner, db = farm
    entered, resume, second = Event(), Event(), Event()
    original = scheduler.Scheduler.run
    engine = db.get_bind()

    def pause(self, session, *args, **kwargs):
        entered.set()
        assert resume.wait(5)
        return original(self, session, *args, **kwargs)

    def run(manual):
        with Session(engine) as session:
            if manual != manual_first:
                second.set()
            if manual:
                return scheduler.run_scheduler(session)
            return planner.tick(session)

    monkeypatch.setattr(scheduler.Scheduler, "run", pause)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(run, manual_first)
        try:
            assert entered.wait(5)
            other = pool.submit(run, not manual_first)
            assert second.wait(5)
            if manual_first:
                # The tick returns before we let the manual run commit.
                assert other.result(timeout=2) is None
                assert planner.last_attempt is None
        finally:
            resume.set()
        manual = first.result() if manual_first else other.result()
        assert manual.scheduled_count == int(manual_first)
        first.result()
    counts = db.execute(text("SELECT scheduled_count FROM scheduler_runs ORDER BY id")).scalars().all()
    assert counts == ([1] if manual_first else [1, 0])
    assert db.execute(text("SELECT status FROM jobs WHERE id=901")).scalar_one() == "scheduled"


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_unchanged_tick_cost(farm, monkeypatch):
    planner, db = farm
    run = Mock()
    monkeypatch.setattr(scheduler, "run_scheduler", run)
    calls = []

    def record(*args):
        calls.append(1)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        def cost():
            planner.tick(db)
            calls.clear()
            start = perf_counter()
            planner.tick(db)
            elapsed = perf_counter() - start
            print("Unchanged tick", elapsed, "seconds,", len(calls), "queries")
            assert elapsed < .1
            return len(calls)
        small = cost()
        db.execute(text("INSERT INTO printers(id,name,api_type,is_active) VALUES(:id,:name,'moonraker',TRUE)"),
                   [{"id": i, "name": str(i)} for i in range(101, 139)])
        add_jobs(db, 902, 499)
        assert cost() == small
        assert run.call_count == 2
    finally:
        event.remove(engine, "before_cursor_execute", record)
