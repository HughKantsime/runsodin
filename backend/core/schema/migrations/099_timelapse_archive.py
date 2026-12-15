"""Copy journal independent of the lifetime of a recording or its numeric ID."""
from sqlalchemy import (BigInteger, CheckConstraint, Column, DateTime, Integer,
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
    # Compare the database's own normalization of the phase CHECK (as in 097).
    reference = copies.to_metadata(MetaData(), name='_check_timelapse_archive')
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
    # Keep paths and deletion intent. No badge until the worker has read the file again.
    connection.execute(copies.update().where(copies.c.phase == 'verified').values(
        phase='claimed', verified_at=None, next_attempt_at=None))
