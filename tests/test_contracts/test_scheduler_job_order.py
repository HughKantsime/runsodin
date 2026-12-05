"""Queue order and shortest-first share the same rules at each selection point."""
from datetime import datetime, timedelta
from random import Random

import pytest
from sqlalchemy import text

from modules.jobs import not_before
from modules.jobs.completion_summary import next_suggestion
from modules.jobs.models import Job, known_duration_hours
from modules.jobs.scheduler import Scheduler
from modules.jobs.scheduler_job_order import ordered_jobs, set_job_order
from modules.printers.dispatch_loading import _get_next_scheduled_job
from modules.printers.plate_clear import select_plate_clear
from tests.test_contracts.test_attended_hours import _config_client
from tests.test_contracts.test_completion_summary import queue
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_followup_queues import order, queued
from tests.test_contracts.test_education_review_workflow import review_session

NOW = datetime(2026, 12, 5, 12)


@pytest.fixture
def review_db(native_engine):
    with review_session(native_engine) as db:
        yield db


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize("mode, expected", [
    ("queue", [202, 203, 201]),
    ("shortest_first", [203, 201, 202]),
])
def test_same_seed_in_planner_dispatch_and_start_next(review_db, queue, mode, expected, monkeypatch):
    import core.db
    db = review_db
    monkeypatch.setattr(core.db, "engine", db.get_bind())
    monkeypatch.setattr(not_before, "now_utc", lambda: NOW)
    # 201 uses the model estimate (1h). 202 needs three 0.5h prints. 203 has aged out.
    db.execute(text("UPDATE jobs SET created_at=:now, duration_hours=CASE id WHEN 202 THEN 0.5 WHEN 203 THEN 2 END, "
                    "quantity=CASE id WHEN 202 THEN 3 ELSE 1 END, target_type='specific',target_filter='201' "
                    "WHERE printer_id=201"), {"now": NOW})
    db.execute(text("UPDATE jobs SET created_at=:old WHERE id=203"), {"old": NOW - timedelta(hours=49)})
    if mode != "queue":
        set_job_order(db, mode)
    db.commit()

    for jid in expected:
        assert next_suggestion(db, queue, at=NOW)["job_id"] == jid
        db.execute(text("UPDATE jobs SET hold=TRUE WHERE id=:jid"), {"jid": jid})
    db.execute(text("UPDATE jobs SET hold=FALSE WHERE printer_id=201"))
    db.commit()
    result = Scheduler().run(db, start_date=NOW)
    assert [a.job_id for a in result.assignments] == expected, result.errors
    for jid in expected:
        assert _get_next_scheduled_job(201, now=NOW)["id"] == jid
        db.execute(text("UPDATE jobs SET hold=TRUE WHERE id=:jid"), {"jid": jid})
        db.commit()

    # Current PostgreSQL only accepts the legacy waiting status in a text column,
    # as in test_pg_waiting_plate_status. native_engine owns a disposable schema.
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("ALTER TABLE jobs ALTER COLUMN status TYPE TEXT USING status::text"))
    db.execute(text("UPDATE jobs SET status='waiting_plate_clear' WHERE printer_id=201"))
    for jid in expected:
        assert select_plate_clear(db, [201, 204])[0] == {201: jid}
        db.execute(text("UPDATE jobs SET status='pending' WHERE id=:jid"), {"jid": jid})


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_boundary_unknown_and_final_ties(review_db):
    db = review_db
    set_job_order(db, "shortest_first")
    cutoff = NOW - timedelta(hours=48)
    # Input is the existing queue order. Cutoff equality stays in the duration group.
    records = [
        (101, 1, None, NOW, 0, 1), (102, None, 0, NOW, None, 1),
        (103, 3, 1, cutoff, 4, 1), (104, 3, 1, NOW, 1, 2),
        (105, 3, 1, NOW, 2, 1), (106, 3, 1, NOW, 1, None),
        (107, 3, 2, NOW, 0, 1), (108, 3, 2, cutoff - timedelta(microseconds=1), 8, 1),
        (109, 3, None, cutoff - timedelta(days=1), None, 1),
        (110, 3, None, NOW, 2, 1), (111, 4, None, cutoff - timedelta(days=2), 1, 1),
        (112, 3, 1, NOW - timedelta(seconds=1), 2, 1),
    ]
    for jid, priority, position, created, hours, quantity in records:
        db.execute(text("INSERT INTO jobs(id,item_name,priority,queue_position,created_at,duration_hours,quantity) "
                        "VALUES(:id,'Print',:priority,:position,:created,:hours,:quantity)"),
                   dict(id=jid, priority=priority, position=position, created=created, hours=hours, quantity=quantity))
    rows = db.query(Job).filter(Job.id >= 101).order_by(
        Job.effective_priority, Job.queue_position.is_(None), Job.queue_position, Job.created_at, Job.id).all()
    assert [j.id for j in ordered_jobs(db, rows, now=NOW)] == [
        101, 109, 108, 112, 104, 105, 110, 103, 102, 106, 107, 111]


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_education_keeps_manual_positions_and_equal_position_ties(review_db):
    set_job_order(review_db, "shortest_first")
    rows = [Job(id=i, priority=3, printer_id=9, queue_position=pos, duration_hours=hours,
                created_at=NOW, quantity=1)
            for i, pos, hours in [(1, 1, 5), (2, 1, 1), (3, 2, 2), (4, 3, 0.5)]]
    assert [j.id for j in ordered_jobs(review_db, rows, {1, 2, 4}, now=NOW)] == [1, 2, 3, 4]


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_shorter_education_job_cannot_pass_its_manual_head(queued):
    set_job_order(queued, "shortest_first")
    order(queued, [42, 41, 13])
    queued.execute(text("UPDATE jobs SET created_at=:now, quantity=1, duration_hours=CASE id WHEN 42 THEN 8 ELSE 1 END"),
                   {"now": NOW})
    queued.commit()
    assert _get_next_scheduled_job(9, now=NOW)["id"] == 42
    queued.execute(text("UPDATE jobs SET hold=TRUE WHERE id=42"))
    queued.commit()
    assert _get_next_scheduled_job(9, now=NOW) is None


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_old_education_tail_cannot_promote_its_new_head(queued, queue):
    db = queued
    order(db, [42, 41, 13])
    db.execute(text("UPDATE jobs SET printer_id=9, status='scheduled', hold=FALSE, priority=3, "
                    "created_at=:now, duration_hours=CASE id WHEN 42 THEN 8 ELSE 1 END, quantity=1"),
               {"now": NOW})
    db.execute(text("UPDATE jobs SET queue_position=CASE id WHEN 201 THEN 0 WHEN 202 THEN 1 "
                    "WHEN 42 THEN 2 WHEN 41 THEN 3 WHEN 13 THEN 4 ELSE 5 END"))
    db.execute(text("UPDATE jobs SET created_at=:old WHERE id=41"), {"old": NOW - timedelta(hours=72)})
    db.execute(text("UPDATE jobs SET created_at=:old WHERE id=203"), {"old": NOW - timedelta(hours=49)})
    db.commit()
    assert _get_next_scheduled_job(9, now=NOW)["id"] == 201
    set_job_order(db, "shortest_first")
    db.commit()
    assert _get_next_scheduled_job(9, now=NOW)["id"] == 203


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_plate_clear_keeps_manual_education_head_in_batch(queued, queue, monkeypatch):
    db = queued
    monkeypatch.setattr(not_before, "now_utc", lambda: NOW)
    db.execute(text("UPDATE jobs SET status='waiting_plate_clear', priority=3, quantity=1, created_at=:now, "
                    "queue_position=id, duration_hours=CASE id WHEN 13 THEN 8 WHEN 201 THEN 10 "
                    "WHEN 203 THEN 0.5 ELSE 1 END"),
               {"now": NOW})
    # The other printer's long generic job occupies a slot before the Education head.
    db.execute(text("UPDATE jobs SET queue_position=0 WHERE id=201"))
    db.execute(text("UPDATE jobs SET printer_id=9 WHERE id=203"))
    db.execute(text("UPDATE jobs SET status='pending' WHERE id=41"))
    db.execute(text("UPDATE jobs SET priority=4 WHERE id=13"))
    # Legacy plate-clear orders by priority before manual position.
    assert select_plate_clear(db, [9])[0] == {9: 42}
    set_job_order(db, "shortest_first")
    assert select_plate_clear(db, [9])[0] == {9: 13}
    assert select_plate_clear(db, [9, 201])[0] == {9: 13, 201: 202}


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
@pytest.mark.parametrize("seed", [39, 48, 72])
def test_seeded_education_slots_in_all_four_selectors(queued, queue, monkeypatch, seed):
    from modules.jobs import scheduler_job_order, services

    db = queued
    rng = Random(seed)
    education_ids = {13, 41, 42}
    queue_ids = [13, 41, 42, 201, 202, 203]
    rng.shuffle(queue_ids)
    hours = {jid: rng.randint(1, 8) for jid in queue_ids}
    for position, jid in enumerate(queue_ids):
        db.execute(text("UPDATE jobs SET printer_id=201, hold=FALSE, priority=3, queue_position=:pos, "
                        "quantity=1, duration_hours=:hours, created_at=:now WHERE id=:jid"),
                   {"jid": jid, "pos": position, "hours": hours[jid], "now": NOW})
    monkeypatch.setattr(not_before, "now_utc", lambda: NOW)
    # Dispatch, Start next and plate-clear expose only the winner. Capture each actual
    # candidate list before downstream eligibility checks or scheduling change the queue.
    seen = []

    def capture(*args, **kwargs):
        rows = ordered_jobs(*args, **kwargs)
        seen.append([row.id for row in rows])
        return rows

    monkeypatch.setattr(scheduler_job_order, "ordered_jobs", capture)
    monkeypatch.setattr(services, "ordered_jobs", capture)
    for mode in ("queue", "shortest_first"):
        set_job_order(db, mode)
        generic = iter(sorted((jid for jid in queue_ids if jid not in education_ids), key=hours.get))
        expected = queue_ids if mode == "queue" else [
            jid if jid in education_ids else next(generic) for jid in queue_ids]
        for status, select in [
            ("scheduled", lambda: _get_next_scheduled_job(201, now=NOW)),
            ("waiting_plate_clear", lambda: select_plate_clear(db, [201])),
            ("pending", lambda: next_suggestion(db, queue, at=NOW)),
            ("pending", lambda: Scheduler().run(db, start_date=NOW)),
        ]:
            db.execute(text("UPDATE jobs SET status=:status, printer_id=201"), {"status": status})
            db.commit()
            seen.clear()
            select()
            assert seen == [expected], (seed, mode, status)


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_aging_starts_at_later_of_creation_and_not_before(review_db):
    set_job_order(review_db, "shortest_first")
    # Oldest first among aged jobs, then shortest first at and inside the cutoff.
    timestamps = [(100, 50), (90, 48), (70, None), (51, 80), (2, 90), (1, None)]
    jobs = [Job(id=i, priority=3, quantity=1, duration_hours=10-i,
                created_at=NOW-timedelta(hours=age),
                not_before=NOW-timedelta(hours=start) if start is not None else None)
            for i, (age, start) in enumerate(timestamps)]
    assert [j.id for j in ordered_jobs(review_db, jobs, now=NOW)] == [2, 3, 0, 5, 4, 1]


def test_duration_uses_real_estimates_without_changing_slot_length():
    assert known_duration_hours(0, 0.5, 3) == 1.5
    assert known_duration_hours(1, 4, 2) == 2
    assert known_duration_hours(1, 4, 0) is None
    job = Job(duration_hours=0, quantity=3)
    assert job.known_duration is None and job.effective_duration == 1.0


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_config_default_permissions_validation_and_partial_updates(review_db):
    def client(role, group):
        return _config_client(review_db, {"id": 3, "role": role, "group_id": group, "is_active": True})
    admin = client("admin", None)
    viewer = client("viewer", 1)
    key = "scheduler_job_order"
    assert viewer.get("/api/config").json()[key] == "queue"
    for actor in (viewer, client("admin", 1)):
        assert actor.put("/api/config", json={key: "shortest_first"}).status_code == 403
    for invalid in ("shortest", None, 1, True):
        assert admin.put("/api/config", json={key: invalid}).status_code == 422
    for mode in ("shortest_first", "queue"):
        assert admin.put("/api/config", json={key: mode}).status_code == 200
        assert admin.put("/api/config", json={"farm_timezone": "UTC"}).status_code == 200
        assert viewer.get("/api/config").json()[key] == mode
