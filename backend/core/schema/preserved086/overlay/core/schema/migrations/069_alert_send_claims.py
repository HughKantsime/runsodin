"""Five-minute claims for immediate per-user email and browser push."""
from sqlalchemy import (
    CheckConstraint, Column, DateTime, ForeignKey, Integer, MetaData, String, Table, inspect, text,
)

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:069-alert-send-claims'
TABLE = 'alert_send_claims'
# Users is owned by the raw SQL migrations, outside the ORM metadata.
users = Table('users', MetaData(), Column('id', Integer, primary_key=True))


def claim_table(metadata, name=TABLE):
    return Table(name, metadata,
        Column('user_id', Integer, ForeignKey(users.c.id, ondelete='CASCADE'), primary_key=True),
        Column('channel', String(5), primary_key=True),
        Column('alert_key', String(64), primary_key=True),
        Column('claimed_at', DateTime(timezone=True), nullable=False, index=True),
        CheckConstraint("channel IN ('email', 'push')"),
        CheckConstraint("length(alert_key) = 64 AND alert_key NOT GLOB '*[^0-9a-f]*'").ddl_if(dialect='sqlite'),
        CheckConstraint("alert_key ~ '^[0-9a-f]{64}$'").ddl_if(dialect='postgresql'))


def _shape(conn, table):
    i = inspect(conn)
    return (
        [(c['name'], c['type'].compile(dialect=conn.dialect), c['nullable'], c['default'])
         for c in i.get_columns(table)],
        i.get_pk_constraint(table)['constrained_columns'],
        [(f['constrained_columns'], f['referred_schema'], f['referred_table'], f['referred_columns'], f['options'])
         for f in i.get_foreign_keys(table)],
        sorted(c['sqltext'] for c in i.get_check_constraints(table)),
        [(x['column_names'], x['unique'], x.get('dialect_options')) for x in i.get_indexes(table)],
        i.get_unique_constraints(table),
    )


def validate(connection):
    if not inspect(connection).has_table(TABLE):
        raise MigrationError('Alert send claims table missing')
    reference = claim_table(MetaData(), '_validate_alert_send_claims')
    reference.create(connection)
    try:
        if _shape(connection, TABLE) != _shape(connection, reference.name):
            raise MigrationError('Alert send claims table shape differs')
        if connection.dialect.name == 'postgresql' and connection.execute(text(
                "SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass(:table) AND NOT convalidated"),
                {'table': TABLE}).first():
            raise MigrationError('Alert send claims constraints are not validated')
    finally:
        reference.drop(connection)


def apply(connection):
    claim_table(MetaData()).create(connection, checkfirst=True)
    validate(connection)
