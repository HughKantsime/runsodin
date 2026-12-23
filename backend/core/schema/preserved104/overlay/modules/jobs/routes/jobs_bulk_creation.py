"""Create jobs in bulk or across multiple printers."""

from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from core.base import JobStatus
from core.db import get_db
from core.dependencies import log_audit
from core.budgets import admission_settings, admit_budget
from core.quota import charge_job_quota, remember_job_charge
from core.rbac import check_org_write, require_action
from modules.jobs.education_guard import assert_generic_model_reference_allowed
from modules.jobs.models import Job
from modules.jobs.not_before import apply_priced_due_hold
from modules.jobs.pinning import _target_columns, _target_printer_id, require_active_pin_printer
from modules.jobs.queue_creation import (
    JobBatchRequest,
    _deliver_queue_entries,
    _stage_prospective_queue_job,
    _stage_queue_entries,
)
from modules.jobs.schemas import JobCreate, JobResponse
from modules.models_library.models import Model
from modules.printers.models import Printer

class BudgetWarningJob(JobResponse):
    budget_warning: str


router = APIRouter(prefix="/jobs", tags=["Jobs"])


@router.post("/bulk", response_model=List[BudgetWarningJob | JobResponse], status_code=status.HTTP_201_CREATED, tags=["Jobs"])
def create_jobs_bulk(jobs: List[JobCreate], current_user: dict = Depends(require_action("jobs.create", scope="write:jobs")), db: Session = Depends(get_db)):
    """Create multiple jobs at once."""
    from modules.models_library.services import calculate_job_cost

    from core.controlled_request import authorize_references
    authorize_references(db, current_user, [job.model_dump() for job in jobs])
    # Pre-load org settings for default filament
    org_settings = {}
    if current_user and current_user.get("group_id"):
        from core.registry import registry
        _org_provider = registry.get_provider("OrgSettingsProvider")
        if _org_provider:
            org_settings = _org_provider.get_org_settings(db, current_user["group_id"])

    # Preflight every Education boundary before quota mutation or job staging.
    pinned = []
    for job in jobs:
        assert_generic_model_reference_allowed(db, job.model_id)
        pinned.append(_target_printer_id(db, current_user, job.printer_id, job.target_type, job.target_filter))
    db_jobs = []
    for job, pinned_printer_id in zip(jobs, pinned):
        estimated_cost, suggested_price, _ = (None, None, None)
        if job.model_id:
            estimated_cost, suggested_price, _ = calculate_job_cost(db, model_id=job.model_id, planned_start=job.not_before)

        effective_filament_type = job.filament_type
        effective_colors = job.colors_required
        if not effective_filament_type and org_settings.get("default_filament_type"):
            effective_filament_type = org_settings["default_filament_type"]
        if not effective_colors and org_settings.get("default_filament_color"):
            effective_colors = org_settings["default_filament_color"]

        db_job = Job(
            item_name=job.item_name,
            model_id=job.model_id,
            quantity=job.quantity,
            priority=job.priority,
            duration_hours=job.duration_hours,
            colors_required=effective_colors,
            filament_type=effective_filament_type,
            notes=job.notes,
            hold=job.hold,
            status=JobStatus.PENDING,
            estimated_cost=estimated_cost,
            suggested_price=suggested_price,
            charged_to_user_id=current_user.get("id") if current_user else None,
            charged_to_org_id=current_user.get("group_id") if current_user else None,
            due_date=job.due_date,
            not_before=job.not_before,
            required_tags=job.required_tags or [],
            **_target_columns(job, pinned_printer_id),
        )
        db_jobs.append(db_job)

    group_id = current_user.get("group_id")
    due_held = any(job.hold_start_until_due for job in jobs)
    settings = None
    staged_ids = ()
    if due_held:
        from modules.jobs import real_print_times
        print_plan = real_print_times.load(db, pinned)
        if any(job.model_id for job in jobs):
            settings = admission_settings(db, group_id)
        for db_job, job in zip(db_jobs, jobs):
            _stage_prospective_queue_job(db, db_job, current_user)
            apply_priced_due_hold(db, db_job, job.hold_start_until_due, print_plan=print_plan)
        db.flush()
        staged_ids = tuple(job.id for job in db_jobs)
    prices = [job.estimated_cost for job in db_jobs if job.estimated_cost is not None]
    warning = admit_budget(db, current_user, group_id, round(sum(prices), 8) if prices else None,
                           prepared_settings=settings, exclude_jobs=staged_ids)
    charge = charge_job_quota(db, current_user, len(jobs))
    if not due_held:
        for db_job in db_jobs:
            _stage_prospective_queue_job(db, db_job, current_user)

    db.flush()
    remember_job_charge(db, charge, [job.id for job in db_jobs])
    for job in db_jobs:
        log_audit(db, "job.created", "job", job.id, {"status": str(JobStatus.PENDING)})
    plans = _stage_queue_entries(db, db_jobs, current_user)
    db.commit()
    _deliver_queue_entries(db, plans)
    for job in db_jobs:
        db.refresh(job)
        if warning:
            job.budget_warning = warning["budget_warning"]
    return db_jobs


@router.post("/batch", tags=["Jobs"])
def create_jobs_batch(
    body: JobBatchRequest,
    current_user: dict = Depends(require_action("jobs.create", scope="write:jobs")),
    db: Session = Depends(get_db),
):
    """Send the same job to multiple printers at once (batch production).

    Creates one job per printer_id and returns all created jobs.
    """
    from modules.models_library.services import calculate_job_cost

    from core.controlled_request import authorize_references
    authorize_references(db, current_user, body.model_dump())
    if not body.printer_ids:
        raise HTTPException(status_code=400, detail="printer_ids cannot be empty")
    if len(body.printer_ids) > 50:
        raise HTTPException(status_code=400, detail="Maximum 50 printers per batch")
    if len(set(body.printer_ids)) != len(body.printer_ids):
        raise HTTPException(status_code=400, detail="printer_ids must be unique")
    if body.model_id is not None:
        model = db.query(Model).filter(Model.id == body.model_id).first()
        if model is None or not check_org_write(current_user, model.org_id, operate=True):
            raise HTTPException(status_code=404, detail="Model not found")
    assert_generic_model_reference_allowed(db, body.model_id)

    # Validate all printers exist and are accessible
    printers = db.query(Printer).filter(Printer.id.in_(body.printer_ids)).all()
    accessible = {p.id: p for p in printers if check_org_write(current_user, p.org_id, operate=True) or p.shared}
    missing = set(body.printer_ids) - accessible.keys()
    if missing:
        raise HTTPException(status_code=400, detail=f"Printer IDs not found: {sorted(missing)}")
    for pid in body.printer_ids:
        require_active_pin_printer(accessible[pid])

    estimated_cost, suggested_price = None, None
    if body.model_id:
        estimated_cost, suggested_price, _ = calculate_job_cost(db, model_id=body.model_id)

    warning = admit_budget(db, current_user, current_user.get("group_id"), estimated_cost, len(body.printer_ids))
    charge = charge_job_quota(db, current_user, len(body.printer_ids))
    created = []
    for pid in body.printer_ids:
        db_job = Job(
            item_name=body.item_name,
            model_id=body.model_id,
            quantity=1,
            priority=body.priority,
            printer_id=pid,
            # Sending a job to chosen printers is an explicit choice: pin each copy.
            target_type="specific", target_filter=str(pid),
            duration_hours=body.duration_hours,
            colors_required=body.colors_required,
            filament_type=body.filament_type,
            notes=body.notes,
            hold=body.queue_only,
            status=JobStatus.PENDING,
            estimated_cost=estimated_cost,
            suggested_price=suggested_price,
            charged_to_user_id=current_user.get("id"),
            charged_to_org_id=current_user.get("group_id"),
            submitted_by=current_user.get("id"),
        )
        _stage_prospective_queue_job(db, db_job, current_user)
        created.append(db_job)

    db.flush()
    remember_job_charge(db, charge, [job.id for job in created])
    plans = _stage_queue_entries(db, created, current_user)
    db.commit()
    _deliver_queue_entries(db, plans)
    return [{"id": j.id, "printer_id": j.printer_id, "status": j.status.value if hasattr(j.status, 'value') else str(j.status), **warning} for j in created]
