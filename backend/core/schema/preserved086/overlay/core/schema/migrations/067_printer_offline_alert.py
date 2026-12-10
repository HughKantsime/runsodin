"""Append the offline alert label. SQLite stores unrestricted VARCHAR(19)."""
from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import ENUM

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:067-printer-offline-alert'
PRIOR = ('print_complete', 'print_failed', 'print_paused', 'print_cancelled',
         'printer_error', 'spool_low', 'maintenance_overdue', 'job_submitted',
         'job_approved', 'job_rejected', 'spaghetti_detected', 'first_layer_issue',
         'detachment_detected', 'bed_cooled', 'queue_added', 'queue_skipped',
         'queue_failed_start', 'audit_integrity')
CURRENT = PRIOR + ('printer_offline',)


def shape(connection):
    inspector = inspect(connection)
    for table in ('alerts', 'alert_preferences'):
        column = next((c for c in inspector.get_columns(table) if c['name'] == 'alert_type'), {})
        datatype = column.get('type')
        if connection.dialect.name == 'postgresql':
            if not isinstance(datatype, ENUM) or datatype.name != 'alerttype':
                raise MigrationError('Expected native alerttype on ' + table)
        elif connection.dialect.name != 'sqlite' or str(datatype) != 'VARCHAR(19)':
            raise MigrationError('Unexpected alert type on ' + table)
        elif any('alert_type' in check['sqltext'].lower() for check in inspector.get_check_constraints(table)):
            raise MigrationError('Unexpected alert type constraint on ' + table)
    if connection.dialect.name == 'sqlite':
        return CURRENT
    return next((tuple(e['labels']) for e in inspector.get_enums(schema='public')
                 if e['name'] == 'alerttype'), ())


def apply(connection):
    if shape(connection) == PRIOR:
        connection.exec_driver_sql("ALTER TYPE public.alerttype ADD VALUE 'printer_offline'")
    validate(connection)


def validate(connection):
    if shape(connection) != CURRENT:
        raise MigrationError('Alert enum labels differ')
