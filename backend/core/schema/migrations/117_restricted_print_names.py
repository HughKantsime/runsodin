"""Repair stored names of printer-started jobs. No schema change."""
import json

from sqlalchemy import text

from core.display_names import PRINT_NAME_MATCH, UNRESTRICTED_NAME_FILE, human_name
from core.schema.migrator import validate_column_shape

MIGRATION_ID = 'python:117-restricted-print-names'

# Reproduce the old lookup: count *all* matches, then check the winning file.
# As in observed_item_name, a model from a different organization was ignored.
_CANDIDATES = f"""
    SELECT j.id,j.item_name,p.job_name,p.filename,f.original_filename,
           CASE WHEN m.org_id IS NULL OR m.org_id=f.org_id THEN m.name END AS model_name
    FROM jobs j JOIN print_jobs p ON p.scheduled_job_id=j.id
    LEFT JOIN printers printer ON printer.id=p.printer_id
    JOIN print_files f ON f.id=(
        SELECT MIN(f.id) FROM print_files f WHERE {PRINT_NAME_MATCH} HAVING COUNT(*)=1)
    LEFT JOIN models m ON m.id=f.model_id
    WHERE j.print_file_id IS NULL AND j.model_id IS NULL
      AND NOT EXISTS (SELECT 1 FROM print_files pf WHERE pf.job_id=j.id)
      AND j.id NOT IN (SELECT entity_id FROM audit_logs WHERE action='job.restricted_name_removed'
                       AND entity_type='job' AND entity_id IS NOT NULL)
      AND NOT ({UNRESTRICTED_NAME_FILE})
    ORDER BY j.id,p.id
"""


def validate(connection):
    validate_column_shape(connection, 'jobs', 'item_name', 'VARCHAR(200) NOT NULL')


def apply(connection):
    # Avoid looking up every historical print on installations without restrictions.
    if not connection.execute(text("""
        SELECT 1 FROM controlled_files UNION ALL SELECT 1 FROM controlled_jobs
        UNION ALL SELECT 1 FROM education_upload_operations
        UNION ALL SELECT 1 FROM education_submissions LIMIT 1
    """)).first():
        return
    # SQLite bootstrap holds BEGIN IMMEDIATE. Lock the job on PostgreSQL too
    # so an operator edit cannot race the comparison and replacement.
    lock = ' FOR UPDATE OF j' if connection.dialect.name == 'postgresql' else ''
    # Multiple attempts can refer to one job. Repair it once, including on replay.
    last_repaired = None
    for row in connection.execute(text(_CANDIDATES + lock)):
        if row.id == last_repaired:
            continue
        derived = human_name(model_name=row.model_name, original_filename=row.original_filename)
        if row.item_name != derived:
            continue
        name = human_name(row.job_name or row.filename)[:200]
        if name == row.item_name:
            continue
        connection.execute(text('UPDATE jobs SET item_name=:name WHERE id=:id'), {'id': row.id, 'name': name})
        connection.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) "
                                "VALUES('job.restricted_name_removed','job',:id,:details)"),
                           {'id': row.id, 'details': json.dumps({'job_id': row.id})})
        last_repaired = row.id
