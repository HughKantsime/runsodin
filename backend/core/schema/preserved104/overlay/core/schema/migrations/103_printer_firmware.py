"""Firmware observations in UTC. The latest start is the current version."""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, MetaData, String, Table, inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:103-printer-firmware'
metadata = MetaData()
Table('printers', metadata, Column('id', Integer, primary_key=True))
history = Table('printer_firmware', metadata,
    Column('printer_id', Integer, ForeignKey('printers.id', ondelete='CASCADE'), primary_key=True),
    Column('first_seen_at', DateTime, primary_key=True),
    Column('version', String(64), nullable=False),
    Column('last_seen_at', DateTime, nullable=False),
    Column('new_version', String(64)))


def apply(connection):
    history.create(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    name = history.name
    columns = schema.get_columns(name) if schema.has_table(name) else []
    dialect = connection.dialect
    if ([(c['name'], c['type'].compile(dialect=dialect), c['nullable'], c['default']) for c in columns]
            != [(c.name, c.type.compile(dialect=dialect), c.nullable, None) for c in history.c]
            or schema.get_pk_constraint(name)['constrained_columns'] != ['printer_id', 'first_seen_at']
            or schema.get_unique_constraints(name) or schema.get_check_constraints(name) or schema.get_indexes(name)):
        raise MigrationError('Printer firmware schema differs')
    keys = schema.get_foreign_keys(name)
    if (len(keys) != 1 or keys[0]['constrained_columns'] != ['printer_id']
            or keys[0]['referred_table'] != 'printers' or keys[0]['referred_columns'] != ['id']
            or keys[0]['referred_schema'] is not None or keys[0]['options'].get('ondelete') != 'CASCADE'):
        raise MigrationError('Printer firmware reference differs')
