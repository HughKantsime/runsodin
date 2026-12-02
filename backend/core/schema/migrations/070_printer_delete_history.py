"""Retain physical print history and its read scope when retiring a printer."""
import importlib
import re
from types import FunctionType, SimpleNamespace

from sqlalchemy import inspect, text

from core.schema.migrator import MigrationError, validate_column_shape

MIGRATION_ID = 'python:070-printer-delete-history'
PRINTER_KEYS = {'print_jobs': 'printer_id', 'printer_profiles': 'last_applied_printer_id'}
HISTORY_COLUMNS = {
    'printer_name': 'TEXT',
    # Historical identity for failure notes, never a link to a live printer.
    'deleted_printer_id': 'INTEGER',
    'deleted_printer_org_id': 'INTEGER REFERENCES groups(id) ON DELETE SET NULL',
    'deleted_printer_public': 'BOOLEAN',
}


# 022 protects a priced attempt against reassignment. The FK action runs
# after the parent row disappears. Direct detach and reattach remain refused.
LIFETIMES = importlib.import_module('core.schema.migrations.022_economic_source_lifetimes')
SQLITE_GUARD = 'print_jobs_economic_birth_update'
PG_GUARD = 'print_jobs_economic_birth_guard'


def _allow_parent_delete(body, comparison, printers):
    if body.count(comparison) != 1:
        raise MigrationError('Unknown economic printer identity guard')
    return body.replace(comparison, f'({comparison} AND (NEW.printer_id IS NOT NULL OR '
                        f'EXISTS(SELECT 1 FROM {printers} WHERE id=OLD.printer_id)))')


def sqlite_guards():
    guards = LIFETIMES._sqlite_triggers()
    guards[SQLITE_GUARD] = _allow_parent_delete(guards[SQLITE_GUARD], 'NEW.printer_id IS NOT OLD.printer_id', 'printers')
    return guards


def pg_guards():
    guards = LIFETIMES._pg_functions()
    guards[PG_GUARD] = _allow_parent_delete(guards[PG_GUARD], 'NEW.printer_id IS DISTINCT FROM OLD.printer_id', 'public.printers')
    return guards


def validate_lifetimes(connection):
    # Same private-namespace pattern as education_archive_validation. Keep
    # every original schema, function attribute and retained data check.
    namespace = {**vars(LIFETIMES), '_sqlite_triggers': sqlite_guards, '_pg_functions': pg_guards}
    FunctionType(LIFETIMES.validate.__code__, namespace)(connection)


def validate_purchase(module, connection):
    module._source()
    # Frozen 025 calls the frozen 022 validator. Resolve just that dependency
    # to the contract above in this invocation, leaving both modules untouched.
    dependencies = {LIFETIMES.__name__: SimpleNamespace(validate=validate_lifetimes)}
    namespace = {**vars(module.schema), 'importlib': SimpleNamespace(import_module=dependencies.__getitem__)}
    FunctionType(module.schema.validate.__code__, namespace)(connection)


def _reference(connection, table, column):
    if connection.dialect.name == 'sqlite':
        rows = [row for row in connection.exec_driver_sql(f'PRAGMA foreign_key_list({table})') if row[3] == column]
        if len(rows) == 1:
            return rows[0][2], rows[0][4], rows[0][6], None
    else:
        rows = [fk for fk in inspect(connection).get_foreign_keys(table) if fk['constrained_columns'] == [column]]
        if (len(rows) == 1 and rows[0]['referred_columns'] == ['id']
                and rows[0]['referred_schema'] in (None, 'public')):
            fk = rows[0]
            valid = connection.execute(text(
                "SELECT convalidated AND NOT condeferrable AND confupdtype='a' FROM pg_constraint "
                "WHERE conrelid=to_regclass(:table) AND conname=:name"
            ), {'table': table, 'name': fk['name']}).scalar()
            if not valid:
                raise MigrationError(f'Unexpected foreign key definition on {table}.{column}')
            return fk['referred_table'], 'id', fk['options'].get('ondelete', 'NO ACTION'), fk['name']
    raise MigrationError(f'Unexpected foreign key on {table}.{column}')


def _rebuild_sqlite(connection, table, column):
    if connection.exec_driver_sql('PRAGMA foreign_keys').scalar_one():
        raise MigrationError('Printer history rebuild requires a dedicated migration transaction')
    original = connection.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:t"),
                                  {'t': table}).scalar_one()
    definition, count = re.subn(
        rf'\b{column}\s+INTEGER\s+(?:NOT\s+NULL\s+)?REFERENCES\s+printers\s*\(\s*id\s*\)(?=\s*[,)])',
        f'{column} INTEGER REFERENCES printers(id) ON DELETE SET NULL', original, flags=re.I)
    if count != 1:
        raise MigrationError(f'Unexpected declaration for {table}.{column}')
    objects = connection.execute(text("SELECT sql FROM sqlite_master WHERE tbl_name=:t "
                                      "AND type IN ('index','trigger') AND sql IS NOT NULL ORDER BY rowid"),
                                 {'t': table}).scalars().all()
    sequence = connection.execute(text('SELECT seq FROM sqlite_sequence WHERE name=:t'), {'t': table}).scalar()
    # External triggers and views must continue to reference the original table name.
    legacy = connection.exec_driver_sql('PRAGMA legacy_alter_table').scalar_one()
    connection.exec_driver_sql('PRAGMA legacy_alter_table=ON')
    try:
        connection.exec_driver_sql(f'ALTER TABLE {table} RENAME TO __070_{table}')
        connection.exec_driver_sql(definition)
        columns = ', '.join(connection.dialect.identifier_preparer.quote(c['name'])
                            for c in inspect(connection).get_columns(table) if not c.get('computed'))
        connection.exec_driver_sql(f'INSERT INTO {table} ({columns}) SELECT {columns} FROM __070_{table}')
        connection.exec_driver_sql(f'DROP TABLE __070_{table}')
        if sequence is not None:
            connection.execute(text('UPDATE sqlite_sequence SET seq=:seq WHERE name=:t AND seq<:seq'),
                               {'seq': sequence, 't': table})
        for ddl in objects:
            connection.exec_driver_sql(ddl)
    finally:
        connection.exec_driver_sql(f'PRAGMA legacy_alter_table={int(legacy)}')


def apply(connection):
    inspector = inspect(connection)
    existing = {c['name'] for c in inspector.get_columns('print_jobs')}
    for column, definition in HISTORY_COLUMNS.items():
        if column in existing:
            validate_column_shape(connection, 'print_jobs', column, definition)
    archive_columns = {c['name'] for c in inspector.get_columns('print_archives')}
    if 'deleted_printer_name' in archive_columns:
        validate_column_shape(connection, 'print_archives', 'deleted_printer_name', 'TEXT')

    for table, column in PRINTER_KEYS.items():
        target, remote, action, name = _reference(connection, table, column)
        if (target, remote) != ('printers', 'id') or action not in ('NO ACTION', 'SET NULL'):
            raise MigrationError(f'Unexpected printer reference on {table}.{column}')
        if action == 'SET NULL':
            continue
        if connection.dialect.name == 'sqlite':
            _rebuild_sqlite(connection, table, column)
        else:
            constraint = connection.dialect.identifier_preparer.quote(name)
            connection.exec_driver_sql(f'ALTER TABLE {table} DROP CONSTRAINT {constraint}, '
                                       f'ALTER COLUMN {column} DROP NOT NULL, ADD CONSTRAINT {constraint} '
                                       f'FOREIGN KEY ({column}) REFERENCES printers(id) ON DELETE SET NULL')
    for column, definition in HISTORY_COLUMNS.items():
        if column not in existing:
            connection.exec_driver_sql(f'ALTER TABLE print_jobs ADD COLUMN {column} {definition}')
    if 'deleted_printer_name' not in archive_columns:
        connection.exec_driver_sql('ALTER TABLE print_archives ADD COLUMN deleted_printer_name TEXT')
    connection.exec_driver_sql('UPDATE print_jobs SET printer_name=(SELECT name FROM printers WHERE id=printer_id) '
                               'WHERE printer_id IS NOT NULL AND printer_name IS NULL')
    if connection.dialect.name == 'sqlite':
        connection.exec_driver_sql(f'DROP TRIGGER {SQLITE_GUARD}')
        connection.exec_driver_sql(sqlite_guards()[SQLITE_GUARD])
    else:
        connection.exec_driver_sql(f'CREATE OR REPLACE FUNCTION public.{PG_GUARD}() RETURNS trigger '
                                   'LANGUAGE plpgsql SET search_path TO pg_catalog, public AS $$'
                                   + pg_guards()[PG_GUARD] + '$$')
    validate(connection)


def validate(connection):
    validate_lifetimes(connection)
    validate_column_shape(connection, 'print_archives', 'deleted_printer_name', 'TEXT')
    for table, column in PRINTER_KEYS.items():
        validate_column_shape(connection, table, column, 'INTEGER')
        if _reference(connection, table, column)[:3] != ('printers', 'id', 'SET NULL'):
            raise MigrationError(f'Printer deletion rule differs on {table}.{column}')
    for column, definition in HISTORY_COLUMNS.items():
        validate_column_shape(connection, 'print_jobs', column, definition)
    if _reference(connection, 'print_jobs', 'deleted_printer_org_id')[:3] != ('groups', 'id', 'SET NULL'):
        raise MigrationError('Deleted printer organization reference differs')
