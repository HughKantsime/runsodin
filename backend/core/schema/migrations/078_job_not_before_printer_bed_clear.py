"""Store optional job start times and printer bed-clear times."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:078-job-not-before-printer-bed-clear'


def _columns(connection):
    dialect = connection.dialect.name
    if dialect not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported scheduling migration dialect')
    stamp = 'DATETIME' if dialect == 'sqlite' else 'TIMESTAMP'
    for table, name, kind in [('jobs', 'not_before', stamp), ('printers', 'bed_clear_minutes', 'INTEGER')]:
        columns = inspect(connection).get_columns(table)
        yield table, name, kind, next((col for col in columns if col['name'] == name), None)


def apply(connection):
    for table, name, kind, column in _columns(connection):
        if column is None:
            connection.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN {name} {kind}')
    validate(connection)


def validate(connection):
    for table, name, kind, column in _columns(connection):
        if (not column or str(column['type']) != kind or getattr(column['type'], 'timezone', False)
                or not column['nullable'] or column['default'] is not None
                or column.get('computed') or column.get('identity')):
            raise MigrationError(f'{table}.{name} column shape differs')
