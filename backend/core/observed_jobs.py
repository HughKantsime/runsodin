"""Identify running prints and link observed print ends to history jobs."""
from sqlalchemy import text

from core.base import DEFAULT_JOB_PRIORITY
from core.db_compat import as_utc_datetime
from core.dispatch_observation_executor import TransactionView
from core.display_names import observed_item_name
from core.interfaces.education_policy import is_education_reserved_filename
from core.job_identity import insert_job
from core.tenancy_mode import install_has_organizations
from core.print_attempts import bind_print_attempt, sqlalchemy_runner


PROVEN_END_TRIES = 3


def proven_end_pending(monitor, still_running, close_unknown):
    """True while a proven end that was not recorded should be tried again on the next poll.

    A handler that keeps refusing (an ambiguous protected row, a lookup that keeps failing) must not
    be called on every poll for ever: after the last try the row is closed as an unknown end, which
    leaves protected rows alone, and the startup check is spent.
    """
    tries = getattr(monitor, '_proven_end_tries', 0) + 1 if still_running else 0
    if tries >= PROVEN_END_TRIES:
        close_unknown()
        tries, still_running = 0, False
    monitor._proven_end_tries = tries
    return still_running


def confirmed_print_name(conn, printer_id, physical_job_id, reported_name):
    """Return a name for the terminal handler only if the printer identifies the sole running row."""
    from core.restart_questions import reserved_name
    if not physical_job_id:
        return None
    rows = conn.execute(text("SELECT job_id,filename,job_name FROM print_jobs WHERE printer_id=:pid "
                             "AND status='running' LIMIT 2"), {'pid': printer_id}).all()
    if len(rows) != 1 or rows[0].job_id != physical_job_id:
        return None
    # The restart handler matches by name. A changed display name must not undo
    # an exact id match, but never supply a reserved name from storage as evidence.
    row = rows[0]
    if reserved_name(reported_name) or reserved_name(row.filename) or reserved_name(row.job_name):
        return reported_name or "Unknown"
    return row.filename or row.job_name or "Unknown"


def link_ended_print(executor, print_job_id, *, duration_hours=None):
    """Caller holds the print's write lock. No events, accounting or commit here."""
    db = TransactionView(executor)
    row = db.execute(text(
        'SELECT pj.printer_id,pj.scheduled_job_id,pj.status,pj.started_at,pj.ended_at,'
        'pj.filename,pj.job_name,pj.print_duration_seconds,p.org_id '
        'FROM print_jobs pj JOIN printers p ON p.id=pj.printer_id WHERE pj.id=:id'
    ), {'id': print_job_id}).first()
    if row is None or row[1] is not None:
        return row[1] if row else None
    printer_id, _, status, started, ended, filename, name, seconds, org_id = row
    if (status not in ('completed', 'failed', 'cancelled') or ended is None
            or is_education_reserved_filename(filename) or is_education_reserved_filename(name)):
        return None
    if duration_hours is None:
        if seconds is None and started is not None:
            try:
                seconds = (as_utc_datetime(ended) - as_utc_datetime(started)).total_seconds()
            except (TypeError, ValueError):
                pass
        duration_hours = round(seconds / 3600, 4) if seconds is not None else None
    job_id = insert_job(executor, '''
        INSERT INTO jobs (item_name, printer_id, status, actual_start, actual_end,
                         duration_hours, priority, quantity, hold, is_locked, quantity_on_bed, charged_to_org_id)
        VALUES (:name, :printer, :status, :start, :end, :hours, :priority, 1, FALSE, FALSE, 1, :org)
        RETURNING id
    ''', {'name': observed_item_name(executor, print_job_id), 'printer': printer_id,
          'status': status, 'start': started, 'end': ended,
          'hours': duration_hours, 'org': org_id, 'priority': DEFAULT_JOB_PRIORITY}).scalar_one()
    db.execute(text('UPDATE print_jobs SET scheduled_job_id=:job WHERE id=:id'),
               {'job': job_id, 'id': print_job_id})
    bind_print_attempt(sqlalchemy_runner(db), print_job_id, job_id,
                       history_job=org_id is None and not install_has_organizations(db))
    return job_id
