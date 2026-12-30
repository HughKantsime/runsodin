"""New bookings use the farm's optional heartbeat limit, including manual runs."""
import json
from datetime import timedelta, timezone

import pytest
from sqlalchemy import text

from modules.jobs.models import Job
from modules.jobs.scheduler import Scheduler, SchedulerConfig
from tests.test_contracts.test_cert_D_jobsB_scheduler import (
    START, FixedClock, add_job, colors, fleet, only_active, rows, run,
)
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_scheduler_auto_plan import client
from tests.test_contracts.test_scheduler_job_order import native_engine, pg_engine, review_db as plug_db
from tests.test_contracts.test_scheduler_material_routing import load, need

KEY = "scheduler_skip_offline_hours"
MESSAGE = "Planning skips printers that have been offline for more than 72 hours, and no other printer can take this job."


@pytest.fixture(autouse=True)
def planning_clock(monkeypatch):
    # Match the fleet fixture's clock even when the planning horizon moves.
    monkeypatch.setattr("modules.jobs.scheduler_planning.datetime", FixedClock)


def save(db, hours):
    assert client(db).put("/api/config", json={KEY: hours}).status_code == 200


def heartbeat(db, printer, age, state="OFFLINE"):
    seen = None if age is None else START.replace(tzinfo=None) - timedelta(hours=age)
    db.execute(text("UPDATE printers SET last_seen=:seen, gcode_state=:state WHERE id=:id"),
               {"id": printer, "seen": seen, "state": state})
    db.commit()


def assert_offline(db, result, job):
    assert result.waiting_reasons[job] == MESSAGE
    assert "No active printers found" not in result.errors
    meta, message = db.execute(text("SELECT CAST(metadata_json AS TEXT),message FROM alerts "
                                    "WHERE job_id=:id AND alert_type='queue_skipped'"), {"id": job}).one()
    assert json.loads(meta) == {"reason": "printer_offline_long", "hours": 72}
    assert message == MESSAGE


def set_plug(db, printer, kind, auto_on):
    db.execute(text("UPDATE printers SET plug_type=:kind, plug_auto_on=:enabled WHERE id=:id"),
               {"kind": kind, "enabled": auto_on, "id": printer})
    db.commit()


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
class TestOfflineSmartPlug:
    @pytest.fixture(autouse=True)
    def quiet_printers(self, plug_db, monkeypatch):
        monkeypatch.setattr("modules.jobs.scheduler.datetime", FixedClock)
        save(plug_db, 72)
        for printer in (9, 10):
            heartbeat(plug_db, printer, 100)

    @pytest.mark.parametrize("kind,auto_on", [("tasmota", False), ("tasmota", None), (None, True), ("", True)])
    def test_slot_requires_both_plug_and_auto_on(self, plug_db, kind, auto_on):
        set_plug(plug_db, 9, kind, auto_on)
        add_job(plug_db, 901, target_filter="9")
        result = run(plug_db)
        assert not result.assignments
        assert_offline(plug_db, result, 901)

        set_plug(plug_db, 9, "tasmota", True)
        assert [a.printer_id for a in run(plug_db).assignments] == [9]

    @pytest.mark.parametrize("kind", ["tasmota", "homeassistant", "mqtt"])
    def test_auto_on_printer_gets_open_job_but_respects_other_printer_pin(self, plug_db, kind):
        set_plug(plug_db, 10, kind, True)
        add_job(plug_db, 901)
        add_job(plug_db, 902, target_filter="9")
        result = run(plug_db)
        assert [(a.job_id, a.printer_id) for a in result.assignments] == [(901, 10)]
        assert rows(plug_db, [902])[902][:2] == ("pending", None)
        assert_offline(plug_db, result, 902)

    def test_replacement_requires_auto_on_and_preserves_booking(self, plug_db):
        add_job(plug_db, 901, printer=9, status="scheduled", start=START)
        before = rows(plug_db, [901])
        planner = Scheduler(SchedulerConfig.from_saved_settings(plug_db))
        now = START.replace(tzinfo=None)
        set_plug(plug_db, 9, "tasmota", False)
        assert planner.find_replacement_slot(plug_db, plug_db.get(Job, 901), now) is None
        set_plug(plug_db, 9, "tasmota", True)
        fit = planner.find_replacement_slot(plug_db, plug_db.get(Job, 901), now)
        assert fit is not None and fit["printer_id"] == 9
        assert rows(plug_db, [901]) == before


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


@pytest.mark.parametrize("days,age", [(5, 1), (-5, 100)])
def test_manual_horizon_does_not_change_heartbeat_age(fleet, days, age):
    only_active(fleet, [9])
    save(fleet, 72)
    heartbeat(fleet, 9, age)
    add_job(fleet, 901)
    result = Scheduler().run(fleet, start_date=START + timedelta(days=days))
    if age == 1:
        assert [a.printer_id for a in result.assignments] == [9]
    else:
        assert not result.assignments
        assert_offline(fleet, result, 901)


def test_booked_offline_printer_does_not_mask_material_mismatch(fleet):
    only_active(fleet, [11])
    heartbeat(fleet, 11, 0, state="IDLE")
    load(fleet, 11, ["PLA"])
    add_job(fleet, 901)
    need(fleet, 901, "PETG")
    baseline = run(fleet)
    assert "filament" in baseline.waiting_reasons[901]
    assert any("no printer has PETG loaded" in error for error in baseline.errors)

    only_active(fleet, [11, 12])
    save(fleet, 72)
    heartbeat(fleet, 12, 73)
    load(fleet, 12, ["PETG"])
    add_job(fleet, 900, printer=12, status="scheduled", start=START, hours=48)
    result = run(fleet)
    assert result.waiting_reasons == baseline.waiting_reasons
    assert result.errors == baseline.errors


def test_only_printer_long_offline_and_booked_for_whole_horizon(fleet):
    only_active(fleet, [9])
    save(fleet, 72)
    heartbeat(fleet, 9, 73)
    add_job(fleet, 900, printer=9, status="scheduled", start=START, hours=48)
    add_job(fleet, 901)
    result = run(fleet)
    assert result.skipped_count == 1 and not result.assignments
    assert_offline(fleet, result, 901)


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


@pytest.mark.parametrize("hours,duration", [(1, "1 hour"), (48, "48 hours")])
def test_quick_print_returns_the_limit_for_translation(fleet, hours, duration):
    from modules.jobs.services import assign_quick_print

    save(fleet, hours)
    heartbeat(fleet, 9, 73)
    add_job(fleet, 901, target_filter="9")
    result = assign_quick_print(fleet, 901, {"id": 3, "role": "admin", "group_id": None})
    assert result["status"] == "pending"
    assert result["waiting_reason"] == MESSAGE.replace("72 hours", duration)
    assert result["waiting_details"] == {"reason": "printer_offline_long", "hours": hours}
