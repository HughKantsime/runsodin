"""Finish when someone is there, including the legacy plan captured on 30ca768d."""
from dataclasses import asdict
from datetime import datetime, timedelta
import hashlib
import json
from random import Random
from time import perf_counter

import pytest
from sqlalchemy import text

from core.attended_hours import DAYS, set_attended_hours
from core.farm_time import set_farm_timezone
from modules.jobs import not_before
from modules.jobs.models import Job
from modules.jobs.scheduler import SKIP_MESSAGES, Scheduler, SchedulerConfig
from modules.jobs.scheduler_job_order import get_job_order, ordered_jobs, set_job_order
from tests.test_contracts.test_attended_hours import _config_client
from tests.test_contracts.test_education_followup_queues import queued
from tests.test_contracts.test_scheduler_job_order import native_engine, pg_engine, queue, review_db

NOW = datetime(2026, 12, 5, 21)
HOURS = {"enabled": True, "weekly": {day: [["05:00", "22:00"]] for day in DAYS}}
DATABASES = ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)]


@pytest.fixture
def planner(review_db, queue, tier_license, monkeypatch):
    tier_license("pro")
    monkeypatch.setenv("AUTO_DISPATCH", "false")
    monkeypatch.setattr(not_before, "now_utc", lambda: NOW)
    db = review_db
    db.execute(text("UPDATE printers SET is_active=FALSE WHERE id<>201"))
    db.execute(text("UPDATE jobs SET created_at=:now, colors_required=NULL, "
                    "duration_hours=CASE id WHEN 202 THEN 2 WHEN 203 THEN 9 ELSE 1 END "
                    "WHERE printer_id=201"), {"now": NOW})
    db.commit()
    return Scheduler(SchedulerConfig(attended_hours=HOURS))


@pytest.mark.parametrize("native_engine", DATABASES, indirect=True)
@pytest.mark.parametrize("mode,first,digest", [
    ("queue", 202, "6b0072fe8aac1cd47db9aac1dd0c5ec80662a39fa8a21c7a11c5d6b84c0136b1"),
    ("shortest_first", 201, "30da531c6926fafb4b8ade79bc3cdf26aa40ab11b904ac95a68a48927b13a1fd"),
    ("attended_finish", 203, None),
])
def test_plan(review_db, planner, mode, first, digest):
    set_job_order(review_db, mode)
    result = planner.run(review_db, NOW)
    assert result.scheduled_count == 3, result.errors
    assert result.assignments[0].start_time == NOW
    assert result.assignments[0].job_id == first
    if digest is not None:
        snapshot = asdict(result)
        # skip_details arrived with the long-offline skip; the snapshot predates the field.
        assert snapshot.pop("skip_details") == {}
        plan = json.dumps(snapshot, sort_keys=True, default=str).encode()
        assert hashlib.sha256(plan).hexdigest() == digest


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
@pytest.mark.parametrize("case,expected", [
    ("pinned", [(203, 204), (202, 201)]),
    # Two starts either way, so standing time decides, and an aged job is not overtaken by new pinned ones.
    ("two_pins", [(203, 201), (201, 204)]),
    ("aged", [(203, 201), (201, 204)]),
    # B is busy until morning: one start is possible, and the print that ends in attended time takes it.
    ("other_printer_later", [(203, 201)]),
    ("slow_clear", [(202, 201), (203, 204)]),
])
def test_flexible_job_leaves_the_pinned_starts_free(review_db, planner, case, expected):
    db = review_db
    set_job_order(db, "attended_finish")
    db.execute(text("UPDATE printers SET is_active=TRUE,api_type='moonraker',shared=FALSE WHERE id=204"))
    db.execute(text("UPDATE jobs SET target_type='specific',target_filter='201' WHERE id=202"))
    db.execute(text("UPDATE jobs SET target_type='specific',target_filter='204',duration_hours=2,hold=:hold "
                    "WHERE id=201"), {"hold": case not in ("two_pins", "aged")})
    if case == "aged":
        db.execute(text("UPDATE jobs SET duration_hours=CASE WHEN id=203 THEN 2 ELSE 9 END,created_at=CASE WHEN id=203 "
                        "THEN :old ELSE :now END WHERE id IN (201,202,203)"), {"old": NOW - timedelta(days=3), "now": NOW})
    if case == "other_printer_later":
        db.execute(text("UPDATE jobs SET status='printing',printer_id=204,hold=FALSE,duration_hours=9,"
                        "scheduled_start=:start,scheduled_end=:end,actual_start=:start WHERE id=201"),
                   {"start": NOW, "end": NOW + timedelta(hours=9)})
    if case == "slow_clear":
        # A 04:45 finish on A waits less than a 06:00 finish on the fallback printer B.
        db.execute(text("UPDATE jobs SET duration_hours=7.75 WHERE id=202"))
        db.execute(text("UPDATE printers SET bed_clear_minutes=60 WHERE id=204"))
    result = planner.run(db, NOW)
    starts = [(a.job_id, a.printer_id) for a in result.assignments if a.start_time == NOW]
    assert starts == expected


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_first_slot_never_loses_starts_to_queue_order(review_db, planner):
    db = review_db
    rng = Random(135)
    db.execute(text("INSERT INTO printers(id,name,api_type,is_active,shared) VALUES(:id,:name,'moonraker',TRUE,FALSE)"),
               [{"id": i, "name": str(i)} for i in range(301, 305)])
    db.execute(text("INSERT INTO jobs(id,item_name,model_id,print_file_id,status,quantity,hold,priority,created_at) "
                    "VALUES(:id,'Print',201,201,'pending',1,FALSE,3,:now)"),
               [{"id": i, "now": NOW} for i in range(204, 208)])
    for _ in range(25):
        printers = range(301, rng.randint(303, 305))
        jobs = range(201, rng.randint(203, 208))
        fits = {j: rng.sample(printers, rng.randint(1, len(printers))) for j in jobs}
        db.execute(text("UPDATE printers SET is_active=FALSE"))
        db.execute(text("UPDATE printers SET is_active=TRUE,tags=:tags WHERE id=:id"),
                   [{"id": p, "tags": json.dumps([str(j) for j in jobs if p in fits[j]])} for p in printers])
        db.execute(text("UPDATE jobs SET hold=TRUE WHERE id BETWEEN 201 AND 207"))
        db.execute(text("UPDATE jobs SET hold=FALSE,queue_position=id,required_tags=:tags,duration_hours=:hours "
                        "WHERE id=:id"), [{"id": j, "tags": json.dumps([str(j)]),
                                          "hours": rng.choice([2, 4, 9])} for j in jobs])
        starts = {}
        for mode in ("queue", "attended_finish"):
            db.execute(text("UPDATE jobs SET status='pending',printer_id=NULL,scheduled_start=NULL,"
                            "scheduled_end=NULL,match_score=NULL WHERE id BETWEEN 201 AND 207"))
            set_job_order(db, mode)
            db.commit()
            result = planner.run(db, NOW)
            assert result.scheduled_count == len(jobs), result.errors
            starts[mode] = sum(a.start_time == NOW for a in result.assignments)
        assert starts["attended_finish"] >= starts["queue"], (fits, starts)


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
@pytest.mark.parametrize("mode", ["queue", "attended_finish"])
def test_bounded_planning(review_db, planner, mode, monkeypatch):
    db = review_db
    db.execute(text("INSERT INTO printers(id,name,api_type,is_active,shared) VALUES(:id,:name,'moonraker',TRUE,FALSE)"),
               [{"id": i, "name": str(i)} for i in range(301, 340)])
    db.execute(text("INSERT INTO jobs(id,item_name,model_id,print_file_id,status,quantity,hold,priority,created_at,"
                    "duration_hours,queue_position) VALUES(:id,'Print',201,201,'pending',1,FALSE,3,:now,:hours,:id)"),
               [{"id": i, "now": NOW, "hours": i % 10 + 1} for i in range(401, 498)])
    db.execute(text("UPDATE jobs SET queue_position=id, duration_hours=2 WHERE id BETWEEN 201 AND 422"))
    db.execute(text("UPDATE jobs SET duration_hours=9 WHERE id=423"))
    set_job_order(db, mode)
    db.commit()
    searches = []
    search = planner._find_first_available_slot

    def observe(**kwargs):
        searches.append(kwargs["printer_id"])
        return search(**kwargs)

    monkeypatch.setattr(planner, "_find_first_available_slot", observe)
    start = perf_counter()
    result = planner.run(db, NOW)
    print(mode, perf_counter() - start, len(searches))
    assert result.scheduled_count == 100, result.errors
    assert len(searches) <= 100 * 40 + 99 * 24
    assert result.assignments[0].job_id == 201
    assert result.assignments[1].job_id == (423 if mode == "attended_finish" else 202)
    assert {a.printer_id for a in result.assignments if a.start_time == NOW} == {201, *range(301, 340)}


@pytest.mark.parametrize("native_engine", DATABASES, indirect=True)
def test_earliest_fit_before_standing_and_rescore_after_assignment(review_db, planner):
    db = review_db
    set_job_order(db, "attended_finish")
    # The nine-hour job cannot win the first slot. At 05:30 both remaining
    # jobs finish during attended hours, so the original queue breaks the tie.
    db.execute(text("UPDATE jobs SET duration_hours=9,not_before=:later WHERE id=201"), {"later": NOW + timedelta(minutes=15)})
    db.execute(text("UPDATE jobs SET duration_hours=2 WHERE id=203"))
    result = planner.run(db, NOW)
    assert [(a.job_id, a.start_slot) for a in result.assignments] == [(202, 0), (203, 34), (201, 43)]


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_attended_order_and_fallbacks(review_db, tier_license):
    db = review_db
    tier_license("pro")
    set_farm_timezone(db, "UTC")
    set_job_order(db, "attended_finish")
    jobs = [Job(id=i, priority=3, created_at=NOW, quantity=1, duration_hours=h, printer_id=1)
            for i, h in enumerate([None, 2, 9, 3])]

    def ids(at=NOW, education=(), clear=None):
        return [j.id for j in ordered_jobs(db, jobs, education, now=at, bed_clear_minutes=clear)]

    assert ids() == [0, 1, 2, 3]
    assert get_job_order(db) == "attended_finish"
    set_attended_hours(db, HOURS, now=NOW)
    assert ids() == [2, 3, 1, 0]
    assert ids(NOW.replace(hour=8)) == [1, 2, 3, 0]
    assert ids(education={1, 3}) == [2, 1, 0, 3]
    jobs[0].priority = 1
    assert ids() == [0, 2, 3, 1]
    jobs[1].created_at = NOW - timedelta(hours=49)
    assert ids() == [0, 1, 2, 3]
    jobs[1].not_before = NOW - timedelta(hours=48)
    assert ids() == [0, 2, 3, 1]
    tier_license(None)
    assert ids() == [0, 1, 2, 3]
    assert get_job_order(db) == "attended_finish"


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_clear_time_rounding_exceptions_and_clock_change(review_db, tier_license):
    db = review_db
    tier_license("education")
    set_job_order(db, "attended_finish")
    set_farm_timezone(db, "UTC")

    def first(start, short, long, clear=None):
        jobs = [Job(id=i, priority=3, quantity=1, duration_hours=h) for i, h in enumerate([short, long])]
        return ordered_jobs(db, jobs, now=start, bed_clear_minutes=clear)[0].id

    set_attended_hours(db, {"enabled": True}, now=NOW)
    assert first(NOW, 2, 9) == 0
    set_attended_hours(db, {**HOURS, "away": [{"start": "2026-12-06T05:00Z", "end": "2026-12-06T07:00Z"}],
                            "visits": [{"start": "2026-12-05T23:00Z", "end": "2026-12-05T23:30Z"}]}, now=NOW)
    assert first(NOW, 2, 9) == 0
    assert first(NOW, 1.9, 2, 5) == 0   # 11 and 5 minutes both round up to 15
    assert first(NOW, 1.9, 2, 10) == 1  # 16 and 10 minutes
    # Spring forward: 01:00 EST + 1 h is 03:00 EDT.
    start = datetime(2027, 3, 14, 6)
    set_farm_timezone(db, "America/New_York")
    set_attended_hours(db, {"weekly": {"sun": [["03:00", "04:00"]]}}, now=start)
    assert first(start, .5, 1) == 1


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_setting_requires_admin_and_paid_feature(review_db, tier_license):
    db = review_db
    def client(role, group=None):
        return _config_client(db, {"id": 3, "role": role, "group_id": group, "is_active": True})
    admin = client("admin")
    key = "scheduler_job_order"
    payload = {key: "attended_finish"}
    tier_license(None)
    assert admin.put("/api/config", json=payload).status_code == 403
    assert admin.put("/api/config", json={key: "attended"}).status_code == 422
    for tier in ("pro", "education", "enterprise"):
        assert "attended_finish" in tier_license(tier).effective_features()
        assert client("viewer").put("/api/config", json=payload).status_code == 403
        assert client("admin", 1).put("/api/config", json=payload).status_code == 403
        assert admin.put("/api/config", json=payload).status_code == 200
    tier_license(None)
    assert admin.put("/api/config", json={"farm_timezone": "UTC"}).status_code == 200
    assert admin.get("/api/config").json()[key] == "attended_finish"
    assert admin.put("/api/config", json={**payload, "auto_start_gap_seconds": 30}).status_code == 200
    saved = admin.get("/api/config").json()
    assert (saved[key], saved["auto_start_gap_seconds"]) == ("attended_finish", 30)
    for free in ("shortest_first", "queue"):
        assert admin.put("/api/config", json={key: free}).status_code == 200
        assert admin.put("/api/config", json=payload).status_code == 403
        assert admin.get("/api/config").json()[key] == free


@pytest.mark.parametrize("native_engine", DATABASES, indirect=True)
def test_printer_clear_time_breaks_tie_without_delaying_either_start(review_db, planner):
    db = review_db
    set_job_order(db, "attended_finish")
    db.execute(text("UPDATE printers SET is_active=TRUE,api_type='moonraker',shared=FALSE,"
                    "bed_clear_minutes=CASE id WHEN 201 THEN 30 ELSE 5 END WHERE id IN (201,204)"))
    db.execute(text("UPDATE jobs SET target_type='specific',target_filter=CASE id WHEN 202 THEN '201' ELSE '204' END,"
                    "duration_hours=2 WHERE printer_id=201"))
    result = planner.run(db, NOW)
    assert [(a.job_id, a.printer_id, a.start_slot) for a in result.assignments[:2]] == [(203, 204, 0), (202, 201, 0)]


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
@pytest.mark.parametrize("case", ["aged", "priority", "hours_off", "downgrade"])
def test_planner_protects_queue_head(review_db, planner, tier_license, case):
    db = review_db
    set_job_order(db, "attended_finish")
    if case == "aged":
        db.execute(text("UPDATE jobs SET created_at=:old WHERE id=202"), {"old": NOW - timedelta(hours=49)})
    elif case == "priority":
        db.execute(text("UPDATE jobs SET priority=1 WHERE id=202"))
    elif case == "hours_off":
        planner.config.attended_hours = {"enabled": False}
    else:
        tier_license(None)
    assert planner.run(db, NOW).assignments[0].job_id == 202
    assert get_job_order(db) == "attended_finish"


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
@pytest.mark.parametrize("education", [None, "after_skips", "before_skips"])
def test_impossible_jobs_leave_room_for_attended_order(queued, planner, tier_license, education, monkeypatch):
    db = queued
    tier_license("education")
    set_job_order(db, "attended_finish")
    db.execute(text("UPDATE jobs SET status='cancelled' WHERE id IN (41,42,201)"))
    if education:
        _education_slot(db)
    first_position = -30
    if education == "before_skips":
        first_position = 3
        db.execute(text("UPDATE jobs SET queue_position=34 WHERE id=203"))
    db.execute(text("INSERT INTO jobs(id,item_name,model_id,print_file_id,status,quantity,hold,priority,created_at,"
                    "duration_hours,queue_position,not_before) "
                    "VALUES(:id,'Print',201,201,'pending',:quantity,FALSE,3,:now,2,:pos,:later)"),
               [{"id": i, "quantity": i % 2 or None, "pos": position, "now": NOW, "later": NOW + timedelta(days=10)}
                for position, i in enumerate(range(300, 330), first_position)])
    searched = []
    find = planner._find_best_fit

    def observe(**kwargs):
        searched.append(kwargs["job"].id)
        return find(**kwargs)

    monkeypatch.setattr(planner, "_find_best_fit", observe)
    result = planner.run(db, NOW)
    assert [a.job_id for a in result.assignments] == ([203, 13, 202] if education else [203, 202])
    assert result.skipped_count == 30
    for i in range(300, 330):
        assert result.waiting_reasons[i] == SKIP_MESSAGES["no_fit" if i % 2 else "unknown_quantity"]
        assert searched.count(i) == i % 2


def _education_slot(db):
    db.execute(text("UPDATE printers SET api_type='bambu',is_active=TRUE WHERE id=9"))
    db.execute(text("UPDATE jobs SET status='pending',quantity=1,duration_hours=1,priority=3,"
                    "created_at=:now,queue_position=2 WHERE id=13"), {"now": NOW})
    db.execute(text("UPDATE education_submissions SET status='pending' WHERE job_id=13"))
    db.execute(text("UPDATE jobs SET target_type='specific',target_filter='201',queue_position="
                    "CASE id WHEN 202 THEN 1 WHEN 203 THEN 3 ELSE 4 END WHERE printer_id=201"))


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_education_keeps_its_slot_between_generic_jobs(queued, planner, tier_license):
    db = queued
    tier_license("education")
    set_job_order(db, "attended_finish")
    _education_slot(db)
    db.execute(text("UPDATE jobs SET status='cancelled' WHERE id IN (41,42)"))
    result = planner.run(db, NOW)
    assert [a.job_id for a in result.assignments] == [203, 13, 202, 201], result.errors
