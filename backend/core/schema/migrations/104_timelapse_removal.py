"""Per-storage confirmation and live identities of unfinished removals."""
from sqlalchemy import BigInteger, Column, DateTime, Index, Integer, MetaData, String, Table, Text, inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:104-timelapse-removal'
confirmations = Table('timelapse_removal_confirmations', MetaData(),
    Column('id', String(32), primary_key=True, nullable=False),
    *(Column(key, BigInteger, nullable=False) for key in (
        'root_device', 'root_inode', 'live_inode', 'live_uid', 'live_gid', 'live_mode', 'locks_inode')),
    Column('actor_id', Integer, nullable=False),
    Column('confirmed_at', DateTime(timezone=True), nullable=False),
    Column('superseded_at', DateTime(timezone=True)),
    Column('pending', Text, nullable=False))
active_root = Index('uq_timelapse_removal_active_root', confirmations.c.root_device, confirmations.c.root_inode,
                    unique=True, sqlite_where=confirmations.c.superseded_at.is_(None),
                    postgresql_where=confirmations.c.superseded_at.is_(None))


def apply(connection):
    confirmations.create(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    name = confirmations.name
    columns = schema.get_columns(name) if schema.has_table(name) else []
    dialect = connection.dialect
    if ([(c['name'], c['type'].compile(dialect=dialect), c['nullable'], c['default']) for c in columns]
            != [(c.name, c.type.compile(dialect=dialect), c.nullable, None) for c in confirmations.c]
            or schema.get_pk_constraint(name)['constrained_columns'] != ['id']
            or schema.get_unique_constraints(name) or schema.get_check_constraints(name)
            or schema.get_foreign_keys(name)):
        raise MigrationError('Recording folder confirmation schema differs')
    indexes = [(i['name'], i['column_names'], bool(i['unique']),
                str(i.get('dialect_options', {}).get(dialect.name + '_where', '')).strip('()').lower())
               for i in schema.get_indexes(name)]
    if indexes != [(active_root.name, ['root_device', 'root_inode'], True, 'superseded_at is null')]:
        raise MigrationError('Recording folder confirmation index differs')
