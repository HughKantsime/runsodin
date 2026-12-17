"""Read the last ten visible physical attempts for each requested job's content."""
from collections import Counter, defaultdict

from sqlalchemy import bindparam, text

from core.controlled_history import media_visibility
from core.controlled_parts import _audience, file_visibility, job_visibility
from core.db_compat import as_utc_datetime
from core.dispatch_payload_selection import SELECTED_PRINT_FILE_ID_SQL
from core.interfaces.education_policy import is_education_reserved_filename
from core.print_history import PRINTER_VISIBLE
from core.print_outcomes import print_outcome
from core.printer_display_facts import may_read
from core.rbac import get_org_scope, should_filter_org
from modules.archives.services import archive_visibility
from modules.jobs import print_failure
from modules.jobs.recent_terminal import education_visibility


# Use dispatch's file selection. Older uploads can have just one reverse link.
_FILE = f"""COALESCE(({SELECTED_PRINT_FILE_ID_SQL}),
    (SELECT MIN(id) FROM print_files WHERE job_id=j.id HAVING COUNT(*)=1))"""
_SOURCES = """
    LEFT JOIN models m ON m.id=j.model_id
    LEFT JOIN education_submissions s ON s.job_id=j.id
"""
_DIGEST = "LOWER(COALESCE(NULLIF(TRIM(j.payload_sha256),''), NULLIF(TRIM(f.file_hash),'')))"


def records(db, actor, job_ids, *, printer_id=None):
    """Two set reads. The manual start preview can override the scheduled printer."""
    if not actor or not job_ids or not may_read(actor, 'jobs'):
        return {}
    org = get_org_scope(actor)
    scoped = should_filter_org(actor, org)
    jobs, params = job_visibility(actor, 'j')
    files, _ = file_visibility(actor, 'f.id')
    archives, bindings = archive_visibility(actor)
    params.update(bindings, org=org, _arc_org=org, _arc_user=actor.get('id'),
                  _arc_admin=int(actor.get('role') == 'admin' and org is not None))
    tenant = """(j.charged_to_org_id IS NULL OR j.charged_to_org_id=:org)
        AND (f.org_id IS NULL OR f.org_id=:org)
        AND (m.org_id IS NULL OR m.org_id=:org)""" if scoped else '1=1'
    visible = f"""({tenant}) AND ({files}) AND s.archived_at IS NULL
        AND (s.id IS NULL OR j.print_file_id IS NULL OR j.print_file_id=s.print_file_id)"""
    fields = f"""j.id AS job_id, j.charged_to_org_id AS org_id, j.model_id,
        f.id AS print_file_id, s.id AS education_submission_id, {_DIGEST} AS digest"""
    education = education_visibility()
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed selection and audience predicates, expanding job ids
    targets = text(f"""
        SELECT a.job_id, a.printer_id, a.digest FROM (
            SELECT {fields}, j.printer_id FROM jobs j {_SOURCES}
            LEFT JOIN print_files f ON f.id={_FILE}
            WHERE j.id IN :ids AND ({jobs}) AND {visible}
        ) a WHERE a.digest IS NOT NULL AND ({education})
    """).bindparams(bindparam('ids', expanding=True))
    requested = db.execute(targets, dict(params, ids=list(job_ids))).all()
    if not requested:
        return {}

    # Group the archives once (print_job_id is not indexed). Require access
    # to every copy and a consistent captured file, including on deleted jobs.
    media, _ = media_visibility(actor, 'pj.scheduled_job_id')
    direct, _ = _audience(actor, 'SELECT audience_id FROM controlled_jobs cp '
                          'WHERE cp.job_id=pj.scheduled_job_id')
    printers = PRINTER_VISIBLE if scoped else '1=1'
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed joins and shared policy fragments, expanding hashes
    history = text(f"""
        WITH captured AS (
            SELECT a.print_job_id, MIN(a.print_file_id) AS file_id, MAX(a.print_file_id) AS last_file_id,
                   MIN(CASE WHEN {archives} THEN 1 ELSE 0 END) AS readable
            FROM print_archives a WHERE a.print_job_id IS NOT NULL GROUP BY a.print_job_id
        )
        SELECT a.*, c.value AS correction, b.value AS binding, seq.value AS reset_seq FROM (
            SELECT {fields}, pj.id, pj.status, pj.started_at, pj.ended_at, pj.printer_id,
                   pj.economic_birth_nonce, pj.filename, pj.job_name,
                   j.status AS job_status, j.fail_reason, j.actual_end
            FROM print_jobs pj
            LEFT JOIN jobs j ON pj.scheduled_job_id=j.id
            {_SOURCES}
            LEFT JOIN captured ar ON ar.print_job_id=pj.id
            LEFT JOIN printers p ON p.id=pj.printer_id
            LEFT JOIN print_files f ON f.id=COALESCE(ar.file_id, {_FILE})
            WHERE pj.ended_at IS NOT NULL AND pj.status IN ('completed','failed','cancelled')
              AND {_DIGEST} IN :hashes AND {printers} AND {visible}
              AND ({media}) AND ({direct})
              AND (ar.print_job_id IS NULL OR (ar.readable=1 AND (ar.file_id IS NULL OR ar.file_id=ar.last_file_id)))
        ) a
        LEFT JOIN system_config c ON c.key=:prefix || CAST(a.id AS TEXT)
        LEFT JOIN system_config seq ON seq.key='quota_attempt:seq:' || CAST(a.job_id AS TEXT)
        LEFT JOIN system_config b ON b.key='quota_attempt:print_seq:' || CAST(a.id AS TEXT)
        WHERE ({education})
    """).bindparams(bindparam('hashes', expanding=True))
    by_file = defaultdict(dict)
    params.update(hashes=list({r.digest for r in requested}), prefix=print_failure.PREFIX)
    for row in db.execute(history, params).mappings():
        if row['education_submission_id'] is None and any(
                is_education_reserved_filename(row[k]) for k in ('filename', 'job_name')):
            continue
        try:
            end = as_utc_datetime(row['ended_at'])
        except (TypeError, ValueError, OverflowError):
            continue
        # A reset creates a new attempt. Legacy prints without a binding
        # retain their physical identity even when linked to the same job.
        try:
            binding = print_failure.decoded(row['binding']) if row['binding'] else None
        except ValueError:
            binding = None
        key = row['id']
        if isinstance(binding, dict) and binding.get('job_id') == row['job_id'] and type(binding.get('seq')) is int:
            key = (row['job_id'], binding['seq'])
        attempts = by_file[row['digest']]
        if key not in attempts or (end, row['id']) > attempts[key][:2]:
            attempts[key] = (end, row['id'], row)

    result = {}
    recent = {digest: sorted(rows.values(), reverse=True)[:10] for digest, rows in by_file.items()}
    for target in requested:
        latest = recent.get(target.digest, [])
        if len(latest) < 3:
            continue
        selected = printer_id if printer_id is not None else target.printer_id
        outcomes = [(row, print_outcome(row['status'], end) or 'completed') for end, _, row in latest]
        counts = _counts(outcomes)
        if counts['completed'] == len(latest):
            continue
        failed = next((row for row, outcome in outcomes if outcome == 'failed'), None)
        reason = _reason(failed) if failed else None
        here = [(row, outcome) for row, outcome in outcomes if selected is not None and row['printer_id'] == selected]
        local = _counts(here)
        differs = any(local[k] * len(latest) != counts[k] * len(here) for k in counts)
        result[target.job_id] = dict(counts, total=len(latest), last_failed_reason=reason,
                                     on_this_printer=local if len(here) >= 3 and differs else None)
    return result


def _reason(row):
    try:
        saved = print_failure._matching(row, 'correction')
        if saved and saved.get('active'):
            return saved['reason']
        # Jobs also has an operator-entered category. It survives resets,
        # so accept it only on an unretried job with an exact matching end.
        if (row['job_status'] == 'failed' and row['fail_reason'] and row['reset_seq'] is None
                and as_utc_datetime(row['actual_end']) == as_utc_datetime(row['ended_at'])):
            return row['fail_reason']
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _counts(outcomes):
    counts = Counter(outcome for _, outcome in outcomes)
    return {key: counts[key] for key in ('completed', 'failed', 'stopped')}
