"""Retain physical print history and its read scope when retiring a printer."""
import re

from sqlalchemy import inspect, text

from core.schema.migrator import MigrationError, validate_column_shape

MIGRATION_ID = 'python:070-printer-delete-history'
PRINTER_KEYS = {'print_jobs': 'printer_id', 'printer_profiles': 'last_applied_printer_id'}
HISTORY_COLUMNS = {
    'printer_name': 'TEXT',
    'deleted_printer_org_id': 'INTEGER REFERENCES groups(id) ON DELETE SET NULL',
    'deleted_printer_public': 'BOOLEAN',
}


PG_FUNCTION = 'print_jobs_printer_exists_guard'
PG_BODY = """BEGIN
    IF TG_OP = 'UPDATE' AND NEW.printer_id IS NOT DISTINCT FROM OLD.printer_id THEN
        RETURN NEW;
    END IF;
    IF NEW.printer_id IS NOT NULL THEN
        PERFORM 1 FROM public.printers WHERE id = NEW.printer_id FOR KEY SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Print job requires a live printer' USING ERRCODE = '23503';
        END IF;
    END IF;
    RETURN NEW;
END;"""


def triggers(dialect):
    definitions = {}
    for suffix, event in [('insert', 'INSERT'), ('update', 'UPDATE OF printer_id')]:
        name = 'print_jobs_printer_exists_' + suffix
        prefix = f'CREATE TRIGGER {name} BEFORE {event} ON '
        if dialect == 'sqlite':
            changed = 'AND NEW.printer_id IS NOT OLD.printer_id ' if suffix == 'update' else ''
            definitions[name] = (prefix + 'print_jobs WHEN NEW.printer_id IS NOT NULL ' + changed
                                 + 'AND NOT EXISTS (SELECT 1 FROM printers WHERE id=NEW.printer_id) '
                                 + "BEGIN SELECT RAISE(ABORT,'Print job requires a live printer'); END")
        else:
            definitions[name] = prefix + f'public.print_jobs FOR EACH ROW EXECUTE FUNCTION {PG_FUNCTION}()'
    return definitions


def _reference(connection, table, column, *, allow_missing=False):
    if connection.dialect.name == 'sqlite':
        keys = connection.exec_driver_sql(f'PRAGMA foreign_key_list({table})').all()
        rows = [row for row in keys if row[3] == column]
        if len(rows) == 1 and rows[0][5] == 'NO ACTION' and sum(key[0] == rows[0][0] for key in keys) == 1:
            return rows[0][2], rows[0][4], rows[0][6], None
    else:
        rows = [fk for fk in inspect(connection).get_foreign_keys(table) if column in fk['constrained_columns']]
        if (len(rows) == 1 and rows[0]['constrained_columns'] == [column] and rows[0]['referred_columns'] == ['id']
                and rows[0]['referred_schema'] in (None, 'public')):
            fk = rows[0]
            valid = connection.execute(text(
                "SELECT convalidated AND NOT condeferrable AND confupdtype='a' FROM pg_constraint "
                "WHERE conrelid=to_regclass(:table) AND conname=:name"
            ), {'table': table, 'name': fk['name']}).scalar()
            if not valid:
                raise MigrationError(f'Unexpected foreign key definition on {table}.{column}')
            return fk['referred_table'], 'id', fk['options'].get('ondelete', 'NO ACTION'), fk['name']
    if allow_missing and not rows:
        return None
    raise MigrationError(f'Unexpected foreign key on {table}.{column}')


def _rebuild_sqlite(connection, table, column):
    if connection.exec_driver_sql('PRAGMA foreign_keys').scalar_one():
        raise MigrationError('Printer history rebuild requires a dedicated migration transaction')
    original = connection.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:t"),
                                  {'t': table}).scalar_one()
    reference = r'\s+REFERENCES\s+printers\s*\(\s*id\s*\)(?=\s*[,)])'
    # Preserve the column declaration, including the original nullability.
    definition, count = re.subn(rf'(\b{column}\s+INTEGER(?:\s+NOT\s+NULL)?){reference}',
                                r'\1' if table == 'print_jobs' else r'\g<0> ON DELETE SET NULL',
                                original, flags=re.I)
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
        reference = _reference(connection, table, column, allow_missing=(table == 'print_jobs'))
        if reference is None:
            continue
        target, remote, action, name = reference
        if table == 'printer_profiles' and (target, remote, action) == ('printers', 'id', 'SET NULL'):
            continue
        if (target, remote, action) != ('printers', 'id', 'NO ACTION'):
            raise MigrationError(f'Unexpected printer reference on {table}.{column}')
        if connection.dialect.name == 'sqlite':
            _rebuild_sqlite(connection, table, column)
        else:
            constraint = connection.dialect.identifier_preparer.quote(name)
            connection.exec_driver_sql(f'ALTER TABLE {table} DROP CONSTRAINT {constraint}')
            if table == 'printer_profiles':
                connection.exec_driver_sql(f'ALTER TABLE {table} ADD CONSTRAINT {constraint} '
                                           f'FOREIGN KEY ({column}) REFERENCES printers(id) ON DELETE SET NULL')
    for column, definition in HISTORY_COLUMNS.items():
        if column not in existing:
            connection.exec_driver_sql(f'ALTER TABLE print_jobs ADD COLUMN {column} {definition}')
    if 'deleted_printer_name' not in archive_columns:
        connection.exec_driver_sql('ALTER TABLE print_archives ADD COLUMN deleted_printer_name TEXT')
    connection.exec_driver_sql('UPDATE print_jobs SET printer_name=(SELECT name FROM printers WHERE id=printer_id) '
                               'WHERE printer_id IS NOT NULL AND printer_name IS NULL')
    dialect = connection.dialect.name
    if dialect == 'postgresql':
        function_exists = connection.execute(text('SELECT to_regprocedure(:function) IS NOT NULL'),
                                             {'function': f'public.{PG_FUNCTION}()'}).scalar_one()
        if not function_exists:
            connection.exec_driver_sql(f'CREATE FUNCTION public.{PG_FUNCTION}() RETURNS trigger '
                                       f'LANGUAGE plpgsql SET search_path TO pg_catalog, public AS $${PG_BODY}$$')
        trigger_names = "SELECT tgname FROM pg_trigger WHERE tgrelid='public.print_jobs'::regclass"
    else:
        trigger_names = "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='print_jobs'"
    existing_triggers = set(connection.exec_driver_sql(trigger_names).scalars())
    for name, ddl in triggers(dialect).items():
        if name not in existing_triggers:
            connection.exec_driver_sql(ddl.replace('EXECUTE FUNCTION ', 'EXECUTE FUNCTION public.'))
    validate(connection)


def validate(connection):
    dialect = connection.dialect.name
    validate_column_shape(connection, 'print_archives', 'deleted_printer_name', 'TEXT')
    try:
        validate_column_shape(connection, 'print_jobs', 'printer_id', 'INTEGER NOT NULL')
    except MigrationError:
        # Databases first created before 1.9 declare this column without NOT NULL and
        # without a reference. The rebuild keeps the original nullability and the
        # existence triggers already allow NULL, so that declaration is accepted too.
        validate_column_shape(connection, 'print_jobs', 'printer_id', 'INTEGER')
    if any('printer_id' in fk['constrained_columns'] for fk in inspect(connection).get_foreign_keys('print_jobs')):
        raise MigrationError('Unexpected printer reference on print_jobs.printer_id')
    validate_column_shape(connection, 'printer_profiles', 'last_applied_printer_id', 'INTEGER')
    if _reference(connection, 'printer_profiles', 'last_applied_printer_id')[:3] != ('printers', 'id', 'SET NULL'):
        raise MigrationError('Printer profile deletion rule differs')
    if dialect == 'sqlite':
        actual = dict(connection.exec_driver_sql(
            "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name='print_jobs'").all())
    else:
        body = connection.execute(text(
            "SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure(:function) "
            "AND NOT prosecdef AND proconfig=ARRAY['search_path=pg_catalog, public']"),
            {'function': f'public.{PG_FUNCTION}()'}).scalar_one_or_none()
        if body != PG_BODY:
            raise MigrationError('Print job printer existence function differs')
        rows = connection.execute(text(
            "SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger WHERE tgrelid='public.print_jobs'::regclass "
            "AND tgfoid=to_regprocedure(:function) AND NOT tgisinternal AND tgenabled='O'"),
            {'function': f'public.{PG_FUNCTION}()'})
        # The OID pins the function. Its displayed qualification depends on search_path.
        actual = {name: ddl.replace('EXECUTE FUNCTION public.', 'EXECUTE FUNCTION ') for name, ddl in rows}
    if any(actual.get(name) != ddl for name, ddl in triggers(dialect).items()):
        raise MigrationError('Print job printer existence triggers differ')
    for column, definition in HISTORY_COLUMNS.items():
        validate_column_shape(connection, 'print_jobs', column, definition)
    if _reference(connection, 'print_jobs', 'deleted_printer_org_id')[:3] != ('groups', 'id', 'SET NULL'):
        raise MigrationError('Deleted printer organization reference differs')
