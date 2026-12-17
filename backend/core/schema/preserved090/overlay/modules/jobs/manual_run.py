"""Match an operator's job to a single physical print in the caller's transaction."""
import json

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text

from core.attempt_start_observation import _reserved_row
from core.controlled_parts import allowed
from core.db_compat import as_utc_datetime
from core.dispatch_observation_executor import TransactionView
from core.filament_ledger import current_attempt, print_attempt, _current_prints
from core.order_production import prepare_job_write, ProductionLinkageChanged
from core.print_attempts import _print_seq_key, bind_print_attempt, sqlalchemy_runner
from core.print_file_binding import job_file_id, require_bound_target
from core.printer_display_facts import may_read
from core.rbac import check_org_access, has_permission
from modules.printers.models import Printer
from modules.jobs.pinning import can_operate_move_printer, move_destination_refusal, parse_target, pin_columns, ISSUE_DELETED


class ManualStart(BaseModel):
    model_config = ConfigDict(extra='forbid')
    printer_id: int = Field(strict=True, gt=0)
    print_id: int | None = Field(default=None, strict=True, gt=0)


async def read_manual_start(request: Request) -> ManualStart | None:
    """Decode the optional body only after the job's Education guard has run."""
    try:
        media = request.headers.get('content-type', '').partition(';')[0].strip().lower()
        if media and media != 'application/json' and not (media.startswith('application/') and media.endswith('+json')):
            return None
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, 'There was an error parsing the body') from exc
    if not isinstance(body, dict) or not {'printer_id', 'print_id'}.intersection(body):
        return None
    try:
        return ManualStart.model_validate(body, from_attributes=True)
    except ValidationError as exc:
        raise RequestValidationError([dict(error, loc=('body', *error['loc']))
                                      for error in exc.errors(include_url=False)], body=body) from exc


def lock_printer(view, printer_id):
    # All manual assignment and adoption decisions on this printer serialize.
    dialect = view.dialect if isinstance(view, TransactionView) else view.get_bind().dialect
    statement = ('SELECT id FROM printers WHERE id=:printer FOR UPDATE' if dialect.name == 'postgresql'
                 else 'UPDATE printers SET id=id WHERE id=:printer')
    view.execute(text(statement), {'printer': printer_id})


def stale_preview():
    return HTTPException(409, 'That print has just finished. Check the Jobs list before starting by hand.')


def assign_printer(db, job, actor, printer, expected_id):
    """Validate the destination while start_job owns the printer and job locks."""
    if not can_operate_move_printer(actor, printer):
        raise HTTPException(404, 'Printer not found')
    if expected_id is not None:
        candidate = visible_running_candidate(db, job.id, printer.id, actor, expected_id=expected_id)
        if candidate is None or candidate['id'] != expected_id:
            raise stale_preview()
    refusal = move_destination_refusal(job, printer)
    if refusal:
        raise HTTPException(409, refusal)
    require_bound_target(db, job_file_id(db, job.model_id, job.print_file_id), printer.id)
    busy = db.execute(text("SELECT id,item_name,charged_to_org_id FROM jobs WHERE printer_id=:printer "
                           "AND id<>:job AND status IN ('printing','paused') ORDER BY id LIMIT 1"),
                      {'printer': printer.id, 'job': job.id}).first()
    if busy:
        detail = f'{printer.name} already has a job printing'
        if (has_permission(actor['role'], 'viewer') and may_read(actor, 'jobs')
                and check_org_access(actor, busy.charged_to_org_id) and allowed(db, 'job', busy.id, actor)):
            detail += f': {busy.item_name}'
        else:
            detail += '.'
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


def _bind(view, job_id, printer_id, row, *, completing=False):
    same = 'IS NOT DISTINCT FROM' if view.dialect.name == 'postgresql' else 'IS'
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- same is a dialect-chosen operator literal; job, printer, filename and name are bound
    changed = view.execute(text(
        "UPDATE print_jobs SET scheduled_job_id=:job WHERE id=:id AND printer_id=:printer "
        "AND status='running' AND scheduled_job_id IS NULL "
        f"AND filename {same} :filename AND job_name {same} :name "
        "AND EXISTS (SELECT 1 FROM jobs WHERE id=:job AND printer_id=:printer AND (status='printing' "
        "OR (:completing AND (status IN ('scheduled','pending','paused') OR status IS NULL)))) "
        "AND NOT EXISTS (SELECT 1 FROM printer_dispatch_claims WHERE printer_id=:printer OR job_id=:job)"),
        {'job': job_id, 'printer': printer_id, 'id': row['id'], 'filename': row['filename'],
         'name': row['job_name'], 'completing': completing})
    if changed.rowcount == 1:
        bind_print_attempt(sqlalchemy_runner(view), row['id'], job_id)
        from modules.archives.services import freeze_running_link
        freeze_running_link(view.executor, row['id'], job_id, 'manual_run')
        return row['id']


def visible_running_candidate(db, job_id, printer_id, actor, *, expected_id=None):
    if may_read(actor, 'printers') and may_read(actor, 'jobs'):
        row = running_candidate(db, job_id, printer_id)
        if row is None or allowed(db, 'print_job', row['id'], actor):
            return row
        if row['id'] != expected_id:
            return None
    if expected_id is not None:
        raise HTTPException(403, 'You do not have permission to view that print.')


def bind_running_print(db, job_id, printer_id, actor, *, expected_id=None):
    row = visible_running_candidate(db, job_id, printer_id, actor, expected_id=expected_id)
    if row and (expected_id is None or row['id'] == expected_id):
        return _bind(TransactionView(db), job_id, printer_id, row)


def bind_on_completion(db, job, actor):
    view = TransactionView(db)
    if job.actual_start is not None:
        audit = manual_start_audit(view, job.id, job.printer_id, job.actual_start)
        actor = recorded_reader(view, job.printer_id, audit) if audit else None
        if actor is None:
            return
    elif not can_operate_move_printer(actor, db.get(Printer, job.printer_id)):
        return
    row = visible_running_candidate(db, job.id, job.printer_id, actor)
    if row:
        return _bind(view, job.id, job.printer_id, row, completing=True)


def start_stamp(value):
    return as_utc_datetime(value).isoformat()


def manual_start_audit(view, job_id, printer_id, started):
    if not started:
        return None
    audit = view.execute(text(
        "SELECT details,actor_user_id FROM audit_logs WHERE entity_type='job' AND entity_id=:id "
        "AND action='job.started' ORDER BY id DESC LIMIT 1"), {'id': job_id}).first()
    if not audit:
        return None
    try:
        details = json.loads(audit[0]) if isinstance(audit[0], str) else audit[0]
        if (isinstance(details, dict) and details.get('manual') is True
                and details.get('printer_id') == printer_id and details.get('actual_start') == start_stamp(started)):
            return details, audit[1]
    except (TypeError, ValueError):
        pass
    return None


def recorded_reader(view, printer_id, audit):
    details, user_id = audit
    if not user_id or details.get('may_read_print') is not True:
        return None
    actor = view.execute(text("SELECT id,role,group_id FROM users WHERE id=:id AND is_active IS TRUE"),
                         {'id': user_id}).mappings().first()
    printer = view.execute(text("SELECT org_id,shared FROM printers WHERE id=:id"), {'id': printer_id}).first()
    if actor and printer and (printer[1] or check_org_access(actor, printer[0])):
        return actor


def _manual_candidate(view, printer_id, print_id, end):
    rows = view.execute(text(
        "SELECT id,actual_start FROM jobs WHERE printer_id=:printer AND status='printing' LIMIT 2"),
        {'printer': printer_id}).all()
    if len(rows) != 1:
        return None
    job_id, started = rows[0]
    audit = manual_start_audit(view, job_id, printer_id, started)
    if not audit:
        return None
    actor = recorded_reader(view, printer_id, audit)
    if not actor or not allowed(view, 'print_job', print_id, actor):
        return None
    try:
        started_at = as_utc_datetime(started)
        cutoff = as_utc_datetime(end)
    except (TypeError, ValueError):
        return None
    if started_at > cutoff:
        return None
    if view.execute(text("SELECT 1 FROM education_submissions WHERE job_id=:job"), {'job': job_id}).first():
        return None
    return job_id


def adopt_at_end(executor, printer_id, print_job_id, ended_at):
    """Prelock the order before the printer and print, as in an operator start."""
    view = TransactionView(executor)
    physical = view.execute(text("SELECT scheduled_job_id,status,printer_id FROM print_jobs WHERE id=:id"),
                            {'id': print_job_id}).first()
    if not physical or tuple(physical) != (None, 'running', printer_id):
        return
    candidate = _manual_candidate(view, printer_id, print_job_id, ended_at)
    if candidate:
        prepare_job_write(executor, [candidate])
    lock_printer(view, printer_id)
    if candidate:
        view.execute(text('UPDATE jobs SET id=id WHERE id=:job'), {'job': candidate})
    if _manual_candidate(view, printer_id, print_job_id, ended_at) != candidate:
        raise ProductionLinkageChanged()
    if candidate:
        row = running_candidate(view, candidate, printer_id)
        if row and row['id'] == print_job_id and _bind(view, candidate, printer_id, row):
            return candidate


def preview_print(db, job, actor, printer):
    row = visible_running_candidate(db, job.id, printer.id, actor)
    if row:
        return {'manual_print_id': row['id'],
                'manual_print_name': row['job_name'] or row['filename'] or 'an unnamed file'}
    return {}
