"""Store optional drying observations alongside AMS sensor readings."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:101-ams-drying'
COLUMNS = {'dry_status': 'TEXT', 'dry_minutes_left': 'INTEGER',
           'dry_target_temp': 'INTEGER', 'dry_filament': 'TEXT'}


def _columns(connection):
    if connection.dialect.name not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported AMS telemetry dialect')
    return {c['name']: c for c in inspect(connection).get_columns('ams_telemetry')}


def apply(connection):
    existing = _columns(connection)
    for name, column_type in COLUMNS.items():
        if name not in existing:
            connection.exec_driver_sql(f'ALTER TABLE ams_telemetry ADD COLUMN {name} {column_type}')
    validate(connection)


def validate(connection):
    columns = _columns(connection)
    for name, column_type in COLUMNS.items():
        column = columns.get(name)
        if (not column or str(column['type']) != column_type or not column['nullable']
                or column['default'] is not None or column.get('computed') or column.get('identity')):
            raise MigrationError(f'AMS drying column shape differs: {name}')
