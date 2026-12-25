"""Read-only advice for the job editor's Not before field."""
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.base import JobStatus
from core.cheapest_start import cheapest_start
from core.controlled_parts import assert_access
from core.db import get_db
from core.db_compat import as_utc_datetime
from core.energy_settings import histories
from core.energy_tariff import MAX_EXACT_DAYS
from core.farm_time import farm_zone
from core.rbac import AGENT_READ_SCOPE, AGENT_WRITE_SCOPE, check_org_access, require_any_scope, require_role
from license_manager import require_feature
from modules.jobs import not_before, power_circuits
from modules.jobs.education_guard import assert_generic_job_mutation_allowed
from modules.jobs.models import Job
from modules.models_library.services import saved_pricing_config

router = APIRouter(prefix="/jobs", tags=["Jobs"])


def _watts(db, printer_id, configured_watts):
    if printer_id is not None and power_circuits.enabled():
        watts = db.scalar(text("SELECT print_watts FROM power_circuit_printers WHERE printer_id=:pid"),
                          {"pid": printer_id})
        if watts is not None:
            return watts, "circuit"
    return (configured_watts, "pricing") if configured_watts is not None else (None, None)


@router.get("/{job_id}/cheapest-start")
def get_cheapest_start(
    job_id: int,
    current_user: dict = Depends(require_role("viewer")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE, AGENT_READ_SCOPE, "read:jobs")),
    db: Session = Depends(get_db),
):
    require_feature("auto_planning")
    job = db.query(Job).filter(Job.id == job_id).first()
    if not job or not check_org_access(current_user, job.charged_to_org_id):
        raise HTTPException(status_code=404, detail="Job not found")
    assert_access(db, "job", job_id, current_user)

    result = dict(reason=None, start=None, latest_start=None, hours=None, price_now=None,
                  price_at_start=None, saving=None, watts=None, watts_source=None)
    try:
        assert_generic_job_mutation_allowed(db, job_id)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return {**result, "reason": "not_editable"}
    if job.status not in (JobStatus.PENDING, JobStatus.SCHEDULED):
        return {**result, "reason": "not_waiting"}
    hours = job.known_duration
    if not hours or hours <= 0:
        return {**result, "reason": "duration_unknown"}
    if hours > 24 * MAX_EXACT_DAYS:
        return {**result, "reason": "too_long"}
    result["hours"] = hours
    versions, _ = histories(db)
    if not versions or not (versions[-1]["weekday"] or versions[-1]["weekend"]):
        return {**result, "reason": "no_tariff"}

    now = as_utc_datetime(not_before.now_utc())
    latest = None
    if job.due_date is not None:
        latest = as_utc_datetime(job.due_date) - timedelta(hours=hours)
        result["latest_start"] = latest
        if latest <= now:
            return {**result, "reason": "no_slack"}

    config, configured = saved_pricing_config(db)
    choice = cheapest_start(versions[-1:], farm_zone(db), now, hours, config.get("electricity_rate", 0.0), latest)
    result["price_now"] = choice.price_now
    if choice.start is None:
        return {**result, "reason": "now_is_cheapest"}
    watts, source = _watts(db, job.printer_id, config.get("printer_wattage") if configured else None)
    if watts is not None:
        result["saving"] = watts / 1000 * hours * (choice.price_now - choice.price_at_start)
    return {**result, "start": choice.start, "price_at_start": choice.price_at_start,
            "watts": watts, "watts_source": source}
