"""Add optional material, temperature, weight, appearance and multi-colour fields to filament_library."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:072-filament-record'
COLUMNS = {
    'density_g_cm3': 'FLOAT',
    'diameter_mm': 'FLOAT',
    'net_weight_g': 'FLOAT',
    'empty_spool_weight_g': 'FLOAT',
    'nozzle_temp_min_c': 'INTEGER',
    'nozzle_temp_max_c': 'INTEGER',
    'bed_temp_min_c': 'INTEGER',
    'bed_temp_max_c': 'INTEGER',
    'chamber_temp_c': 'INTEGER',
    'drying_temp_c': 'INTEGER',
    'drying_hours': 'FLOAT',
    'article_number': 'VARCHAR(64)',
    'finish': 'VARCHAR(32)',
    'pattern': 'VARCHAR(32)',
    'translucent': 'BOOLEAN',
    'glow': 'BOOLEAN',
    'multi_color_hexes': 'JSON',
    'multi_color_direction': 'TEXT',
}


def _columns(connection):
    dialect = connection.dialect.name
    if dialect not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported filament record dialect')
    schema = 'public' if dialect == 'postgresql' else None
    return dialect, {c['name']: c for c in inspect(connection).get_columns('filament_library', schema=schema)}


def apply(connection):
    _, existing = _columns(connection)
    for name, kind in COLUMNS.items():
        if name not in existing:
            connection.exec_driver_sql(f'ALTER TABLE filament_library ADD COLUMN {name} {kind}')
    validate(connection)


def validate(connection):
    dialect, existing = _columns(connection)
    for name, kind in COLUMNS.items():
        column = existing.get(name)
        expected_type = 'DOUBLE PRECISION' if dialect == 'postgresql' and kind == 'FLOAT' else kind
        if (column is None or str(column['type']).upper() != expected_type
                or not column['nullable'] or column['default'] is not None
                or column.get('computed') or column.get('identity')):
            raise MigrationError(f'Filament record column {name} differs')
