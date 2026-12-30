"""B233 upgrades a populated 091 journal without changing retained references."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError

from core.schema import bootstrap
from core.schema.migrator import MIGRATION_TABLE, MigrationError, apply_dedicated_python_migration, apply_python_migration
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_timelapse_bootstrap_validation import M, P, history, seed
from tests.test_contracts.test_timelapse_publication_retained import phase_fixture

previous = import_module('core.schema.migrations.091_timelapse_frame_retirement')
migration = import_module('core.schema.migrations.092_timelapse_publication_recovery')
started = import_module('core.schema.migrations.093_print_started_alert')
energy = import_module('core.schema.migrations.094_plug_energy_open')
ams = import_module('core.schema.migrations.095_ams_reported_units')
power = import_module('core.schema.migrations.096_power_unsent')
store = import_module('core.schema.migrations.097_store_orders')
removal = import_module('core.schema.migrations.104_timelapse_removal')
pctg = import_module('core.schema.migrations.105_pctg')
availability = import_module("core.schema.migrations.106_printer_availability")
source = import_module("core.schema.migrations.107_plug_energy_source")
system = import_module("core.schema.migrations.108_system_alert_type")
pauses = import_module("core.schema.migrations.109_printer_pause_log")
corrections = import_module("core.schema.migrations.112_filament_corrections")
plans = import_module("core.schema.migrations.113_plate_plans")
evidence = import_module('core.schema.migrations.114_ams_evidence_v2')
fields = import_module("core.schema.migrations.111_traceability_fields")
reports = import_module("core.schema.migrations.110_slot_reports")
firmware = import_module('core.schema.migrations.103_printer_firmware')
original = import_module('core.schema.migrations.102_timelapse_original')
drying = import_module('core.schema.migrations.101_ams_drying')
library = import_module('core.schema.migrations.100_library_folders')
archive = import_module('core.schema.migrations.099_timelapse_archive')
attested = import_module('core.schema.migrations.098_power_attested')


def references(db):
    return db.exec_driver_sql("""
        SELECT m.name, f.seq, f."table", f."from", f."to", f.on_update, f.on_delete, f.match FROM sqlite_master m JOIN pragma_foreign_key_list(m.name) f
        WHERE m.type='table' AND (m.name='timelapse_publications' OR f."table"='timelapse_publications'
              OR f."table"='odin_publications_092') ORDER BY m.name, f."table", f."from", f.seq
    """).all()


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_and_adoption(native_engine, monkeypatch):
    engine = native_engine
    sqlite = engine.dialect.name == 'sqlite'
    with monkeypatch.context() as patch:
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'api_tokens')
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'print_jobs',
                      bootstrap.RAW_REQUIRED_COLUMNS['print_jobs'] - {'archive_deleted_at'})
        patch.setattr(bootstrap, 'apply_python_migration',
                      lambda db, name: name not in (started.__name__, energy.__name__, ams.__name__, power.__name__, store.__name__, attested.__name__, archive.__name__, library.__name__, drying.__name__, original.__name__, firmware.__name__, removal.__name__, pctg.__name__, availability.__name__, source.__name__, system.__name__, pauses.__name__, reports.__name__, fields.__name__, corrections.__name__, plans.__name__, 'core.schema.migrations.115_drop_folders', 'core.schema.migrations.116_job_name_match', 'core.schema.migrations.117_restricted_print_names', 'core.schema.migrations.118_power_circuits', 'core.schema.migrations.119_printer_connection_issue', 'core.schema.migrations.120_plug_wake_failed', 'core.schema.migrations.121_file_print_record', 'core.schema.migrations.122_library_list_indexes', 'core.schema.migrations.123_archive_deleted') and apply_python_migration(db, name))
        patch.setattr(bootstrap, 'apply_dedicated_python_migration',
                      lambda target, name: name not in (migration.__name__, evidence.__name__) and apply_dedicated_python_migration(target, name))
        patch.setattr(bootstrap, 'RAW_REQUIRED_TABLES', bootstrap.RAW_REQUIRED_TABLES - {'timelapse_leftovers', energy.TABLE, store.lines.name, store.sync.name, attested.OBSERVATIONS, archive.copies.name, library.folders.name, library.links.name, firmware.history.name, removal.confirmations.name, availability.TABLE, source.TABLE, pauses.TABLE})
        field_tables = {"power_circuits", "power_circuit_printers", "traceability_field_definitions", "traceability_field_values", "traceability_certificate_layouts", "filament_corrections", "plate_plans"}
        patch.setattr(bootstrap, "RAW_REQUIRED_TABLES", bootstrap.RAW_REQUIRED_TABLES - field_tables)
        for table in field_tables:
            patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, table)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'timelapse_leftovers')
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, energy.TABLE)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, store.lines.name)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, store.sync.name)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, attested.OBSERVATIONS)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, archive.copies.name)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, library.folders.name)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, library.links.name)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, firmware.history.name)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, removal.confirmations.name)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, availability.TABLE)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, source.TABLE)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, pauses.TABLE)
        patch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'printers')
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, attested.TABLE, frozenset(attested.schema.COLUMNS))
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'ams_telemetry',
                      frozenset('id printer_id ams_unit humidity temperature recorded_at humidity_percent'.split()))
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'timelapse_publications',
                      bootstrap.RAW_REQUIRED_COLUMNS['timelapse_publications'] - {'abandoned_at', 'abandoned_reason'})
        assert bootstrap.bootstrap_database(engine)['applied'][-2] == previous.MIGRATION_ID
    seed(engine)
    phase_fixture(engine, 'private_created')
    with engine.begin() as db:
        if sqlite:
            db.exec_driver_sql('CREATE VIEW publication_view AS SELECT operation_id FROM timelapse_publications')
            keys = references(db)
        before = db.exec_driver_sql('SELECT * FROM timelapse_publications').one()
    upgraded = bootstrap.bootstrap_database(engine)
    assert upgraded['applied'] == [migration.MIGRATION_ID, started.MIGRATION_ID, energy.MIGRATION_ID, ams.MIGRATION_ID, power.MIGRATION_ID, store.MIGRATION_ID, attested.MIGRATION_ID, archive.MIGRATION_ID, library.MIGRATION_ID, drying.MIGRATION_ID, original.MIGRATION_ID, firmware.MIGRATION_ID, removal.MIGRATION_ID, pctg.MIGRATION_ID, availability.MIGRATION_ID, source.MIGRATION_ID, system.MIGRATION_ID, pauses.MIGRATION_ID, reports.MIGRATION_ID, fields.MIGRATION_ID, corrections.MIGRATION_ID, plans.MIGRATION_ID, evidence.MIGRATION_ID, 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted']
    with engine.begin() as db:
        assert db.exec_driver_sql('SELECT * FROM timelapse_publications').one() == (*before, None, None)
        if sqlite:
            assert references(db) == keys
            assert not db.exec_driver_sql("SELECT name FROM sqlite_master WHERE instr(sql,'odin_publications_092')").first()
            assert db.exec_driver_sql('SELECT operation_id FROM publication_view').scalar_one() == 'frame-op'
            db.exec_driver_sql('DROP VIEW publication_view')
        db.exec_driver_sql("UPDATE timelapse_publications SET state='blocked',reason_code='phase_uncertain'")
        db.exec_driver_sql("UPDATE timelapse_publications SET state='abandoned',abandoned_reason='interrupted',"
                           "abandoned_at=CURRENT_TIMESTAMP")
        MIGRATION_TABLE.drop(db)
    adopted = bootstrap.bootstrap_database(engine)
    assert adopted['applied'][-34:] == [
        previous.MIGRATION_ID, migration.MIGRATION_ID, started.MIGRATION_ID, energy.MIGRATION_ID, ams.MIGRATION_ID, power.MIGRATION_ID, store.MIGRATION_ID, attested.MIGRATION_ID, archive.MIGRATION_ID, library.MIGRATION_ID, drying.MIGRATION_ID, original.MIGRATION_ID, firmware.MIGRATION_ID, removal.MIGRATION_ID, pctg.MIGRATION_ID, availability.MIGRATION_ID, source.MIGRATION_ID, system.MIGRATION_ID, pauses.MIGRATION_ID, reports.MIGRATION_ID, fields.MIGRATION_ID, corrections.MIGRATION_ID, plans.MIGRATION_ID, evidence.MIGRATION_ID, 'python:115-drop-folders', 'python:116-job-name-match', 'python:117-restricted-print-names', 'python:118-power-circuits', 'python:119-printer-connection-issue', 'python:120-plug-wake-failed', 'python:121-file-print-record', 'python:122-library-list-indexes', 'python:123-archive-deleted', 'orm-baseline:1',
    ]
    assert bootstrap.bootstrap_database(engine)['applied'] == []
    with pytest.raises(IntegrityError), engine.begin() as db:
        db.exec_driver_sql("UPDATE timelapse_publications SET state='active',reason_code=NULL,"
                           "abandoned_reason=NULL,abandoned_at=NULL")


@pytest.fixture
def journal():
    engine = create_engine('sqlite://')
    try:
        history(engine, 'complete')
        apply_dedicated_python_migration(engine, previous.__name__)
        yield engine
    finally:
        engine.dispose()


def test_failed_rename_restores_pragma_and_old_journal(journal):
    @event.listens_for(journal, 'before_cursor_execute')
    def interrupt(conn, cursor, sql, params, context, many):
        if sql.startswith('ALTER TABLE odin_publications_092'):
            raise RuntimeError('rename interrupted')

    with pytest.raises(RuntimeError, match='rename interrupted'):
        apply_dedicated_python_migration(journal, migration.__name__)
    with journal.begin() as db:
        assert db.exec_driver_sql('PRAGMA legacy_alter_table').scalar_one() == 0
        previous.validate(db)


@pytest.mark.parametrize('damage', ['ledger', 'columns', 'guard', 'missing_table', 'drift'])
def test_adoption_refuses_partial_shapes(journal, damage):
    if damage not in ('ledger', 'columns'):
        apply_dedicated_python_migration(journal, migration.__name__)
    with journal.begin() as db:
        if damage == 'ledger':
            db.execute(MIGRATION_TABLE.insert().values(
                migration_id=migration.MIGRATION_ID, checksum='fixture', dialect='sqlite'))
        elif damage == 'columns':
            db.exec_driver_sql('ALTER TABLE timelapse_publications ADD COLUMN abandoned_at DATETIME')
        else:
            with pytest.raises(IntegrityError):
                db.exec_driver_sql("UPDATE timelapse_publications SET state='abandoned',phase='published',"
                                   "completed_at=NULL,abandoned_reason='interrupted',abandoned_at=CURRENT_TIMESTAMP")
            if damage == 'guard':
                db.exec_driver_sql('DROP TRIGGER timelapse_publications_membership_update')
            elif damage == 'missing_table':
                db.exec_driver_sql('DROP TABLE timelapse_leftovers')
            else:
                db.exec_driver_sql('ALTER TABLE timelapse_publications ADD COLUMN drift TEXT')
        with pytest.raises(MigrationError):
            apply_python_migration(db, P.__name__)
            apply_python_migration(db, M.__name__)


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_direct_apply_validates_expanded_journal(native_engine, monkeypatch):
    bootstrap.bootstrap_database(native_engine)
    calls = []
    validate = migration.validate

    def checked(db):
        calls.append(db)
        validate(db)

    monkeypatch.setattr(migration, 'validate', checked)
    with native_engine.begin() as db:
        MIGRATION_TABLE.drop(db)
        migration.apply(db)
        assert calls == [db]
        db.exec_driver_sql('DROP TABLE timelapse_leftovers')
        with pytest.raises(MigrationError):
            migration.apply(db)
