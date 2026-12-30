"""Read-time human names. Raw dispatch and audit identity is never rewritten."""
import re
from sqlalchemy import bindparam, text

from core.controlled_parts import _file_rules

_TRANSPORT = re.compile(r'odin-dispatch-[0-9a-f-]+', re.IGNORECASE)


def _strip_extension(value):
    return re.sub(r'\.(?:gcode\.3mf|3mf|gcode|bgcode)$', '', (value or '').strip(), flags=re.IGNORECASE).strip()


def filename_stem(value):
    return _strip_extension((value or '').replace('\\', '/').rsplit('/', 1)[-1])


def human_name(stored=None, *, model_name=None, original_filename=None):
    # Model names made from filenames (e.g. "latch-v3.2-H2D-150-slot2-HF.gcode") keep no extension.
    for candidate in (_strip_extension(model_name), filename_stem(original_filename), _strip_extension(stored)):
        if candidate and candidate.strip() and not _TRANSPORT.search(candidate):
            return candidate.strip()
    return 'Unnamed print'


def job_name(stored, *, model_name=None, original_filename=None, project_name=None, previous_names=()):
    """An operator's job name wins. A name derived from the transport, the 3MF title, the filename, or the
    model/file's current or any audited earlier name does not, so a rename reaches every generated job name."""
    value = (stored or '').strip()
    derived = {name for name in (project_name, original_filename, filename_stem(original_filename),
                                 model_name, _strip_extension(model_name), *previous_names) if name}
    if value and not _TRANSPORT.search(value) and value not in derived and _strip_extension(value) == value:
        return value
    return human_name(stored, model_name=model_name, original_filename=original_filename)


# Shared with the optional library suggestion. History can still name a file
# whose blob is gone, so only the suggestion requires a present blob.
NON_EDUCATION_FILE = """
    NOT EXISTS (SELECT 1 FROM education_upload_operations o WHERE o.final_path=f.stored_path)
    AND NOT EXISTS (SELECT 1 FROM education_submissions s
                    WHERE s.print_file_id=f.id OR s.model_id=f.model_id OR s.print_file_id=m.print_file_id)
"""
UNRESTRICTED_NAME_FILE = NON_EDUCATION_FILE + ' AND NOT EXISTS (' + _file_rules('f.id') + ')'
PRINT_NAME_MATCH = """
    (f.filename=p.filename OR f.filename=p.job_name OR f.original_filename=p.filename OR f.original_filename=p.job_name)
    AND (f.org_id=COALESCE(printer.org_id,p.deleted_printer_org_id) OR f.org_id IS NULL)
"""


_QUERIES = {
    'print_file': """SELECT f.id,f.filename AS raw_name,m.name AS model_name,
        m.org_id AS model_org,f.original_filename,f.org_id AS file_org
        FROM print_files f LEFT JOIN models m ON m.id=f.model_id WHERE f.id IN :ids""",
    'job': """SELECT j.id, j.item_name AS raw_name, m.name AS model_name,
        m.org_id AS model_org, f.original_filename, f.org_id AS file_org, f.project_name,
        m.id AS model_id, f.id AS file_id
        FROM jobs j LEFT JOIN models jm ON jm.id=j.model_id
        LEFT JOIN print_files f ON f.id=COALESCE(j.print_file_id,jm.print_file_id,
            (SELECT MIN(pf.id) FROM print_files pf WHERE pf.job_id=j.id HAVING COUNT(*)=1))
        LEFT JOIN models m ON m.id=COALESCE(j.model_id,f.model_id) WHERE j.id IN :ids""",
    'print_job': f"""SELECT p.id, COALESCE(p.job_name,p.filename) AS raw_name,
        m.name AS model_name,m.org_id AS model_org,f.original_filename,f.org_id AS file_org
        FROM print_jobs p LEFT JOIN jobs j ON j.id=p.scheduled_job_id
        LEFT JOIN models jm ON jm.id=j.model_id
        LEFT JOIN printers printer ON printer.id=p.printer_id
        LEFT JOIN print_files f ON f.id=COALESCE(j.print_file_id,jm.print_file_id,
            (SELECT MIN(pf.id) FROM print_files pf WHERE pf.job_id=j.id HAVING COUNT(*)=1),
            (SELECT MIN(f.id) FROM print_files f LEFT JOIN models m ON m.id=f.model_id
             WHERE {PRINT_NAME_MATCH} AND {UNRESTRICTED_NAME_FILE} HAVING COUNT(*)=1))
        LEFT JOIN models m ON m.id=COALESCE(j.model_id,f.model_id) WHERE p.id IN :ids""",
    'archive': """SELECT a.id,a.print_name AS raw_name,m.name AS model_name,
        m.org_id AS model_org,f.original_filename,f.org_id AS file_org
        FROM print_archives a LEFT JOIN print_jobs p ON p.id=a.print_job_id
        LEFT JOIN jobs j ON j.id=COALESCE(p.scheduled_job_id,a.job_id)
        LEFT JOIN models jm ON jm.id=j.model_id
        LEFT JOIN print_files f ON f.id=COALESCE(j.print_file_id,a.print_file_id,jm.print_file_id,
            (SELECT MIN(pf.id) FROM print_files pf WHERE pf.job_id=j.id HAVING COUNT(*)=1))
        LEFT JOIN models m ON m.id=COALESCE(j.model_id,f.model_id) WHERE a.id IN :ids""",
}


def _audited_names(db, rows):
    """Raw earlier model/file names, batched for one page of jobs."""
    import json
    wanted = {('model', row['model_id']) for row in rows if row['model_id'] is not None} | {
        ('print_file', row['file_id']) for row in rows if row['file_id'] is not None}
    names = {}
    for entity, action in (('model', 'model.renamed'), ('print_file', 'print_file.renamed')):
        entity_ids = sorted(entity_id for kind, entity_id in wanted if kind == entity)
        if not entity_ids:
            continue
        query = text("SELECT entity_id, details FROM audit_logs WHERE action=:action AND entity_type=:entity "
                     "AND entity_id IN :ids").bindparams(bindparam('ids', expanding=True))
        for row in db.execute(query, {'action': action, 'entity': entity, 'ids': entity_ids}).mappings():
            try:
                details = json.loads(row['details']) if isinstance(row['details'], str) else row['details']
                before = details.get('before') if isinstance(details, dict) else None
            except (TypeError, ValueError):
                continue
            if isinstance(before, str) and before.strip():
                names.setdefault((entity, row['entity_id']), set()).add(before)
    return names


def _previous_names(db, rows):
    """Include display aliases as well as the audited names."""
    return {key: {alias for before in values
                  for alias in (before.strip(), _strip_extension(before), filename_stem(before))}
            for key, values in _audited_names(db, rows).items()}


def display_names(db, kind, ids, user=None, *, visibility_checked=False):
    """One bounded batch query, with the same tenant visibility as source names.

    ``visibility_checked`` is for source-owned readers that already applied the
    controlled job predicate in a batch. Model and file organization checks remain.
    """
    from core.rbac import check_org_access
    ids = list(dict.fromkeys(ids))
    result = {}
    for offset in range(0, len(ids), 400):
        query = text(_QUERIES[kind]).bindparams(bindparam('ids', expanding=True))
        rows = db.execute(query, {'ids': ids[offset:offset+400]}).mappings().all()
        previous = _previous_names(db, rows) if kind == 'job' else {}
        for row in rows:
            from core.controlled_parts import allowed
            if user is not None and not visibility_checked and not allowed(db, kind, row['id'], user):
                result[row['id']] = 'Controlled work'
                continue
            model = row['model_name'] if user is None or check_org_access(user, row['model_org']) else None
            filename = row['original_filename'] if user is None or check_org_access(user, row['file_org']) else None
            if kind == 'job':
                earlier = (previous.get(('model', row['model_id']), set()) if model is not None else set()) | (
                    previous.get(('print_file', row['file_id']), set()) if filename is not None else set())
                result[row['id']] = job_name(row['raw_name'], model_name=model, original_filename=filename,
                                             project_name=row['project_name'] if filename is not None else None,
                                             previous_names=earlier)
            else:
                result[row['id']] = human_name(row['raw_name'], model_name=model, original_filename=filename)
    return result


def name_payloads(db, kind, rows, user=None):
    from core.controlled_parts import allowed
    if user is not None:
        rows = [row for row in rows if allowed(db, kind, row['id'], user)]
    names = display_names(db, kind, [row['id'] for row in rows], user)
    return [dict(row, display_name=names.get(row['id'], human_name(row.get('item_name') or row.get('job_name') or row.get('print_name')))) for row in rows]


def name_jobs(db, jobs, user=None, *, visibility_checked=False):
    from core.controlled_parts import allowed
    if user is not None and not visibility_checked:
        jobs = [job for job in jobs if allowed(db, 'job', job.id, user)]
    names = display_names(db, 'job', [job.id for job in jobs], user, visibility_checked=visibility_checked)
    for job in jobs:
        job._read_display_name = names.get(job.id, human_name(job.item_name))
    return jobs


def name_printers(db, printers, user=None):
    """Batch the currently tracked print name for printer cards."""
    from core.controlled_parts import allowed
    if not printers:
        return printers
    query = text("SELECT id,printer_id FROM print_jobs WHERE printer_id IN :ids AND status='running' ORDER BY id DESC").bindparams(bindparam('ids', expanding=True))
    rows = db.execute(query, {'ids':[printer.id for printer in printers]}).mappings().all()
    names = display_names(db, 'print_job', [row['id'] for row in rows], user)
    active = {}
    for row in rows:
        active.setdefault(row['printer_id'], names[row['id']])
    for printer in printers:
        printer.current_print_display_name = active.get(printer.id)
        if printer.current_print_display_name and not allowed(db, 'printer_names', printer.id, user):
            printer.current_print_display_name = 'Controlled work'
    return printers


def observed_item_name(executor, print_job_id):
    """Name a newly attached metrics job using the same graph as history reads."""
    from core.dispatch_observation_executor import TransactionView
    # The query and replaced predicate are constants; the attempt id stays bound.
    query = _QUERIES['print_job'].replace('p.id IN :ids', 'p.id=:id')
    row = TransactionView(executor).execute(text(query), {'id':print_job_id}).mappings().first()
    if row is None:
        return human_name()
    model = row['model_name'] if row['model_org'] in (None, row['file_org']) else None
    return human_name(model_name=model, original_filename=row['original_filename'] or row['raw_name'])
