"""A physical start takes its actual slot; the planner refits conflicting bookings."""
from datetime import timedelta

import pytest
from sqlalchemy import text

from core import printer_reservations as calendar
from modules.jobs import completion_summary, scheduler
from modules.jobs.models import Job
from modules.jobs.routes.jobs_lifecycle import start_job
from modules.printers import dispatch, start_next
from modules.printers.models import Printer
from tests.test_contracts.dispatch_test_support import configure_dispatch
from tests.test_contracts.test_cert_D_jobsB_scheduler import add_job
from tests.test_contracts.test_completion_summary import request
from tests.test_contracts.test_education_classes_migration import native_engine
from tests.test_contracts.test_idempotency_postgres import pg_engine
from tests.test_contracts.test_planner_occupancy_paths import ADMIN, NOW, farm

pytestmark = pytest.mark.parametrize("native_engine", [
    "sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)
], indirect=True)


@pytest.mark.parametrize("path", ["start-next", "auto-dispatch", "start-job"])
def test_started_job_displaces_later_booking(farm, tmp_path, monkeypatch, path):
    configure_dispatch(farm, tmp_path, monkeypatch)
    auto = path == "auto-dispatch"
    previous = NOW - timedelta(minutes=30)
    farm.execute(text("UPDATE jobs SET status=:status, duration_hours=1.5, quantity=2, "
                      "scheduled_start=:start, scheduled_end=:end, created_at=:created WHERE id=53"),
                 {"status": "scheduled" if auto else "pending", "start": previous if auto else None,
                  "end": previous + timedelta(hours=3) if auto else None, "created": previous})
    farm.execute(text("UPDATE jobs SET status='completed' WHERE id=54"))
    add_job(farm, 901, hours=2, status="scheduled", printer=59, start=NOW + timedelta(hours=1),
            target_filter="59" if path == "start-job" else None)
    monkeypatch.setattr(dispatch, "_dispatch_moonraker", lambda *args, **kwargs: (True, "Accepted"))
    if auto:
        monkeypatch.setenv("AUTO_DISPATCH", "true")
        dispatch.attempt_dispatch(59)
    elif path == "start-next":
        monkeypatch.setattr(completion_summary, "finished_attempt",
                            lambda *args: {"economic_uid": "previous-attempt", "ended_at": previous})
        printer = farm.get(Printer, 59)
        suggestion = start_next.next_suggestion(farm, printer, actor=ADMIN)
        assert suggestion["job_id"] == 53, suggestion
        outcome = start_next.start(farm, printer, ADMIN, request(suggestion))
        assert outcome["success"], outcome
    else:
        start_job(53, ADMIN, farm)
    farm.expire_all()
    running = farm.get(Job, 53)
    assert running.status == "printing"
    result = scheduler.Scheduler().run(farm, start_date=NOW)
    assert result.success, result.errors
    later = farm.get(Job, 901)
    assert later.status == "scheduled"
    assert later.printer_id != 59 or calendar.utc(later.scheduled_start) >= NOW + timedelta(hours=3), (
        path, running.scheduled_start, running.scheduled_end, later.scheduled_start)
    assert [assignment.job_id for assignment in result.assignments] == [901]
    assert calendar.utc(running.scheduled_start) == NOW
    assert calendar.utc(running.scheduled_end) == NOW + timedelta(hours=3)


@pytest.mark.parametrize("quantity", [1, None])
def test_unknown_duration_keeps_existing_booking_and_capacity(farm, quantity):
    add_job(farm, 900, printer=9, hours=None)
    farm.execute(text("UPDATE jobs SET quantity=:quantity WHERE id=900"), {"quantity": quantity})
    booked = NOW + timedelta(hours=2)
    add_job(farm, 901, hours=2, status="scheduled", printer=9, start=booked)
    add_job(farm, 902, target_filter="9")
    start_job(900, ADMIN, farm)
    result = scheduler.Scheduler().run(farm, start_date=NOW)
    running, later, queued = (farm.get(Job, jid) for jid in (900, 901, 902))
    assert running.scheduled_end is None and calendar.utc(running.scheduled_start) == NOW
    assert later.status == "scheduled" and calendar.utc(later.scheduled_start) == booked
    if quantity is None:
        assert queued.status == "pending" and not result.assignments
    else:
        assert [a.job_id for a in result.assignments] == [902]
        assert calendar.utc(queued.scheduled_start) == NOW + timedelta(hours=1)


@pytest.mark.parametrize("clear_minutes, offset, plan_offset, moved", [
    (0, 180, 0, False), (30, 180, 0, True), (30, 210, 0, False), (30, 195, 195, True),
])
def test_clear_time_and_exact_boundary(farm, monkeypatch, clear_minutes, offset, plan_offset, moved):
    monkeypatch.setenv("AUTO_DISPATCH", "false")
    attendance = {"enabled": True, "weekly": {"mon": [["08:00", "20:00"]]}, "bed_clear_minutes": 5}
    farm.execute(text("UPDATE printers SET bed_clear_minutes=:minutes WHERE id=9"), {"minutes": clear_minutes})
    add_job(farm, 900, hours=3, printer=9)
    booked = NOW + timedelta(minutes=offset)
    add_job(farm, 901, status="scheduled", printer=9, target_filter="9", start=booked)
    add_job(farm, 902, status="scheduled", printer=10, start=NOW + timedelta(hours=1))
    start_job(900, ADMIN, farm)
    planner = scheduler.Scheduler(scheduler.SchedulerConfig(attended_hours=attendance))
    result = planner.run(farm, start_date=NOW + timedelta(minutes=plan_offset))
    assert result.success
    assert [a.job_id for a in result.assignments] == ([901] if moved else [])
    assert calendar.utc(farm.get(Job, 901).scheduled_start) == (NOW + timedelta(minutes=210) if moved else booked)
    assert calendar.utc(farm.get(Job, 902).scheduled_start) == NOW + timedelta(hours=1)


def test_repeated_start_observation_keeps_first_interval(farm, monkeypatch):
    from modules.jobs import not_before
    from modules.jobs.state_machine import transition_job

    add_job(farm, 900, hours=3, printer=9)
    assert transition_job(farm, 900, "printing", "monitor")
    monkeypatch.setattr(not_before, "now_utc", lambda: NOW + timedelta(hours=1))
    assert transition_job(farm, 900, "printing", "dispatch")
    farm.commit()
    running = farm.get(Job, 900)
    assert (calendar.utc(running.scheduled_start), calendar.utc(running.scheduled_end)) == (NOW, NOW + timedelta(hours=3))


def test_displaced_pinned_job_without_a_fit_returns_to_queue(farm):
    add_job(farm, 900, hours=48, printer=9)
    add_job(farm, 901, status="scheduled", printer=9, target_filter="9", start=NOW + timedelta(hours=1))
    start_job(900, ADMIN, farm)
    result = scheduler.Scheduler(scheduler.SchedulerConfig(horizon_days=1)).run(farm, start_date=NOW)
    later = farm.get(Job, 901)
    assert result.success and not result.assignments
    assert later.status == "pending" and later.target_filter == "9"
    assert later.scheduled_start is None and later.scheduled_end is None
