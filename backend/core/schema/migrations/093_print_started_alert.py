"""Append the print started label. SQLite retains its unrestricted VARCHAR(19)."""
from importlib import import_module

from core.schema.migrator import MigrationError


MIGRATION_ID = 'python:093-print-started-alert'
first_layer = import_module('core.schema.migrations.080_first_layer_done_alert')
offline = first_layer.offline
PRIOR = first_layer.CURRENT
CURRENT = PRIOR + ('print_started',)


def apply(connection):
    if connection.dialect.name == 'postgresql' and offline.shape(connection) == PRIOR:
        connection.exec_driver_sql("ALTER TYPE public.alerttype ADD VALUE 'print_started'")
    validate(connection)


def validate(connection):
    expected = offline.CURRENT if connection.dialect.name == 'sqlite' else CURRENT
    if offline.shape(connection) != expected:
        raise MigrationError('Alert enum labels differ')
