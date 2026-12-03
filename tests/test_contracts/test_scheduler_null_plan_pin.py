"""Pin all assignments for the same fleet with attended hours off and on."""
import pytest
from sqlalchemy import text

from core.attended_hours import default_attended_hours
from modules.jobs.scheduler import Scheduler, SchedulerConfig
from tests.test_contracts.test_attended_hours_scheduler import BASELINE_START, _add_job, _setup_fixed_fleet
from tests.test_contracts.test_education_review_workflow import review_db


@pytest.mark.parametrize("attended, expected", [
    (False, [
        (902, 10, "2026-10-12T06:00:00+00:00", "2026-10-12T07:00:00+00:00", 100),
        (901, 9, "2026-10-12T06:00:00+00:00", "2026-10-12T08:00:00+00:00", 100),
        (903, 11, "2026-10-12T06:00:00+00:00", "2026-10-12T07:30:00+00:00", 100),
        (904, 9, "2026-10-12T08:00:00+00:00", "2026-10-12T09:00:00+00:00", 100),
        (905, 10, "2026-10-12T07:00:00+00:00", "2026-10-12T09:00:00+00:00", 100),
        (906, 11, "2026-10-12T07:30:00+00:00", "2026-10-12T08:30:00+00:00", 100),
        (907, 11, "2026-10-12T08:45:00+00:00", "2026-10-12T09:45:00+00:00", 0),
        (908, 11, "2026-10-12T09:45:00+00:00", "2026-10-12T11:15:00+00:00", 100),
    ]),
    (True, [
        (902, 10, "2026-10-12T08:00:00+00:00", "2026-10-12T09:00:00+00:00", 100),
        (901, 9, "2026-10-12T08:00:00+00:00", "2026-10-12T10:00:00+00:00", 100),
        (903, 11, "2026-10-12T08:00:00+00:00", "2026-10-12T09:30:00+00:00", 100),
        (904, 9, "2026-10-12T10:15:00+00:00", "2026-10-12T11:15:00+00:00", 100),
        (905, 10, "2026-10-12T09:15:00+00:00", "2026-10-12T11:15:00+00:00", 100),
        (906, 11, "2026-10-12T09:45:00+00:00", "2026-10-12T10:45:00+00:00", 100),
        (907, 11, "2026-10-12T11:15:00+00:00", "2026-10-12T12:15:00+00:00", 0),
        (908, 11, "2026-10-12T12:30:00+00:00", "2026-10-12T14:00:00+00:00", 100),
    ]),
])
def test_whole_plan(review_db, monkeypatch, attended, expected):
    _setup_fixed_fleet(review_db, monkeypatch)
    monkeypatch.setenv("AUTO_DISPATCH", "false")
    review_db.execute(text("INSERT INTO printers (id,name,is_active,org_id) VALUES (11,'Third printer',TRUE,1)"))
    review_db.execute(text("INSERT INTO filament_slots (printer_id,slot_number,filament_type,color) "
                           "VALUES (11,1,'PLA','green')"))
    for job_id, color, hours, priority in [
        (901, "red", 2, 2), (902, "blue", 1, 1), (903, "green", 1.5, 2), (904, "red", 1, 3),
        (905, "blue", 2, 3), (906, "green", 1, 3), (907, "white", 1, 4), (908, "white", 1.5, 5),
    ]:
        _add_job(review_db, job_id, colors=color, hours=hours, priority=priority)

    attendance = default_attended_hours()
    attendance["enabled"] = attended
    attendance["weekly"]["mon"] = [["08:00", "18:00"]]
    config = SchedulerConfig.from_time_strings("00:00", "00:00", horizon_days=1, attended_hours=attendance)
    result = Scheduler(config).run(review_db, start_date=BASELINE_START)
    plan = [(a.job_id, a.printer_id, a.start_time.isoformat(), a.end_time.isoformat(), a.match_score)
            for a in result.assignments]
    assert plan == expected
