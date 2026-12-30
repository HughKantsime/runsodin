"""PCTG extends 059's enum without changing existing PC rows."""
from importlib import import_module

import pytest
from sqlalchemy import event, text

from core.base import FilamentType
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts.test_post027_migration_059 import engine, pg_engine

migration = import_module('core.schema.migrations.105_pctg')


def test_sqlite_validates_without_writing(engine):
    assert migration.CURRENT == tuple(member.value for member in FilamentType)
    first = bootstrap_database(engine)
    assert first['applied'][-20:] == [migration.MIGRATION_ID, 'python:106-printer-availability', 'python:107-plug-energy-source', 'python:108-system-alert-type', 'python:109-printer-pause-log', 'python:110-slot-reports', 'python:111-traceability-fields', 'python:112-filament-corrections', 'python:113-plate-plans', 'python:114-ams-evidence-v2', 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted', 'orm-baseline:1']
    second = bootstrap_database(engine)
    assert second['applied'] == [] and second['schema_fingerprint'] == first['schema_fingerprint']
    with engine.begin() as db:
        statements = []
        event.listen(db, 'before_cursor_execute', lambda conn, cursor, sql, *args: statements.append(sql))
        migration.apply(db)
        migration.validate(db)
        assert statements and all(sql.split()[0].upper() in ('PRAGMA', 'SELECT') for sql in statements)

    with engine.begin() as db:
        db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': migration.MIGRATION_ID})
        db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(901,'Fixture')")
        db.exec_driver_sql("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(901,1,'PC')")
    assert bootstrap_database(engine)['applied'] == [migration.MIGRATION_ID]
    with engine.begin() as db:
        assert db.exec_driver_sql('SELECT filament_type FROM filament_slots WHERE printer_id=901').scalar_one() == 'PC'
        db.exec_driver_sql('ALTER TABLE filament_slots RENAME COLUMN filament_type TO wrong_name')
        with pytest.raises(MigrationError, match='column missing'):
            migration.apply(db)


@pytest.mark.postgresql
def test_postgres_appends_once_and_adopts_the_expanded_enum(pg_engine):
    assert migration.MIGRATION_ID in bootstrap_database(pg_engine)['applied']
    forget = text('DELETE FROM odin_schema_migrations WHERE migration_id=:id')
    with pg_engine.begin() as db:
        db.exec_driver_sql('ALTER TYPE public.filamenttype RENAME TO filamenttype_new')
        db.exec_driver_sql('CREATE TYPE public.filamenttype AS ENUM (' +
                           ','.join("'" + label + "'" for label in migration.six.CURRENT) + ')')
        for table, column in migration.six.COLUMNS:
            db.exec_driver_sql(f'ALTER TABLE {table} ALTER COLUMN {column} TYPE public.filamenttype '
                               f'USING {column}::text::public.filamenttype')
        db.exec_driver_sql('DROP TYPE public.filamenttype_new')
        db.execute(forget, {'id': migration.MIGRATION_ID})
        db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(901,'Fixture')")
        db.exec_driver_sql("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(901,1,'PC')")
    assert bootstrap_database(pg_engine)['applied'] == [migration.MIGRATION_ID]
    assert bootstrap_database(pg_engine)['applied'] == []
    with pg_engine.begin() as db:
        migration.apply(db)
        assert migration.six._shape(db) == migration.six.CURRENT + ('PCTG',)
        db.exec_driver_sql("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(901,2,'PCTG')")
        assert db.exec_driver_sql('SELECT filament_type::text FROM filament_slots WHERE printer_id=901 '
                                  'ORDER BY slot_number').scalars().all() == ['PC', 'PCTG']
        for mid in (migration.six.MIGRATION_ID, migration.MIGRATION_ID):
            db.execute(forget, {'id': mid})
    assert bootstrap_database(pg_engine)['applied'] == [migration.six.MIGRATION_ID, migration.MIGRATION_ID]
    with pg_engine.begin() as db:
        db.exec_driver_sql("ALTER TYPE public.filamenttype ADD VALUE 'unexpected'")
        with pytest.raises(MigrationError, match='labels differ'):
            migration.apply(db)
