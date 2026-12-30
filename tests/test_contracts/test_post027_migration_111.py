"""Both native dialects must upgrade a 110 ledger and recover an interrupted boot."""
from importlib import import_module

import pytest
from sqlalchemy import inspect

from core.schema import bootstrap
from core.schema.migrator import MigrationError, _recorded, apply_python_migration
from tests.test_contracts.test_ams_evidence_v2_migration import skip_114
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

plans = import_module('core.schema.migrations.113_plate_plans')
evidence = import_module('core.schema.migrations.114_ams_evidence_v2')
migration = import_module('core.schema.migrations.111_traceability_fields')
following = import_module('core.schema.migrations.112_filament_corrections')
previous = import_module('core.schema.migrations.052_traceability')
both = pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)],
                               indirect=True)


def through_110(engine, monkeypatch):
    with monkeypatch.context() as patch:
        skip_114(patch)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'api_tokens')
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'print_jobs',
                      bootstrap.RAW_REQUIRED_COLUMNS['print_jobs'] - {'archive_deleted_at'})
        patch.setattr(bootstrap, 'RAW_REQUIRED_TABLES', bootstrap.RAW_REQUIRED_TABLES - {'power_circuits', 'power_circuit_printers'})
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'power_circuits')
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'power_circuit_printers')
        patch.setattr(bootstrap, 'apply_python_migration',
                      lambda db, name: name not in (migration.__name__, following.__name__, plans.__name__, 'core.schema.migrations.115_drop_folders', 'core.schema.migrations.116_job_name_match', 'core.schema.migrations.117_restricted_print_names', 'core.schema.migrations.118_power_circuits', 'core.schema.migrations.119_printer_connection_issue', 'core.schema.migrations.120_plug_wake_failed', 'core.schema.migrations.121_file_print_record', 'core.schema.migrations.122_library_list_indexes', 'core.schema.migrations.123_archive_deleted') and apply_python_migration(db, name))
        patch.setattr(bootstrap, 'RAW_REQUIRED_TABLES', bootstrap.RAW_REQUIRED_TABLES - migration.DDL.keys() - {following.TABLE, plans.TABLE})
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, plans.TABLE)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, following.TABLE)
        for name in migration.DDL:
            patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, name)
        assert bootstrap.bootstrap_database(engine)['applied'][-2] == 'python:110-slot-reports'


@both
@pytest.mark.parametrize('upgrade', [False, True])
def test_fresh_and_upgrade(native_engine, monkeypatch, upgrade):
    if upgrade:
        through_110(native_engine, monkeypatch)
        with native_engine.begin() as db:
            db.exec_driver_sql("INSERT INTO jobs(id,item_name,status) VALUES(301,'Kept','completed')")
            db.exec_driver_sql("INSERT INTO traceability_records(job_id,attempt,snapshot,snapshot_sha256,captured_at) "
                               "VALUES(301,0,'{}','kept','now')")
            shapes = [previous._shape(db, name) for name in previous.DDL]
    first = bootstrap.bootstrap_database(native_engine)
    if upgrade:
        assert first['applied'] == [migration.MIGRATION_ID, following.MIGRATION_ID, plans.MIGRATION_ID, evidence.MIGRATION_ID, 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted']
    else:
        assert first['applied'][-14:] == [migration.MIGRATION_ID, following.MIGRATION_ID, plans.MIGRATION_ID, evidence.MIGRATION_ID, 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted', 'orm-baseline:1']
    with native_engine.begin() as db:
        previous.validate(db)
        migration.apply(db)
        if upgrade:
            assert shapes == [previous._shape(db, name) for name in previous.DDL]
            assert db.exec_driver_sql('SELECT snapshot_sha256 FROM traceability_records').scalar_one() == 'kept'
        for table in migration.DDL:
            assert {c['name'] for c in inspect(db).get_columns(table)} == bootstrap.RAW_REQUIRED_COLUMNS[table]
    again = bootstrap.bootstrap_database(native_engine)
    assert again['applied'] == [] and again['schema_fingerprint'] == first['schema_fingerprint']


@both
def test_interrupted_upgrade(native_engine, monkeypatch):
    through_110(native_engine, monkeypatch)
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
        assert not migration.DDL.keys() & set(inspect(db).get_table_names())
    assert bootstrap.bootstrap_database(native_engine)['applied'] == [migration.MIGRATION_ID, following.MIGRATION_ID, plans.MIGRATION_ID, evidence.MIGRATION_ID, 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted']


@both
@pytest.mark.parametrize('statement', [
    'ALTER TABLE traceability_field_definitions ADD COLUMN bad TEXT',
    'ALTER TABLE traceability_certificate_layouts RENAME COLUMN sections TO missing',
    'CREATE UNIQUE INDEX wrong_values ON traceability_field_values(value)',
])
def test_wrong_shapes_refused(native_engine, statement):
    bootstrap.bootstrap_database(native_engine)
    with native_engine.begin() as db:
        db.exec_driver_sql(statement)
    with pytest.raises(MigrationError, match='Traceability schema differs'):
        bootstrap.bootstrap_database(native_engine)
