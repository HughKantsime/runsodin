"""Upgrade actual 2.3.0 evidence and reject noncanonical tray tables."""
from importlib import import_module
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, event, text

from core import ams_evidence_schema as frozen, ams_evidence_schema_v2 as current
from core.schema import bootstrap_database, preserved060
from core.schema.migrator import MigrationError, _recorded, apply_python_migration
from modules.system import backup_service as backup
from tests.test_contracts.test_ams_evidence_migration import engine, seed

migration = import_module('core.schema.migrations.114_ams_evidence_v2')


def retained(db):
    return [db.execute(table.select().order_by(*table.primary_key.columns)).all()
            for table in frozen.EVIDENCE_TABLES]


def populate(db):
    instant = seed(db)
    db.execute(frozen.current_reads.insert().values(printer_id=1, generation_id='a'*32,
                                                    runtime_incarnation='c'*32))
    seq = db.execute(frozen.packets.insert().values(packet_id='d'*32, generation_id='a'*32,
        received_at=instant, receipt_provenance='db-clock-estimate-v1')).inserted_primary_key[0]
    for i, state in enumerate(('reported', 'unknown', 'invalid', 'explicit_empty')):
        db.execute(frozen.trays.insert().values(packet_sequence=seq, slot_number=i+1, unit_id=0,
            tray_id=i, material='PETG' if i == 0 else None, material_state=state))
    return retained(db)


def assert_fresh_repeat(engine):
    first = bootstrap_database(engine)
    assert first['applied'][-2:] == [migration.MIGRATION_ID, 'orm-baseline:1']
    with engine.begin() as db:
        assert _recorded(db, migration.MIGRATION_ID)
        assert current.installed_materials(db) == current.SCHEMA_MATERIALS_V2
        migration.apply(db)
    again = bootstrap_database(engine)
    assert again['applied'] == [] and again['schema_fingerprint'] == first['schema_fingerprint']


def test_fresh_repeat_and_unledgered_adoption(tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path / 'fresh.db'))
    try:
        assert_fresh_repeat(engine)
        with engine.begin() as db:
            db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id IN "
                            "('python:020-ams-evidence','python:114-ams-evidence-v2')"))
        assert bootstrap_database(engine)['applied'] == [migration.legacy.MIGRATION_ID, migration.MIGRATION_ID]
    finally:
        engine.dispose()


def test_upgrade_preserves_rows_indexes_triggers_and_rowids(engine):
    with engine.begin() as db:
        migration.legacy.apply(db)
        before = populate(db)
        db.exec_driver_sql('UPDATE ams_report_trays SET rowid=rowid+10')
        db.exec_driver_sql('CREATE INDEX retained_material ON ams_report_trays(material) WHERE material IS NOT NULL')
        db.exec_driver_sql("""CREATE TRIGGER no_update BEFORE UPDATE ON ams_report_trays
                              BEGIN SELECT RAISE(ABORT, 'immutable'); END""")
        objects = "SELECT name, sql FROM sqlite_master WHERE tbl_name='ams_report_trays' AND type IN ('index','trigger') ORDER BY name"
        old = db.exec_driver_sql(objects).all()
        assert apply_python_migration(db, migration.__name__)
        assert not apply_python_migration(db, migration.__name__)
        assert db.exec_driver_sql(objects).all() == old
        assert db.exec_driver_sql('SELECT rowid FROM ams_report_trays ORDER BY rowid').scalars().all() == [11,12,13,14]
        assert retained(db) == before
        from sqlalchemy.exc import IntegrityError
        with pytest.raises(IntegrityError, match='immutable'):
            db.exec_driver_sql('UPDATE ams_report_trays SET material=material')


def test_interrupted_replacement_rolls_back(engine):
    with engine.begin() as db:
        migration.legacy.apply(db)
        before = populate(db)
    def interrupt(conn, cursor, sql, *args):
        if sql.startswith('ALTER TABLE __ams_trays_114'):
            raise RuntimeError('interrupted')
    with pytest.raises(RuntimeError, match='interrupted'), engine.begin() as db:
        event.listen(db, 'before_cursor_execute', interrupt)
        apply_python_migration(db, migration.__name__)
    with engine.begin() as db:
        assert not _recorded(db, migration.MIGRATION_ID)
        assert current.installed_materials(db) == frozen.SCHEMA_MATERIALS
        assert retained(db) == before
        assert apply_python_migration(db, migration.__name__)


@pytest.mark.parametrize('change', ["'PLA','PCTG'", "'pla'", "'PLA') OR 1=1 OR material IN ('PLA'"])
def test_unknown_check_refused_before_adoption(engine, change):
    with engine.begin() as db:
        migration.legacy.apply(db)
        ddl = db.exec_driver_sql("SELECT sql FROM sqlite_master WHERE name='ams_report_trays'").scalar_one()
        db.exec_driver_sql('DROP TABLE ams_report_trays')
        db.exec_driver_sql(ddl.replace("'PLA'", change))
        with pytest.raises(MigrationError, match='ck_ams_tray_material'):
            migration.validate_installed(db)
        for name in (migration.legacy.__name__, migration.__name__):
            with pytest.raises(MigrationError, match='ck_ams_tray_material.*Restore'):
                apply_python_migration(db, name)
        assert not _recorded(db, migration.MIGRATION_ID)


def test_released_230_backup_restores_and_upgrades(tmp_path):
    source = tmp_path / 'released.db'
    code = """
import runpy,sys
runpy.run_path(sys.argv[1],run_name='frozen060')['prepare_sources']()
from sqlalchemy import create_engine
from core.schema import bootstrap_database
engine=create_engine('sqlite:///'+sys.argv[2])
assert bootstrap_database(engine)['applied'][-2]=='python:060-print-files-stored-path-index'
with engine.begin() as db:
    db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'School')")
"""
    subprocess.run([sys.executable, '-I', '-c', code, str(Path(preserved060.__file__).with_name('runner.py')),
                    str(source)], cwd=tmp_path, check=True, timeout=90)
    old = create_engine('sqlite:///' + str(source))
    with old.begin() as db:
        before = populate(db)
        assert current.installed_materials(db) == frozen.SCHEMA_MATERIALS
    old.dispose()
    path = tmp_path / 'live.db'
    url = 'sqlite:///' + str(path)
    engine = create_engine(url)
    bootstrap_database(engine)
    engine.dispose()
    backup.stage_restore(source, url)
    assert backup.apply_pending_restore(url, pid_file=None)['status'] == 'applied_pending_validation'
    assert bootstrap_database(engine)['applied'][-1] == migration.MIGRATION_ID
    backup.finalize_pending_restore(url, pid_file=None)
    backup.validate_database(path)
    with engine.begin() as db:
        assert retained(db) == before
        assert current.installed_materials(db) == current.SCHEMA_MATERIALS_V2
        db.exec_driver_sql('ALTER TABLE ams_report_trays ADD COLUMN bad TEXT')
    engine.dispose()
    with pytest.raises(backup.BackupValidationError, match='ck_ams_tray_material'):
        backup.validate_database(path)

def test_captured_postgres_expression_and_roundtrip():
    from core.schema.prepriced_restore_contract import inventory
    checks = dict(inventory()['schema']['ams_report_trays']['checks'])
    original = checks[current.CHECK_NAME]
    assert current.materials_for_check(original, 'postgresql') == frozen.SCHEMA_MATERIALS
    restored = original.replace('::character varying', '::character varying::text')
    assert current.materials_for_check(restored, 'postgresql') == frozen.SCHEMA_MATERIALS
    with pytest.raises(ValueError, match='ck_ams_tray_material'):
        current.materials_for_check(original + ' OR true', 'postgresql')
