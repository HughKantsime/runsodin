"""Add custom_field_definitions table (with partial unique indexes) and custom_fields JSON columns on spools and filament_library."""
from sqlalchemy import Boolean, Column, DateTime, Index, Integer, JSON, MetaData, String, Table, inspect, text
from sqlalchemy.sql import func

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:075-custom-fields'
TABLE = 'custom_field_definitions'
INDEX_ORG = 'uq_custom_field_def_org'
INDEX_GLOBAL = 'uq_custom_field_def_global'
COLUMN = 'custom_fields'
VALUE_TABLES = ('spools', 'filament_library')

DEF_COLUMNS = (
    ('id', 'INTEGER', False),
    ('entity', 'VARCHAR(16)', False),
    ('org_id', 'INTEGER', True),
    ('key', 'VARCHAR(40)', False),
    ('label', 'VARCHAR(80)', False),
    ('field_type', 'VARCHAR(16)', False),
    ('choices', 'JSON', True),
    ('multi_choice', 'BOOLEAN', False),
    ('sort_order', 'INTEGER', False),
    ('created_at', 'DATETIME', True),
)


def _definition_table(name=TABLE):
    metadata = MetaData()
    return Table(
        name,
        metadata,
        Column('id', Integer, primary_key=True),
        Column('entity', String(16), nullable=False),
        Column('org_id', Integer, nullable=True),
        Column('key', String(40), nullable=False),
        Column('label', String(80), nullable=False),
        Column('field_type', String(16), nullable=False),
        Column('choices', JSON(none_as_null=True), nullable=True),
        Column('multi_choice', Boolean, nullable=False, default=False),
        Column('sort_order', Integer, nullable=False, default=0),
        Column('created_at', DateTime, server_default=func.now()),
        Index(
            INDEX_ORG, 'entity', 'org_id', 'key',
            unique=True,
            sqlite_where=text('org_id IS NOT NULL'),
            postgresql_where=text('org_id IS NOT NULL'),
        ),
        Index(
            INDEX_GLOBAL, 'entity', 'key',
            unique=True,
            sqlite_where=text('org_id IS NULL'),
            postgresql_where=text('org_id IS NULL'),
        ),
    )


def _dialect_and_schema(connection):
    dialect = connection.dialect.name
    if dialect not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported custom fields dialect')
    return dialect, ('public' if dialect == 'postgresql' else None)


def _norm_predicate(index, dialect):
    predicate = str((index or {}).get('dialect_options', {}).get(dialect + '_where', ''))
    return ''.join(predicate.lower().replace('(', '').replace(')', '').split())


def apply(connection):
    _, schema = _dialect_and_schema(connection)
    inspector = inspect(connection)
    if not inspector.has_table(TABLE, schema=schema):
        _definition_table(TABLE).create(connection, checkfirst=True)
    else:
        connection.exec_driver_sql(
            f'CREATE UNIQUE INDEX IF NOT EXISTS {INDEX_ORG} '
            f'ON {TABLE} (entity, org_id, key) WHERE org_id IS NOT NULL'
        )
        connection.exec_driver_sql(
            f'CREATE UNIQUE INDEX IF NOT EXISTS {INDEX_GLOBAL} '
            f'ON {TABLE} (entity, key) WHERE org_id IS NULL'
        )
    for table_name in VALUE_TABLES:
        existing = {c['name'] for c in inspector.get_columns(table_name, schema=schema)}
        if COLUMN not in existing:
            connection.exec_driver_sql(f'ALTER TABLE {table_name} ADD COLUMN {COLUMN} JSON')
    validate(connection)


def validate(connection):
    dialect, schema = _dialect_and_schema(connection)
    inspector = inspect(connection)
    if not inspector.has_table(TABLE, schema=schema):
        raise MigrationError('Custom field definitions table is missing')
    columns = {c['name']: c for c in inspector.get_columns(TABLE, schema=schema)}
    if set(columns) != {name for name, _, _ in DEF_COLUMNS}:
        raise MigrationError('Custom field definitions columns differ')
    for name, kind, nullable in DEF_COLUMNS:
        col = columns.get(name)
        expected_type = 'TIMESTAMP' if dialect == 'postgresql' and kind == 'DATETIME' else kind
        if (col is None or str(col['type']).upper() != expected_type
                or bool(col['nullable']) != nullable
                or col.get('computed') or col.get('identity')):
            raise MigrationError(f'Custom field definition column {name} differs')
        if name not in ('id', 'created_at') and col['default'] is not None:
            raise MigrationError(f'Custom field definition column {name} differs')
    pk = inspector.get_pk_constraint(TABLE, schema=schema)
    if (pk or {}).get('constrained_columns') != ['id']:
        raise MigrationError('Custom field definitions primary key differs')
    indexes = inspector.get_indexes(TABLE, schema=schema)
    org_idx = next((i for i in indexes if i['name'] == INDEX_ORG), None)
    if (not org_idx or not org_idx['unique']
            or org_idx['column_names'] != ['entity', 'org_id', 'key']
            or _norm_predicate(org_idx, dialect) != 'org_idisnotnull'):
        raise MigrationError('Custom field definitions org index differs')
    global_idx = next((i for i in indexes if i['name'] == INDEX_GLOBAL), None)
    if (not global_idx or not global_idx['unique']
            or global_idx['column_names'] != ['entity', 'key']
            or _norm_predicate(global_idx, dialect) != 'org_idisnull'):
        raise MigrationError('Custom field definitions global index differs')

    for table_name in VALUE_TABLES:
        tbl_cols = {c['name']: c for c in inspector.get_columns(table_name, schema=schema)}
        column = tbl_cols.get(COLUMN)
        if (column is None or str(column['type']).upper() != 'JSON'
                or not column['nullable'] or column['default'] is not None
                or column.get('computed') or column.get('identity')):
            raise MigrationError(f'Custom fields column on {table_name} differs')
