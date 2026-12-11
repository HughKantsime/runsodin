import pytest
from sqlalchemy import create_engine

from core.schema import bootstrap_database
from modules.system import backup_service as backup
from tests.test_contracts.test_post027_migration_089 import migration, restore_088_schema


@pytest.mark.parametrize('ledger', ['088', '089'])
def test_restored_running_print_keeps_legacy_tray_cutoff(tmp_path, ledger):
    url = 'sqlite:///' + str(tmp_path / 'live.db')
    engine = create_engine(url)
    bootstrap_database(engine)
    with engine.begin() as c:
        restore_088_schema(c)
        c.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'Printer')")
        c.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(9,1,'running',CURRENT_TIMESTAMP)")
    expected = [(9, 9)]
    if ledger == '089':
        assert bootstrap_database(engine)['applied'] == [migration.MIGRATION_ID]
        with engine.begin() as c:
            c.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(2,1,'running',CURRENT_TIMESTAMP)")
        expected = [(2, None), (9, 9)]
    candidate, _ = backup.create_online_backup(url)
    with engine.begin() as c:
        c.exec_driver_sql('DELETE FROM print_jobs')
    engine.dispose()

    backup.stage_restore(candidate, url)
    assert backup.apply_pending_restore(url, pid_file=None)['status'] == 'applied_pending_validation'
    assert bootstrap_database(engine)['applied'] == ([migration.MIGRATION_ID] if ledger == '088' else [])
    backup.finalize_pending_restore(url, pid_file=None)
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT id,legacy_tray_id_cutoff FROM print_jobs WHERE status='running' ORDER BY id").all() == expected
    engine.dispose()
