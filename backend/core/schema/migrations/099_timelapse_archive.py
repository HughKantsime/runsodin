"""Copy journal independent of the lifetime of a recording or its numeric ID."""
from sqlalchemy import (BigInteger, CheckConstraint, Column, DateTime, Index, Integer,
                        MetaData, String, Table, Text, inspect, text)

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:099-timelapse-archive'
copies = Table('timelapse_archive_copies', MetaData(),
    Column('nonce', String(64), primary_key=True),
    Column('timelapse_id', Integer, nullable=False),
    Column('digest', String(64), nullable=False),
    Column('byte_count', BigInteger, nullable=False),
    Column('relative_name', Text, nullable=False),
    Column('temporary_name', Text),
    Column('phase', Text, nullable=False),
    Column('reason', Text),
    Column('attempts', Integer, nullable=False, server_default=text('0')),
    Column('next_attempt_at', DateTime),
    Column('created_at', DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP')),
    Column('updated_at', DateTime, nullable=False, server_default=text('CURRENT_TIMESTAMP')),
    Column('verified_at', DateTime),
    CheckConstraint("phase IN ('claimed','copying','verified','failed','delete_pending','deleted')",
                    name='ck_timelapse_archive_phase'))

queue = Index('ix_timelapse_archive_queue', copies.c.phase, copies.c.created_at)


def apply(connection):
    copies.create(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    name = copies.name
    dialect = connection.dialect
    columns = schema.get_columns(name) if schema.has_table(name) else []
    if ([(c['name'], c['type'].compile(dialect=dialect), c['nullable'], str(c['default'] or '').lower())
         for c in columns] != [(c.name, c.type.compile(dialect=dialect), c.nullable,
                                str(c.server_default.arg).lower() if c.server_default else '') for c in copies.c]
            or schema.get_pk_constraint(name)['constrained_columns'] != ['nonce']
            or schema.get_foreign_keys(name) or schema.get_unique_constraints(name)):
        raise MigrationError('Timelapse archive schema differs')
    indexes = schema.get_indexes(name)
    if (len(indexes) != 1 or indexes[0]['name'] != queue.name or indexes[0]['unique']
            or indexes[0]['column_names'] != ['phase', 'created_at']
            or indexes[0].get('column_sorting') or indexes[0].get('include_columns')
            or indexes[0].get('dialect_options', {}).get(dialect.name + '_where') is not None):
        raise MigrationError('Timelapse archive queue index differs')
    # Compare the database's own normalization of the phase CHECK (as in 097).
    reference = copies.to_metadata(MetaData(), name='_check_timelapse_archive')
    reference.indexes.clear()
    reference._prefixes = ['TEMPORARY']
    reference.create(connection)
    try:
        temp = 'temp' if dialect.name == 'sqlite' else connection.scalar(text(
            'SELECT nspname FROM pg_namespace WHERE oid=pg_my_temp_schema()'))
        if schema.get_check_constraints(name) != schema.get_check_constraints(reference.name, schema=temp):
            raise MigrationError('Timelapse archive phase check differs')
    finally:
        reference.drop(connection)


def after_restore(connection):
    # Only phase='verified' grants a badge. Keep the timestamp so cleanup can
    # distinguish a possible final file from a claim that never wrote anything.
    connection.execute(copies.update().where(copies.c.phase == 'verified').values(
        phase='claimed', next_attempt_at=None))
    # The copy of an open claim may have finished after the backup was taken.
    connection.execute(copies.update().where(copies.c.phase.in_(('claimed', 'copying', 'failed')),
        copies.c.verified_at.is_(None)).values(verified_at=copies.c.created_at))
