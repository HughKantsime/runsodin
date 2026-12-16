"""Archive receipts survive media retirement, but restore must verify them again."""
from importlib import import_module

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine


def test_archive_upgrade_replay_and_phase_guard(native_engine):
    migration = import_module('core.schema.migrations.099_timelapse_archive')
    table = migration.copies
    assert migration.MIGRATION_ID in bootstrap_database(native_engine)['applied']
    with native_engine.begin() as c:
        assert any(i['column_names'] == ['phase', 'created_at'] for i in inspect(c).get_indexes(table.name))
        c.exec_driver_sql('DROP INDEX ix_timelapse_archive_queue')
        with pytest.raises(MigrationError):
            migration.validate(c)
        table.drop(c)
        c.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': migration.MIGRATION_ID})
    assert bootstrap_database(native_engine)['applied'] == [migration.MIGRATION_ID]
    with native_engine.begin() as c:
        assert not inspect(c).get_foreign_keys(table.name)
        insert = table.insert().values(timelapse_id=1, digest='a'*64, byte_count=10, relative_name='x')
        c.execute(insert.values(nonce='first', phase='verified'))
        c.execute(insert.values(nonce='second', phase='claimed'))
        with pytest.raises(IntegrityError), c.begin_nested():
            c.execute(insert.values(nonce='third', phase='unknown'))
        migration.apply(c)
        migration.after_restore(c)
        assert c.execute(text('SELECT phase FROM timelapse_archive_copies ORDER BY nonce')).scalars().all() == ['claimed', 'claimed']
    assert bootstrap_database(native_engine)['applied'] == []
    with native_engine.begin() as c:
        c.exec_driver_sql('ALTER TABLE timelapse_archive_copies DROP COLUMN reason')
        with pytest.raises(MigrationError):
            migration.validate(c)


def test_sqlite_archive_receipt_restore_and_missing_table(tmp_path):
    from sqlalchemy import create_engine
    from modules.system import backup_service as backup
    url = 'sqlite:///' + str(tmp_path / 'archive.db')
    engine = create_engine(url)
    bootstrap_database(engine)
    with engine.begin() as c:
        c.execute(text("""INSERT INTO timelapse_archive_copies
            (nonce,timelapse_id,digest,byte_count,relative_name,phase,verified_at)
            VALUES ('saved',88,:digest,42,'2026/saved.mp4','verified',CURRENT_TIMESTAMP)"""),
                  {'digest': 'a'*64})
    engine.dispose()
    candidate, _ = backup.create_online_backup(url)
    backup.stage_restore(candidate, url)
    backup.apply_pending_restore(url, pid_file=None)
    bootstrap_database(engine)
    with engine.connect() as c:
        assert c.execute(text('SELECT nonce,phase,verified_at IS NOT NULL FROM timelapse_archive_copies')).one() == (
            'saved', 'claimed', True)
    engine.dispose()
    assert backup.finalize_pending_restore(url, pid_file=None)['status'] == 'restored'
    with engine.begin() as c:
        c.exec_driver_sql('DROP TABLE timelapse_archive_copies')
    engine.dispose()
    with pytest.raises(backup.BackupValidationError, match='timelapse archive'):
        backup.validate_database(tmp_path / 'archive.db')


@pytest.mark.parametrize('version', [95, 96, 97, 98, 99])
def test_power_restore_sources_keep_their_original_schema(native_engine, version):
    from core.schema.bootstrap import POST027_MIGRATIONS
    from ops.database_parity.post027_restore_native import prepare_power_source, stage_power_history
    ids = [key for key, _ in POST027_MIGRATIONS]
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        prepare_power_source(c, int(ids[-1].split(':')[1][:3]), version, ids)
        tables = set(inspect(c).get_table_names())
        assert not {'library_folders', 'library_folder_files'} & tables
        assert ('timelapse_archive_copies' in tables) == (version >= 99)
        assert ('power_operation_observations' in tables) == (version >= 98)
        assert ('store_order_lines' in tables) == ('store_sync_state' in tables) == (version >= 97)
        stage_power_history(c)
        assert c.scalar(text('SELECT count(*) FROM power_target_operations')) == 6
