"""File history indexes on a fresh database, an upgrade and a restored backup."""
from importlib import import_module
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from modules.system import backup_service
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module('core.schema.migrations.121_file_print_record')


def check_indexes(db):
    if db.dialect.name == 'sqlite':
        rows = db.exec_driver_sql("SELECT name,sql FROM sqlite_master WHERE type='index'")
        expected_hash = 'ON print_files (lower(trim(file_hash)), job_id, model_id)'
        expected_archive = 'ON print_archives (print_file_id, print_job_id)'
    else:
        rows = db.exec_driver_sql("SELECT indexname,indexdef FROM pg_indexes WHERE schemaname=current_schema()")
        expected_hash = 'ON public.print_files USING btree (lower(TRIM(BOTH FROM file_hash)), job_id, model_id)'
        expected_archive = 'ON public.print_archives USING btree (print_file_id, print_job_id)'
    indexes = dict(rows.all())
    assert indexes['ix_print_files_hash_links'].endswith(expected_hash)
    assert indexes['ix_print_archives_file_job'].endswith(expected_archive)


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_file_record_indexes(native_engine):
    fresh = bootstrap_database(native_engine)
    assert fresh['applied'][-5:] == ['python:120-plug-wake-failed', migration.MIGRATION_ID, 'python:122-library-list-indexes', 'python:123-archive-deleted', 'orm-baseline:1']
    with native_engine.begin() as db:
        check_indexes(db)
        db.exec_driver_sql("DROP INDEX ix_print_files_hash_links")
        db.exec_driver_sql("DROP INDEX ix_print_archives_file_job")
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id IN (:id, 'python:122-library-list-indexes', 'python:123-archive-deleted')"), dict(id=migration.MIGRATION_ID))
        db.exec_driver_sql("INSERT INTO print_files(id,file_hash,mesh_data) VALUES(1,' Mixed ','kept')")
    assert bootstrap_database(native_engine)['applied'] == [migration.MIGRATION_ID, 'python:122-library-list-indexes', 'python:123-archive-deleted']
    with native_engine.begin() as db:
        check_indexes(db)
        migration.apply(db)
        assert db.exec_driver_sql("SELECT file_hash,mesh_data FROM print_files WHERE id=1").one() == (' Mixed ', 'kept')
    assert bootstrap_database(native_engine)['applied'] == []
    with native_engine.begin() as db:
        db.exec_driver_sql("DROP INDEX ix_print_files_hash_links")
        db.exec_driver_sql("CREATE INDEX ix_print_files_hash_links ON print_files (lower(file_hash),job_id,model_id)")
    with pytest.raises(MigrationError, match='ix_print_files_hash_links'):
        bootstrap_database(native_engine)


@pytest.mark.parametrize('digest,accepted', [('lower(TRIM(BOTH FROM file_hash))', True), ('lower(btrim(file_hash))', True),
                                             ('lower(file_hash)', False)])
def test_postgresql_versions_print_the_hash_expression_differently(monkeypatch, digest, accepted):
    """A stand-in for the catalog text: only PostgreSQL 16 is available to the tests."""
    reflected = {
        'print_files': dict(name='ix_print_files_hash_links', unique=False, column_names=[None, 'job_id', 'model_id'],
                            expressions=[digest, 'job_id', 'model_id']),
        'print_archives': dict(name='ix_print_archives_file_job', unique=False,
                               column_names=['print_file_id', 'print_job_id']),
    }
    schema = SimpleNamespace(get_indexes=lambda table: [reflected[table]])
    monkeypatch.setattr(migration, 'inspect', lambda connection: schema)
    connection = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'))
    if accepted:
        migration.validate(connection)
    else:
        with pytest.raises(MigrationError, match='ix_print_files_hash_links'):
            migration.validate(connection)


def test_backup_requires_recorded_indexes(tmp_path):
    path = tmp_path / 'history.db'
    engine = create_engine('sqlite:///' + str(path))
    try:
        bootstrap_database(engine)
        backup_service.validate_database(path)
        with engine.begin() as db:
            db.exec_driver_sql("DROP INDEX ix_print_archives_file_job")
        with pytest.raises(backup_service.BackupValidationError, match='file history index'):
            backup_service.validate_database(path)
    finally:
        engine.dispose()
