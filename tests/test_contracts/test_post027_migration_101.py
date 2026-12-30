"""Drying observations are optional on both new and upgraded AMS rows."""
from importlib import import_module

import pytest
from sqlalchemy import text

from core.schema import bootstrap_database
from core.schema.bootstrap import RAW_REQUIRED_COLUMNS
from core.schema.migrator import MigrationError, apply_python_migration
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module('core.schema.migrations.101_ams_drying')


def test_ams_drying_upgrade_and_replay(native_engine):
    first = bootstrap_database(native_engine)
    assert first['applied'][-24:] == [migration.MIGRATION_ID, 'python:102-timelapse-original', 'python:103-printer-firmware', 'python:104-timelapse-removal', 'python:105-pctg', 'python:106-printer-availability', 'python:107-plug-energy-source', 'python:108-system-alert-type', 'python:109-printer-pause-log', 'python:110-slot-reports', 'python:111-traceability-fields', 'python:112-filament-corrections', 'python:113-plate-plans', 'python:114-ams-evidence-v2', 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted', 'orm-baseline:1']
    assert set(migration.COLUMNS) <= RAW_REQUIRED_COLUMNS['ams_telemetry']
    with native_engine.begin() as c:
        for name in migration.COLUMNS:
            c.exec_driver_sql(f'ALTER TABLE ams_telemetry DROP COLUMN {name}')
        c.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': migration.MIGRATION_ID})
        c.exec_driver_sql('INSERT INTO ams_telemetry(printer_id,ams_unit,humidity) VALUES(1,0,2)')
    upgrade = bootstrap_database(native_engine)
    assert upgrade['applied'] == [migration.MIGRATION_ID]
    with native_engine.begin() as c:
        migration.apply(c)
        c.exec_driver_sql("INSERT INTO ams_telemetry(printer_id,ams_unit,humidity,dry_status,dry_minutes_left,"
                          "dry_target_temp,dry_filament) VALUES(1,0,3,'drying',200,65,'PETG')")
        assert c.exec_driver_sql("SELECT humidity,dry_status,dry_minutes_left,dry_target_temp,dry_filament "
                                 "FROM ams_telemetry ORDER BY id").all() == [
            (2, None, None, None, None), (3, 'drying', 200, 65, 'PETG')]
    again = bootstrap_database(native_engine)
    assert not again['applied']
    assert first['schema_fingerprint'] == upgrade['schema_fingerprint'] == again['schema_fingerprint']


@pytest.mark.parametrize('definition', ['INTEGER', 'TEXT NOT NULL', "TEXT DEFAULT 'off'"])
def test_incompatible_column_refused_without_ledger_entry(native_engine, definition):
    with native_engine.begin() as c:
        c.exec_driver_sql('CREATE TABLE ams_telemetry(dry_status ' + definition + ')')
        with pytest.raises(MigrationError, match='AMS drying column shape differs'):
            apply_python_migration(c, migration.__name__)
        assert not c.execute(text('SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id'),
                             {'id': migration.MIGRATION_ID}).first()


def test_published_sqlite_upgrade(tmp_path):
    from tests.test_contracts.test_post027_migration_032 import test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command
    import sqlite3
    test_published_v1_9_24_database_upgrades_through_032_with_the_entrypoint_command(tmp_path)
    with sqlite3.connect(tmp_path / 'odin.db') as c:
        assert c.execute('SELECT 1 FROM odin_schema_migrations WHERE migration_id=?', (migration.MIGRATION_ID,)).fetchone()
