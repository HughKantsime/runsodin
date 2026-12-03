"""Match an operator's job to a single physical print in the caller's transaction."""
import json

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from core.attempt_start_observation import _reserved_row
from core.controlled_parts import allowed
from core.db_compat import as_utc_datetime
from core.dispatch_observation_executor import TransactionView
from core.filament_ledger import current_attempt, print_attempt, _current_prints
from core.order_production import prepare_job_write, ProductionLinkageChanged
from core.print_attempts import _print_seq_key, bind_print_attempt, sqlalchemy_runner
from core.print_file_binding import job_file_id, require_bound_target
from core.rbac import check_org_access
from modules.jobs.write_access import require_job_write
from modules.jobs.pinning import can_operate_move_printer, move_destination_refusal, parse_target, pin_columns, ISSUE_DELETED


class ManualStart(BaseModel):
    model_config = ConfigDict(extra='forbid')
    printer_id: int = Field(strict=True, gt=0)


def lock_printer(view, printer_id):
    # All manual assignment and adoption decisions on this printer serialize.
    view.execute(text('UPDATE printers SET is_active=is_active WHERE id=:printer'), {'printer': printer_id})


def assign_printer(db, job, actor, printer):
    if not can_operate_move_printer(actor, printer):
        raise HTTPException(404, 'Printer not found')
    lock_printer(db, printer.id)
    db.refresh(printer)
    if not can_operate_move_printer(actor, printer):
        raise HTTPException(404, 'Printer not found')
    db.refresh(job, with_for_update=True)
    require_job_write(actor, job)
    refusal = move_destination_refusal(job, printer)
    if refusal:
        raise HTTPException(409, refusal)
    require_bound_target(db, job_file_id(db, job.model_id, job.print_file_id), printer.id)
    busy = db.execute(text("SELECT id,item_name,charged_to_org_id FROM jobs WHERE printer_id=:printer "
                           "AND id<>:job AND status IN ('printing','paused') ORDER BY id LIMIT 1"),
                      {'printer': printer.id, 'job': job.id}).first()
    if busy:
        detail = f'{printer.name} already has a job printing'
        if check_org_access(actor, busy.charged_to_org_id) and allowed(db, 'job', busy.id, actor):
            detail += f': {busy.item_name}'
        raise HTTPException(409, detail)
    fields = {'printer_id': printer.id}
    pin, problem = parse_target(job.target_type, job.target_filter)
    if pin is not None or problem == ISSUE_DELETED:
        fields.update(pin_columns(printer.id))
    return fields


def running_candidate(view, job_id, printer_id):
    rows = view.execute(text(
        "SELECT id,filename,job_name,scheduled_job_id FROM print_jobs WHERE printer_id=:printer "
        "AND status='running' ORDER BY id LIMIT 2"), {'printer': printer_id}).mappings().all()
    if len(rows) != 1 or rows[0]['scheduled_job_id'] is not None or _reserved_row(rows[0]):
        return None
    if view.execute(text(
            "SELECT 1 FROM printer_dispatch_claims WHERE printer_id=:printer OR job_id=:job "
            "UNION ALL SELECT 1 FROM dispatch_attempt_receipts WHERE observed_print_job_id=:physical "
            "UNION ALL SELECT 1 FROM system_config WHERE key=:binding "
            "UNION ALL SELECT 1 FROM jobs WHERE printer_id=:printer AND id<>:job AND status IN ('printing','paused')"),
            {'printer': printer_id, 'job': job_id, 'physical': rows[0]['id'], 'binding': _print_seq_key(rows[0]['id'])}).first():
        return None
    run = sqlalchemy_runner(view)
    if _current_prints(run, job_id) or not print_attempt(run, job_id, rows[0]['id']).same_attempt(current_attempt(run, job_id)):
        return None
    return rows[0]


def _bind(view, job_id, printer_id, row):
    changed = view.execute(text(
        "UPDATE print_jobs SET scheduled_job_id=:job WHERE id=:id AND printer_id=:printer "
        "AND status='running' AND scheduled_job_id IS NULL "
        "AND filename IS NOT DISTINCT FROM :filename AND job_name IS NOT DISTINCT FROM :name "
        "AND NOT EXISTS (SELECT 1 FROM printer_dispatch_claims WHERE printer_id=:printer OR job_id=:job) "
        "RETURNING id"),
        {'job': job_id, 'printer': printer_id, 'id': row['id'], 'filename': row['filename'], 'name': row['job_name']}).first()
    if changed:
        bind_print_attempt(sqlalchemy_runner(view), row['id'], job_id)
        return row['id']


def bind_running_print(db, job):
    if job.printer_id is None:
        return None
    row = running_candidate(db, job.id, job.printer_id)
    if row:
        return _bind(db, job.id, job.printer_id, row)


def start_stamp(value):
    return as_utc_datetime(value).isoformat()


def _manual_candidate(view, printer_id, end):
    rows = view.execute(text(
        "SELECT id,actual_start FROM jobs WHERE printer_id=:printer AND status='printing' LIMIT 2"),
        {'printer': printer_id}).all()
    if len(rows) != 1:
        return None
    job_id, started = rows[0]
    audit = view.execute(text(
        "SELECT details FROM audit_logs WHERE entity_type='job' AND entity_id=:id AND action='job.started' "
        "ORDER BY id DESC LIMIT 1"), {'id': job_id}).scalar()
    try:
        details = json.loads(audit) if isinstance(audit, str) else audit
        started_at = as_utc_datetime(started)
        cutoff = as_utc_datetime(end)
    except (TypeError, ValueError):
        return None
    # SQLite monitor timestamps have second precision. Compare like precision there.
    comparable = started_at.replace(microsecond=0) if view.dialect.name == 'sqlite' and not cutoff.microsecond else started_at
    if comparable > cutoff:
        return None
    if (not isinstance(details, dict) or details.get('manual') is not True
            or not details.get('may_link') or details.get('printer_id') != printer_id
            or details.get('actual_start') != started_at.isoformat()):
        return None
    if view.execute(text("SELECT 1 FROM education_submissions WHERE job_id=:job"), {'job': job_id}).first():
        return None
    return job_id


def adopt_at_end(executor, printer_id, print_job_id, ended_at=None):
    """Prelock the order before the printer and print, as in an operator start."""
    view = TransactionView(executor)
    physical = view.execute(text("SELECT scheduled_job_id,status,printer_id FROM print_jobs WHERE id=:id"),
                            {'id': print_job_id}).first()
    if not physical or tuple(physical) != (None, 'running', printer_id):
        return
    end = ended_at or view.execute(text('SELECT CURRENT_TIMESTAMP')).scalar()
    candidate = _manual_candidate(view, printer_id, end)
    if candidate:
        prepare_job_write(executor, [candidate])
    lock_printer(view, printer_id)
    if candidate:
        view.execute(text('UPDATE jobs SET id=id WHERE id=:job'), {'job': candidate})
    if _manual_candidate(view, printer_id, end) != candidate:
        raise ProductionLinkageChanged()
    if candidate:
        row = running_candidate(view, candidate, printer_id)
        if row and row['id'] == print_job_id:
            _bind(view, candidate, printer_id, row)


def preview_name(db, job, actor, printer):
    from core.printer_display_facts import may_read
    if not may_read(actor, 'printers') or not can_operate_move_printer(actor, printer):
        return None
    row = running_candidate(db, job.id, printer.id)
    if row and allowed(db, 'print_job', row['id'], actor):
        return row['job_name'] or row['filename'] or 'an unnamed file'
