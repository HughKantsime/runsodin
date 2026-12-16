"""Folder sources survive restore, but never keep deleted files or tenants alive."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine


def seed(c):
    c.execute(text("INSERT INTO groups(id,name,is_org) VALUES(831,'Studio',TRUE)"))
    c.execute(text("INSERT INTO print_files(id,filename) VALUES(831,'a.gcode')"))
    c.execute(text("INSERT INTO library_folders(id,name,org_id,relpath,excludes) "
                   "VALUES(831,'Tools',831,'tools','[]')"))
    c.execute(text("INSERT INTO library_folder_files(folder_id,relpath,print_file_id,size,mtime_ns) "
                   "VALUES(831,'a.gcode',831,123,1799999999999999999)"))


def test_upgrade_replay_constraints_and_cascades(native_engine):
    migration = import_module('core.schema.migrations.100_library_folders')
    assert migration.MIGRATION_ID in bootstrap_database(native_engine)['applied']
    with native_engine.begin() as c:
        migration.links.drop(c)
        migration.folders.drop(c)
        c.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': migration.MIGRATION_ID})
    assert bootstrap_database(native_engine)['applied'] == [migration.MIGRATION_ID]
    assert bootstrap_database(native_engine)['applied'] == []
    with native_engine.begin() as c:
        if c.dialect.name == 'sqlite':
            c.exec_driver_sql('PRAGMA foreign_keys=ON')
        seed(c)
        with pytest.raises(IntegrityError), c.begin_nested():
            c.execute(migration.links.insert().values(folder_id=831, relpath='b', print_file_id=831, size=2, mtime_ns=0))
        c.execute(text("DELETE FROM print_files WHERE id=831"))
        assert not c.scalar(text('SELECT count(*) FROM library_folder_files'))
        c.execute(text("DELETE FROM groups WHERE id=831"))
        assert not c.scalar(text('SELECT count(*) FROM library_folders'))
        c.exec_driver_sql('DROP INDEX ix_library_folder_path')
        with pytest.raises(MigrationError):
            migration.validate(c)


def test_sqlite_backup_roundtrip_and_incomplete_restore(tmp_path):
    from modules.system import backup_service as backup
    url = 'sqlite:///' + str(tmp_path / 'library.db')
    engine = create_engine(url)
    bootstrap_database(engine)
    with engine.begin() as c:
        seed(c)
    engine.dispose()
    candidate, _ = backup.create_online_backup(url)
    with engine.begin() as c:
        c.execute(text("DELETE FROM library_folder_files"))
        c.execute(text("DELETE FROM library_folders"))
    engine.dispose()
    backup.stage_restore(candidate, url)
    backup.apply_pending_restore(url, pid_file=None)
    bootstrap_database(engine)
    with engine.connect() as c:
        assert c.execute(text('SELECT f.name,l.relpath,l.mtime_ns FROM library_folders f '
                              'JOIN library_folder_files l ON l.folder_id=f.id')).one() == (
            'Tools', 'a.gcode', 1799999999999999999)
    engine.dispose()
    assert backup.finalize_pending_restore(url, pid_file=None)['status'] == 'restored'
    with engine.begin() as c:
        c.exec_driver_sql('DROP TABLE library_folder_files')
    engine.dispose()
    with pytest.raises(backup.BackupValidationError, match='library folder'):
        backup.validate_database(tmp_path / 'library.db')
