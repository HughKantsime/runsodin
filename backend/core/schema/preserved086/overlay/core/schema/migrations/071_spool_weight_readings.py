"""Bounded AMS measurement and runout history, owned by the spool."""
from sqlalchemy import (
    CheckConstraint, Column, DOUBLE_PRECISION, ForeignKey, Identity, Index, Integer, MetaData,
    REAL, TIMESTAMP, Table, Text, inspect, text,
)

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:071-spool-weight-readings'
TABLE = 'spool_weight_readings'


def _table(name):
    metadata = MetaData()
    Table('spools', metadata, Column('id', Integer, primary_key=True))
    table = Table(name, metadata,
        Column('id', Integer, Identity(), primary_key=True),
        Column('spool_id', Integer, ForeignKey('spools.id', ondelete='CASCADE'), nullable=False),
        Column('kind', Text, nullable=False),
        Column('printer_id', Integer),
        Column('grams', REAL().with_variant(DOUBLE_PRECISION(), 'postgresql')),
        Column('recorded_at', TIMESTAMP, nullable=False),
        CheckConstraint("kind IN ('ams','runout')"),
        sqlite_autoincrement=True)
    Index(f'ix_{name}_spool_id_id', table.c.spool_id, table.c.id)
    return table


def apply(connection):
    _table(TABLE).create(connection, checkfirst=True)
    validate(connection)


def _shape(connection, name):
    inspector = inspect(connection)
    columns = inspector.get_columns(name)
    return (
        [(c['name'], str(c['type']), c['nullable'], c['default'], c.get('identity')) for c in columns],
        inspector.get_pk_constraint(name)['constrained_columns'],
        [(fk['constrained_columns'], fk['referred_schema'], fk['referred_table'], fk['referred_columns'],
          fk['options']) for fk in inspector.get_foreign_keys(name)],
        [ck['sqltext'] for ck in inspector.get_check_constraints(name)],
        inspector.get_unique_constraints(name),
        [(ix['name'] == f'ix_{name}_spool_id_id', ix['column_names'], ix['unique'], ix.get('dialect_options'))
         for ix in inspector.get_indexes(name)],
    )


def validate(connection):
    if not inspect(connection).has_table(TABLE):
        raise MigrationError('Spool weight history table is missing')
    # Compare native check expressions, types and identity options on the running provider.
    reference = _table('_validate_spool_weight_readings')
    reference.create(connection)
    try:
        if _shape(connection, TABLE) != _shape(connection, reference.name):
            raise MigrationError('Spool weight history table shape differs')
        if connection.dialect.name == 'sqlite':
            ddl = connection.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:name"),
                                     {'name': TABLE}).scalar_one()
            if 'PRIMARY KEY AUTOINCREMENT' not in ' '.join(ddl.upper().split()):
                raise MigrationError('Spool weight history requires an automatic reading ID')
        elif connection.execute(text('SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass(:name) AND NOT convalidated'),
                                {'name': TABLE}).first():
            raise MigrationError('Spool weight history constraints are not validated')
    finally:
        reference.drop(connection)
