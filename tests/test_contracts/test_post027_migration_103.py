from datetime import datetime
from importlib import import_module

import pytest
from sqlalchemy import text

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module('core.schema.migrations.103_printer_firmware')


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_firmware_upgrade_replay_and_cascade(native_engine):
    assert migration.MIGRATION_ID in bootstrap_database(native_engine)['applied']
    with native_engine.begin() as db:
        migration.history.drop(db)
        db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': migration.MIGRATION_ID})
    assert bootstrap_database(native_engine)['applied'] == [migration.MIGRATION_ID]
    assert not bootstrap_database(native_engine)['applied']
    with native_engine.begin() as db:
        if db.dialect.name == 'sqlite':
            db.exec_driver_sql('PRAGMA foreign_keys=ON')
        db.execute(text("INSERT INTO printers(id,name) VALUES (1,'North')"))
        at = datetime(2026, 12, 3)
        db.execute(migration.history.insert().values(printer_id=1, version='1', first_seen_at=at, last_seen_at=at))
        db.execute(text('DELETE FROM printers WHERE id=1'))
        assert not db.execute(migration.history.select()).first()
        migration.history.drop(db)
        db.exec_driver_sql('CREATE TABLE printer_firmware(printer_id INTEGER)')
        with pytest.raises(MigrationError):
            migration.apply(db)


def test_sqlite_restore_retains_history_and_rejects_missing_table(tmp_path):
    from sqlalchemy import create_engine
    from modules.system import backup_service as backup
    url = 'sqlite:///' + str(tmp_path / 'firmware.db')
    engine = create_engine(url)
    bootstrap_database(engine)
    with engine.begin() as db:
        db.execute(text("INSERT INTO printers(id,name) VALUES (1,'North')"))
        at = datetime(2026, 12, 3)
        db.execute(migration.history.insert().values(printer_id=1, version='1', first_seen_at=at, last_seen_at=at))
    engine.dispose()
    candidate, _ = backup.create_online_backup(url)
    with engine.begin() as db:
        db.execute(migration.history.delete())
    engine.dispose()
    backup.stage_restore(candidate, url)
    backup.apply_pending_restore(url, pid_file=None)
    bootstrap_database(engine)
    with engine.connect() as db:
        assert db.execute(migration.history.select()).one().version == '1'
    engine.dispose()
    assert backup.finalize_pending_restore(url, pid_file=None)['status'] == 'restored'
    with engine.begin() as db:
        migration.history.drop(db)
    engine.dispose()
    with pytest.raises(backup.BackupValidationError, match='firmware'):
        backup.validate_database(tmp_path / 'firmware.db')
