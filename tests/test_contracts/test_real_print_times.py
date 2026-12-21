"""Physical print history, booking paths and scheduling with printer-local durations."""
from dataclasses import asdict
from datetime import datetime, timedelta
import hashlib
import json

import pytest
from sqlalchemy import event, text

from core.dispatch_observation_executor import TransactionView
from modules.jobs import not_before, real_print_times as times
from modules.jobs.models import Job
from modules.jobs.occupancy import immediate_booking
from modules.jobs.routes.jobs_lifecycle import MoveJobRequest, move_job, start_job
from modules.jobs.scheduler import Scheduler
from modules.jobs.scheduler_job_order import set_job_order
from modules.printers.routes_crud import get_printer, list_printers
from modules.printers.plate_clear import record_plate_clear
from modules.printers.schemas import PrinterResponse, PrinterDetailResponse
from tests.test_contracts.test_attended_finish import DATABASES, NOW, planner
from tests.test_contracts.test_scheduler_auto_plan import client
from tests.test_contracts.test_scheduler_job_order import native_engine, pg_engine, queue, review_db

ADMIN = {"id": 3, "role": "admin", "group_id": None}
START = datetime(2027, 6, 1, 12)
BOTH = pytest.mark.parametrize("native_engine", DATABASES, indirect=True)
SQLITE = pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)


def history(db, ratios, pid=201, *, first=1000, estimate=1, quantity=1):
    jobs = []
    prints = []
    for i, ratio in enumerate(ratios):
        start = datetime(2026, 1, 1) + timedelta(days=i)
        jobs.append(dict(jid=first+i, pid=pid, estimate=estimate, quantity=quantity))
        prints.append(dict(jid=first+i, pid=pid, start=start, end=start+timedelta(hours=estimate*ratio)))
    db.execute(text("INSERT INTO jobs(id,printer_id,item_name,status,quantity,duration_hours) "
                    "VALUES(:jid,:pid,'Part','completed',:quantity,:estimate)"), jobs)
    db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at,ended_at) "
                    "VALUES(:jid,:pid,:jid,'completed',:start,:end)"), prints)


@BOTH
def test_usable_samples_and_printer_isolation(review_db, queue):
    db = review_db
    history(db, [.5, .9, 1.02, 1.04, 1.1, 1.2, 3, .499, 3.001, 0, -1, 1, 1.0005])
    history(db, [1.3] * 8, 204, first=2000)
    history(db, [1.2], first=3000, estimate=.16)
    history(db, [1.2], first=3001, quantity=2)
    history(db, [1.2], first=3002)
    history(db, [1.2], first=3004)
    db.execute(text("UPDATE jobs SET printer_id=204 WHERE id=3004"))
    db.execute(text("UPDATE print_jobs SET status='failed' WHERE id=3002"))
    assert times.factors(db, [201]) == {}
    history(db, [2], first=3003, estimate=1/6)
    assert times.factors(db, [201, 204]) == {201: times.PrintTimes(1.07, 8), 204: times.PrintTimes(1.3, 8)}


@BOTH
def test_newest_usable_by_finish_not_id_and_clamps(review_db, queue):
    db = review_db
    history(db, [.7] * 20 + [1.8] * 16 + [1] * 4)
    history(db, [.6] * 8, 204, first=2000)
    history(db, [.6] * 10, first=3000)
    assert times.factors(db, [201, 204]) == {201: times.PrintTimes(1.5, 30), 204: times.PrintTimes(.8, 8)}


@BOTH
def test_unusable_prints_do_not_hide_usable_ones_and_work_is_bounded(review_db, queue):
    db = review_db
    history(db, [1.4] * 8)
    history(db, [1.2] * 130, first=2000, quantity=2)
    assert times.factors(db, [201]) == {201: times.PrintTimes(1.4, 8)}
    history(db, [1] * 113, first=3000)  # 1 means the estimate was filled from the measured time.
    history(db, [1.2] * 7, first=4000)
    assert times.factors(db, [201]) == {}
    history(db, [1.2], first=5000)
    assert times.factors(db, [201]) == {201: times.PrintTimes(1.2, 8)}


@SQLITE
def test_offsets_fractions_and_daemon_transaction(review_db, queue, pro_license):
    db = review_db
    history(db, [1.11] * 3 + [1.23456, 1.23456] + [1.4] * 3)
    db.execute(text("UPDATE print_jobs SET started_at='2026-01-04T02:00:00.125+02:00', "
                    "ended_at='2026-01-04 01:14:04.541Z' WHERE id=1003"))
    db.execute(text("UPDATE print_jobs SET started_at='2026-01-05 00:00:00',"
                    "ended_at='2026-01-04T20:14:04.416-05:00' WHERE id=1004"))
    times.set_enabled(db, True)
    daemon = TransactionView(db.connection().connection.driver_connection)
    assert times.load(daemon, [201]).times == {201: times.PrintTimes(1.235, 8)}


@SQLITE
def test_setting_permissions_round_trip_and_downgrade(review_db, tier_license):
    admin = client(review_db)
    key = "scheduler_real_print_times"
    tier_license(None)
    assert admin.get("/api/config").json()[key] is False
    assert admin.put("/api/config", json={key: True}).status_code == 403
    for value in ("true", 1, None):
        assert admin.put("/api/config", json={key: value}).status_code == 422
    for tier in ("pro", "education", "enterprise"):
        tier_license(tier)
        for actor in (client(review_db, "viewer"), client(review_db, "admin", 1)):
            assert actor.put("/api/config", json={key: True}).status_code == 403
        assert admin.put("/api/config", json={key: True}).status_code == 200
        assert admin.get("/api/config").json()[key] is True
    tier_license(None)
    assert times.load(review_db, [201]).times is None
    assert admin.put("/api/config", json={key: False}).status_code == 200
    assert admin.get("/api/config").json()[key] is False


@SQLITE
def test_off_keeps_entire_legacy_plan(review_db, planner, queue):
    history(review_db, [1.21] * 8)
    assert record_plate_clear(review_db, queue, ADMIN)
    times.set_enabled(review_db, False)
    snapshot = asdict(planner.run(review_db, NOW))
    # skip_details arrived with the long-offline skip; the snapshot predates the field.
    assert snapshot.pop("skip_details") == {}
    plan = json.dumps(snapshot, sort_keys=True, default=str).encode()
    # Same pre-feature snapshot as test_attended_finish.test_plan.
    assert hashlib.sha256(plan).hexdigest() == "6b0072fe8aac1cd47db9aac1dd0c5ec80662a39fa8a21c7a11c5d6b84c0136b1"


def track_history(conn, calls):
    @event.listens_for(conn, "before_cursor_execute")
    def record(conn, cursor, statement, params, context, many):
        if "print_jobs h JOIN jobs e" in statement:
            calls.append(statement)


@BOTH
@pytest.mark.parametrize("count", [1, 3])
def test_rounds_up_and_reads_history_once(review_db, planner, count):
    db = review_db
    history(db, [1.07] * 8)
    times.set_enabled(db, True)
    db.execute(text("UPDATE jobs SET duration_hours=1,hold=(id>:last) WHERE id BETWEEN 201 AND 203"),
               {"last": 200 + count})
    calls = []
    track_history(db.connection(), calls)
    result = Scheduler().run(db, START)
    assert [(a.start_slot, a.end_slot) for a in result.assignments] == [(5*i, 5*i+5) for i in range(count)]
    assert len(calls) == 1
    assert result.total_duration == count


@SQLITE
def test_faster_printer_wins_same_start(review_db, planner):
    db = review_db
    history(db, [1.2] * 8)
    history(db, [.9] * 8, 204, first=2000)
    times.set_enabled(db, True)
    db.execute(text("UPDATE printers SET is_active=TRUE,api_type='moonraker',shared=FALSE WHERE id=204"))
    db.execute(text("UPDATE jobs SET printer_id=NULL WHERE id BETWEEN 201 AND 203"))
    first = Scheduler().run(db, START).assignments[0]
    assert (first.printer_id, first.start_slot, first.end_slot) == (204, 0, 8)


@SQLITE
def test_stored_booking_is_never_shortened(review_db, planner):
    db = review_db
    history(db, [.81] * 8)
    times.set_enabled(db, True)
    end = START + timedelta(minutes=97)
    db.execute(text("UPDATE jobs SET status='scheduled',scheduled_start=:start,scheduled_end=:end WHERE id=201"),
               {"start": START, "end": end})
    assert Scheduler().run(db, START).assignments[0].start_slot == 7
    assert db.get(Job, 201).scheduled_end == end


@SQLITE
def test_manual_move_start_and_due_hold(review_db, planner):
    db = review_db
    history(db, [1.1] * 8)
    times.set_enabled(db, True)
    move_job(201, MoveJobRequest(printer_id=201, scheduled_start=START), ADMIN, db)
    job = db.get(Job, 201)
    duration = timedelta(minutes=66)
    assert job.scheduled_end == START + duration
    job.due_date = START + duration + timedelta(minutes=5)
    assert not_before.start_for_due(db, job) == START
    assert immediate_booking(db, 201, 201)["scheduled_end"] == NOW + duration
    started = start_job(201, ADMIN, db)
    assert started.scheduled_end == NOW + duration
    assert started.duration_hours == 1


@SQLITE
def test_attended_choice_uses_adjusted_finish(review_db, planner, queue):
    db = review_db
    history(db, [1.2] * 8)
    times.set_enabled(db, True)
    assert record_plate_clear(db, queue, ADMIN)
    set_job_order(db, "attended_finish")
    # At 21:00, 50 minutes becomes an hour, outside the window ending at 22:00.
    db.execute(text("UPDATE jobs SET duration_hours=CASE id WHEN 202 THEN :hours ELSE 7 END, "
                    "hold=(id=201) WHERE id BETWEEN 201 AND 203"), {"hours": 50/60})
    result = planner.run(db, NOW)
    assert [(a.job_id, a.start_slot) for a in result.assignments] == [(203, 0), (202, 35)]


@SQLITE
@pytest.mark.parametrize("enabled", [False, True])
def test_detail_only_aggregate_even_when_off(review_db, planner, enabled):
    db = review_db
    history(db, [1.07] * 8)
    db.execute(text("UPDATE printers SET shared=FALSE,tags='[]',timelapse_enabled=FALSE,slot_count=4 WHERE id=201"))
    times.set_enabled(db, enabled)
    calls = []
    track_history(db.connection(), calls)
    detail = get_printer(201, ADMIN, ADMIN, db)
    assert PrinterDetailResponse.model_validate(detail).model_dump()["real_print_times"] == {
        "factor": 1.07, "samples": 8, "used_for_planning": enabled}
    assert len(calls) == 1
    printer = next(p for p in list_printers(current_user=ADMIN, db=db) if p.id == 201)
    assert "real_print_times" not in PrinterResponse.model_validate(printer).model_dump()


@SQLITE
def test_corrected_finish_agrees_for_suggestion_plate_and_dispatch(review_db, planner, queue):
    from core.attended_hours import set_attended_hours
    from core.farm_time import set_farm_timezone
    from modules.jobs.completion_summary import next_suggestion
    from modules.printers.dispatch_loading import preview_jobs
    from modules.printers.plate_clear import select_plate_clear
    from tests.test_contracts.test_attended_finish import HOURS

    db = review_db
    history(db, [1.2] * 8)
    set_farm_timezone(db, "UTC")
    set_attended_hours(db, HOURS, now=NOW)
    set_job_order(db, "attended_finish")
    db.execute(text("UPDATE jobs SET duration_hours=CASE id WHEN 202 THEN :hours ELSE 7 END, "
                    "hold=(id=201) WHERE id BETWEEN 201 AND 203"), {"hours": 50/60})
    assert next_suggestion(db, queue, at=NOW)["job_id"] == 202
    times.set_enabled(db, True)
    assert next_suggestion(db, queue, at=NOW)["job_id"] == 203
    db.execute(text("UPDATE jobs SET status='waiting_plate_clear' WHERE id IN (202,203)"))
    assert select_plate_clear(db, [201], now=NOW)[0] == {201: 203}
    db.execute(text("UPDATE jobs SET status='scheduled' WHERE id IN (202,203)"))
    assert preview_jobs(db.connection(), {201}, now=NOW) == {201: 203}


@SQLITE
def test_visit_keeps_live_remaining_and_adjusts_only_next_end(review_db, queue, pro_license):
    from modules.printers.routes_visit import build_visit
    from tests.test_contracts.test_next_visit import NOW as visit_now, VIEWER, hours

    db = review_db
    hours(db, 60, 138)
    history(db, [1.2] * 8)
    times.set_enabled(db, True)
    queue.last_seen = visit_now
    queue.gcode_state = "PRINTING"
    db.execute(text("INSERT INTO print_jobs(printer_id,status,filename,started_at,remaining_minutes) "
                    "VALUES(201,'running','local.gcode','2026-12-14 09:00:00',60)"))
    db.commit()
    calls = []
    track_history(db.connection(), calls)
    rows = build_visit(db, VIEWER, visit_now)["printers"]
    row = next(r for r in rows if r["printer"]["id"] == 201)
    assert row["finishes_at"] == visit_now + timedelta(minutes=60)
    assert row["next_job"]["duration_hours"] == 1
    assert row["next_job"]["ends_at"] == visit_now + timedelta(minutes=60 + 8 + 72)
    assert row["next_job"]["ends_before_following_visit"] is False
    assert len(calls) == 1


@SQLITE
def test_booking_between_grid_lines_covers_adjusted_end_without_rewriting_it(review_db, planner):
    db = review_db
    history(db, [1.2] * 8)
    times.set_enabled(db, True)
    start = START + timedelta(minutes=9)
    end = start + timedelta(hours=1)
    db.execute(text("UPDATE jobs SET status='scheduled',scheduled_start=:start,scheduled_end=:end WHERE id=201"),
               {"start": start, "end": end})
    assert Scheduler().run(db, START).assignments[0].start_slot == 6
    assert db.get(Job, 201).scheduled_end == end


@SQLITE
def test_bulk_due_holds_share_printer_history(review_db, planner):
    from modules.jobs.routes.jobs_bulk_creation import create_jobs_bulk
    from modules.jobs.schemas import JobCreate

    db = review_db
    history(db, [1.1] * 8)
    times.set_enabled(db, True)
    calls = []
    track_history(db.connection(), calls)
    jobs = [JobCreate(item_name="Part", printer_id=201, duration_hours=1, quantity=1,
                      due_date=START, hold_start_until_due=True) for _ in range(3)]
    created = create_jobs_bulk(jobs, ADMIN, db)
    assert [job.not_before for job in created] == [START - timedelta(minutes=71)] * 3
    assert len(calls) == 1
