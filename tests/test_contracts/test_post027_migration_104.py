"""Recording confirmations survive backups, but still need matching storage."""
from datetime import datetime, timezone
from importlib import import_module

import pytest
from sqlalchemy import create_engine, text

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

migration = import_module('core.schema.migrations.104_timelapse_removal')
table = migration.confirmations


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_replay_and_wrong_shape(native_engine):
    assert migration.MIGRATION_ID in bootstrap_database(native_engine)['applied']
    with native_engine.begin() as db:
        table.drop(db)
        db.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': migration.MIGRATION_ID})
    assert bootstrap_database(native_engine)['applied'] == [migration.MIGRATION_ID]
    assert not bootstrap_database(native_engine)['applied']
    with native_engine.begin() as db:
        table.drop(db)
        db.exec_driver_sql('CREATE TABLE timelapse_removal_confirmations(id INTEGER)')
        with pytest.raises(MigrationError):
            migration.apply(db)


def test_restore_confirmation_and_reject_missing_table(tmp_path):
    from modules.system import backup_service as backup
    url = 'sqlite:///' + str(tmp_path / 'confirmation.db')
    engine = create_engine(url)
    bootstrap_database(engine)
    with engine.begin() as db:
        db.execute(table.insert().values(id='a'*32, root_device=1, root_inode=2, live_inode=3,
            live_uid=4, live_gid=5, live_mode=16832, locks_inode=6, actor_id=7,
            confirmed_at=datetime.now(timezone.utc), pending='{}'))
    engine.dispose()
    candidate, _ = backup.create_online_backup(url)
    with engine.begin() as db:
        db.execute(table.delete())
    engine.dispose()
    backup.stage_restore(candidate, url)
    backup.apply_pending_restore(url, pid_file=None)
    bootstrap_database(engine)
    with engine.connect() as db:
        assert db.execute(table.select()).one().locks_inode == 6
    engine.dispose()
    assert backup.finalize_pending_restore(url, pid_file=None)['status'] == 'restored'
    with engine.begin() as db:
        table.drop(db)
    engine.dispose()
    with pytest.raises(backup.BackupValidationError, match='confirmation'):
        backup.validate_database(tmp_path / 'confirmation.db')
