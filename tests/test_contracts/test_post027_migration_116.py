"""Unverified job file references on fresh, upgraded and restored installations."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, inspect, text

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from modules.system import backup_service
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module('core.schema.migrations.116_job_name_match')


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_job_name_match_upgrade(native_engine):
    fresh = bootstrap_database(native_engine)
    assert fresh['applied'][-9:] == [migration.MIGRATION_ID, 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted', 'orm-baseline:1']
    with native_engine.begin() as db:
        db.exec_driver_sql('ALTER TABLE jobs DROP COLUMN name_matched_file_id')
        db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': migration.MIGRATION_ID})
        db.exec_driver_sql("INSERT INTO jobs(id,item_name,status) VALUES(901,'Old job','completed')")
    upgrade = bootstrap_database(native_engine)
    assert upgrade['applied'] == [migration.MIGRATION_ID]
    assert upgrade['schema_fingerprint'] == fresh['schema_fingerprint']
    assert bootstrap_database(native_engine)['applied'] == []
    with native_engine.begin() as db:
        migration.apply(db)
        assert db.exec_driver_sql('SELECT name_matched_file_id FROM jobs WHERE id=901').scalar_one() is None
        assert all(migration.COLUMN not in fk['constrained_columns'] for fk in inspect(db).get_foreign_keys('jobs'))
        db.exec_driver_sql('ALTER TABLE jobs DROP COLUMN name_matched_file_id')
        db.exec_driver_sql('ALTER TABLE jobs ADD COLUMN name_matched_file_id TEXT')
    with pytest.raises(MigrationError, match='name_matched_file_id'):
        bootstrap_database(native_engine)


def test_backup_refuses_missing_or_malformed_job_hint(tmp_path):
    path = tmp_path / 'jobs.db'
    engine = create_engine('sqlite:///' + str(path))
    try:
        bootstrap_database(engine)
        backup_service.validate_database(path)
        with engine.begin() as db:
            db.exec_driver_sql('ALTER TABLE jobs DROP COLUMN name_matched_file_id')
        with pytest.raises(backup_service.BackupValidationError, match='job name match'):
            backup_service.validate_database(path)
        with engine.begin() as db:
            db.exec_driver_sql('ALTER TABLE jobs ADD COLUMN name_matched_file_id INTEGER DEFAULT 0')
        with pytest.raises(backup_service.BackupValidationError, match='job name match'):
            backup_service.validate_database(path)
    finally:
        engine.dispose()
