"""Append PCTG to the shared filament enum. SQLite retains VARCHAR(11)."""
from importlib import import_module

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:105-pctg'
six = import_module('core.schema.migrations.059_six_materials')
CURRENT = six.CURRENT + ('PCTG',)


def apply(connection):
    if connection.dialect.name == 'postgresql' and six._shape(connection) == six.CURRENT:
        connection.exec_driver_sql("ALTER TYPE public.filamenttype ADD VALUE 'PCTG'")
    validate(connection)


def validate(connection):
    expected = six.CURRENT if connection.dialect.name == 'sqlite' else CURRENT
    if six._shape(connection) != expected:
        raise MigrationError('Filament enum labels differ')
