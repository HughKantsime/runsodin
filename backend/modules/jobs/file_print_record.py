"""Read the last ten visible physical attempts for each requested job's content."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from time import monotonic

from sqlalchemy import bindparam, text

from core.controlled_history import media_visibility
from core.controlled_parts import _audience, file_visibility, job_visibility
from core.db_compat import as_utc_datetime
from core.dispatch_payload_selection import SELECTED_PRINT_FILE_ID_SQL
from core.interfaces.education_policy import is_education_reserved_filename
from core.print_history import PRINTER_VISIBLE
from core.print_outcomes import print_outcome
from core.printer_display_facts import may_read
from core.rbac import get_org_scope, has_permission, should_filter_org
from modules.archives.services import archive_visibility
from modules.jobs import print_failure
from modules.jobs.recent_terminal import education_visibility


# Visibility, corrections and repeated rows are settled on this many newest prints
# of a file. Ten remain in practice; a file whose newest 200 are hidden stays silent.
CHECKED = 200

# Use dispatch's file selection. Older uploads can have just one reverse link.
_FILE = f"""COALESCE(({SELECTED_PRINT_FILE_ID_SQL}),
    (SELECT CASE WHEN COUNT(*)=1 THEN MIN(id) END FROM print_files WHERE job_id=j.id))"""
_SOURCES = """
    LEFT JOIN models m ON m.id=j.model_id
    LEFT JOIN education_submissions s ON s.job_id=j.id
"""
_DIGEST = "LOWER(COALESCE(NULLIF(TRIM(j.payload_sha256),''), NULLIF(TRIM(f.file_hash),'')))"


@contextmanager
def record_budget(db):
    """Keep an optional detail out of lock queues and bound its database work."""
    connection = db.connection()
    if connection.dialect.name == 'sqlite':
        raw = connection.connection.driver_connection
        previous = connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
        deadline = monotonic() + 0.25
        try:
            connection.exec_driver_sql("PRAGMA busy_timeout=0")
            raw.set_progress_handler(lambda: monotonic() >= deadline, 10000)
            yield
        finally:
            raw.set_progress_handler(None, 0)
            connection.exec_driver_sql(f"PRAGMA busy_timeout={int(previous)}")
    else:
        # Rollback to the enclosing savepoint also restores both settings on error.
        previous = db.execute(text("SELECT current_setting('lock_timeout'), current_setting('statement_timeout')")).one()
        db.execute(text("SET LOCAL lock_timeout = '1ms'"))
        # Planning the access rules alone takes about 65 ms on a fast machine.
        db.execute(text("SET LOCAL statement_timeout = '500ms'"))
        yield
        db.execute(text("SELECT set_config('lock_timeout',:lock,true), set_config('statement_timeout',:duration,true)"),
                   dict(lock=previous[0], duration=previous[1]))


def _time_key(value):
    try:
        return as_utc_datetime(value).replace(tzinfo=None).isoformat(' ', timespec='microseconds')
    except (TypeError, ValueError, OverflowError):
        return None


# Candidate links are a superset. Resolve dispatch precedence and permissions
# only for those prints. Work of other organizations, or of a job that names
# another file, must not fill the shortlist. Use set membership instead of correlated
# scans because print_jobs.scheduled_job_id is not indexed.
_CANDIDATES = """
    matching_files AS MATERIALIZED (
        SELECT id, job_id, model_id FROM print_files WHERE LOWER(TRIM(file_hash)) = :digest
    ),
    matching_jobs AS (
        SELECT id FROM jobs WHERE print_file_id IN (SELECT id FROM matching_files)
            OR (payload_sha256 IS NOT NULL AND LOWER(TRIM(payload_sha256)) = :digest)
            OR (print_file_id IS NULL AND NULLIF(TRIM(payload_sha256),'') IS NULL AND model_id IN (
                SELECT model_id FROM matching_files WHERE model_id IS NOT NULL
                UNION ALL SELECT id FROM models WHERE print_file_id IN (SELECT id FROM matching_files)))
        UNION ALL SELECT job_id FROM matching_files WHERE job_id IS NOT NULL
        UNION ALL SELECT job_id FROM education_submissions WHERE print_file_id IN (SELECT id FROM matching_files)
    ),
    candidates AS MATERIALIZED (
        SELECT id, scheduled_job_id, ended_at FROM print_jobs
        WHERE (scheduled_job_id IN (SELECT id FROM matching_jobs)
            OR id IN (SELECT print_job_id FROM print_archives WHERE print_file_id IN (SELECT id FROM matching_files)))
          AND ended_at IS NOT NULL AND status IN ('completed','failed','cancelled')
          AND (:all_orgs OR scheduled_job_id IS NULL OR scheduled_job_id NOT IN (
              SELECT id FROM jobs WHERE charged_to_org_id IS NOT NULL AND charged_to_org_id<>:org))
    )
"""


def records(db, actor, job_ids, *, printer_id=None):
    """One read for the jobs and one per distinct file. The manual start preview can override the printer."""
    if not actor or not job_ids or not has_permission(actor.get('role'), 'viewer') or not may_read(actor, 'jobs'):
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
    fields = """j.id AS job_id, j.charged_to_org_id AS org_id, j.model_id,
        f.id AS print_file_id, s.id AS education_submission_id"""
    # Both association branches require Education rows. Avoid walking every
    # file of the same model for every print on installs with neither kind.
    education = """(NOT EXISTS (SELECT 1 FROM education_submissions)
        AND NOT EXISTS (SELECT 1 FROM education_upload_operations)) OR """ + education_visibility()
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed selection and audience predicates, expanding job ids
    targets = text(f"""
        SELECT a.job_id, a.printer_id, a.digest FROM (
            SELECT {fields}, {_DIGEST} AS digest, j.printer_id FROM jobs j {_SOURCES}
            LEFT JOIN print_files f ON f.id={_FILE}
            WHERE j.id IN :ids AND ({jobs}) AND {visible}
        ) a WHERE a.digest IS NOT NULL AND ({education})
    """).bindparams(bindparam('ids', expanding=True))
    requested = db.execute(targets, dict(params, ids=list(job_ids))).all()
    if not requested:
        return {}

    # Check every copy of the shortlisted prints, including on deleted jobs.
    media, _ = media_visibility(actor, 'pj.scheduled_job_id')
    direct, _ = _audience(actor, 'SELECT audience_id FROM controlled_jobs cp '
                          'WHERE cp.job_id=pj.scheduled_job_id')
    printers = PRINTER_VISIBLE if scoped else '1=1'
    digests = list({r.digest for r in requested})
    params.update(all_orgs=not scoped, org=org if org is not None else -1, prefix=print_failure.PREFIX, good_prefix=print_failure.GOOD_PREFIX)
    sqlite = db.get_bind().dialect.name == 'sqlite'
    if sqlite:
        db.connection().connection.driver_connection.create_function('odin_record_time', 1, _time_key, deterministic=True)
        # Stored UTC timestamps sort directly at fixed precision. Parse offsets
        # and legacy encodings, and validate the final rows with the same parser.
        order = """CASE WHEN length(ended_at)=19 AND substr(ended_at,11,1)=' ' THEN ended_at || '.000000'
                        WHEN length(ended_at)=26 AND substr(ended_at,11,1)=' ' AND instr(substr(ended_at,20),'-')=0
                             AND instr(substr(ended_at,20),'+')=0 THEN ended_at
                        ELSE odin_record_time(ended_at) END"""
    else:
        order = 'CASE WHEN isfinite(ended_at) THEN ended_at END'
    digest = f"CASE WHEN ar.file_id IS NOT NULL THEN LOWER(TRIM(f.file_hash)) ELSE {_DIGEST} END"
    history = f"""
        captured AS MATERIALIZED (
            SELECT a.print_job_id, MIN(a.print_file_id) AS file_id, MAX(a.print_file_id) AS last_file_id,
                   MIN(CASE WHEN {archives} THEN 1 ELSE 0 END) AS readable
            FROM print_archives a WHERE a.print_job_id IN (SELECT id FROM picked) GROUP BY a.print_job_id
        )
        SELECT a.*, c.value AS correction, g.value AS good, b.value AS binding, seq.value AS reset_seq FROM (
            SELECT {fields}, {digest} AS digest, pj.id, pj.status, pj.started_at, pj.ended_at, pj.printer_id,
                   pj.economic_birth_nonce, pj.filename, pj.job_name, ar.file_id AS captured_file,
                   j.status AS job_status, j.fail_reason, j.actual_end
            FROM picked
            JOIN print_jobs pj ON pj.id=picked.id
            LEFT JOIN jobs j ON pj.scheduled_job_id=j.id
            {_SOURCES}
            LEFT JOIN captured ar ON ar.print_job_id=pj.id
            LEFT JOIN printers p ON p.id=pj.printer_id
            LEFT JOIN print_files f ON f.id=COALESCE(ar.file_id, {_FILE})
            WHERE {digest} = :digest AND {printers} AND {visible}
              AND ({media}) AND ({direct})
              AND (ar.print_job_id IS NULL OR (ar.readable=1 AND (ar.file_id IS NULL OR ar.file_id=ar.last_file_id)))
        ) a
        LEFT JOIN system_config c ON c.key=:prefix || CAST(a.id AS TEXT)
        LEFT JOIN system_config g ON g.key=:good_prefix || CAST(a.id AS TEXT)
        LEFT JOIN system_config seq ON seq.key='quota_attempt:seq:' || CAST(a.job_id AS TEXT)
        LEFT JOIN system_config b ON b.key='quota_attempt:print_seq:' || CAST(a.id AS TEXT)
        WHERE ({education})
          AND (a.captured_file IS NOT NULL OR seq.value IS NULL OR b.value IS NOT NULL
               OR TRIM(CAST(seq.value AS TEXT)) IN ('0','"0"'))
    """

    statement = _history_statement(history, order)
    by_file = defaultdict(dict)
    for row in (row for value in digests for row in db.execute(statement, dict(params, digest=value)).mappings()):
        if row['education_submission_id'] is None and any(
                is_education_reserved_filename(row[k]) for k in ('filename', 'job_name')):
            continue
        try:
            end = as_utc_datetime(row['ended_at'])
        except (TypeError, ValueError, OverflowError):
            continue
        seq = _binding(row)
        if row['captured_file'] is None and row['reset_seq'] is not None:
            current = str(row['reset_seq']).strip().strip('"')
            if current != '0' and (seq is None or str(seq) != current):
                continue
        key = (row['job_id'], seq) if seq is not None else row['id']
        attempts = by_file[row['digest']]
        priority = (_corrected(row), end, row['id'])
        if key not in attempts or priority > attempts[key][0]:
            attempts[key] = priority, row

    result = {}
    recent = {}
    for digest, attempts in by_file.items():
        rows = [(end, identifier, row) for (_, end, identifier), row in attempts.values()]
        recent[digest] = sorted(rows, reverse=True)[:10]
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


def _history_statement(history, order):
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed joins and shared policy fragments, bound digest
    return text(f"""WITH {_CANDIDATES}, picked AS MATERIALIZED (
            SELECT id FROM candidates WHERE {order} IS NOT NULL ORDER BY {order} DESC, id DESC LIMIT {CHECKED}
        ), {history}""")


def _binding(row):
    try:
        binding = print_failure.decoded(row['binding']) if row['binding'] else None
    except ValueError:
        return None
    if (isinstance(binding, dict) and binding.get('job_id') == row['job_id']
            and type(binding.get('seq')) is int):
        return binding['seq']


def _corrected(row):
    try:
        correction = print_failure._matching(row, 'correction')
        return bool((correction and correction.get('active')) or print_failure._matching(row, 'good'))
    except (KeyError, TypeError, ValueError):
        return False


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
