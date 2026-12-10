"""Maintenance intervals and a transactional odometer for attributed spool charges."""
from sqlalchemy import inspect, text

from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:068-maintenance-intervals'
COLUMNS = {
    'maintenance_tasks': {'interval_print_count': 'INTEGER', 'interval_filament_g': 'FLOAT'},
    'maintenance_logs': {'print_count_at_service': 'INTEGER', 'filament_g_at_service': 'FLOAT'},
    'printers': {'total_filament_g': "FLOAT DEFAULT '0' NOT NULL"},
    'spool_usage': {'charged_printer_id': 'INTEGER REFERENCES printers(id) ON DELETE SET NULL'},
    'print_jobs': {'completed_counted_at': 'TIMESTAMP'},
}


def _sqlite_utc_timestamp(value):
    """SQL for a sortable UTC timestamp, retaining all six stored fractional digits."""
    # SQLite's date functions accept offsets and either separator, but round
    # fractional seconds to milliseconds. Convert only the whole seconds.
    zone = (f"CASE WHEN substr({value},-6,1) IN ('+','-') AND substr({value},-3,1)=':' "
            f"THEN substr({value},-6) ELSE '' END")
    seconds = f"strftime('%Y-%m-%d %H:%M:%S', substr({value},1,19) || {zone})"
    micros = (f"CASE WHEN substr({value},20,1)='.' THEN "
              f"round(CAST('0.' || substr({value},21,6) AS REAL) * 1000000) ELSE 0 END")
    return f"({seconds} || printf('.%06d', {micros}))"


# A signed delta follows each charge in the same transaction, including direct
# corrections and reversals. Job deletion or reassignment never moves a charge.
def _charge_delta(row, sign, *, pg, reversal=False):
    # Keep each known service reading consistent with the charge's current
    # attribution at its original use time. Status still reads two odometers.
    live_spool = ' AND EXISTS (SELECT 1 FROM spools WHERE id = OLD.spool_id)' if reversal else ''
    performed, used = 'performed_at', f'{row}.used_at'
    if not pg:
        performed, used = _sqlite_utc_timestamp(performed), _sqlite_utc_timestamp(used)
    return (
        f'UPDATE printers SET total_filament_g = total_filament_g {sign} {row}.weight_used_g '
        f'WHERE id = {row}.charged_printer_id{live_spool}; '
        f'UPDATE maintenance_logs SET filament_g_at_service = filament_g_at_service {sign} {row}.weight_used_g '
        f'WHERE printer_id = {row}.charged_printer_id AND filament_g_at_service IS NOT NULL '
        f'AND {performed} >= {used}{live_spool};'
    )


def _charge_events(pg):
    add = _charge_delta('NEW', '+', pg=pg)
    sub = _charge_delta('OLD', '-', pg=pg)
    reverse = _charge_delta('OLD', '-', pg=pg, reversal=True)
    return {'insert': ('INSERT', add), 'delete': ('DELETE', reverse),
            'update': ('UPDATE OF charged_printer_id, weight_used_g, used_at', sub + ' ' + add)}


# A hard delete loses the dates needed for a subsequently backdated log.
# Retain only the latest lost use time per printer, atomically with the cascade.
def _remember_lost_use(pg):
    timestamp = "to_char(OLD.used_at, 'YYYY-MM-DD HH24:MI:SS.US')" if pg else _sqlite_utc_timestamp("OLD.used_at")
    stamp = f"COALESCE({timestamp}, '9999-12-31 23:59:59.999999')"
    value = f'to_json({stamp})' if pg else f'json_quote({stamp})'
    # Both marker values use the same fixed-width, microsecond UTC format.
    later = ("(excluded.value #>> '{}')::timestamp > (system_config.value #>> '{}')::timestamp" if pg else
             "json_extract(excluded.value, '$') > json_extract(system_config.value, '$')")
    return (
        "INSERT INTO system_config (key, value) "
        f"SELECT 'maintenance_lost_use:' || OLD.charged_printer_id, {value} "
        "WHERE OLD.charged_printer_id IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM spools WHERE id = OLD.spool_id) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value "
        f"WHERE {later};"
    )


FUNCTION = 'odin_maintenance_filament_charge'
PG_BODY = (f"""
BEGIN
    IF TG_OP = 'DELETE' THEN
        {_charge_delta('OLD', '-', pg=True, reversal=True)}
        {_remember_lost_use(True)}
    ELSE
        IF TG_OP = 'UPDATE' THEN
            {_charge_delta('OLD', '-', pg=True)}
        END IF;
        {_charge_delta('NEW', '+', pg=True)}
    END IF;
    RETURN NULL;
END;
""".replace('UPDATE printers', 'UPDATE public.printers')
    .replace('FROM spools', 'FROM public.spools')
    .replace('UPDATE maintenance_logs', 'UPDATE public.maintenance_logs')
    .replace('INSERT INTO system_config', 'INSERT INTO public.system_config'))


def triggers(dialect):
    definitions = {}
    for op, (event, delta) in _charge_events(dialect == 'postgresql').items():
        if dialect == 'sqlite' and op == 'delete':
            delta += ' ' + _remember_lost_use(False)
        name = 'maintenance_filament_' + op
        prefix = f'CREATE TRIGGER {name} AFTER {event} ON '
        definitions[name] = (prefix + 'spool_usage BEGIN ' + delta + ' END' if dialect == 'sqlite'
                             else prefix + f'public.spool_usage FOR EACH ROW EXECUTE FUNCTION {FUNCTION}()')
    return definitions


# Persist the effective end instant and advance the odometer in the transaction
# that first records success. A completed row can also arrive already terminal.
PRINT_FUNCTION = 'odin_maintenance_completed_print'
COUNT_PRINT = """UPDATE printers SET total_print_count = COALESCE(total_print_count, 0) + 1,
    prints_since_maintenance = COALESCE(prints_since_maintenance, 0) + 1 WHERE id = NEW.printer_id;"""
STAMP_PRINT = """UPDATE print_jobs SET completed_counted_at = {instant}
    WHERE id = NEW.id AND completed_counted_at IS NULL;"""
PRINT_BODY = f"""
BEGIN
    IF NEW.status = 'completed' AND NEW.completed_counted_at IS NULL
       AND (TG_OP = 'INSERT' OR OLD.status IS DISTINCT FROM 'completed') THEN
        {STAMP_PRINT.format(instant='COALESCE(NEW.ended_at, CURRENT_TIMESTAMP)').replace('UPDATE print_jobs', 'UPDATE public.print_jobs')}
        IF FOUND THEN
            {COUNT_PRINT.replace('UPDATE printers', 'UPDATE public.printers')}
        END IF;
    END IF;
    RETURN NULL;
END;
"""


def print_triggers(dialect):
    definitions = {}
    sqlite_end = _sqlite_utc_timestamp('NEW.ended_at')
    stamp = STAMP_PRINT.format(instant=f"COALESCE({sqlite_end}, CURRENT_TIMESTAMP || '.000000')")
    for op, event in [('insert', 'INSERT'), ('update', 'UPDATE OF status')]:
        transition = "AND OLD.status IS NOT 'completed' " if op == 'update' else ''
        name = 'maintenance_print_' + op
        prefix = f'CREATE TRIGGER {name} AFTER {event} ON '
        definitions[name] = (
            prefix + "print_jobs WHEN NEW.status = 'completed' AND NEW.completed_counted_at IS NULL "
            + transition + f'BEGIN {stamp} {COUNT_PRINT} END' if dialect == 'sqlite'
            else prefix + f'public.print_jobs FOR EACH ROW EXECUTE FUNCTION {PRINT_FUNCTION}()'
        )
    return definitions


def apply(connection):
    dialect = connection.dialect.name
    if dialect not in ('sqlite', 'postgresql'):
        raise MigrationError('Unsupported maintenance intervals dialect')
    new_attribution = False
    for table, fields in COLUMNS.items():
        existing = {c['name'] for c in inspect(connection).get_columns(table)}
        for name, definition in fields.items():
            if name not in existing:
                if name == 'completed_counted_at' and dialect == 'postgresql':
                    definition = 'TIMESTAMP WITH TIME ZONE'
                connection.exec_driver_sql(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')
                if name == 'charged_printer_id':
                    new_attribution = True
    if new_attribution:
        # Place retained successes by the best available historical timestamp.
        times = ('ended_at', 'started_at', 'created_at')
        if dialect == 'sqlite':
            times = tuple(_sqlite_utc_timestamp(column) for column in times)
        connection.exec_driver_sql(f"""
            UPDATE print_jobs SET completed_counted_at = COALESCE({', '.join(times)})
            WHERE status = 'completed'
        """)
        # Retained history can repair an undercount, but cannot disprove earlier prints.
        greatest = 'MAX' if dialect == 'sqlite' else 'GREATEST'
        connection.exec_driver_sql(f"""
            UPDATE printers SET total_print_count = {greatest}(COALESCE(total_print_count, 0), (
                SELECT COUNT(*) FROM print_jobs WHERE printer_id = printers.id AND status = 'completed'
            ))
        """)
        # Evidence can retain a physical print link after a scheduled job was deleted.
        evidence_time, usage_time = 'e.used_at', 'u.used_at'
        if dialect == 'sqlite':
            evidence_time, usage_time = _sqlite_utc_timestamp(evidence_time), _sqlite_utc_timestamp(usage_time)
        connection.exec_driver_sql(f"""
            WITH evidence AS (
                SELECT u.id, CASE WHEN COUNT(p.printer_id) = COUNT(*) AND COUNT(DISTINCT p.printer_id) = 1
                                  THEN MIN(p.printer_id) END AS printer_id
                FROM spool_usage u JOIN print_filament_evidence e
                  ON e.usage_id=u.id AND e.spool_id=u.spool_id AND {evidence_time}={usage_time} AND e.kind='usage'
                LEFT JOIN print_jobs p ON p.id=e.print_job_id AND COALESCE(p.economic_birth_nonce,'')=e.print_birth_nonce
                GROUP BY u.id
            ), attributed AS (
                SELECT u.id, CASE WHEN e.id IS NOT NULL THEN e.printer_id
                                  WHEN u.print_job_id IS NOT NULL THEN p.printer_id
                                  ELSE j.printer_id END AS printer_id
                FROM spool_usage u LEFT JOIN evidence e ON e.id=u.id
                LEFT JOIN print_jobs p ON p.id=u.print_job_id LEFT JOIN jobs j ON j.id=u.job_id
            )
            UPDATE spool_usage SET charged_printer_id = a.printer_id
            FROM attributed a JOIN printers target ON target.id=a.printer_id WHERE spool_usage.id=a.id
        """)
        connection.exec_driver_sql("""
            UPDATE printers SET total_filament_g = totals.grams FROM (
                SELECT charged_printer_id, SUM(weight_used_g) AS grams FROM spool_usage
                WHERE charged_printer_id IS NOT NULL GROUP BY charged_printer_id
            ) AS totals WHERE printers.id = totals.charged_printer_id
        """)
        if dialect == 'postgresql':
            connection.exec_driver_sql(f'CREATE FUNCTION public.{PRINT_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $$'
                                       + PRINT_BODY + '$$')
            connection.exec_driver_sql(f'CREATE FUNCTION public.{FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $$'
                                       + PG_BODY + '$$')
        for definition in (triggers(dialect) | print_triggers(dialect)).values():
            connection.exec_driver_sql(definition.replace('EXECUTE FUNCTION odin_', 'EXECUTE FUNCTION public.odin_'))
    validate(connection)


def validate(connection):
    dialect = connection.dialect.name
    inspector = inspect(connection)
    schema = 'public' if dialect == 'postgresql' else None
    for table, fields in COLUMNS.items():
        existing = {c['name']: c for c in inspector.get_columns(table, schema=schema)}
        for name, definition in fields.items():
            column = existing.get(name)
            is_odometer = name == 'total_filament_g'
            expected_type = definition.split()[0]
            if dialect == 'postgresql' and expected_type == 'FLOAT':
                expected_type = 'DOUBLE PRECISION'
            defaults = ("'0'", '0', "'0'::double precision") if is_odometer else (None,)
            if (column is None or str(column['type']) != expected_type
                    or column['nullable'] != (not is_odometer) or column['default'] not in defaults
                    or column.get('computed') or column.get('identity')):
                raise MigrationError(f'Maintenance column {table}.{name} differs')
            if name == 'completed_counted_at' and dialect == 'postgresql' and not column['type'].timezone:
                raise MigrationError('Maintenance count timestamp timezone differs')
    if not any(fk['constrained_columns'] == ['charged_printer_id'] and fk['referred_table'] == 'printers'
               and fk['referred_columns'] == ['id'] and fk['options'].get('ondelete') == 'SET NULL'
               for fk in inspector.get_foreign_keys('spool_usage', schema=schema)):
        # SQLite reflection can omit ON DELETE for inline column references.
        if dialect != 'sqlite' or not any(r[2:5] == ('printers', 'charged_printer_id', 'id') and r[6] == 'SET NULL'
                                          for r in connection.exec_driver_sql('PRAGMA foreign_key_list(spool_usage)')):
            raise MigrationError('Maintenance charge printer reference differs')
    if dialect == 'sqlite':
        actual = dict(connection.exec_driver_sql(
            "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name IN ('spool_usage','print_jobs')").all())
    else:
        # Pin the target function by OID before accepting either spelling
        # pg_get_triggerdef uses for that same function under search_path.
        actual = {}
        for table, function, expected in [('spool_usage', FUNCTION, PG_BODY), ('print_jobs', PRINT_FUNCTION, PRINT_BODY)]:
            rows = connection.execute(text(
                "SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger WHERE tgrelid=to_regclass(:table) "
                "AND tgfoid=to_regprocedure(:function) AND NOT tgisinternal AND tgenabled='O'"),
                {'table': f'public.{table}', 'function': f'public.{function}()'})
            suffix = f' EXECUTE FUNCTION public.{function}()'
            for name, ddl in rows:
                if ddl.endswith(suffix):
                    ddl = ddl.removesuffix(suffix) + f' EXECUTE FUNCTION {function}()'
                actual[name] = ddl
            body = connection.execute(text("SELECT prosrc FROM pg_proc WHERE oid=to_regprocedure(:function)"),
                                      {'function': f'public.{function}()'}).scalar_one_or_none()
            if body != expected:
                raise MigrationError(f'Maintenance {table} function differs')
    if any(actual.get(name) != ddl for name, ddl in triggers(dialect).items()):
        raise MigrationError('Maintenance charge triggers differ')
    if any(actual.get(name) != ddl for name, ddl in print_triggers(dialect).items()):
        raise MigrationError('Maintenance print triggers differ')
