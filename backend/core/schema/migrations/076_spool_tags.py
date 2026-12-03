"""Add spool_tags table for hardware tag UIDs linked to spools."""
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, MetaData, String, Table, inspect
from sqlalchemy.sql import func

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:076-spool-tags'
TABLE = 'spool_tags'
INDEX_UID = 'uq_spool_tags_uid'
INDEX_SPOOL = 'ix_spool_tags_spool_id'

COLUMNS = (
    ('id', 'INTEGER', False),
    ('uid', 'VARCHAR(32)', False),
    ('spool_id', 'INTEGER', False),
    ('org_id', 'INTEGER', True),
    ('label', 'VARCHAR(40)', True),
    ('created_at', 'DATETIME', True),
    ('created_by', 'INTEGER', True),
)


def _tags_table(name=TABLE):
    metadata = MetaData()
    Table('spools', metadata, Column('id', Integer, primary_key=True))
    return Table(
        name,
        metadata,
        Column('id', Integer, primary_key=True),
        Column('uid', String(32), nullable=False),
        Column('spool_id', Integer, ForeignKey('spools.id', ondelete='CASCADE'), nullable=False),
        Column('org_id', Integer, nullable=True),
        Column('label', String(40), nullable=True),
        Column('created_at', DateTime, server_default=func.now()),
        Column('created_by', Integer, nullable=True),
        Index(INDEX_UID, 'uid', unique=True),
        Index(INDEX_SPOOL, 'spool_id'),
    )


def _dialect_and_schema(connection):
    dialect = connection.dialect.name
    if dialect not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported spool tags dialect')
    return dialect, ('public' if dialect == 'postgresql' else None)


def apply(connection):
    _, schema = _dialect_and_schema(connection)
    inspector = inspect(connection)
    if not inspector.has_table(TABLE, schema=schema):
        _tags_table(TABLE).create(connection, checkfirst=True)
    else:
        connection.exec_driver_sql(
            f'CREATE UNIQUE INDEX IF NOT EXISTS {INDEX_UID} ON {TABLE} (uid)'
        )
        connection.exec_driver_sql(
            f'CREATE INDEX IF NOT EXISTS {INDEX_SPOOL} ON {TABLE} (spool_id)'
        )
    validate(connection)


def validate(connection):
    dialect, schema = _dialect_and_schema(connection)
    inspector = inspect(connection)
    if not inspector.has_table(TABLE, schema=schema):
        raise MigrationError('Spool tags table is missing')
    columns = {c['name']: c for c in inspector.get_columns(TABLE, schema=schema)}
    if set(columns) != {name for name, _, _ in COLUMNS}:
        raise MigrationError('Spool tags columns differ')
    for name, kind, nullable in COLUMNS:
        col = columns.get(name)
        expected_type = 'TIMESTAMP' if dialect == 'postgresql' and kind == 'DATETIME' else kind
        if (col is None or str(col['type']).upper() != expected_type
                or bool(col['nullable']) != nullable
                or col.get('computed') or col.get('identity')):
            raise MigrationError(f'Spool tags column {name} differs')
        if name not in ('id', 'created_at') and col['default'] is not None:
            raise MigrationError(f'Spool tags column {name} differs')
    pk = inspector.get_pk_constraint(TABLE, schema=schema)
    if (pk or {}).get('constrained_columns') != ['id']:
        raise MigrationError('Spool tags primary key differs')
    fks = inspector.get_foreign_keys(TABLE, schema=schema)
    spool_fk = next(
        (
            fk for fk in fks
            if fk.get('constrained_columns') == ['spool_id']
            and fk.get('referred_table') == 'spools'
            and fk.get('referred_columns') == ['id']
            and str((fk.get('options') or {}).get('ondelete') or '').upper() == 'CASCADE'
        ),
        None,
    )
    if spool_fk is None:
        raise MigrationError('Spool tags spool_id foreign key differs')
    indexes = inspector.get_indexes(TABLE, schema=schema)
    uid_idx = next((i for i in indexes if i['name'] == INDEX_UID), None)
    if not uid_idx or not uid_idx['unique'] or uid_idx['column_names'] != ['uid']:
        raise MigrationError('Spool tags uid unique index differs')
    spool_idx = next((i for i in indexes if i['name'] == INDEX_SPOOL), None)
    if not spool_idx or spool_idx['unique'] or spool_idx['column_names'] != ['spool_id']:
        raise MigrationError('Spool tags spool_id index differs')
