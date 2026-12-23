"""O.D.I.N. — Scheduler & Timeline Routes"""

from core.rbac import should_filter_org, require_page

# Domain: jobs
# Depends on: core, printers, inventory, organizations
# Owns tables: scheduler_runs

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import text
from typing import Optional
from datetime import datetime, timedelta, timezone
import logging

from core.display_names import name_jobs, display_names
from core.db import get_db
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
    jobs = jq.all()

    from core.attended_hours import attended_intervals, completed_deadline, compute_finish_facts, get_attended_hours
    from core.farm_time import farm_zone_source
    from modules.printers.services import running_job_ends

    attended_cfg = get_attended_hours(db)
    zone_name = farm_zone_source(db)[0]
    now_utc = datetime.now(timezone.utc)
    printing_pairs = [(j.id, j.printer_id) for j in jobs if j.status == JobStatus.PRINTING]
    live_ends = running_job_ends(db, printing_pairs, now=now_utc) if printing_pairs else {}

    print_plan = real_print_times.load(db, (p.id for p in printers))
    # Build timeline slots
    slots = []
    for job in name_jobs(db, jobs, current_user):
        if job.printer_id is None:
            continue

        printer = next((p for p in printers if p.id == job.printer_id), None)
        if not printer:
            continue

        if job.status in (JobStatus.SCHEDULED, JobStatus.PRINTING, JobStatus.PAUSED, JobStatus.PENDING):
            expected_end = live_ends.get(job.id) if job.status == JobStatus.PRINTING else None
            if expected_end is None:
                expected_end = job.scheduled_end
            finish_info = compute_finish_facts(
                expected_end, job.due_date, print_plan.hours(job.printer_id, job.effective_duration), attended_cfg, zone_name
            )
        else:
            finish_info = {"finish_attended": None, "ready_at": None,
                           "deadline_state": completed_deadline(job.status, job.actual_end, job.due_date)}

        slots.append(TimelineSlot(
            start=job.scheduled_start,
            end=job.scheduled_end,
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


    # Add MQTT-tracked print jobs to timeline (org-scoped)
    mqtt_org_filter = ""
    mqtt_params = {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()}
    if should_filter_org(current_user, org):
        mqtt_org_filter = "AND (p.org_id = :org OR p.org_id IS NULL OR p.shared IS TRUE)"
        mqtt_params["org"] = org
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
    mqtt_jobs_query = text(f"""
        SELECT pj.*
        FROM print_jobs pj
        JOIN printers p ON p.id = pj.printer_id
        WHERE pj.started_at < :end_date
        AND (pj.ended_at > :start_date OR (pj.ended_at IS NULL AND pj.status = 'running'))
        {mqtt_org_filter}
    """)
    mqtt_jobs = db.execute(mqtt_jobs_query, mqtt_params).fetchall()

    physical_names = display_names(db, 'print_job', [row._mapping['id'] for row in mqtt_jobs], current_user)
    for mj in mqtt_jobs:
        row = dict(mj._mapping)
        printer = next((p for p in printers if p.id == row["printer_id"]), None)
        if not printer:
            continue
        start_time = datetime.fromisoformat(row["started_at"])
        end_time = datetime.fromisoformat(row["ended_at"]) if row["ended_at"] else datetime.now(timezone.utc)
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
        if mqtt_status == "running" and row.get("remaining_minutes") is not None:
            try:
                rem = float(row["remaining_minutes"])
                if 0 <= rem <= 60 * 24 * 30:
                    mqtt_finish = compute_finish_facts(
                        now_utc + timedelta(minutes=rem), None, None, attended_cfg, zone_name
                    )
            except (TypeError, ValueError):
                pass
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
