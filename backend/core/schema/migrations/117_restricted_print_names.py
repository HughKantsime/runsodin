"""Repair stored names of printer-started jobs. No schema change."""
import json

from sqlalchemy import text

from core.display_names import PRINT_NAME_MATCH, UNRESTRICTED_NAME_FILE, _audited_names, human_name
from core.schema.migrator import validate_column_shape

MIGRATION_ID = 'python:117-restricted-print-names'

# Only the first attempt supplied the stored name. More files with the same
# name may have arrived since then, so consider every restricted match.
_CANDIDATES = f"""
    SELECT j.id,j.item_name,p.job_name,p.filename,f.id AS file_id,f.original_filename,
           CASE WHEN m.org_id IS NULL OR m.org_id=f.org_id THEN m.id END AS model_id,
           CASE WHEN m.org_id IS NULL OR m.org_id=f.org_id THEN m.name END AS model_name
    FROM jobs j
    JOIN (SELECT scheduled_job_id,MIN(id) AS attempt_id FROM print_jobs
          WHERE scheduled_job_id IS NOT NULL GROUP BY scheduled_job_id) first_attempt
      ON first_attempt.scheduled_job_id=j.id
    JOIN print_jobs p ON p.id=first_attempt.attempt_id
    LEFT JOIN printers printer ON printer.id=p.printer_id
    JOIN print_files f ON {PRINT_NAME_MATCH}
    LEFT JOIN models m ON m.id=f.model_id
    WHERE j.print_file_id IS NULL AND j.model_id IS NULL
      AND NOT EXISTS (SELECT 1 FROM print_files pf WHERE pf.job_id=j.id)
      AND j.id NOT IN (SELECT entity_id FROM audit_logs WHERE action='job.restricted_name_removed'
                       AND entity_type='job' AND entity_id IS NOT NULL)
      AND NOT ({UNRESTRICTED_NAME_FILE})
    ORDER BY j.id
"""


def validate(connection):
    validate_column_shape(connection, 'jobs', 'item_name', 'VARCHAR(200) NOT NULL')


def _derived_names(row, previous):
    models = previous.get(('model', row.model_id), ())
    files = previous.get(('print_file', row.file_id), ())
    for model in (row.model_name, *models):
        for filename in (row.original_filename, *files):
            yield human_name(model_name=model, original_filename=filename)


def apply(connection):
    # Avoid looking up every historical print on installations without restrictions.
    if not connection.execute(text("""
        SELECT 1 FROM controlled_files UNION ALL SELECT 1 FROM controlled_jobs
        UNION ALL SELECT 1 FROM education_upload_operations
        UNION ALL SELECT 1 FROM education_submissions LIMIT 1
    """)).first():
        return
    # Keep rename lookups bounded, even when multiple files match one job.
    last_repaired = None
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- _CANDIDATES is a module constant built only from the two literal SQL fragments imported from core.display_names; no request or database value reaches it
    for rows in connection.execute(text(_CANDIDATES)).mappings().partitions(400):
        previous = _audited_names(connection, rows)
        for row in rows:
            if row.id == last_repaired:
                continue
            if not any(row.item_name in (name, name[:200]) for name in _derived_names(row, previous)):
                continue
            name = human_name(row.job_name or row.filename)[:200]
            if name == row.item_name:
                continue
            # Replace only the name that was compared: an operator edit made meanwhile wins.
            if connection.execute(text('UPDATE jobs SET item_name=:name WHERE id=:id AND item_name=:old'),
                                  {'id': row.id, 'name': name, 'old': row.item_name}).rowcount != 1:
                continue
            connection.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) "
                                    "VALUES('job.restricted_name_removed','job',:id,:details)"),
                               {'id': row.id, 'details': json.dumps({'job_id': row.id})})
            last_repaired = row.id
