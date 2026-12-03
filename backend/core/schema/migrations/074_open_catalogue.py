"""Add nullable external_id column and partial unique index to filament_library."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:074-open-catalogue'
COLUMN = 'external_id'
INDEX = 'uq_filament_external_id'


def _schema_info(connection):
    dialect = connection.dialect.name
    if dialect not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported Open catalogue filament link dialect')
    schema = 'public' if dialect == 'postgresql' else None
    inspector = inspect(connection)
    columns = {c['name']: c for c in inspector.get_columns('filament_library', schema=schema)}
    indexes = inspector.get_indexes('filament_library', schema=schema)
    return dialect, columns, indexes


def apply(connection):
    _, columns, _ = _schema_info(connection)
    if COLUMN not in columns:
        connection.exec_driver_sql(f'ALTER TABLE filament_library ADD COLUMN {COLUMN} VARCHAR(200)')
    connection.exec_driver_sql(
        f'CREATE UNIQUE INDEX IF NOT EXISTS {INDEX} '
        f'ON filament_library ({COLUMN}) WHERE {COLUMN} IS NOT NULL'
    )
    validate(connection)


def validate(connection):
    dialect, columns, indexes = _schema_info(connection)
    column = columns.get(COLUMN)
    if (column is None or str(column['type']).upper() != 'VARCHAR(200)'
            or not column['nullable'] or column['default'] is not None
            or column.get('computed') or column.get('identity')):
        raise MigrationError('Open catalogue filament link column differs')
    index = next((i for i in indexes if i['name'] == INDEX), None)
    predicate = str((index or {}).get('dialect_options', {}).get(dialect + '_where', ''))
    predicate = ''.join(predicate.lower().replace('(', '').replace(')', '').split())
    if not index or not index['unique'] or index['column_names'] != [COLUMN] or predicate != f'{COLUMN}isnotnull':
        raise MigrationError('Open catalogue filament link index differs')
