"""B135 Part A: attended hours scheduler planning, B136/B137 fixes, and read-side fields.

Baseline plan was pinned on the unchanged codebase before any B135 edits.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from core.attended_hours import default_attended_hours, set_attended_hours
from core.farm_time import set_farm_timezone
from core.scheduler_settings import disable_blackout, set_blackout
from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401


BASELINE_START = datetime(2026, 10, 12, 6, 0, tzinfo=timezone.utc)  # Monday 06:00 UTC


class _FixedClock(datetime):
    _now = BASELINE_START

    @classmethod
    def now(cls, tz=None):
        return cls._now if tz is None else cls._now.astimezone(tz)


@pytest.fixture(autouse=True)
def manual_dispatch_by_default(monkeypatch):
    monkeypatch.delenv("AUTO_DISPATCH", raising=False)


def _setup_fixed_fleet(db, monkeypatch, start=BASELINE_START):
    from core.registry import registry
    from modules.jobs import scheduler as scheduler_mod
    from modules.organizations.services import EducationPolicyService

    _FixedClock._now = start
    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    monkeypatch.setattr(scheduler_mod, "datetime", _FixedClock)
    db.execute(text("UPDATE printers SET is_active=CASE WHEN id IN (9,10) THEN 1 ELSE 0 END"))
    db.execute(text("UPDATE filament_slots SET color='red' WHERE printer_id=9"))
    db.execute(text("UPDATE filament_slots SET color='blue' WHERE printer_id=10"))
    db.execute(text("UPDATE jobs SET status='completed' WHERE status IN ('pending','scheduled','printing')"))
    db.commit()


def _add_job(
    db,
    job_id: int,
    *,
    name: str | None = None,
    colors: str | None = None,
    hours: float = 1.0,
    status: str = "pending",
    printer_id: int | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    priority: int = 3,
    due_date: datetime | None = None,
    actual_end: datetime | None = None,
):
    if start is not None and end is None:
        end = start + timedelta(hours=hours)
    db.execute(
        text(
            "INSERT INTO jobs(id,item_name,status,charged_to_org_id,charged_to_user_id,quantity,"
            "duration_hours,hold,priority,colors_required,printer_id,scheduled_start,scheduled_end,"
            "due_date,actual_end,target_type,created_at) "
            "VALUES(:id,:name,:status,1,1,1,:hours,0,:priority,:colors,:printer,:start,:end,"
            ":due,:actual_end,'specific',:created)"
        ),
        {
            "id": job_id,
            "name": name or f"Fixture job {job_id}",
            "status": status,
            "hours": hours,
            "priority": priority,
            "colors": colors,
            "printer": printer_id,
            "start": start.replace(tzinfo=None) if start else None,
            "end": end.replace(tzinfo=None) if end else None,
            "due": due_date.replace(tzinfo=None) if due_date else None,
            "actual_end": actual_end.replace(tzinfo=None) if actual_end else None,
            "created": f"2026-10-01 00:00:{job_id % 60:02d}",
        },
    )
    db.commit()


def _as_utc(value) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _plan_snapshot(db, result, job_ids):
    db.expire_all()
    rows = db.execute(
        text(
            f"SELECT id, status, printer_id, scheduled_start, scheduled_end, match_score "
            f"FROM jobs WHERE id IN ({','.join(map(str, job_ids))}) ORDER BY id"
        )
    ).all()
    payload = {
        "scheduled_count": result.scheduled_count,
        "skipped_count": result.skipped_count,
        "setup_blocks": result.setup_blocks,
        "jobs": [
            {
                "id": r[0],
                "status": r[1],
                "printer_id": r[2],
                "scheduled_start": str(r[3]) if r[3] is not None else None,
                "scheduled_end": str(r[4]) if r[4] is not None else None,
                "match_score": r[5],
            }
            for r in rows
        ],
    }
    return json.dumps(payload, sort_keys=True)


# Pinned on unchanged code (base commit) before any B135 changes:
PINNED_BASELINE_PLAN = (
    '{"jobs": ['
    '{"id": 901, "match_score": 100, "printer_id": 9, "scheduled_end": "2026-10-12 08:00:00+00:00", "scheduled_start": "2026-10-12 06:00:00+00:00", "status": "scheduled"}, '
    '{"id": 902, "match_score": 100, "printer_id": 10, "scheduled_end": "2026-10-12 10:00:00+00:00", "scheduled_start": "2026-10-12 07:00:00+00:00", "status": "scheduled"}, '
    '{"id": 903, "match_score": 0, "printer_id": 9, "scheduled_end": "2026-10-12 09:45:00+00:00", "scheduled_start": "2026-10-12 08:15:00+00:00", "status": "scheduled"}, '
    '{"id": 904, "match_score": 0, "printer_id": 9, "scheduled_end": "2026-10-12 11:00:00+00:00", "scheduled_start": "2026-10-12 10:00:00+00:00", "status": "scheduled"}'
    '], "scheduled_count": 4, "setup_blocks": 2, "skipped_count": 0}'
)


@pytest.mark.parametrize("enabled, auto_dispatch", [(False, "false"), (False, "true"), (True, "TRUE")])
def test_scheduler_preserves_pinned_plan(review_db, monkeypatch, enabled, auto_dispatch):  # noqa: F811
    """Only manual dispatch with attendance enabled changes the baseline plan."""
    from modules.jobs.scheduler import Scheduler, SchedulerConfig

    _setup_fixed_fleet(review_db, monkeypatch, BASELINE_START)
    _add_job(
        review_db,
        900,
        colors="blue",
        hours=2.0,
        status="printing",
        printer_id=10,
        start=datetime(2026, 10, 12, 5, 0, tzinfo=timezone.utc),
    )
    _add_job(review_db, 901, colors="red", hours=2.0, priority=1)
    _add_job(review_db, 902, colors="blue", hours=3.0, priority=2)
    _add_job(review_db, 903, colors="green", hours=1.5, priority=3)
    _add_job(review_db, 904, colors="red", hours=1.0, priority=3)

    monkeypatch.setenv("AUTO_DISPATCH", auto_dispatch)
    attendance = {**default_attended_hours(), "enabled": enabled, "bed_clear_minutes": 30}
    result = Scheduler(SchedulerConfig(horizon_days=2, attended_hours=attendance)).run(
        review_db, start_date=BASELINE_START
    )
    assert _plan_snapshot(review_db, result, [901, 902, 903, 904]) == PINNED_BASELINE_PLAN
    from modules.jobs.scheduler import SlotAssignment
    assert result.assignments == [
        SlotAssignment(pid, name, jid, first, last,
                       BASELINE_START + timedelta(minutes=15 * print_start),
                       BASELINE_START + timedelta(minutes=15 * last), match_score=score)
        for pid, name, jid, first, print_start, last, score in [
            (9, "P1S-09", 901, 0, 0, 8, 100),
            (10, "P1S-10", 902, 4, 4, 16, 100),
            (9, "P1S-09", 903, 8, 9, 15, 0),
            (9, "P1S-09", 904, 15, 16, 20, 0),
        ]
    ]


# ---------------- Attended-hours scheduler planning ----------------

def test_off_grid_manual_booking_preserves_base_assignments(review_db, monkeypatch):
    """Ran the scheduler and planner from 7fd9cfb1 with this setup. Job 900's
    estimate ends at 06:30, its booking ends at 07:07, and clearing finishes
    at 07:12. Jobs 901 and 902 started at 07:15 and 08:30 on printer 9."""
    from modules.jobs.scheduler import Scheduler, SchedulerConfig

    _setup_fixed_fleet(review_db, monkeypatch)
    review_db.execute(text("UPDATE printers SET is_active=FALSE WHERE id<>9"))
    _add_job(review_db, 900, colors="red", hours=0.5, status="scheduled", printer_id=9,
             start=BASELINE_START, end=BASELINE_START + timedelta(minutes=67))
    for jid in (901, 902):
        _add_job(review_db, jid, colors="red")
    attendance = {**default_attended_hours(), "enabled": True, "bed_clear_minutes": 5,
                  "weekly": {"mon": [["06:00", "12:00"]]}}
    planner = Scheduler(SchedulerConfig(horizon_days=1, attended_hours=attendance))
    result = planner.run(review_db, start_date=BASELINE_START)
    assert [(a.job_id, a.printer_id, a.start_slot, a.end_slot) for a in result.assignments] == [
        (901, 9, 5, 9), (902, 9, 10, 14)]
    assert result.skipped_count == 0


@pytest.mark.parametrize(
    "bed_clear_minutes, override, expected_start",
    [
        (0, None, datetime(2026, 10, 12, 5, 0, tzinfo=timezone.utc)),
        (5, None, datetime(2026, 10, 12, 5, 15, tzinfo=timezone.utc)),
        (15, None, datetime(2026, 10, 12, 5, 15, tzinfo=timezone.utc)),
        (30, None, datetime(2026, 10, 12, 5, 30, tzinfo=timezone.utc)),
        (30, 0, datetime(2026, 10, 12, 5, 0, tzinfo=timezone.utc)),
    ],
)
def test_job_ending_at_0310_frees_printer_at_0500_plus_clear_time(
    review_db, monkeypatch, bed_clear_minutes, override, expected_start  # noqa: F811
):
    from modules.jobs.scheduler import Scheduler, SchedulerConfig, needs_person_between_jobs

    monkeypatch.delenv("AUTO_DISPATCH", raising=False)
    monkeypatch.setattr("core.db.engine", review_db.get_bind())
    assert needs_person_between_jobs(object()) is True
    start = datetime(2026, 10, 12, 0, 0, tzinfo=timezone.utc)  # Mon 00:00 UTC
    _setup_fixed_fleet(review_db, monkeypatch, start)
    review_db.execute(text("UPDATE printers SET is_active=CASE WHEN id=9 THEN 1 ELSE 0 END"))
    review_db.commit()

    review_db.execute(text("UPDATE printers SET bed_clear_minutes=:minutes WHERE id=9"), {"minutes": override})

    # Locked printing job on printer 9 ending at 03:10 UTC (nobody there until 05:00)
    _add_job(
        review_db,
        910,
        colors="red",
        hours=3.0,
        status="printing",
        printer_id=9,
        start=datetime(2026, 10, 12, 0, 10, tzinfo=timezone.utc),
        end=datetime(2026, 10, 12, 3, 10, tzinfo=timezone.utc),
    )
    _add_job(review_db, 911, colors="red", hours=1.0, priority=1)

    attended = {
        **default_attended_hours(),
        "enabled": True,
        "weekly": {**default_attended_hours()["weekly"], "mon": [["05:00", "17:00"]]},
        "bed_clear_minutes": bed_clear_minutes,
    }
    config = SchedulerConfig.from_time_strings(
        "00:00", "00:00", horizon_days=2, attended_hours=attended, attended_timezone="UTC"
    )
    res = Scheduler(config).run(review_db, start_date=start)
    assert res.scheduled_count == 1
    scheduled_start = review_db.execute(text("SELECT scheduled_start FROM jobs WHERE id=911")).scalar_one()
    assert _as_utc(scheduled_start) == expected_start


@pytest.mark.parametrize("auto_dispatch, first, second", [
    ("false", (9, 0), (10, 15)),
    ("true", (1, 0), (2, 0)),
])
def test_start_times_on_confirmed_clear_plate(review_db, monkeypatch, auto_dispatch, first, second):  # noqa: F811
    from modules.jobs.scheduler import Scheduler, SchedulerConfig

    night = datetime(2026, 10, 12, 1, 0, tzinfo=timezone.utc)  # Mon 01:00 UTC (unattended)
    _setup_fixed_fleet(review_db, monkeypatch, night)
    review_db.execute(text("UPDATE printers SET is_active=CASE WHEN id=9 THEN 1 ELSE 0 END"))
    # Completed job on printer 9 with plate-clear confirmation AFTER its actual_end
    _add_job(
        review_db,
        920,
        colors="red",
        hours=1.0,
        status="completed",
        printer_id=9,
        start=datetime(2026, 10, 11, 20, 0, tzinfo=timezone.utc),
        end=datetime(2026, 10, 11, 21, 0, tzinfo=timezone.utc),
        actual_end=datetime(2026, 10, 11, 21, 0, tzinfo=timezone.utc),
    )
    review_db.execute(
        text(
            "INSERT INTO job_timeline_events(id,job_id,printer_id,org_id,kind,detail,occurred_at) "
            "VALUES('clear-920',920,9,1,'bed_clear_confirmed','{}',:at)"
        ),
        {"at": datetime(2026, 10, 11, 21, 15)},
    )
    review_db.commit()

    monkeypatch.setenv("AUTO_DISPATCH", auto_dispatch)
    _add_job(review_db, 921, colors="red", hours=1.0, priority=1)
    _add_job(review_db, 922, colors="red", hours=1.0, priority=2)

    attended = {
        **default_attended_hours(),
        "enabled": True,
        "weekly": {**default_attended_hours()["weekly"], "mon": [["09:00", "17:00"]]},
        "bed_clear_minutes": 15,
    }
    config = SchedulerConfig.from_time_strings(
        "00:00", "00:00", horizon_days=2, attended_hours=attended, attended_timezone="UTC"
    )
    res = Scheduler(config).run(review_db, start_date=night)
    assert res.scheduled_count == 2
    starts = dict(review_db.execute(text("SELECT id, scheduled_start FROM jobs WHERE id IN (921, 922)")).all())
    assert _as_utc(starts[921]) == datetime(2026, 10, 12, *first, tzinfo=timezone.utc)
    assert _as_utc(starts[922]) == datetime(2026, 10, 12, *second, tzinfo=timezone.utc)


def test_job_needing_filament_change_or_unconfirmed_plate_cannot_start_at_night(review_db, monkeypatch):  # noqa: F811
    from modules.jobs.scheduler import Scheduler, SchedulerConfig

    night = datetime(2026, 10, 12, 1, 0, tzinfo=timezone.utc)
    _setup_fixed_fleet(review_db, monkeypatch, night)
    # Printer 9: confirmed clear, loaded red. Printer 10: finished print NOT confirmed clear, loaded blue.
    _add_job(
        review_db,
        930,
        colors="blue",
        hours=1.0,
        status="completed",
        printer_id=10,
        start=datetime(2026, 10, 11, 20, 0, tzinfo=timezone.utc),
        end=datetime(2026, 10, 11, 21, 0, tzinfo=timezone.utc),
        actual_end=datetime(2026, 10, 11, 21, 0, tzinfo=timezone.utc),
    )
    # Job 931 requires green (needs filament swap on both printers) -> cannot start at 01:00
    _add_job(review_db, 931, colors="green", hours=1.0, priority=1)
    # Job 932 requires blue, pinned to printer 10 (unconfirmed plate!) -> cannot start at 01:00
    _add_job(review_db, 932, colors="blue", hours=1.0, priority=2)
    review_db.execute(text("UPDATE jobs SET target_type='specific', target_filter='10' WHERE id=932"))
    review_db.commit()

    attended = {
        **default_attended_hours(),
        "enabled": True,
        "weekly": {**default_attended_hours()["weekly"], "mon": [["09:00", "17:00"]]},
        "bed_clear_minutes": 5,
    }
    config = SchedulerConfig.from_time_strings(
        "00:00", "00:00", horizon_days=2, attended_hours=attended, attended_timezone="UTC"
    )
    res = Scheduler(config).run(review_db, start_date=night)
    assert res.scheduled_count == 2
    starts = dict(review_db.execute(text("SELECT id, scheduled_start FROM jobs WHERE id IN (931, 932)")).all())
    # Job 931 pays 15-min setup starting at 09:00 -> job starts at 09:15
    assert _as_utc(starts[931]) == datetime(2026, 10, 12, 9, 15, tzinfo=timezone.utc)
    # Job 932 on unconfirmed printer 10 needs five minutes after attendance begins, rounded up to a slot
    assert _as_utc(starts[932]) == datetime(2026, 10, 12, 9, 15, tzinfo=timezone.utc)


def test_setup_cannot_push_manual_start_outside_attended_window(review_db, monkeypatch):
    from modules.jobs.scheduler import Scheduler, SchedulerConfig

    monkeypatch.delenv("AUTO_DISPATCH", raising=False)
    _setup_fixed_fleet(review_db, monkeypatch)
    _add_job(review_db, 933, colors="green")
    attended = default_attended_hours()
    attended["enabled"] = True
    attended["weekly"]["mon"] = [["06:00", "06:15"], ["08:00", "09:00"]]
    config = SchedulerConfig.from_time_strings("00:00", "00:00", attended_hours=attended)
    assert Scheduler(config).run(review_db, start_date=BASELINE_START).scheduled_count == 1
    start = review_db.execute(text("SELECT scheduled_start FROM jobs WHERE id=933")).scalar_one()
    assert _as_utc(start) == BASELINE_START.replace(hour=8, minute=15)


def test_quiet_hours_still_block_confirmed_clear_unattended_start(review_db, monkeypatch):  # noqa: F811
    from modules.jobs.scheduler import Scheduler, SchedulerConfig

    night = datetime(2026, 10, 12, 1, 0, tzinfo=timezone.utc)
    _setup_fixed_fleet(review_db, monkeypatch, night)
    review_db.execute(text("UPDATE printers SET is_active=CASE WHEN id=9 THEN 1 ELSE 0 END"))
    review_db.commit()
    _add_job(review_db, 940, colors="red", hours=1.0, priority=1)

    attended = {
        **default_attended_hours(),
        "enabled": True,
        "weekly": {**default_attended_hours()["weekly"], "mon": [["09:00", "17:00"]]},
        "bed_clear_minutes": 5,
    }
    # Auto-dispatch skips attendance constraints but still respects quiet hours.
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    config = SchedulerConfig.from_time_strings(
        "22:30", "05:30", horizon_days=2, attended_hours=attended, attended_timezone="UTC"
    )
    res = Scheduler(config).run(review_db, start_date=night)
    assert res.scheduled_count == 1
    scheduled_start = review_db.execute(text("SELECT scheduled_start FROM jobs WHERE id=940")).scalar_one()
    assert _as_utc(scheduled_start) == datetime(2026, 10, 12, 5, 30, tzinfo=timezone.utc)


# ---------------- B136 (quiet-hours half) & B137 ----------------

def test_b136_auto_dispatch_skips_during_quiet_hours_and_runs_outside(review_db, monkeypatch):  # noqa: F811
    from core import db as core_db
    from core import scheduler_settings
    from modules.printers import dispatch, dispatch_loading, quiet_dispatch

    monkeypatch.setattr(core_db, "engine", review_db.get_bind())
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    set_blackout(review_db, "22:00", "06:00", "America/New_York")
    review_db.commit()

    monkeypatch.setattr(dispatch, "_get_printer_info", lambda pid: {"api_type": "bambu"})
    monkeypatch.setattr(
        dispatch,
        "_scheduled_candidates",
        lambda pid: [{"id": 999, "item_name": "Night job"}],
    )
    dispatched = []
    monkeypatch.setattr(dispatch, "dispatch_job", lambda pid, jid: (dispatched.append((pid, jid)) or True, "ok"))

    # 2026-10-12 03:00 UTC = 2026-10-11 23:00 EDT -> INSIDE quiet hours -> blocked!
    class InsideQuiet(datetime):
        @classmethod
        def now(cls, tz=None):
            t = datetime(2026, 10, 12, 3, 0, tzinfo=timezone.utc)
            return t if tz is None else t.astimezone(tz)

    monkeypatch.setattr(scheduler_settings, "datetime", InsideQuiet)
    assert dispatch_loading._is_quiet_hours_now() is True
    dispatch.attempt_dispatch(9)
    assert dispatched == []

    # A fresh connection must see the marker even if the monitor restarted overnight.
    with core_db.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM system_config WHERE key='quiet-dispatch:9'")).scalar() == 1
    quiet_dispatch.retry_quiet_dispatches()
    assert dispatched == []
    # 10:00 UTC is the exact 06:00 EDT boundary.
    class OutsideQuiet(datetime):
        @classmethod
        def now(cls, tz=None):
            t = datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc)
            return t if tz is None else t.astimezone(tz)

    monkeypatch.setattr(scheduler_settings, "datetime", OutsideQuiet)
    assert dispatch_loading._is_quiet_hours_now() is False
    monkeypatch.setenv("AUTO_DISPATCH", "false")
    quiet_dispatch.retry_quiet_dispatches()
    assert dispatched == []
    assert review_db.scalar(text("SELECT count(*) FROM system_config WHERE key='quiet-dispatch:9'")) == 0
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    monkeypatch.setattr(scheduler_settings, "datetime", InsideQuiet)
    dispatch.attempt_dispatch(9)
    monkeypatch.setattr(scheduler_settings, "datetime", OutsideQuiet)
    # Start the worker as lifespan does. Its first pass runs before the first sleep.
    import asyncio
    async def end_test_at_first_sleep(seconds):
        assert seconds == 60
        raise asyncio.CancelledError()
    monkeypatch.setattr(quiet_dispatch.asyncio, "sleep", end_test_at_first_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(quiet_dispatch.run())
    quiet_dispatch.retry_quiet_dispatches()
    assert dispatched == [(9, 999)]


@pytest.mark.parametrize("saved, cause", [
    (None, "RuntimeError"),  # the configuration read fails
    ("broken-json", "JSONDecodeError"),
    ("[]", "ValueError"),
    ('{"end":"06:00"}', "ValueError"),
    ('{"start":"25:00","end":"25:00"}', "ValueError"),
    ('{"start":"invalid","end":"06:00"}', "ValueError"),
])
def test_b136_unreadable_quiet_hours_block_auto_dispatch(review_db, monkeypatch, caplog, saved, cause):
    from core import db as core_db
    from modules.printers import dispatch

    monkeypatch.setenv("AUTO_DISPATCH", "true")
    monkeypatch.setattr(core_db, "engine", review_db.get_bind())
    if saved is None:
        # Isolate the quiet-hours connection failure from the earlier sending check.
        monkeypatch.setattr("core.scheduler_settings.auto_dispatch_enabled", lambda: True)
        def failed_read():
            raise RuntimeError("internal detail")
        monkeypatch.setattr(core_db.engine, "connect", failed_read)
    else:
        review_db.execute(text("DELETE FROM system_config WHERE key='scheduler_blackout'"))
        review_db.execute(text("INSERT INTO system_config(key,value) VALUES('scheduler_blackout', :saved)"),
                          {"saved": saved})
        review_db.commit()
    monkeypatch.setattr(dispatch, "_get_printer_info", lambda pid: {"api_type": "bambu"})
    monkeypatch.setattr(dispatch, "_scheduled_candidates", lambda pid: [{"id": 999, "item_name": "Part"}])
    monkeypatch.setattr(dispatch, "dispatch_job", lambda *args: pytest.fail("unexpected print start"))
    with caplog.at_level("WARNING"):
        dispatch.attempt_dispatch(9)
    expected = [f"Auto-dispatch paused: quiet hours unavailable ({cause})"]
    if saved is None:
        expected.append("Could not save quiet-hours retry marker for printer 9 (RuntimeError)")
    else:
        assert review_db.scalar(text("SELECT count(*) FROM system_config WHERE key='quiet-dispatch:9'")) == 1
    assert caplog.messages == expected


def test_b137_explicit_scheduler_run_keeps_saved_blackout_timezone(review_db, monkeypatch):  # noqa: F811
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.jobs import scheduler_routes

    set_blackout(review_db, "22:00", "06:00", "America/New_York")
    review_db.commit()

    captured = []

    def fake_run(db, config=None):
        from modules.jobs.scheduler import SchedulerResult
        captured.append(config)
        return SchedulerResult(success=True)

    monkeypatch.setattr(scheduler_routes, "run_scheduler", fake_run)

    app = FastAPI()
    app.include_router(scheduler_routes.router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: review_db
    app.dependency_overrides[get_current_user] = lambda: {"id": 3, "role": "admin", "group_id": None, "is_active": True}
    client = TestClient(app)

    # Explicit body overriding blackout times must keep saved blackout_timezone
    res = client.post(
        "/api/scheduler/run",
        json={"blackout_start": "21:00", "blackout_end": "05:00", "horizon_days": 3},
    )
    assert res.status_code == 200, res.text
    assert len(captured) == 1
    assert captured[0].blackout_timezone == "America/New_York"
    assert (captured[0].blackout_start_hour, captured[0].blackout_end_hour) == (21, 5)

    # Empty body {} (like MQTT bump trigger) preserves saved blackout window AND timezone
    res2 = client.post("/api/scheduler/run", json={})
    assert res2.status_code == 200, res2.text
    assert captured[1].blackout_timezone == "America/New_York"
    assert (captured[1].blackout_start_hour, captured[1].blackout_end_hour) == (22, 6)


# ---------------- Read-side finish_attended, ready_at, deadline_state ----------------

def _jobs_and_timeline_client(db):
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.jobs.routes.jobs_crud import router as jobs_router
    from modules.jobs.scheduler_routes import router as scheduler_router

    app = FastAPI()
    app.include_router(jobs_router, prefix="/api")
    app.include_router(scheduler_router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: {
        "id": 3,
        "role": "admin",
        "group_id": None,
        "is_active": True,
    }
    return TestClient(app)


@pytest.mark.parametrize("auto_dispatch", ["false", "true"])
def test_read_side_finish_and_deadline_fields_on_list_detail_and_timeline(review_db, monkeypatch, auto_dispatch):  # noqa: F811
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService

    monkeypatch.setenv("AUTO_DISPATCH", auto_dispatch)
    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    disable_blackout(review_db)
    set_farm_timezone(review_db, "UTC")
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE status IN ('pending','scheduled','printing')"))
    review_db.execute(text("UPDATE printers SET is_active=1 WHERE id IN (9,10)"))
    review_db.commit()

    # 951: finishes 03:10 (unattended until 05:00), due 02:00 -> late
    _add_job(
        review_db,
        951,
        name="Night late",
        hours=2.0,
        status="scheduled",
        printer_id=9,
        start=datetime(2026, 10, 12, 1, 10, tzinfo=timezone.utc),
        end=datetime(2026, 10, 12, 3, 10, tzinfo=timezone.utc),
        due_date=datetime(2026, 10, 12, 2, 0, tzinfo=timezone.utc),
    )
    # 952: finishes 10:00 (attended), 1h job, due 10:20 (within 30m floor) -> tight
    _add_job(
        review_db,
        952,
        name="Day tight short",
        hours=1.0,
        status="scheduled",
        printer_id=9,
        start=datetime(2026, 10, 12, 9, 0, tzinfo=timezone.utc),
        end=datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc),
        due_date=datetime(2026, 10, 12, 10, 20, tzinfo=timezone.utc),
    )
    # 953: finishes 15:00 (attended), 10h job, due 15:50 (50m <= 10% of 10h = 60m) -> tight
    _add_job(
        review_db,
        953,
        name="Day tight long",
        hours=10.0,
        status="scheduled",
        printer_id=10,
        start=datetime(2026, 10, 12, 5, 0, tzinfo=timezone.utc),
        end=datetime(2026, 10, 12, 15, 0, tzinfo=timezone.utc),
        due_date=datetime(2026, 10, 12, 15, 50, tzinfo=timezone.utc),
    )
    # 954: finishes 11:00 (attended), 1h job, due 13:00 (2h slack) -> on time (deadline_state None)
    _add_job(
        review_db,
        954,
        name="Day plenty",
        hours=1.0,
        status="scheduled",
        printer_id=9,
        start=datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc),
        end=datetime(2026, 10, 12, 11, 0, tzinfo=timezone.utc),
        due_date=datetime(2026, 10, 12, 13, 0, tzinfo=timezone.utc),
    )

    client = _jobs_and_timeline_client(review_db)

    # First with attended hours OFF -> finish_attended is null, deadline_state still computed
    listed_off = {j["id"]: j for j in client.get("/api/jobs?limit=500").json() if j["id"] >= 950}
    assert listed_off[951]["finish_attended"] is None
    assert listed_off[951]["ready_at"] == "2026-10-12T03:10:00"
    assert listed_off[951]["deadline_state"] == "late"
    assert listed_off[952]["deadline_state"] == "tight"
    assert listed_off[953]["deadline_state"] == "tight"
    assert listed_off[954]["deadline_state"] is None

    # Turn attended hours ON (Mon 05:00-17:00 UTC)
    set_attended_hours(
        review_db,
        {
            **default_attended_hours(),
            "enabled": True,
            "weekly": {**default_attended_hours()["weekly"], "mon": [["05:00", "17:00"]]},
            "bed_clear_minutes": 5,
        },
        now=datetime(2026, 10, 1, tzinfo=timezone.utc),
    )
    review_db.commit()

    listed_on = {j["id"]: j for j in client.get("/api/jobs?limit=500").json() if j["id"] >= 950}
    assert listed_on[951]["finish_attended"] is False
    assert listed_on[951]["ready_at"] == "2026-10-12T05:00:00"
    assert listed_on[951]["deadline_state"] == "late"

    assert listed_on[952]["finish_attended"] is True
    assert listed_on[952]["ready_at"] == "2026-10-12T10:00:00"
    assert listed_on[952]["deadline_state"] == "tight"

    # Detail route agrees with list
    detail_951 = client.get("/api/jobs/951").json()
    assert detail_951["finish_attended"] is False
    assert detail_951["ready_at"] == "2026-10-12T05:00:00"
    assert detail_951["deadline_state"] == "late"

    # Timeline route includes attended_hours_enabled, attended_windows, and per-slot fields
    tl = client.get("/api/timeline?start_date=2026-10-12T00:00:00Z&days=2").json()
    assert tl["attended_hours_enabled"] is True
    assert any(w["start"].startswith("2026-10-12T05:00:00") for w in tl["attended_windows"])
    slots_by_id = {s["job_id"]: s for s in tl["slots"] if s.get("job_id") in (951, 952, 953, 954)}
    assert slots_by_id[951]["finish_attended"] is False
    assert slots_by_id[951]["deadline_state"] == "late"
    assert slots_by_id[952]["finish_attended"] is True
    assert slots_by_id[952]["deadline_state"] == "tight"
    assert slots_by_id[954]["deadline_state"] is None


def test_job_list_uses_quiet_hours_zone_until_a_farm_zone_is_saved(review_db, monkeypatch):
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService

    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    set_blackout(review_db, "23:00", "05:00", "America/New_York")
    set_attended_hours(review_db, {"enabled": True, "weekly": {"mon": [["08:00", "10:00"]]}})
    _add_job(review_db, 951, status="scheduled", start=datetime(2026, 10, 12, 12))
    client = _jobs_and_timeline_client(review_db)

    def attended():
        response = client.get("/api/jobs?limit=500")
        assert response.status_code == 200
        return next(job["finish_attended"] for job in response.json() if job["id"] == 951)

    assert attended() is True  # 13:00 UTC is 09:00 in New York.
    set_farm_timezone(review_db, "UTC")
    review_db.commit()
    assert attended() is False


def test_printing_job_uses_live_remaining_time_for_finish_facts(review_db, monkeypatch):  # noqa: F811
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService

    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    disable_blackout(review_db)
    set_farm_timezone(review_db, "UTC")

    # Enable attended hours only for 05:00-17:00 UTC every day
    set_attended_hours(
        review_db,
        {
            **default_attended_hours(),
            "enabled": True,
            "weekly": {d: [["05:00", "17:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")},
            "bed_clear_minutes": 5,
        },
        now=datetime(2026, 10, 1, tzinfo=timezone.utc),
    )

    now = datetime.now(timezone.utc).replace(microsecond=0)
    # Scheduled end is far in the future, due_date is in 30 minutes, but live remaining_minutes is 120 -> late!
    _add_job(
        review_db,
        960,
        name="Live printing job",
        hours=1.0,
        status="printing",
        printer_id=9,
        start=now - timedelta(minutes=30),
        end=now + timedelta(minutes=10),  # stale scheduled_end would look on time
        due_date=now + timedelta(minutes=30),
    )
    review_db.execute(
        text(
            "INSERT INTO print_jobs(printer_id,scheduled_job_id,job_name,status,started_at,remaining_minutes) "
            "VALUES(9,960,'live.gcode','running',:started,120)"
        ),
        {"started": (now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")},
    )
    review_db.commit()

    client = _jobs_and_timeline_client(review_db)
    detail = client.get("/api/jobs/960").json()
    listed = next(j for j in client.get("/api/jobs?limit=500").json() if j["id"] == 960)
    for job in (detail, listed):
        assert len(job["expected_end"]) == 19
        assert abs((_as_utc(job["expected_end"]) - now).total_seconds() - 7200) < 10
    tl = client.get("/api/timeline", params={"start_date": (now - timedelta(hours=1)).isoformat(), "days": 1}).json()
    slot = next(s for s in tl["slots"] if s["job_id"] == 960)
    assert slot["ready_at"] is None or len(slot["ready_at"]) == 19
    assert detail["deadline_state"] == "late"
    assert detail["finish_attended"] is not None


def test_candidate_reserves_clear_time_and_clips_at_horizon():
    from modules.jobs.scheduler import Scheduler, SchedulerConfig
    cfg = default_attended_hours()
    cfg.update(enabled=True, bed_clear_minutes=30, weekly={"mon": [["00:00", "24:00"]]})
    planner = Scheduler(SchedulerConfig.from_time_strings("00:00", "00:00", attended_hours=cfg))
    # Four slots would just fit before the existing booking, but the clear time overlaps.
    assert planner._find_first_available_slot(9, 4, {(9, 4): "booked"}, BASELINE_START, 9,
                                              must_start_attended=True) == 5


@pytest.mark.parametrize("zone_io_error", [False, True])
def test_missing_quiet_hours_zone_uses_utc(review_db, caplog, monkeypatch, zone_io_error):
    from core import scheduler_settings
    monkeypatch.setattr(scheduler_settings, "_warned_blackout_zones", set())

    def unavailable(name):
        raise OSError("zone database unavailable")

    if zone_io_error:
        monkeypatch.setattr(scheduler_settings, "ZoneInfo", unavailable)
    from core.scheduler_settings import is_in_quiet_hours
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES('scheduler_blackout', :value)"),
                      {"value": json.dumps({"start": "22:00", "end": "06:00", "timezone": "Unknown/Test"})})
    with caplog.at_level("WARNING"):
        assert is_in_quiet_hours(review_db, BASELINE_START.replace(hour=23))
        assert not is_in_quiet_hours(review_db, BASELINE_START.replace(hour=12))
    assert len(caplog.messages) == 1 and "applying the window in UTC" in caplog.messages[0]


@pytest.mark.parametrize("enabled", [False, True])
def test_completed_deadlines_use_actual_end_and_timeline_range(review_db, enabled):
    cfg = default_attended_hours()
    cfg.update(enabled=enabled, weekly={day: [["00:00", "24:00"]] for day in cfg["weekly"]})
    set_attended_hours(review_db, cfg)
    for jid, minutes in [(970, 10), (971, 31)]:
        _add_job(review_db, jid, printer_id=9, status="completed", start=BASELINE_START,
                 actual_end=BASELINE_START + timedelta(minutes=minutes),
                 due_date=BASELINE_START + timedelta(minutes=30))
    for jid, status in [(972, "failed"), (973, "cancelled")]:
        _add_job(review_db, jid, printer_id=9, status=status, start=BASELINE_START,
                 actual_end=BASELINE_START + timedelta(hours=1), due_date=BASELINE_START)
    client = _jobs_and_timeline_client(review_db)
    jobs = {j["id"]: j for j in client.get("/api/jobs?limit=500").json()}
    tl = client.get("/api/timeline", params={"start_date": BASELINE_START.isoformat(), "days": 1}).json()
    for jid, mark in [(970, None), (971, "late")]:
        for payload in [jobs[jid], client.get(f"/api/jobs/{jid}").json(),
                        next(s for s in tl["slots"] if s["job_id"] == jid)]:
            assert payload["deadline_state"] == mark
    for jid in [972, 973]:
        assert jobs[jid]["deadline_state"] is None
        assert client.get(f"/api/jobs/{jid}").json()["deadline_state"] is None
    assert tl["start_date"] == "2026-10-12T06:00:00" and tl["end_date"] == "2026-10-13T06:00:00"
    if enabled:
        assert tl["attended_windows"] == [{"start": "2026-10-12T06:00:00", "end": "2026-10-13T06:00:00"}]

def test_unlinked_print_does_not_change_job_estimate(review_db):
    _add_job(review_db, 972, status="printing", printer_id=9, start=BASELINE_START)
    review_db.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at,remaining_minutes) "
                           "VALUES(9,'other','running',:at,120)"), {"at": BASELINE_START})
    review_db.commit()
    client = _jobs_and_timeline_client(review_db)
    job = client.get("/api/jobs/972").json()
    assert job["expected_end"] == job["ready_at"] == job["scheduled_end"] == "2026-10-12T07:00:00"

def test_plate_clear_can_finish_before_the_first_grid_slot(review_db, monkeypatch):
    from modules.jobs import scheduler_planning
    from modules.jobs.scheduler import Scheduler, SchedulerConfig

    now = BASELINE_START.replace(hour=9, minute=1)
    _setup_fixed_fleet(review_db, monkeypatch, now)
    monkeypatch.setattr(scheduler_planning, "datetime", _FixedClock)
    review_db.execute(text("UPDATE printers SET is_active=CASE WHEN id=9 THEN 1 ELSE 0 END"))
    _add_job(review_db, 973, status="completed", printer_id=9, actual_end=now - timedelta(hours=1))
    _add_job(review_db, 974, colors="red")
    cfg = {**default_attended_hours(), "enabled": True, "weekly": {"mon": [["09:00", "17:00"]]}}
    planner = Scheduler(SchedulerConfig.from_time_strings("00:00", "00:00", attended_hours=cfg))
    assert planner.run(review_db).scheduled_count == 1
    start = review_db.execute(text("SELECT scheduled_start FROM jobs WHERE id=974")).scalar_one()
    assert _as_utc(start) == now.replace(minute=15)


def test_retry_keeps_failed_printer_and_continues(review_db, monkeypatch, caplog):
    from core import db as core_db
    from modules.printers import dispatch, quiet_dispatch
    monkeypatch.setattr(core_db, "engine", review_db.get_bind())
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    disable_blackout(review_db)
    for pid in [9, 10, 99999]:
        review_db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,'true')"),
                          {"key": quiet_dispatch.deferred_key(pid)})
    review_db.commit()
    markers = text("SELECT key FROM system_config WHERE key LIKE 'quiet-dispatch:%'")
    called = []

    def attempt(pid):
        assert quiet_dispatch.deferred_key(pid) in review_db.scalars(markers).all()
        called.append(pid)
        if pid == 9:
            raise RuntimeError()

    monkeypatch.setattr(dispatch, "attempt_dispatch", attempt)
    quiet_dispatch.retry_quiet_dispatches()
    assert sorted(called) == [9, 10]
    assert review_db.scalars(markers).all() == ["quiet-dispatch:9"]
    assert any("9" in msg and "RuntimeError" in msg for msg in caplog.messages)


@pytest.mark.parametrize("operation", ["save", "delete"])
def test_marker_errors_identify_the_failed_operation(review_db, monkeypatch, caplog, operation):
    from core import db as core_db
    from modules.printers import dispatch, dispatch_loading, quiet_dispatch
    monkeypatch.setattr(core_db, "engine", review_db.get_bind())
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    set_blackout(review_db, "22:00", "06:00", "UTC")
    if operation == "delete":
        disable_blackout(review_db)
        review_db.execute(text("INSERT INTO system_config(key,value) VALUES('quiet-dispatch:9','true')"))
    review_db.flush()
    event = "INSERT" if operation == "save" else "DELETE"
    review_db.execute(text(f"CREATE TRIGGER block_marker BEFORE {event} ON system_config "
                           "BEGIN SELECT RAISE(FAIL, 'marker error'); END"))
    review_db.commit()
    if operation == "save":
        assert dispatch_loading._is_quiet_hours_now(BASELINE_START.replace(hour=23), printer_id=9)
    else:
        monkeypatch.setattr(dispatch, "attempt_dispatch", lambda pid: None)
        quiet_dispatch.retry_quiet_dispatches()
    assert any(f"Could not {operation} quiet-hours retry marker" in msg for msg in caplog.messages)
    assert all("quiet hours unavailable" not in msg for msg in caplog.messages)


def test_orphan_is_pruned_during_quiet_hours_and_disabled_startup_prunes_the_rest(review_db, monkeypatch):
    import asyncio
    from core import db as core_db, scheduler_settings
    from modules.printers import quiet_dispatch
    monkeypatch.setattr(core_db, "engine", review_db.get_bind())
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    monkeypatch.setattr(scheduler_settings, "is_in_quiet_hours", lambda conn: True)
    for pid in [9, 99999]:
        quiet_dispatch.save_marker(pid)
    markers = text("SELECT key FROM system_config WHERE key LIKE 'quiet-dispatch:%'")
    quiet_dispatch.retry_quiet_dispatches()
    assert review_db.scalars(markers).all() == ["quiet-dispatch:9"]
    monkeypatch.setenv("AUTO_DISPATCH", "false")
    async def stop_after_first_pass(seconds):
        assert seconds == 60
        raise asyncio.CancelledError()

    monkeypatch.setattr(quiet_dispatch.asyncio, "sleep", stop_after_first_pass)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(quiet_dispatch.run())
    assert review_db.scalars(markers).all() == []


def test_fresh_idle_transition_consumes_existing_marker_after_dispatch(review_db, monkeypatch):
    from types import SimpleNamespace
    from core import db as core_db
    from modules.printers import dispatch, quiet_dispatch
    from modules.printers.monitors import mqtt_printer
    monkeypatch.setattr(core_db, "engine", review_db.get_bind())
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    monkeypatch.setattr(mqtt_printer.time, "sleep", lambda seconds: None)
    disable_blackout(review_db)
    review_db.commit()
    quiet_dispatch.save_marker(9)
    dispatched = []

    def run_job(pid, jid):
        assert review_db.scalar(text("SELECT count(*) FROM system_config WHERE key='quiet-dispatch:9'")) == 1
        dispatched.append(jid)
        return True, "ok"

    monkeypatch.setattr(dispatch, "_get_printer_info", lambda pid: {"api_type": "bambu"})
    monkeypatch.setattr(dispatch, "_scheduled_candidates", lambda pid: [{"id": 999, "item_name": "Part"}])
    monkeypatch.setattr(dispatch, "dispatch_job", run_job)
    monitor = SimpleNamespace(printer_id=9, name="test")
    monitor._try_dispatch = mqtt_printer.PrinterMonitor._try_dispatch.__get__(monitor)
    monitor._try_dispatch()
    quiet_dispatch.retry_quiet_dispatches()
    assert dispatched == [999]


@pytest.mark.parametrize("override,second_start", [(None, (7, 45)), (0, (7, 15)), (60, (8, 15))])
def test_not_before_rounding_and_clear_override(review_db, monkeypatch, override, second_start):
    from modules.jobs.scheduler import Scheduler, SchedulerConfig

    _setup_fixed_fleet(review_db, monkeypatch)
    review_db.execute(text("UPDATE printers SET is_active=(id=9), bed_clear_minutes=:clear"),
                      {"clear": override})
    for index in range(3):
        _add_job(review_db, 981 + index, colors="red", priority=index + 1)
    review_db.execute(text("UPDATE jobs SET not_before='2026-10-12 06:06:00' WHERE id=981"))
    review_db.execute(text("UPDATE jobs SET not_before='2026-10-15 00:00:00' WHERE id=983"))
    review_db.commit()
    config = default_attended_hours()
    config.update(enabled=True, bed_clear_minutes=30)
    config["weekly"]["mon"] = [["06:00", "18:00"]]
    scheduler = Scheduler(SchedulerConfig.from_time_strings("00:00", "00:00", horizon_days=1, attended_hours=config))
    result = scheduler.run(review_db, start_date=BASELINE_START)
    assert (result.scheduled_count, result.skipped_count) == (2, 1)
    first, second, beyond = review_db.scalars(text("SELECT scheduled_start FROM jobs WHERE id BETWEEN 981 AND 983 ORDER BY id")).all()
    assert _as_utc(first) == BASELINE_START.replace(minute=15)
    assert _as_utc(second) == BASELINE_START.replace(hour=second_start[0], minute=second_start[1])
    assert beyond is None
