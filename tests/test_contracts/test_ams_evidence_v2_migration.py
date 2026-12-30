"""Upgrade actual 2.3.0 evidence and reject noncanonical tray tables."""
from importlib import import_module
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import SQLAlchemyError

from core import ams_evidence_schema as frozen, ams_evidence_schema_v2 as current
from core.schema import bootstrap, bootstrap_database, preserved060
from core.schema.migrator import MigrationError, _recorded, apply_dedicated_python_migration, apply_python_migration
from modules.system import backup_service as backup
from tests.test_contracts.test_ams_evidence_migration import engine, seed

migration = import_module('core.schema.migrations.114_ams_evidence_v2')


def skip_114(patch):
    dedicated = bootstrap.apply_dedicated_python_migration
    patch.setattr(bootstrap, 'apply_dedicated_python_migration',
                  lambda engine, name: name != migration.__name__ and dedicated(engine, name))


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
    assert first['applied'][-11:] == [migration.MIGRATION_ID, 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted', 'orm-baseline:1']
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
    assert apply_dedicated_python_migration(engine, migration.__name__)
    assert not apply_dedicated_python_migration(engine, migration.__name__)
    with engine.begin() as db:
        assert db.exec_driver_sql(objects).all() == old
        assert db.exec_driver_sql('SELECT rowid FROM ams_report_trays ORDER BY rowid').scalars().all() == [11,12,13,14]
        assert retained(db) == before
        from sqlalchemy.exc import IntegrityError
        with pytest.raises(IntegrityError, match='immutable'):
            db.exec_driver_sql('UPDATE ams_report_trays SET material=material')


def references(db):
    db.exec_driver_sql("""CREATE TABLE tray_notes(packet INTEGER, slot INTEGER, note TEXT,
                          FOREIGN KEY(packet,slot) REFERENCES ams_report_trays(packet_sequence,slot_number)
                          ON DELETE CASCADE)""")
    db.exec_driver_sql("INSERT INTO tray_notes VALUES(1,1,'kept')")
    db.exec_driver_sql('CREATE VIEW "tray view" AS SELECT material FROM "AMS_REPORT_TRAYS" WHERE slot_number=1')
    db.exec_driver_sql('CREATE VIEW nested AS SELECT * FROM "tray view"')
    db.exec_driver_sql('''CREATE TRIGGER "read ""tray""" AFTER INSERT ON tray_notes
                          BEGIN UPDATE tray_notes SET note=(SELECT material FROM ams_report_trays
                          WHERE slot_number=NEW.slot AND packet_sequence=NEW.packet) WHERE rowid=NEW.rowid; END''')
    db.exec_driver_sql("""CREATE TRIGGER add_note INSTEAD OF INSERT ON "TRAY VIEW"
                          BEGIN INSERT INTO tray_notes VALUES(1,1,NEW.material); END""")


def test_bootstrap_preserves_cascading_children_views_and_outside_triggers(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "dependencies.db"))
    with monkeypatch.context() as patch:
        skip_114(patch)
        bootstrap_database(engine)
    with engine.begin() as db:
        db.exec_driver_sql("INSERT INTO printers(id,name) VALUES(1,'School')")
        populate(db)
        references(db)
    assert bootstrap_database(engine)['applied'] == [migration.MIGRATION_ID]
    with engine.begin() as db:
        assert db.exec_driver_sql('PRAGMA foreign_keys').scalar_one() == 1
        assert db.exec_driver_sql('SELECT * FROM tray_notes').all() == [(1, 1, 'kept')]
        assert db.exec_driver_sql('SELECT * FROM nested').all() == [('PETG',)]
        db.exec_driver_sql('INSERT INTO "tray view" VALUES(NULL)')
        assert db.exec_driver_sql('SELECT note FROM tray_notes ORDER BY rowid').scalars().all() == ['kept', 'PETG']
    engine.dispose()


def test_refuses_to_lose_temporary_trigger(engine):
    with engine.begin() as db:
        assert apply_python_migration(db, migration.legacy.__name__)
        db.exec_driver_sql('CREATE TEMP TRIGGER keep AFTER INSERT ON main.ams_report_trays BEGIN SELECT 1; END')
    with pytest.raises(MigrationError, match='temporary database object'):
        apply_dedicated_python_migration(engine, migration.__name__)
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT name FROM sqlite_temp_master WHERE type='trigger'").scalar_one() == 'keep'
        assert current.installed_materials(db) == frozen.SCHEMA_MATERIALS
        assert not _recorded(db, migration.MIGRATION_ID)


@pytest.mark.parametrize('shadow', [
    'CREATE TEMP TABLE TRAY_NOTES(packet, slot, note)',
    'CREATE TEMP VIEW "TRAY VIEW" AS SELECT 1 AS material',
])
def test_refuses_temporary_shadow_of_recreated_objects(engine, shadow):
    with engine.begin() as db:
        assert apply_python_migration(db, migration.legacy.__name__)
        populate(db)
        references(db)
        db.exec_driver_sql(shadow)
        before = list(db.connection.driver_connection.iterdump())
        temporary = db.exec_driver_sql('SELECT * FROM sqlite_temp_master').all()
    with pytest.raises(MigrationError, match='temporary database object'):
        apply_dedicated_python_migration(engine, migration.__name__)
    with engine.connect() as db:
        assert list(db.connection.driver_connection.iterdump()) == before
        assert db.exec_driver_sql('SELECT * FROM main.tray_notes').all() == [(1, 1, 'kept')]
        assert db.exec_driver_sql('SELECT * FROM sqlite_temp_master').all() == temporary
        assert not _recorded(db, migration.MIGRATION_ID)


def test_unrelated_temporary_table_survives_upgrade(engine):
    with engine.begin() as db:
        assert apply_python_migration(db, migration.legacy.__name__)
        populate(db)
        references(db)
        db.exec_driver_sql('CREATE TEMP TABLE unrelated AS SELECT 42 AS value')
    assert apply_dedicated_python_migration(engine, migration.__name__)
    with engine.connect() as db:
        assert db.exec_driver_sql('SELECT value FROM temp.unrelated').scalar_one() == 42
        assert migration.sqlite_shape(db.exec_driver_sql) is current.trays


@pytest.mark.parametrize('hook, statement, legacy_alter', [
    ('after_cursor_execute', 'PRAGMA legacy_alter_table=ON', 0),
    ('before_cursor_execute', 'ALTER TABLE __ams_trays_114', 0),
    ('before_cursor_execute', 'ALTER TABLE __ams_trays_114', 1),
    ('before_cursor_execute', 'CREATE TRIGGER add_note', 0),
])
def test_interrupted_replacement_rolls_back(engine, hook, statement, legacy_alter):
    with engine.begin() as db:
        assert apply_python_migration(db, migration.legacy.__name__)
        populate(db)
        references(db)
        db.exec_driver_sql(f'PRAGMA legacy_alter_table={legacy_alter}')
        before = list(db.connection.driver_connection.iterdump())

    failure = SQLAlchemyError('interrupted with private SQL and row data')

    def interrupt(conn, cursor, sql, *args):
        if sql.startswith(statement):
            raise failure

    event.listen(engine, hook, interrupt)
    try:
        with pytest.raises(MigrationError, match='could not upgrade the AMS tray table') as error:
            apply_dedicated_python_migration(engine, migration.__name__)
        assert error.value.__cause__ is failure
        assert 'Nothing was changed.' in str(error.value)
        assert 'private' not in str(error.value)
    finally:
        event.remove(engine, hook, interrupt)
    with engine.begin() as db:
        assert db.exec_driver_sql('PRAGMA foreign_keys').scalar_one() == 1
        assert db.exec_driver_sql('PRAGMA legacy_alter_table').scalar_one() == legacy_alter
        assert list(db.connection.driver_connection.iterdump()) == before
        assert not _recorded(db, migration.MIGRATION_ID)
        assert current.installed_materials(db) == frozen.SCHEMA_MATERIALS
    assert apply_dedicated_python_migration(engine, migration.__name__)


@pytest.fixture
def recorded_with_old_check(tmp_path):
    path = tmp_path / 'old-check.db'
    engine = create_engine('sqlite:///' + str(path))
    try:
        bootstrap_database(engine)
        with engine.begin() as db:
            assert _recorded(db, migration.MIGRATION_ID)
            db.exec_driver_sql('DROP TABLE ams_report_trays')
            frozen.trays.create(db)
        yield engine, path
    finally:
        engine.dispose()


def test_recorded_114_requires_expanded_check(recorded_with_old_check):
    engine, _ = recorded_with_old_check
    with engine.connect() as db:
        with pytest.raises(MigrationError, match='ck_ams_tray_material'):
            migration.validate_installed(db)
    with pytest.raises(MigrationError, match='ck_ams_tray_material'):
        bootstrap_database(engine)


def test_backup_refuses_recorded_114_with_old_check(recorded_with_old_check):
    _, path = recorded_with_old_check
    with pytest.raises(backup.BackupValidationError, match='ck_ams_tray_material'):
        backup.validate_database(path)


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
    assert bootstrap_database(engine)['applied'][-10:] == [migration.MIGRATION_ID, 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted']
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
