"""Widen only the material vocabulary of immutable Education AMS evidence."""
import hashlib
from importlib import import_module
from pathlib import Path

from sqlalchemy import MetaData, inspect
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import AddConstraint, CreateTable

from core import ams_evidence_schema as frozen, ams_evidence_schema_v2 as current
from core.schema.migrator import MigrationError

MIGRATION_ID = 'python:114-ams-evidence-v2'
TABLE = 'ams_report_trays'
SCHEMA_SOURCE_SHA256 = '69881764e6e26a3beb2c96b676369430f8fdbf90787d4416be11c78659aeb9cf'
legacy = import_module('core.schema.migrations.020_ams_evidence')
DRIFT = ('The AMS tray check ck_ams_tray_material differs from the supported schema. '
         'Restore a verified backup before restarting ODIN.')


def _sqlite_ddl(table):
    return str(CreateTable(table).compile(dialect=sqlite.dialect()))


def sqlite_shape(execute):
    row = execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='ams_report_trays'").fetchone()
    if row:
        # SQLite quotes the target name on ALTER TABLE ... RENAME.
        sql = row[0].replace('CREATE TABLE "ams_report_trays"', 'CREATE TABLE ams_report_trays', 1)
        for table in (frozen.trays, current.trays):
            if legacy._normalize(sql) == legacy._normalize(_sqlite_ddl(table)):
                return table
    return None


def validate_installed(connection):
    """Read-only schema and health checks must not take migration locks."""
    from core.schema.migrator import _recorded
    labels = _materials(connection)
    if labels != current.SCHEMA_MATERIALS_V2 and _recorded(connection, MIGRATION_ID):
        raise MigrationError(DRIFT)


def _materials(connection):
    try:
        return current.installed_materials(connection)
    except ValueError:
        raise MigrationError(DRIFT) from None


def _postgres_shape(connection):
    table = frozen.trays if _materials(connection) == frozen.SCHEMA_MATERIALS else current.trays
    # Use 020's native deparser for both original and pg_dump round-tripped checks.
    inspector = inspect(connection)
    checks = {c['name']: legacy._normalize(c['sqltext']) for c in inspector.get_check_constraints(TABLE)}
    expected = legacy._checks(connection, table)
    if checks != expected:
        restored = legacy._checks(connection, table, roundtrip=True)
        if checks.keys() != expected.keys() or any(checks[k] not in (v, restored[k]) for k, v in expected.items()):
            raise MigrationError(DRIFT)
    # 020 rejects standalone indexes. Verify the actual keys independently so
    # additional indexes can survive a constraint-only upgrade.
    columns = inspector.get_columns(TABLE)
    if ([(c['name'], c['type'].compile(dialect=connection.dialect), c['nullable']) for c in columns]
            != [(c.name, c.type.compile(dialect=connection.dialect), c.nullable) for c in table.columns]
            or any(c.get('default') is not None or c.get('identity') or c.get('computed') for c in columns)):
        raise MigrationError('AMS columns differ')
    keys = connection.exec_driver_sql("""
        SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c
        JOIN pg_index i ON i.indexrelid=c.conindid
        WHERE c.conrelid='ams_report_trays'::regclass AND c.contype IN ('p','u')
        AND i.indisvalid AND i.indisready AND i.indimmediate AND NOT i.indnullsnotdistinct
        AND i.indpred IS NULL AND i.indexprs IS NULL AND i.indnkeyatts=i.indnatts
        ORDER BY c.contype
    """).scalars().all()
    if keys != ['PRIMARY KEY (packet_sequence, slot_number)', 'UNIQUE (packet_sequence, unit_id, tray_id)']:
        raise MigrationError('AMS native key enforcement differs')
    constraints = connection.exec_driver_sql("""
        SELECT contype, convalidated AND NOT condeferrable AND (contype<>'c' OR NOT connoinherit),
               CASE WHEN contype='f' THEN pg_get_constraintdef(oid) END
        FROM pg_constraint WHERE conrelid='ams_report_trays'::regclass AND contype IN ('c','f','p','u')
        ORDER BY contype
    """).all()
    if constraints != [('c', True, None)] * 3 + [
            ('f', True, 'FOREIGN KEY (packet_sequence) REFERENCES ams_report_packets(packet_sequence)'),
            ('p', True, None), ('u', True, None)]:
        raise MigrationError(DRIFT)
    return table


def validate_legacy(connection):
    """Validate migration 020 before or after 114, retaining its locks and history checks."""
    legacy._source()
    if hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest() != SCHEMA_SOURCE_SHA256:
        raise MigrationError('AMS evidence revision 114 source contract changed')
    legacy._boundary(connection)
    for table in frozen.EVIDENCE_TABLES:
        if not inspect(connection).has_table(table.name):
            raise MigrationError('AMS table missing')
        if table is not frozen.trays:
            legacy._table(connection, table)
    if connection.dialect.name == 'sqlite':
        shape = sqlite_shape(connection.exec_driver_sql)
        if shape is None:
            raise MigrationError('AMS columns or constraints differ. ' + DRIFT)
        if (connection.exec_driver_sql("PRAGMA integrity_check('ams_report_trays')").scalars().all() != ['ok']
                or connection.exec_driver_sql("PRAGMA foreign_key_check('ams_report_trays')").first()):
            raise MigrationError('AMS retained records violate constraints')
    else:
        shape = _postgres_shape(connection)
    legacy._retained(connection)
    return shape


def _replace_sqlite(connection):
    if connection.exec_driver_sql('PRAGMA foreign_keys').scalar_one():
        raise MigrationError('The AMS tray upgrade requires a dedicated transaction.')
    objects = connection.exec_driver_sql("""
        SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL
        AND (type='trigger' OR (type='view' AND instr(lower(sql),'ams_report_trays'))
             OR (type='index' AND tbl_name='ams_report_trays')) ORDER BY rowid
    """).all()
    views = [obj for obj in objects if obj.type == 'view']
    # Dropping a view also drops its INSTEAD OF triggers. Keep sibling triggers
    # on each affected table in their original creation order.
    replaced = {TABLE, *(view.name.lower() for view in views)}
    owners = replaced | {obj.tbl_name.lower() for obj in objects if obj.type == 'trigger' and TABLE in obj.sql.lower()}
    # SQLite silently drops TEMP triggers attached to a dropped main object.
    # A TEMP table or view can also capture a recreated trigger on another owner.
    temporary = connection.exec_driver_sql('SELECT type, name, tbl_name FROM sqlite_temp_master')
    for kind, name, owner in temporary:
        if ((kind == 'trigger' and owner.lower() in replaced)
                or (kind in ('table', 'view') and name.lower() in owners)
                or name.lower() in (TABLE, '__ams_trays_114')):
            raise MigrationError('A temporary database object prevents a safe AMS tray upgrade.')
    triggers = [obj for obj in objects if obj.type == 'trigger' and obj.tbl_name.lower() in owners]
    quote = connection.dialect.identifier_preparer.quote_identifier
    for trigger in triggers:
        connection.exec_driver_sql('DROP TRIGGER main.' + quote(trigger.name))
    for view in views:
        connection.exec_driver_sql('DROP VIEW main.' + quote(view.name))
    connection.exec_driver_sql(_sqlite_ddl(current.trays).replace(
        'CREATE TABLE ams_report_trays', 'CREATE TABLE __ams_trays_114', 1))
    connection.exec_driver_sql("""
        INSERT INTO __ams_trays_114 (rowid, packet_sequence, slot_number, unit_id, tray_id,
                                     material, material_state, mechanically_ready)
        SELECT rowid, packet_sequence, slot_number, unit_id, tray_id, material, material_state,
               mechanically_ready FROM ams_report_trays
    """)
    connection.exec_driver_sql('DROP TABLE ams_report_trays')
    # As in 091, avoid rewriting other references, including views built on
    # temporarily absent views. All references already use the final name.
    legacy_alter = connection.exec_driver_sql('PRAGMA legacy_alter_table').scalar_one()
    try:
        connection.exec_driver_sql('PRAGMA legacy_alter_table=ON')
        connection.exec_driver_sql('ALTER TABLE __ams_trays_114 RENAME TO ams_report_trays')
    finally:
        connection.exec_driver_sql(f'PRAGMA legacy_alter_table={int(legacy_alter)}')
    indexes = [obj for obj in objects if obj.type == 'index']
    for obj in indexes + views + triggers:
        connection.exec_driver_sql(obj.sql)


def apply(connection):
    if validate_legacy(connection) is current.trays:
        return
    if connection.dialect.name == 'sqlite':
        try:
            _replace_sqlite(connection)
        except SQLAlchemyError as error:
            raise MigrationError('ODIN could not upgrade the AMS tray table because of a database error. '
                                 'Nothing was changed.') from error
    else:
        connection.exec_driver_sql('ALTER TABLE ams_report_trays DROP CONSTRAINT ck_ams_tray_material')
        check = next(c for c in current.trays.to_metadata(MetaData()).constraints if c.name == current.CHECK_NAME)
        connection.execute(AddConstraint(check))
    validate(connection)


def validate(connection):
    if validate_legacy(connection) is not current.trays:
        raise MigrationError(DRIFT)
