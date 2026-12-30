"""Identify running prints and link observed print ends to history jobs."""
import json
import logging
import re

from sqlalchemy import bindparam, text

from core.audit_writer import system_details
from core.base import DEFAULT_JOB_PRIORITY
from core.db_compat import as_utc_datetime
from core.dispatch_observation_executor import TransactionView
from core.display_names import NON_EDUCATION_FILE, filename_stem, observed_item_name
from core.interfaces.education_policy import is_education_reserved_filename
from core.job_identity import insert_job
from core.tenancy_mode import install_has_organizations
from core.print_attempts import bind_print_attempt, sqlalchemy_runner


logger = logging.getLogger(__name__)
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


# Mirror file ownership and generic model admission, including aliases of an
# Education upload and models whose primary file belongs to a submission.
_LIBRARY_FILE = f"""
    FROM print_files f LEFT JOIN models m ON m.id=f.model_id
    WHERE f.blob_state='present' AND {NON_EDUCATION_FILE}
"""


def _stem_pattern(stem):
    # One wildcard per non-ASCII character, before casefold can expand it.
    # Length-changing folds (ß vs ss) and locale-specific database lower()
    # can miss a match. A miss is safer than guessing.
    escaped = stem.replace('!', '!!').replace('%', '!%').replace('_', '!_')
    return '%' + ''.join(c.lower() if c.isascii() else '_' for c in escaped) + '%'


def _match_library_name(db, job_id, org_id, name, filename):
    from core.controlled_parts import file_visibility
    from core.restart_questions import reserved_name

    stems = []
    patterns = []
    for value, is_path in ((name, False), (filename, True)):
        raw = filename_stem(value)
        stem = raw.casefold()
        if not stem or reserved_name(value) or reserved_name(stem):
            continue
        if (is_path and value.replace('\\', '/').casefold().startswith('metadata/')
                and re.fullmatch(r'plate_[0-9]+', stem)):
            continue
        stems.append(stem)
        patterns.append(_stem_pattern(raw))
    if not stems:
        return

    # No audience membership means every controlled file (including shared
    # paths and job marks) is excluded, in the same query as the name lookup.
    visible, params = file_visibility(None, 'f.id')
    params.update(org=org_id, first=patterns[0], last=patterns[-1])
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed predicates and trusted file_visibility SQL, all values bound
    rows = db.execute(text('SELECT f.id,f.filename,f.original_filename ' + _LIBRARY_FILE + """
        AND (f.org_id=:org OR f.org_id IS NULL)
        AND f.id IN (
            SELECT id FROM print_files
            WHERE lower(filename) LIKE :first ESCAPE '!' OR lower(filename) LIKE :last ESCAPE '!'
               OR lower(original_filename) LIKE :first ESCAPE '!'
               OR lower(original_filename) LIKE :last ESCAPE '!'
        )
        AND (""" + visible + ') ORDER BY f.id LIMIT 501'), params).all()
    if len(rows) == 501:
        logger.warning('Skipped library name match for job %s: %s candidates', job_id, len(rows))
        return
    matches = [fid for fid, current, original in rows
               if any(filename_stem(value).casefold() in stems for value in (current, original))]
    if len(matches) != 1:
        return
    db.execute(text('UPDATE jobs SET name_matched_file_id=:file WHERE id=:job'),
               {'file': matches[0], 'job': job_id})
    db.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) "
                    "VALUES('job.library_name_matched','job',:job,:details)"),
               {'job': job_id, 'details': json.dumps(system_details({'job_id': job_id, 'how': 'name'}))})


def visible_name_match(db, file_id, actor):
    return visible_name_matches(db, [file_id], actor).get(file_id)


def visible_name_matches(db, file_ids, actor):
    """Recheck file and model access for one page without recording access refusals."""
    from core.controlled_parts import file_visibility, model_visibility
    from core.rbac import check_org_access, is_scoped_token, token_scope_granted

    ids = set(file_ids) - {None}
    if not ids or (is_scoped_token(actor) and not token_scope_granted(actor.get('_token_scopes') or [], 'read:models')):
        return {}

    visible, params = file_visibility(actor, 'f.id')
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed file predicate and trusted file_visibility SQL
    files = text('SELECT f.id AS file_id,f.filename,f.original_filename,f.org_id,m.id AS model_id,m.name,m.org_id AS model_org '
                 + _LIBRARY_FILE + ' AND f.id IN :ids AND (' + visible + ')').bindparams(bindparam('ids', expanding=True))
    rows = [row for row in db.execute(files, {**params, 'ids': list(ids)})
            if (row.original_filename or row.filename) and check_org_access(actor, row.org_id)
            and (row.model_id is None or check_org_access(actor, row.model_org))]

    # SQL equivalent of allowed(db, 'model', ...): check every variant and the primary file.
    model_ids = {row.model_id for row in rows if row.model_id is not None}
    visible, params = model_visibility(actor)
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- trusted model_visibility SQL and bound IDs
    models = text('SELECT id FROM models WHERE id IN :ids AND (' + visible + ')').bindparams(bindparam('ids', expanding=True))
    allowed_models = set(db.execute(models, {**params, 'ids': list(model_ids)}).scalars())
    return {row.file_id: {'file_id': row.file_id, 'file_name': row.original_filename or row.filename,
                          'model_id': row.model_id, 'model_name': row.name}
            for row in rows if row.model_id is None or row.model_id in allowed_models}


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
    _match_library_name(db, job_id, org_id, name, filename)
    db.execute(text('UPDATE print_jobs SET scheduled_job_id=:job WHERE id=:id'),
               {'job': job_id, 'id': print_job_id})
    bind_print_attempt(sqlalchemy_runner(db), print_job_id, job_id,
                       history_job=org_id is None and not install_has_organizations(db))
    return job_id
