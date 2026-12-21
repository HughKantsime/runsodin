"""New bookings use the farm's optional heartbeat limit, including manual runs."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from modules.jobs.models import Job
from modules.jobs.scheduler import Scheduler, SchedulerConfig
from tests.test_contracts.test_cert_D_jobsB_scheduler import (
    START, add_job, colors, fleet, only_active, rows, run,
)
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_scheduler_auto_plan import client

KEY = "scheduler_skip_offline_hours"
MESSAGE = "Its printer has been offline for more than 72 hours. Planning skips it until it reconnects."


def save(db, hours):
    assert client(db).put("/api/config", json={KEY: hours}).status_code == 200


def heartbeat(db, printer, age, now=START):
    seen = None if age is None else now.replace(tzinfo=None) - timedelta(hours=age)
    db.execute(text("UPDATE printers SET last_seen=:seen, gcode_state='OFFLINE' WHERE id=:id"),
               {"id": printer, "seen": seen})
    db.commit()


def assert_offline(db, result, job):
    assert result.waiting_reasons[job] == MESSAGE
    assert "No active printers found" not in result.errors
    meta, message = db.execute(text("SELECT metadata_json,message FROM alerts "
                                    "WHERE job_id=:id AND alert_type='queue_skipped'"), {"id": job}).one()
    assert json.loads(meta) == {"reason": "printer_offline_long", "hours": 72}
    assert message == MESSAGE


def test_config_is_strict_and_only_farm_admin_can_change_it(review_db):
    admin = client(review_db)
    assert admin.get("/api/config").json()[KEY] == 0
    for actor in (client(review_db, "viewer"), client(review_db, "operator"), client(review_db, "admin", 1)):
        assert actor.put("/api/config", json={KEY: 72}).status_code == 403
    for hours in (1, 720, 0):
        save(review_db, hours)
        assert admin.get("/api/config").json()[KEY] == hours
    for invalid in (-1, 721, 1.5, "x", True, None):
        assert admin.put("/api/config", json={KEY: invalid}).status_code == 422
    assert admin.get("/api/config").json()[KEY] == 0


def test_absent_and_zero_preserve_the_same_color_plan(fleet):
    only_active(fleet, [9, 10])
    colors(fleet, {9: "white", 10: "red"})
    add_job(fleet, 901, colors_required="red")
    baseline = run(fleet).assignments
    assert [a.printer_id for a in baseline] == [10]
    heartbeat(fleet, 10, 30 * 24)
    for hours in (None, 0):
        if hours is not None:
            save(fleet, hours)
        fleet.execute(text("UPDATE jobs SET status='pending',printer_id=NULL,scheduled_start=NULL,"
                           "scheduled_end=NULL,match_score=NULL WHERE id=901"))
        fleet.commit()
        assert run(fleet).assignments == baseline


@pytest.mark.parametrize("age", [73, 72, 71, None, -1])
def test_only_elapsed_time_strictly_over_limit_blocks_a_slot(fleet, age):
    only_active(fleet, [9])
    save(fleet, 72)
    heartbeat(fleet, 9, age)
    add_job(fleet, 901)
    result = run(fleet)
    if age == 73:
        assert not result.assignments and result.skipped_count == 1
        assert_offline(fleet, result, 901)
    else:
        assert [a.printer_id for a in result.assignments] == [9]


def test_mixed_fleet_respects_pins_model_and_existing_bookings(fleet):
    only_active(fleet, [11, 12])
    save(fleet, 72)
    heartbeat(fleet, 11, 73)
    add_job(fleet, 900, printer=11, status="scheduled", start=START + timedelta(hours=3))
    booked = rows(fleet, [900])
    add_job(fleet, 901, target_filter="11")
    add_job(fleet, 902, target_type="model", target_filter="X1C")
    add_job(fleet, 903, target_type="model", target_filter="P1S")
    add_job(fleet, 904)
    result = run(fleet)
    assert [(a.job_id, a.printer_id) for a in result.assignments] == [(904, 12)]
    assert rows(fleet, [900]) == booked
    for job in (901, 902):
        assert rows(fleet, [job])[job][:2] == ("pending", None)
        assert_offline(fleet, result, job)
    assert "No compatible printer" in result.waiting_reasons[903]


def test_long_offline_printer_cannot_win_on_color_and_can_reconnect(fleet):
    only_active(fleet, [9, 10])
    colors(fleet, {9: "white", 10: "red"})
    save(fleet, 72)
    heartbeat(fleet, 10, 73)
    add_job(fleet, 901, colors_required="red")
    add_job(fleet, 902, target_filter="10")
    result = run(fleet)
    assert [(a.job_id, a.printer_id) for a in result.assignments] == [(901, 9)]
    assert_offline(fleet, result, 902)
    heartbeat(fleet, 10, 0)
    assert [(a.job_id, a.printer_id) for a in run(fleet).assignments] == [(902, 10)]


def test_every_printer_long_offline_uses_automatic_clock(fleet):
    only_active(fleet, [9, 10])
    save(fleet, 72)
    for printer in (9, 10):
        heartbeat(fleet, printer, 71)
    add_job(fleet, 901)
    later = (START + timedelta(hours=2)).astimezone(timezone(timedelta(hours=-5)))
    result = Scheduler(automatic_at=later).run(fleet, start_date=START)
    assert result.skipped_count == 1 and not result.assignments
    assert_offline(fleet, result, 901)


def test_replacement_slot_checks_the_same_limit_without_changing_the_booking(fleet):
    add_job(fleet, 901, printer=9, status="scheduled", start=START)
    before = rows(fleet, [901])
    heartbeat(fleet, 9, 73)
    for hours in (72, 0):
        save(fleet, hours)
        planner = Scheduler(SchedulerConfig.from_saved_settings(fleet))
        fit = planner.find_replacement_slot(fleet, fleet.get(Job, 901), START.replace(tzinfo=None))
        assert (fit is None) == (hours == 72)
        assert rows(fleet, [901]) == before


def test_quick_print_returns_the_limit_for_translation(fleet):
    from modules.jobs.services import assign_quick_print

    save(fleet, 48)
    heartbeat(fleet, 9, 73, datetime.now(timezone.utc))
    add_job(fleet, 901, target_filter="9")
    result = assign_quick_print(fleet, 901, {"id": 3, "role": "admin", "group_id": None})
    assert result["status"] == "pending"
    assert result["waiting_reason"] == MESSAGE.replace("72", "48")
    assert result["waiting_details"] == {"reason": "printer_offline_long", "hours": 48}
