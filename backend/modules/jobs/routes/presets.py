"""Print presets, failure reasons, config, and print-job tracking."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from operator import itemgetter

from core.budgets import admit_budget
from core.quota import charge_job_quota, remember_job_charge

from core.rbac import should_filter_org, require_action

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import bindparam, text
from typing import Optional, List
from datetime import datetime as dt, timezone
import logging
import json

from core.print_history import PRINTER_NAME, PRINTER_VISIBLE
from core.print_outcomes import PRINT_FAILED_SQL, PRINT_STOPPED_SQL, PRINT_DID_NOT_COMPLETE_SQL
from core.db import get_db
from core.rbac import require_role, get_org_scope, _get_org_filter
from modules.jobs.paused_time import END_GRACE, paused_time
from modules.jobs.models import Job, PrintPreset
from modules.models_library.models import Model
from modules.jobs.schemas import JobResponse
from core.models import SystemConfig
from license_manager import require_feature

log = logging.getLogger("odin.api")

router = APIRouter(tags=["Jobs"])


FAILURE_REASONS = [
    {"value": "spaghetti", "label": "Spaghetti / Detached"},
    {"value": "adhesion", "label": "Bed Adhesion Failure"},
    {"value": "clog", "label": "Nozzle Clog"},
    {"value": "layer_shift", "label": "Layer Shift"},
    {"value": "stringing", "label": "Excessive Stringing"},
    {"value": "warping", "label": "Warping / Curling"},
    {"value": "filament_runout", "label": "Filament Runout"},
    {"value": "filament_tangle", "label": "Filament Tangle"},
    {"value": "power_loss", "label": "Power Loss"},
    {"value": "firmware_error", "label": "Firmware / HMS Error"},
    {"value": "user_cancelled", "label": "User Cancelled"},
    {"value": "other", "label": "Other"},
]


# ──────────────────────────────────────────────
# Failure reasons
# ──────────────────────────────────────────────

@router.get("/failure-reasons", tags=["Jobs"])
async def get_failure_reasons(current_user: dict = Depends(require_role("viewer", scope="read:jobs"))):
    """List available failure reason categories."""
    return FAILURE_REASONS


# ──────────────────────────────────────────────
# Config: require-job-approval
# ──────────────────────────────────────────────

@router.get("/config/require-job-approval", tags=["Config"])
def get_approval_setting(current_user: dict = Depends(require_role("viewer", scope="read:jobs")), db: Session = Depends(get_db)):
    """Get the current job approval requirement setting."""
    config = db.query(SystemConfig).filter(SystemConfig.key == "require_job_approval").first()
    enabled = False
    if config and config.value in (True, "true", "True", "1"):
        enabled = True
    return {"require_job_approval": enabled}


@router.put("/config/require-job-approval", tags=["Config"])
def set_approval_setting(body: dict, db: Session = Depends(get_db), current_user: dict = Depends(require_action("settings.edit"))):
    """Toggle the job approval requirement. Admin only. Requires Education tier."""
    require_feature("job_approval")
    enabled = body.get("enabled", False)
    config = db.query(SystemConfig).filter(SystemConfig.key == "require_job_approval").first()
    if config:
        config.value = "true" if enabled else "false"
    else:
        config = SystemConfig(key="require_job_approval", value="true" if enabled else "false")
        db.add(config)
    db.commit()
    return {"require_job_approval": enabled}


# ──────────────────────────────────────────────
# Print jobs (MQTT-tracked)
# ──────────────────────────────────────────────

# Both history queries expose these columns. Maintenance counters stay internal.
PRINT_JOB_PUBLIC_COLUMNS = """
    pj.id, p.id AS printer_id, pj.job_id, pj.filename, pj.job_name, pj.started_at, pj.ended_at,
    pj.status, pj.progress_percent, pj.remaining_minutes, pj.total_layers, pj.current_layer,
    pj.bed_temp_target, pj.nozzle_temp_target, pj.filament_slots, pj.error_code, pj.scheduled_job_id,
    pj.created_at, pj.model_revision_id, pj.print_duration_seconds, pj.filament_used_g,
    pj.spool_snapshot, pj.observed_received_at, pj.economic_uid, pj.economic_birth_nonce
"""


def _print_date(value, name):
    if value is None:
        return None
    try:
        parsed = dt.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise HTTPException(422, f"{name} must be a date or date-time, for example 2026-11-01 or 2026-11-01T00:00:00Z.") from None


@router.get("/print-jobs", tags=["Print Jobs"], responses={
    200: {"headers": {"X-Total-Count": {"description": "Visible records matching the filters before paging.",
                                       "schema": {"type": "integer"}}}},
})
def get_print_jobs(
    response: Response,
    printer_id: Optional[int] = None,
    status: Optional[str] = None,
    limit: int = Query(50, description="Records per page, from 1 to 1000."),
    job_id: Optional[int] = None,
    org_id: Optional[int] = None,
    started_after: Optional[str] = Query(None, description="Inclusive start date or date-time; no offset means UTC."),
    started_before: Optional[str] = Query(None, description="Exclusive start date or date-time; no offset means UTC."),
    ended_after: Optional[str] = Query(None, description="Inclusive end date or date-time; excludes unknown ends; no offset means UTC."),
    ended_before: Optional[str] = Query(None, description="Exclusive end date or date-time; excludes unknown ends; no offset means UTC."),
    days: Optional[str] = Query(None, include_in_schema=False),
    offset: int = Query(0, description="Records to skip, 0 or more."),
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_role("viewer", scope="read:jobs")),
):
    """Print history, newest start instant then newest id first, as a bare array.

    Dates mean midnight UTC. After bounds are inclusive; before bounds are exclusive.
    X-Total-Count reports the visible matching records before limit and offset.

    duration_minutes includes waiting time. paused_seconds counts whole seconds
    ODIN saw the print paused. Zero means no pause has ended yet. For a running
    print, add the time since paused_since (UTC) if a pause is still open.
    Both fields are null for older prints, unverified times, a missed start,
    or a detected monitor restart or failed log write during the print.
    Both fields are also null if ODIN's offline check found the printer offline
    while the print was in progress. ODIN checks every 30 seconds and treats a
    printer as offline if it reports a disconnect or sends no reading for about
    90 seconds. ODIN can miss a loss of contact that lasts less than about two
    minutes or begins and ends while the ODIN web service is down. A pause that
    starts and ends during a missed outage is not counted.
    ODIN applies observations as they arrive, so the last pause can change the
    total just after the print ends.
    """
    if days is not None:
        raise HTTPException(422, "The days parameter is unsupported. Use started_after or ended_after to choose the date range.")
    if not 1 <= limit <= 1000:
        raise HTTPException(422, "limit must be between 1 and 1000.")
    if offset < 0:
        raise HTTPException(422, "offset must be 0 or more.")
    dates = {name: _print_date(value, name) for name, value in (
        ('started_after', started_after), ('started_before', started_before),
        ('ended_after', ended_after), ('ended_before', ended_before))}
    for prefix in ('started', 'ended'):
        after, before = dates[prefix + '_after'], dates[prefix + '_before']
        if after is not None and before is not None and after > before:
            raise HTTPException(422, f"{prefix}_after must not be later than {prefix}_before.")
    jobs, total = _print_jobs(db, current_user, printer_id=printer_id, status=status,
                              limit=limit, job_id=job_id, org_id=org_id, dates=dates, offset=offset)
    response.headers['X-Total-Count'] = str(total)
    return jobs


def _print_jobs(db, current_user, *, printer_id=None, status=None, limit=50,
                job_id=None, org_id=None, dates=None, offset=0):
    """Shared list/detail read with ordinary Python defaults."""
    org = _get_org_filter(current_user, org_id)
    from core.energy_settings import histories
    from core.energy_tariff import carbon_grams
    from modules.archives.services import archive_visibility
    tariffs, intensities = histories(db)
    archive_filter, params = archive_visibility(current_user) if tariffs or intensities else ("1=1", {})
    # Build query dynamically
    sql = f"""
        SELECT {PRINT_JOB_PUBLIC_COLUMNS}, pj.printer_id AS history_printer_id, {PRINTER_NAME} as printer_name,
               rp.value as restart_record, rq.value as restart_question,
               (SELECT a.energy_kwh FROM print_archives a WHERE a.print_job_id = pj.id
                AND a.energy_kwh IS NOT NULL AND ({archive_filter}) ORDER BY a.id LIMIT 1) AS energy_kwh,
               (SELECT a.energy_cost FROM print_archives a WHERE a.print_job_id = pj.id
                AND a.energy_kwh IS NOT NULL AND ({archive_filter}) ORDER BY a.id LIMIT 1) AS energy_cost
        FROM print_jobs pj
        LEFT JOIN printers p ON p.id = pj.printer_id
        LEFT JOIN system_config rp ON rp.key = 'restart_print:' || CAST(pj.id AS TEXT)
        LEFT JOIN system_config rq ON rq.key = 'restart_question:' || CAST(p.id AS TEXT)
        WHERE 1=1
    """

    if should_filter_org(current_user, org):
        sql += " AND " + PRINTER_VISIBLE
        params["org"] = org
    if printer_id is not None:
        sql += " AND p.id = :printer_id"
        params["printer_id"] = printer_id
    if job_id is not None:
        sql += " AND pj.id = :job_id"
        params["job_id"] = job_id
    if status == "did_not_complete":
        sql += " AND " + PRINT_DID_NOT_COMPLETE_SQL.format(prefix="pj.")
    elif status is not None:
        sql += " AND pj.status = :status"
        params["status"] = status

    sqlite = db.get_bind().dialect.name == 'sqlite'
    for name, value in (dates or {}).items():
        if value is None:
            continue
        column = 'pj.started_at' if name.startswith('started_') else 'pj.ended_at'
        operator = '>=' if name.endswith('_after') else '<'
        expression = f'datetime({column})' if sqlite else column
        bound = f'datetime(:{name})' if sqlite else f':{name}'
        sql += f" AND {expression} {operator} {bound}"
        # PostgreSQL stores these columns as timestamp with time zone: an aware bound is exact in any session time zone.
        params[name] = value.isoformat() if sqlite else value

    order = 'datetime(pj.started_at)' if sqlite else 'pj.started_at'
    from core.controlled_parts import any_controlled_data
    if any_controlled_data(db):
        # A print inherits its scheduled job's live or deleted-job audience rule.
        from core.controlled_history import media_visibility
        from core.controlled_parts import _audience
        visible, bindings = media_visibility(current_user, 'pj.scheduled_job_id')
        # Item policy also honors retained orphan marks from older databases.
        direct, _ = _audience(current_user, 'SELECT audience_id FROM controlled_jobs cp '
                             'WHERE cp.job_id=pj.scheduled_job_id')
        sql += " AND (" + visible + ") AND (" + direct + ")"
        params.update(bindings)
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — sql is assembled from fixed fragments in this function, PRINT_DID_NOT_COMPLETE_SQL and the audience predicates of core.controlled_history/controlled_parts; every value is a bound parameter.
    total = db.execute(text("SELECT COUNT(*) FROM (" + sql + ") AS matching"), params).scalar_one()

    sql += f" ORDER BY {order} DESC, pj.id DESC LIMIT :limit OFFSET :offset"
    params.update(limit=limit, offset=offset)
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — same fixed fragments plus a fixed ORDER BY column; limit and offset are bound.
    result = db.execute(text(sql), params).fetchall()

    jobs = []
    for row in result:
        job = dict(row._mapping)
        if tariffs or intensities:
            job["carbon_g"] = carbon_grams(intensities, job["ended_at"], job["energy_kwh"])
        if job.get('ended_at') and job.get('started_at'):
            try:
                # Rows may mix a zoned start (older Moonraker writes) with a naive end; both are UTC.
                from core.db_compat import as_utc_datetime
                start = as_utc_datetime(job['started_at'])
                end = as_utc_datetime(job['ended_at'])
                job['duration_minutes'] = round((end - start).total_seconds() / 60, 1)
            except Exception:
                job['duration_minutes'] = None
        else:
            job['duration_minutes'] = None
        question = job.pop('restart_question')
        question = json.loads(question) if isinstance(question, str) else question
        job['awaiting_confirmation'] = bool(question and question['state'] in ('pending', 'investigation')
                                            and job['id'] in question.get('candidate_ids', [question['print_job_id']]))
        provenance = _restart_record(job)
        if provenance.get('duration_verified') is False:
            job.update(duration_minutes=None, print_duration_seconds=None, filament_used_g=None,
                       duration_verified=False, usage_verified=False,
                       recording_note=('Print no longer active; outcome and end time unknown. Duration and filament use are unverified.'
                                       if provenance.get('reported_result') == 'unknown' else
                                       'First seen mid-print; full duration and filament use are unverified.'
                                       if provenance.get('first_seen_mid_print') else
                                       'Ended while unconfirmed; duration and filament use are unverified.'))
        jobs.append(job)

    from core.display_names import name_payloads
    from modules.jobs.print_failure import annotate
    jobs = annotate(db, name_payloads(db, 'print_job', jobs, current_user), user=current_user)
    _add_paused_time(db, jobs)
    return jobs, total


def _restart_record(job):
    value = job.pop('restart_record', None)
    return (json.loads(value) if isinstance(value, str) else value) or {}


def _add_paused_time(db, jobs):
    """Read only the visible page's time span on each printer, including retired ones."""
    from core.job_timeline import utc
    now = dt.now(timezone.utc)
    spans = {}
    records = defaultdict(list)
    windows = []
    for job in jobs:
        printer = job.pop('history_printer_id')
        job.update(paused_seconds=None, paused_since=None)
        # Only the list and detail already expose the verification flag.
        unverified = _restart_record(job).get('duration_verified') is False
        if printer is None or unverified or job.get('duration_verified') is False:
            continue
        running = job['status'] in ('running', 'printing', 'paused')
        try:
            start = utc(job['started_at'])
            end = now if running else utc(job['ended_at'])
            upper = end + END_GRACE
        except (ValueError, OverflowError):
            continue
        if end < start:
            continue
        first, last = spans.get(printer, (start, upper))
        spans[printer] = min(first, start), max(last, upper)
        records[printer].append(job['id'])
        windows.append((job, printer, start, end, running))

    history = defaultdict(list)
    markers = defaultdict(list)
    printers = list(spans)
    # Limit the OR expression depth. Marker lookup is independent of time.
    for offset in range(0, len(printers), 250):
        predicates, params = [], {'records': []}
        for i, printer in enumerate(printers[offset:offset + 250]):
            params['records'].extend(records[printer])
            lower, upper = spans[printer]
            predicates.append(f"(printer_id=:p{i} AND occurred_at BETWEEN :lo{i} AND :hi{i})")
            # The log uses one UTC TIMESTAMP format on both databases.
            params[f'p{i}'] = printer
            params[f'lo{i}'] = lower.replace(tzinfo=None)
            params[f'hi{i}'] = upper.replace(tzinfo=None)
        predicates.append("(kind='started' AND print_job_id IN :records)")
        sql = ("SELECT printer_id,kind,occurred_at,gap_before,print_job_id,process FROM printer_pause_log WHERE "
               + " OR ".join(predicates) + " ORDER BY printer_id,occurred_at,id")
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- only loop indices form bind names, all values are bound
        statement = text(sql).bindparams(bindparam('records', expanding=True))
        for printer, kind, at, gap, record, process in db.execute(statement, params):
            row = (kind, utc(at), gap, record, process)
            history[printer].append(row)
            if kind == 'started' and record is not None:
                markers[printer, record].append(row)

    by_time = itemgetter(1)
    for job, printer, start, end, running in windows:
        rows = history[printer]
        coverage_end = end + END_GRACE
        left = bisect_left(rows, start, key=by_time)
        right = bisect_right(rows, coverage_end, key=by_time)
        events = rows[left:right]
        # Include outlying markers for identity checks only, without duplicating in-window rows.
        events.extend(row for row in markers.get((printer, job['id']), ()) if not start <= row[1] <= coverage_end)
        job['paused_seconds'], job['paused_since'] = paused_time(events, job['id'], start, end, now, running)


@router.get("/print-jobs/stats", tags=["Print Jobs"])
def get_print_job_stats(db: Session = Depends(get_db), current_user: dict = Depends(require_role("viewer", scope="read:jobs"))):
    """Get aggregated print job statistics."""
    org = get_org_scope(current_user)
    org_filter = ""
    params = {}
    if should_filter_org(current_user, org):
        org_filter = "WHERE (p.org_id = :org OR p.org_id IS NULL OR p.shared IS TRUE)"
        params["org"] = org
    duration_hours = (
        "EXTRACT(EPOCH FROM (pj.ended_at - pj.started_at)) / 3600.0"
        if db.bind.dialect.name == "postgresql"
        else "(julianday(pj.ended_at) - julianday(pj.started_at)) * 24"
    )
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
    query = text(f"""
        SELECT
            p.id as printer_id,
            p.name as printer_name,
            COUNT(*) as total_jobs,
            SUM(CASE WHEN pj.status = 'completed' THEN 1 ELSE 0 END) as completed_jobs,
            SUM(CASE WHEN {PRINT_FAILED_SQL.format(prefix='pj.')} THEN 1 ELSE 0 END) as failed_jobs,
            SUM(CASE WHEN {PRINT_STOPPED_SQL.format(prefix='pj.')} THEN 1 ELSE 0 END) as stopped_jobs,
            SUM(CASE WHEN {PRINT_DID_NOT_COMPLETE_SQL.format(prefix='pj.')} THEN 1 ELSE 0 END) as did_not_complete_jobs,
            SUM(CASE WHEN pj.status = 'running' THEN 1 ELSE 0 END) as running_jobs,
            ROUND(SUM(
                CASE WHEN pj.ended_at IS NOT NULL
                THEN {duration_hours}
                ELSE 0 END
            ), 2) as total_hours
        FROM print_jobs pj
        JOIN printers p ON p.id = pj.printer_id
        {org_filter}
        GROUP BY p.id, p.name
        ORDER BY total_hours DESC
    """)
    result = db.execute(query, params).fetchall()
    return [dict(row._mapping) for row in result]


@router.get("/print-jobs/unlinked", tags=["Print Jobs"])
def get_unlinked_print_jobs(printer_id: int = None, db: Session = Depends(get_db), current_user: dict = Depends(require_role("viewer", scope="read:jobs"))):
    """Recent unlinked prints.

    paused_seconds and paused_since are null for unverified times, a missed
    start, or a detected monitor restart or failed log write during the print.
    Both fields are also null if ODIN's offline check found the printer offline
    while the print was in progress. ODIN checks every 30 seconds and treats a
    printer as offline if it reports a disconnect or sends no reading for about
    90 seconds. ODIN can miss a loss of contact that lasts less than about two
    minutes or begins and ends while the ODIN web service is down. A pause that
    starts and ends during a missed outage is not counted.
    ODIN applies observations as they arrive, so the last pause can change the
    total just after the print ends.
    """
    org = get_org_scope(current_user)
    sql = f"""
        SELECT {PRINT_JOB_PUBLIC_COLUMNS}, pj.printer_id AS history_printer_id, {PRINTER_NAME} as printer_name,
               rp.value AS restart_record
        FROM print_jobs pj
        LEFT JOIN printers p ON p.id = pj.printer_id
        LEFT JOIN system_config rp ON rp.key = 'restart_print:' || CAST(pj.id AS TEXT)
        WHERE pj.scheduled_job_id IS NULL
    """
    params = {}

    if should_filter_org(current_user, org):
        sql += " AND " + PRINTER_VISIBLE
        params["org"] = org
    if printer_id:
        sql += " AND p.id = :printer_id"
        params["printer_id"] = printer_id

    sql += " ORDER BY pj.started_at DESC LIMIT 20"

    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- sql is assembled in this function from literals and the PRINT_JOB_PUBLIC_COLUMNS, PRINTER_NAME and PRINTER_VISIBLE constants; org and printer id are bound
    result = db.execute(text(sql), params).fetchall()
    from core.display_names import name_payloads
    jobs = name_payloads(db, 'print_job', [dict(row._mapping) for row in result], current_user)
    _add_paused_time(db, jobs)
    return jobs


# ──────────────────────────────────────────────
# Print Presets
# ──────────────────────────────────────────────

@router.get("/presets", tags=["Presets"])
def list_presets(db: Session = Depends(get_db), current_user: dict = Depends(require_role("viewer", scope="read:jobs"))):
    """List all print presets."""
    presets = db.query(PrintPreset).order_by(PrintPreset.name).all()
    return [
        {
            "id": p.id,
            "name": p.name,
            "model_id": p.model_id,
            "model_name": p.model.name if p.model else None,
            "item_name": p.item_name,
            "quantity": p.quantity,
            "priority": p.priority,
            "duration_hours": p.duration_hours,
            "colors_required": p.colors_required,
            "filament_type": p.filament_type.value if p.filament_type else None,
            "required_tags": p.required_tags or [],
            "notes": p.notes,
        }
        for p in presets
    ]


class CreatePresetRequest(BaseModel):
    name: str
    model_id: Optional[int] = None
    item_name: Optional[str] = None
    quantity: int = 1
    priority: int = 3
    duration_hours: Optional[float] = None
    colors_required: Optional[str] = None
    filament_type: Optional[str] = None
    required_tags: List[str] = []
    notes: Optional[str] = None


@router.post("/presets", tags=["Presets"], status_code=status.HTTP_201_CREATED)
def create_preset(
    request_data: CreatePresetRequest,
    current_user: dict = Depends(require_action("jobs.create", scope="write:jobs")),
    db: Session = Depends(get_db),
):
    """Create a new print preset."""
    from core.controlled_parts import assert_access
    assert_access(db, "model", request_data.model_id, current_user)
    preset = PrintPreset(
        name=request_data.name,
        model_id=request_data.model_id,
        item_name=request_data.item_name,
        quantity=request_data.quantity,
        priority=request_data.priority,
        duration_hours=request_data.duration_hours,
        colors_required=request_data.colors_required,
        filament_type=request_data.filament_type,
        required_tags=request_data.required_tags,
        notes=request_data.notes,
    )
    db.add(preset)
    db.commit()
    db.refresh(preset)
    return {"id": preset.id, "name": preset.name}


@router.delete("/presets/{preset_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["Presets"])
def delete_preset(
    preset_id: int,
    current_user: dict = Depends(require_action("jobs.delete", scope="write:jobs")),
    db: Session = Depends(get_db),
):
    """Delete a print preset."""
    preset = db.query(PrintPreset).filter(PrintPreset.id == preset_id).first()
    if not preset:
        raise HTTPException(status_code=404, detail="Preset not found")
    db.delete(preset)
    db.commit()


@router.post("/presets/{preset_id}/schedule", tags=["Presets"])
def schedule_from_preset(
    preset_id: int,
    current_user: dict = Depends(require_action("jobs.create", scope="write:jobs")),
    db: Session = Depends(get_db),
):
    """Create a new job from a preset."""
    preset = db.query(PrintPreset).filter(PrintPreset.id == preset_id).first()
    if not preset:
        raise HTTPException(status_code=404, detail="Preset not found")

    from core.controlled_parts import assert_access
    assert_access(db, "model", preset.model_id, current_user)
    job = Job(
        item_name=preset.item_name or preset.name,
        model_id=preset.model_id,
        quantity=preset.quantity or 1,
        priority=preset.priority or 3,
        duration_hours=preset.duration_hours,
        colors_required=preset.colors_required,
        filament_type=preset.filament_type,
        required_tags=preset.required_tags or [],
        notes=preset.notes,
        submitted_by=current_user.get("id"),
        charged_to_org_id=current_user.get("group_id"),
    )

    # Inherit build time and cost from the library model when one is bound.
    # Model has no stored cost columns; cost is computed exactly as POST /jobs does.
    if preset.model_id:
        from modules.jobs.education_guard import assert_generic_model_reference_allowed
        from modules.models_library.services import calculate_job_cost
        assert_generic_model_reference_allowed(db, preset.model_id)
        model = db.query(Model).filter(Model.id == preset.model_id).first()
        if model:
            if not job.duration_hours and model.build_time_hours:
                job.duration_hours = model.build_time_hours
            estimated_cost, suggested_price, _ = calculate_job_cost(
                db, model_id=model.id, planned_start=job.scheduled_start or job.not_before)
            job.estimated_cost = estimated_cost
            job.suggested_price = suggested_price

    warning = admit_budget(db, current_user, job.charged_to_org_id, job.estimated_cost)
    charge = charge_job_quota(db, current_user)
    job.charged_to_user_id = current_user.get("id")
    from modules.jobs.routes.jobs_crud import _stage_prospective_queue_job
    _stage_prospective_queue_job(db, job, current_user)
    db.flush()
    remember_job_charge(db, charge, [job.id])
    db.commit()
    db.refresh(job)
    return {"id": job.id, "item_name": job.item_name, "status": job.status.value, **warning}


@router.get("/print-jobs/{job_id}", tags=["Print Jobs"])
def get_print_job(
    job_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_role("viewer", scope="read:jobs")),
):
    """Print detail.

    paused_seconds and paused_since are null for unverified times, a missed
    start, or a detected monitor restart or failed log write during the print.
    Both fields are also null if ODIN's offline check found the printer offline
    while the print was in progress. ODIN checks every 30 seconds and treats a
    printer as offline if it reports a disconnect or sends no reading for about
    90 seconds. ODIN can miss a loss of contact that lasts less than about two
    minutes or begins and ends while the ODIN web service is down. A pause that
    starts and ends during a missed outage is not counted.
    ODIN applies observations as they arrive, so the last pause can change the
    total just after the print ends.
    """
    jobs, _ = _print_jobs(db, current_user, limit=1, job_id=job_id)
    if not jobs:
        raise HTTPException(status_code=404, detail="Print job not found")
    return jobs[0]
