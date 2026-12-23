"""O.D.I.N. — Scheduler & Timeline Routes"""

from core.rbac import should_filter_org, require_page

# Domain: jobs
# Depends on: core, printers, inventory, organizations
# Owns tables: scheduler_runs

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import bindparam, text
from typing import Optional
from datetime import datetime, timedelta, timezone
import logging

from core.display_names import name_jobs, display_names
from core.db import get_db
from core.db_compat import as_utc_datetime, sqlite_utc_timestamp
from core.dependencies import get_current_user
from core.rbac import require_role, get_org_scope, check_org_access
from core.base import JobStatus
from modules.jobs.models import Job, SchedulerRun
from modules.jobs import real_print_times
from modules.printers.models import Printer
from modules.jobs.schemas import (
    SchedulerConfig as SchedulerConfigSchema, ScheduleResult, SchedulerRunResponse,
    JobSummary, TimelineResponse, TimelineSlot, TimelineWindow,
)
from modules.printers.schemas import PrinterSummary
from modules.jobs.scheduler import Scheduler, SchedulerConfig, run_scheduler
from modules.jobs.services import require_scheduler_run

log = logging.getLogger("odin.api")

router = APIRouter()


# ──────────────────────────────────────────────
# Scheduler
# ──────────────────────────────────────────────

@router.post("/scheduler/run", response_model=ScheduleResult, tags=["Scheduler"])
def run_scheduler_endpoint(
    config: Optional[SchedulerConfigSchema] = None,
    current_user: dict = Depends(require_scheduler_run), db: Session = Depends(get_db)
):
    """Run the scheduler to assign pending jobs to printers."""
    scheduler_config = None
    if config:
        from core.scheduler_settings import get_blackout, get_blackout_timezone
        from core.attended_hours import get_attended_hours
        from core.farm_time import farm_zone_source
        saved_start, saved_end = get_blackout(db)
        fields = config.model_fields_set
        scheduler_config = SchedulerConfig.from_time_strings(
            blackout_start=config.blackout_start if "blackout_start" in fields else saved_start,
            blackout_end=config.blackout_end if "blackout_end" in fields else saved_end,
            blackout_timezone=get_blackout_timezone(db),
            setup_duration_slots=config.setup_duration_slots,
            horizon_days=config.horizon_days,
            attended_hours=get_attended_hours(db),
            attended_timezone=farm_zone_source(db)[0],
        )

    result = run_scheduler(db, scheduler_config)

    # Get the run ID from the most recent log
    run_log = db.query(SchedulerRun).order_by(SchedulerRun.id.desc()).first()

    # Get scheduled job summaries (org-scoped)
    org = get_org_scope(current_user)
    jq = db.query(Job).filter(Job.status == JobStatus.SCHEDULED)
    if should_filter_org(current_user, org):
        jq = jq.filter((Job.charged_to_org_id == org) | (Job.charged_to_org_id == None))
    scheduled_jobs = jq.order_by(Job.scheduled_start).all()

    from core.attended_hours import compute_finish_facts, get_attended_hours
    from core.farm_time import farm_zone_source
    attended_cfg = get_attended_hours(db)
    zone_name = farm_zone_source(db)[0]

    job_summaries = []
    for job in name_jobs(db, scheduled_jobs, current_user):
        printer_name = None
        if job.printer:
            printer_name = job.printer.name
        finish_info = compute_finish_facts(
            job.scheduled_end, job.due_date, result.print_plan.hours(job.printer_id, job.effective_duration),
            attended_cfg, zone_name
        )
        job_summaries.append(JobSummary(
            id=job.id,
            item_name=job.item_name,
            display_name=job.display_name,
            status=job.status,
            priority=job.priority,
            printer_id=job.printer_id,
            printer_name=printer_name,
            scheduled_start=job.scheduled_start,
            scheduled_end=job.scheduled_end,
            duration_hours=job.effective_duration,
            colors_list=job.colors_list,
            match_score=job.match_score,
            finish_attended=finish_info["finish_attended"],
            ready_at=finish_info["ready_at"],
            deadline_state=finish_info["deadline_state"],
        ))

    return ScheduleResult(
        success=result.success,
        run_id=run_log.id if run_log else 0,
        scheduled=result.scheduled_count,
        skipped=result.skipped_count,
        setup_blocks=result.setup_blocks,
        message=f"Scheduled {result.scheduled_count} jobs, skipped {result.skipped_count}",
        jobs=job_summaries
    )


@router.get("/scheduler/runs", response_model=list[SchedulerRunResponse], tags=["Scheduler"])
def list_scheduler_runs(
    limit: int = Query(default=30, le=100),
    current_user: dict = Depends(require_role("viewer", scope="read:jobs")),
    db: Session = Depends(get_db)
):
    """Get scheduler run history. Superadmin sees all; org admins see summary only."""
    if current_user.get("group_id"):
        # Org-scoped users: return empty — scheduler runs are system-wide operations
        return []
    return db.query(SchedulerRun).order_by(SchedulerRun.run_at.desc()).limit(limit).all()


# ──────────────────────────────────────────────
# Timeline
# ──────────────────────────────────────────────

def _timeline_prints(db, start_date, end_date, current_user, org):
    # Monitors store both space- and T-separated timestamps. A text comparison
    # would miss a print that finished on the first day of the window.
    started, ended = "pj.started_at", "pj.ended_at"
    if db.get_bind().dialect.name == "sqlite":
        started, ended = sqlite_utc_timestamp(started), sqlite_utc_timestamp(ended)
        start_date = as_utc_datetime(start_date).replace(tzinfo=None).isoformat(" ", timespec="microseconds")
        end_date = as_utc_datetime(end_date).replace(tzinfo=None).isoformat(" ", timespec="microseconds")
    mqtt_org_filter = ""
    mqtt_params = {"start_date": start_date, "end_date": end_date}
    if should_filter_org(current_user, org):
        mqtt_org_filter = "AND (p.org_id = :org OR p.org_id IS NULL OR p.shared IS TRUE)"
        mqtt_params["org"] = org
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
    mqtt_jobs_query = text(f"""
        SELECT pj.id, pj.printer_id, pj.scheduled_job_id, pj.status,
               pj.started_at, pj.ended_at, pj.remaining_minutes
        FROM print_jobs pj
        JOIN printers p ON p.id = pj.printer_id
        WHERE p.is_active IS TRUE AND {started} < :end_date
        AND ({ended} > :start_date OR (pj.ended_at IS NULL AND pj.status = 'running'))
        {mqtt_org_filter}
    """)
    prints = {}
    for row in db.execute(mqtt_jobs_query, mqtt_params).mappings():
        prints[row["id"]] = dict(
            row, started_at=as_utc_datetime(row["started_at"]),
            ended_at=as_utc_datetime(row["ended_at"]) if row["ended_at"] else None,
        )
    return prints


def _latest_attempts(db, jobs, printers_by_id):
    # Only look up visible jobs on their own active, visible printer. A retry
    # outside the window still supersedes every earlier attempt inside it.
    pairs = [
        (job.id, job.printer_id) for job in jobs
        if job.printer_id in printers_by_id and job.status in (JobStatus.PRINTING, JobStatus.COMPLETED)
    ]
    if not pairs:
        return {}
    started = "pj.started_at"
    if db.get_bind().dialect.name == "sqlite":
        started = sqlite_utc_timestamp(started)
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- internal timestamp expression, bound job and printer pairs
    query = text(f"""
        SELECT id, scheduled_job_id, status, ended_at, remaining_minutes
        FROM (
            SELECT pj.id, pj.scheduled_job_id, pj.status, pj.ended_at, pj.remaining_minutes,
                   ROW_NUMBER() OVER (PARTITION BY pj.scheduled_job_id ORDER BY {started} DESC, pj.id DESC) AS attempt
            FROM print_jobs pj
            WHERE (pj.scheduled_job_id, pj.printer_id) IN :pairs
        ) ranked WHERE attempt = 1
    """).bindparams(bindparam("pairs", expanding=True))
    return {row["scheduled_job_id"]: row for row in db.execute(query, {"pairs": pairs}).mappings()}


def _live_end(row, now):
    if row and row["status"] == "running" and row["remaining_minutes"] is not None:
        try:
            minutes = float(row["remaining_minutes"])
        except (TypeError, ValueError):
            return None
        if 0 <= minutes <= 60 * 24 * 30:
            return now + timedelta(minutes=minutes)
    return None


@router.get("/timeline", response_model=TimelineResponse, tags=["Timeline"])
def get_timeline(
    start_date: Optional[datetime] = None,
    days: float = Query(default=7, ge=0.5, le=30),
    current_user: dict = Depends(require_page("timeline", scope="read:jobs")),
    db: Session = Depends(get_db)
):
    """Get timeline view data for the scheduler."""
    if start_date is None:
        from core.farm_time import farm_day_start
        start_date = farm_day_start(db, datetime.now(timezone.utc))  # the farm's local midnight, as UTC

    end_date = start_date + timedelta(days=days)
    slot_duration = 30  # minutes

    # Get printers (org-scoped)
    org = get_org_scope(current_user)
    pq = db.query(Printer).filter(Printer.is_active.is_(True))
    if should_filter_org(current_user, org):
        pq = pq.filter((Printer.org_id == org) | (Printer.org_id == None) | (Printer.shared == True))
    printers = pq.all()
    printer_summaries = [
        PrinterSummary(
            id=p.id,
            name=p.name,
            model=p.model,
            is_active=p.is_active,
            loaded_colors=p.loaded_colors
        )
        for p in printers
    ]

    # Get scheduled/printing/completed jobs in range (org-scoped)
    jq = db.query(Job).filter(
        Job.scheduled_start.isnot(None),
        Job.scheduled_start < end_date,
        Job.scheduled_end > start_date,
        Job.status.in_([JobStatus.SCHEDULED, JobStatus.PRINTING, JobStatus.COMPLETED])
    )
    if should_filter_org(current_user, org):
        jq = jq.filter((Job.charged_to_org_id == org) | (Job.charged_to_org_id == None))
    jobs = name_jobs(db, jq.all(), current_user)

    from core.attended_hours import attended_intervals, completed_deadline, compute_finish_facts, get_attended_hours
    from core.farm_time import farm_zone_source

    attended_cfg = get_attended_hours(db)
    zone_name = farm_zone_source(db)[0]
    now_utc = datetime.now(timezone.utc)
    printers_by_id = {p.id: p for p in printers}
    prints = _timeline_prints(db, start_date, end_date, current_user, org)
    latest = _latest_attempts(db, jobs, printers_by_id)

    print_plan = real_print_times.load(db, (p.id for p in printers))
    # Build timeline slots
    slots = []
    for job in jobs:
        printer = printers_by_id.get(job.printer_id)
        if not printer:
            continue

        start, end = job.scheduled_start, job.scheduled_end
        attempt = latest.get(job.id)
        live_end = None
        tracked = None
        if attempt:
            if job.status == JobStatus.PRINTING and attempt["status"] == "running" and attempt["ended_at"] is None:
                live_end = _live_end(attempt, now_utc)
                tracked = prints.pop(attempt["id"], None)
            elif job.status == JobStatus.COMPLETED and attempt["status"] != "running" and attempt["ended_at"] is not None:
                tracked = prints.pop(attempt["id"], None)
        if tracked:
            start = tracked["started_at"]
            if job.status == JobStatus.PRINTING:
                end = live_end or max(now_utc, as_utc_datetime(job.scheduled_end))
            else:
                end = as_utc_datetime(attempt["ended_at"])
            end = max(start, end)

        if job.status in (JobStatus.SCHEDULED, JobStatus.PRINTING, JobStatus.PAUSED, JobStatus.PENDING):
            expected_end = live_end or job.scheduled_end
            finish_info = compute_finish_facts(
                expected_end, job.due_date, print_plan.hours(job.printer_id, job.effective_duration), attended_cfg, zone_name
            )
        else:
            finish_info = {"finish_attended": None, "ready_at": None,
                           "deadline_state": completed_deadline(job.status, job.actual_end, job.due_date)}

        slots.append(TimelineSlot(
            start=start,
            end=end,
            mqtt_job_id=tracked["id"] if tracked else None,
            printer_id=job.printer_id,
            printer_name=printer.name,
            job_id=job.id,
            item_name=job.item_name,
            display_name=job.display_name,
            status=job.status,
            is_setup=False,
            colors=job.colors_list,
            finish_attended=finish_info["finish_attended"],
            ready_at=finish_info["ready_at"],
            deadline_state=finish_info["deadline_state"],
        ))

    physical_names = display_names(db, 'print_job', list(prints), current_user)
    for row in prints.values():
        printer = printers_by_id.get(row["printer_id"])
        if not printer:
            continue
        start_time = row["started_at"]
        # A print can start after this request read the clock. Its bar never ends before it starts.
        end_time = max(start_time, row["ended_at"] or now_utc)
        mqtt_status = row["status"]
        if mqtt_status == "running":
            job_status = JobStatus.PRINTING
        elif mqtt_status == "completed":
            job_status = JobStatus.COMPLETED
        elif mqtt_status == "failed":
            job_status = JobStatus.FAILED
        else:
            job_status = JobStatus.COMPLETED
        mqtt_finish = {"finish_attended": None, "ready_at": None, "deadline_state": None}
        live_end = _live_end(row, now_utc)
        if live_end is not None:
            mqtt_finish = compute_finish_facts(live_end, None, None, attended_cfg, zone_name)
        slots.append(TimelineSlot(
            start=start_time,
            end=end_time,
            printer_id=row["printer_id"],
            printer_name=printer.name,
            job_id=None,
            mqtt_job_id=row["id"],
            item_name=physical_names.get(row["id"], "MQTT Print"),
            display_name=physical_names[row["id"]],
            status=job_status,
            is_setup=False,
            colors=[],
            finish_attended=mqtt_finish["finish_attended"],
            ready_at=mqtt_finish["ready_at"],
            deadline_state=None,
        ))
    attended_enabled = bool(attended_cfg.get("enabled"))
    windows = (
        [
            TimelineWindow(start=s, end=e)
            for s, e in attended_intervals(start_date, end_date, attended_cfg, zone_name)
        ]
        if attended_enabled
        else []
    )
    from core import printer_reservations as calendar
    from core import printer_availability
    schedules = printer_availability.load(db, [p.id for p in printers], start_date, end_date, zone_name)
    reservations_mode = calendar.mode()
    return TimelineResponse(
        unavailable=list(printer_availability.unavailable(schedules, start_date, end_date)),
        reservations=calendar.calendar(db, [p.id for p in printers], start_date, end_date, current_user),
        reservations_enabled=reservations_mode is not None, reservations_mode=reservations_mode, farm_timezone=zone_name,
        start_date=start_date,
        end_date=end_date,
        slot_duration_minutes=slot_duration,
        printers=printer_summaries,
        slots=slots,
        attended_hours_enabled=attended_enabled,
        attended_windows=windows,
    )
