"""The jobs module's cross-module service boundary.

Other modules (monitors, dispatch, education, notifications, printers) change a
job's status and react to printer deletion only through these names; the
implementations live in modules.jobs.state_machine and modules.jobs.pinning.
Education queue reads and ordering use this same boundary so scheduling and
dispatch share the jobs-owned rank and head-of-queue policy.
"""
import logging
from contextlib import contextmanager

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError

from core.log_redaction import redact_text
from core.rbac import require_action
from modules.jobs.serials import allocate_for_completion, order_line_serials, order_line_piece_groups
from modules.jobs.serial_records import find_piece, job_pieces, owner_access, piece_record, print_facts, visible_piece_references
from modules.jobs.occupancy import immediate_booking, lock_booking_job, lock_booking_printer, sqlite_writer
from modules.jobs import auto_plan, not_before, power_circuits, real_print_times
from modules.jobs.manual_run import adopt_at_end
from modules.jobs.completion_materials import completion_session, deduct_manual_print_end
from modules.jobs.scheduler_job_order import KEY as JOB_ORDER_KEY, QUEUE_ORDER_SQL, ordered_jobs, row_duration, load_job_order, get_job_order, set_job_order
from modules.jobs.education_order import education_order, waiting_rows, ordered_waiting, ordered_waiting_for_printers, head_refusal
from modules.jobs.pinning import (
    clear_pins_for_deleted_printer,
    job_pin,
    move_destination_refusal,
    require_active_pin_printer,
)
from modules.jobs.state_machine import Expr, TransitionError, transition_job, transition_result
from modules.jobs.write_access import require_job_write
from modules.jobs.education_guard import EDUCATION_UNAVAILABLE
from modules.jobs.print_failure import PRINT_REFUSALS

__all__ = ["EDUCATION_UNAVAILABLE", "PRINT_REFUSALS", "immediate_booking", "lock_booking_job", "lock_booking_printer", "sqlite_writer", "JOB_ORDER_KEY", "QUEUE_ORDER_SQL", "ordered_jobs", "row_duration", "load_job_order", "get_job_order", "set_job_order", "find_piece", "job_pieces", "owner_access", "piece_record", "print_facts", "visible_piece_references", "order_line_piece_groups", "order_line_serials", "allocate_for_completion", "auto_plan", "power_circuits", "real_print_times", "not_before", "require_job_write", "hold_before_start", "clear_job_links", "deleting_job_links", "rollback_on_integrity_error", "JobLinkConflict", "delete_org_jobs", "education_order", "waiting_rows", "ordered_waiting", "ordered_waiting_for_printers", "job_pin", "head_refusal", "Expr", "TransitionError", "clear_pins_for_deleted_printer", "move_destination_refusal", "require_active_pin_printer", "transition_job", "transition_result"]


def hold_before_start(db, job_id):
    """Set the ordinary scheduling hold only while a job is still waiting."""
    # Plain SQL that names its one column: the job status census refuses ORM bulk updates on jobs.
    return db.execute(text(
        "UPDATE jobs SET hold = TRUE WHERE id = :id AND actual_start IS NULL "
        "AND status IN ('submitted', 'pending', 'scheduled')"
    ), {"id": job_id}).rowcount == 1


def clear_job_links(db, job_ids):
    """Apply the current FK actions to locked jobs, including on older databases."""
    ids = bindparam("ids", expanding=True)
    db.execute(text("DELETE FROM alerts WHERE job_id IN :ids").bindparams(ids), {"ids": job_ids})
    db.execute(text("DELETE FROM piece_serials WHERE job_id IN :ids").bindparams(ids), {"ids": job_ids})
    db.execute(text("UPDATE spool_usage SET job_id=NULL WHERE job_id IN :ids").bindparams(ids), {"ids": job_ids})


class JobLinkConflict(Exception):
    def __init__(self, job_ids, cause):
        self.job_ids = job_ids[:20]
        self.cause = cause

    def response(self, db, path):
        db.rollback()
        # PostgreSQL's DETAIL can contain row data. Log only the primary message.
        diagnostic = getattr(self.cause.orig, "diag", None)
        reason = getattr(diagnostic, "message_primary", None) or str(self.cause.orig).partition("\n")[0]
        logging.getLogger("odin.api").warning("Job deletion blocked: path=%s job_ids=%s: %s",
                                              path, self.job_ids, redact_text(reason))
        return JSONResponse(status_code=409, content={
            "code": "job_has_linked_records",
            "message": "This job has linked records and cannot be deleted.",
        })


@contextmanager
def deleting_job_links(db, job_ids):
    try:
        from core.quota import forget_job_quota, release_job_quota
        from modules.jobs.models import Job
        # Jobs first, then their quota receipts: the same order a start or cancel takes them in (PostgreSQL).
        for start in range(0, len(job_ids), 500):
            db.query(Job.id).filter(Job.id.in_(job_ids[start:start + 500])).order_by(Job.id).with_for_update().all()
        for job_id in job_ids:
            release_job_quota(db, job_id)
            forget_job_quota(db, job_id)
        for start in range(0, len(job_ids), 500):
            clear_job_links(db, job_ids[start:start + 500])
        yield
    except IntegrityError as exc:
        raise JobLinkConflict(job_ids, exc) from exc


@contextmanager
def rollback_on_integrity_error(db):
    try:
        yield
    except IntegrityError:
        # SQLite leaves the transaction open when a deferred constraint fails at commit.
        db.rollback()
        raise


def delete_org_jobs(db, org_id):
    """Remove owned jobs and their cascading history. Return the number removed."""
    from modules.jobs.models import Job
    from core.print_attempts import clear_job_attempts, sqlalchemy_runner
    from core.controlled_parts import assert_group_deletable
    assert_group_deletable(db, org_id)
    from core.controlled_deletion import controlled_job_ids, redact_job_history_ids
    owned = db.query(Job.id).filter(Job.charged_to_org_id == org_id).order_by(Job.id).with_for_update()
    job_ids = [row.id for row in owned]
    restricted = controlled_job_ids(db, job_ids)
    for job_id in job_ids:
        from core.traceability_delivery import prepare_job_deletion
        prepare_job_deletion(db, job_id)
        clear_job_attempts(sqlalchemy_runner(db), job_id)
    with deleting_job_links(db, job_ids):
        removed = db.execute(text('DELETE FROM jobs WHERE charged_to_org_id=:org'), {'org':org_id})
    if removed.rowcount != len(job_ids):
        db.rollback()
        raise HTTPException(409, "The job list changed. Try again.")
    redact_job_history_ids(db, restricted)
    return removed.rowcount


def viewer_approval_required(db, user):
    if not user or user.get("role") != "viewer":
        return False
    from core.models import SystemConfig
    setting = db.query(SystemConfig).filter(SystemConfig.key == "require_job_approval").first()
    if not setting or setting.value not in (True, "true", "True", "1"):
        return False
    from core.license_manager import require_feature
    require_feature("job_approval")
    return True


require_scheduler_run = require_action("jobs.create", scope="write:jobs")


def assign_quick_print(db, job_id, current_user):
    """Run normal queue assignment after admission commits and report this job's outcome."""
    from core.base import JobStatus
    from modules.jobs.models import Job
    from core.printer_display_facts import may_read
    from modules.jobs.list_query import visible_jobs_query
    from modules.jobs.scheduler import run_scheduler

    try:
        require_scheduler_run(None, current_user, db)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        return {"status": "pending", "waiting_reason": "Waiting for the next scheduler run.", "also_scheduled": 0}

    unavailable = "The scheduler could not run just now."
    try:
        result = run_scheduler(db)
    except Exception as exc:
        db.rollback()
        logging.getLogger("odin.api").warning("Quick Print scheduler failed for job %s (%s)", job_id, type(exc).__name__)
        result = None

    job = db.get(Job, job_id, populate_existing=True)
    also_scheduled = 0
    if result and may_read(current_user, "jobs"):
        other_ids = [a.job_id for a in result.assignments if a.job_id != job_id]
        if other_ids:
            also_scheduled = visible_jobs_query(db, current_user).filter(Job.id.in_(other_ids)).count()
    if job is not None and job.status == JobStatus.SCHEDULED:
        return {"status": "scheduled", "printer_id": job.printer_id, "printer_name": job.printer.name,
                "also_scheduled": also_scheduled}
    reason = result.waiting_reasons.get(job_id, unavailable) if result else unavailable
    details = result.skip_details.get(job_id) if result else None
    return {"status": "pending", "waiting_reason": reason, "also_scheduled": also_scheduled,
            **({"waiting_details": details} if details else {})}


def scheduler_material_modes():
    """Service-layer entry for other modules (settings): the allowed scheduler material modes."""
    from modules.jobs.scheduler_materials import MODES
    return MODES


def scheduler_material_mode(db):
    from modules.jobs.scheduler_materials import get_mode
    return get_mode(db)


def set_scheduler_material_mode(db, mode):
    from modules.jobs.scheduler_materials import set_mode
    return set_mode(db, mode)


def printer_matches_sliced_model(printer, required_model):
    """Service-layer entry for other modules: the scheduler's own "is this the printer model the
    file was sliced for" rule (scheduler._same_printer_model on scheduler._printer_identity)."""
    from modules.jobs.scheduler import _printer_identity, _same_printer_model
    return _same_printer_model(_printer_identity(printer), required_model)


def job_actual_costs(db, jobs, config, user):
    """Service-layer entry for other modules (reporting): {job_id: cost_actual result} for jobs
    the caller has already been allowed to see, with a fixed number of statements per 500 jobs."""
    from modules.jobs.cost_actual import cost_actual, load_attempts
    attempts = load_attempts(db, [job.id for job in jobs], user)
    from core.energy_settings import histories
    from core.farm_time import farm_zone
    tariffs, _ = histories(db)
    zone = farm_zone(db) if tariffs else None
    return {job.id: cost_actual(attempts[job.id], config, job.quantity_on_bed, tariffs=tariffs, zone=zone)
            for job in jobs}


def job_export_energy(db, jobs, user):
    """(figures by job id, whether a carbon intensity has been entered).

    Figures are None on farms without energy settings, which retains the original export format.
    Carbon is a column only once an intensity exists: time-of-day prices alone add energy, not carbon."""
    from core.energy_settings import histories
    from modules.jobs.cost_actual import attempt_energy, load_attempts
    from modules.models_library.services import saved_pricing_config
    tariffs, intensities = histories(db)
    if not tariffs and not intensities:
        return None, False
    config, configured = saved_pricing_config(db)
    wattage = config.get("printer_wattage") if configured else None
    attempts = load_attempts(db, [job.id for job in jobs], user)
    return {key: attempt_energy(rows, wattage, intensities) for key, rows in attempts.items()}, bool(intensities)


def check_filament_correction(db, print_id, user, *, lock):
    """Use the same access, terminal state and dispatch checks as print corrections."""
    from .print_failure import _load, _settled, locked_print
    row, job, archives = locked_print(db, print_id, user)[:3] if lock else _load(db, print_id, user)
    _settled(db, row, job, archives, filament=True)
    return row


def planning_skipped_hours(printer, now, hours):
    from modules.jobs.scheduler_planning import _long_offline
    return hours if _long_offline(printer, now, hours) else None


def last_print_outcomes(db, printers, user):
    from .print_failure import last_print_outcomes as read_outcomes
    return read_outcomes(db, printers, user)


def recovery_printers(db, printers, actor):
    from .display_facts import recovery_printers as read_recovery
    return read_recovery(db, printers, actor)


def annotate_print_failures(db, rows, *, archive=False, user=None):
    from .print_failure import annotate
    return annotate(db, rows, archive=archive, user=user)


def visible_job_names(db, user, job_ids):
    """Apply queue visibility and the submission audience before naming shared spool usage."""
    from core.display_names import display_names
    from core.education_archive_audience import _BASE_SELECT, _SUBMISSION_AUDIENCE
    from core.rbac import _is_platform_superadmin
    from modules.jobs.list_query import visible_jobs_query
    from modules.jobs.models import Job
    ids = visible_jobs_query(db, user).with_entities(Job.id).filter(Job.id.in_(job_ids))
    if not _is_platform_superadmin(user):
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant Education projection and audience, bound principal
        ids = ids.filter(text(
            "(NOT EXISTS (SELECT 1 FROM education_submissions es WHERE es.job_id=jobs.id) OR EXISTS ("
            + _BASE_SELECT + " WHERE s.job_id=jobs.id AND s.org_id=:org_id AND (" + _SUBMISSION_AUDIENCE + ")))"
        )).params(org_id=user.get('group_id'), user_id=user.get('id'), is_admin=int(user.get('role') == 'admin'))
    return display_names(db, 'job', [row.id for row in ids], user, visibility_checked=True)
