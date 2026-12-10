"""Append the first-layer alert label. SQLite's existing VARCHAR needs no DDL."""
from importlib import import_module

from core.schema.migrator import MigrationError


MIGRATION_ID = 'python:080-first-layer-done-alert'
offline = import_module('core.schema.migrations.067_printer_offline_alert')
PRIOR = offline.CURRENT
CURRENT = PRIOR + ('first_layer_done',)


def apply(connection):
    if connection.dialect.name == 'postgresql' and offline.shape(connection) == PRIOR:
        connection.exec_driver_sql("ALTER TYPE public.alerttype ADD VALUE 'first_layer_done'")
    validate(connection)


def validate(connection):
    expected = PRIOR if connection.dialect.name == 'sqlite' else CURRENT
    if offline.shape(connection) != expected:
        raise MigrationError('Alert enum labels differ')
