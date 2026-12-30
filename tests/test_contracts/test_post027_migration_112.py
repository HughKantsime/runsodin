"""Migration 112 upgrades a 111 database without changing recorded use."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError

from core.schema import bootstrap
from core.schema.migrator import MigrationError, _recorded, apply_python_migration
from modules.system import backup_service
from modules.system.postgres_backup_service import canonical_tables
from tests.test_contracts.test_ams_evidence_v2_migration import skip_114
from tests.test_contracts.test_post027_migration_111 import both, native_engine, pg_engine

plans = import_module('core.schema.migrations.113_plate_plans')
evidence = import_module('core.schema.migrations.114_ams_evidence_v2')
migration = import_module('core.schema.migrations.112_filament_corrections')


def through_111(engine, monkeypatch):
    with monkeypatch.context() as patch:
        skip_114(patch)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'api_tokens')
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'print_jobs',
                      bootstrap.RAW_REQUIRED_COLUMNS['print_jobs'] - {'archive_deleted_at'})
        patch.setattr(bootstrap, 'RAW_REQUIRED_TABLES', bootstrap.RAW_REQUIRED_TABLES - {'power_circuits', 'power_circuit_printers'})
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'power_circuits')
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'power_circuit_printers')
        patch.setattr(bootstrap, 'apply_python_migration',
                      lambda db, name: name not in (migration.__name__, plans.__name__, 'core.schema.migrations.115_drop_folders', 'core.schema.migrations.116_job_name_match', 'core.schema.migrations.117_restricted_print_names', 'core.schema.migrations.118_power_circuits', 'core.schema.migrations.119_printer_connection_issue', 'core.schema.migrations.120_plug_wake_failed', 'core.schema.migrations.121_file_print_record', 'core.schema.migrations.122_library_list_indexes', 'core.schema.migrations.123_archive_deleted') and apply_python_migration(db, name))
        patch.setattr(bootstrap, 'RAW_REQUIRED_TABLES', bootstrap.RAW_REQUIRED_TABLES - {migration.TABLE, plans.TABLE})
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, plans.TABLE)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, migration.TABLE)
        assert bootstrap.bootstrap_database(engine)['applied'][-2] == 'python:111-traceability-fields'


@both
@pytest.mark.parametrize('upgrade', [False, True])
def test_fresh_upgrade_repeat(native_engine, monkeypatch, upgrade):
    if upgrade:
        through_111(native_engine, monkeypatch)
    first = bootstrap.bootstrap_database(native_engine)
    if upgrade:
        assert first['applied'] == [migration.MIGRATION_ID, plans.MIGRATION_ID, evidence.MIGRATION_ID, 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted']
    else:
        assert first['applied'][-13:] == [migration.MIGRATION_ID, plans.MIGRATION_ID, evidence.MIGRATION_ID, 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted', 'orm-baseline:1']
    with native_engine.begin() as db:
        migration.apply(db)
        assert migration.TABLE in canonical_tables()
        assert {c['name'] for c in inspect(db).get_columns(migration.TABLE)} == bootstrap.RAW_REQUIRED_COLUMNS[migration.TABLE]
        db.exec_driver_sql("INSERT INTO filament_library(id,brand,name) VALUES(1,'Test','Roll')")
        db.exec_driver_sql('INSERT INTO spools(id,filament_id) VALUES(1,1)')
        db.exec_driver_sql('INSERT INTO spool_usage(id,spool_id,weight_used_g) VALUES(1,1,10)')
        insert = """INSERT INTO filament_corrections(id,archive_id,print_job_id,print_birth_nonce,usage_id,recorded_usage_id,spool_id,
            grams_recorded,grams_corrected,balance_changed,note,corrected_at)
            VALUES(:id,1,1,'',1,1,1,20,10,TRUE,'Stopped',CURRENT_TIMESTAMP)"""
        from sqlalchemy import text
        db.execute(text(insert), dict(id='a'))
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(text(insert), dict(id='b'))
        db.exec_driver_sql('UPDATE filament_corrections SET undone_at=CURRENT_TIMESTAMP')
        db.execute(text(insert), dict(id='b'))
    again = bootstrap.bootstrap_database(native_engine)
    assert again['applied'] == [] and again['schema_fingerprint'] == first['schema_fingerprint']


@both
def test_interrupted_upgrade(native_engine, monkeypatch):
    through_111(native_engine, monkeypatch)
    apply = migration.apply

    def interrupted(db):
        apply(db)
        raise RuntimeError('power lost')

    with monkeypatch.context() as patch:
        patch.setattr(migration, 'apply', interrupted)
        with pytest.raises(RuntimeError, match='power lost'):
            bootstrap.bootstrap_database(native_engine)
    with native_engine.connect() as db:
        assert not _recorded(db, migration.MIGRATION_ID)
        assert not inspect(db).has_table(migration.TABLE)
    assert bootstrap.bootstrap_database(native_engine)['applied'] == [migration.MIGRATION_ID, plans.MIGRATION_ID, evidence.MIGRATION_ID, 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted']


@both
@pytest.mark.parametrize('statement', [
    'ALTER TABLE filament_corrections ADD COLUMN bad TEXT',
    'DROP INDEX uq_filament_corrections_standing',
    'CREATE INDEX wrong_index ON filament_corrections(archive_id)',
])
def test_wrong_shape_refused(native_engine, statement):
    bootstrap.bootstrap_database(native_engine)
    with native_engine.begin() as db:
        db.exec_driver_sql(statement)
    with pytest.raises(MigrationError, match='Filament correction schema differs'):
        bootstrap.bootstrap_database(native_engine)


def test_backup_before_after_and_wrong_index(tmp_path, monkeypatch):
    path = tmp_path / 'corrections.db'
    engine = create_engine('sqlite:///' + str(path))
    try:
        through_111(engine, monkeypatch)
        backup_service.validate_database(path)
        bootstrap.bootstrap_database(engine)
        backup_service.validate_database(path)
        with engine.begin() as db:
            db.exec_driver_sql('DROP INDEX uq_filament_corrections_standing')
            db.exec_driver_sql('CREATE UNIQUE INDEX uq_filament_corrections_standing ON filament_corrections (usage_id)')
        with pytest.raises(backup_service.BackupValidationError, match='filament corrections'):
            backup_service.validate_database(path)
    finally:
        engine.dispose()
