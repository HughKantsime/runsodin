"""Add optional target rules to maintenance task templates."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:066-maintenance-task-targets'
COLUMNS = ('applies_to', 'applies_to_values')


def _columns(connection):
    if connection.dialect.name not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported maintenance task dialect')
    return {c['name']: c for c in inspect(connection).get_columns('maintenance_tasks')}


def apply(connection):
    columns = _columns(connection)
    for name in COLUMNS:
        if name not in columns:
            connection.exec_driver_sql(f'ALTER TABLE maintenance_tasks ADD COLUMN {name} TEXT')
    validate(connection)


def validate(connection):
    columns = _columns(connection)
    for name in COLUMNS:
        column = columns.get(name)
        if (not column or str(column['type']) != 'TEXT' or not column['nullable']
                or column['default'] is not None or column.get('computed') or column.get('identity')):
            raise MigrationError(f'Maintenance task column {name} differs')
