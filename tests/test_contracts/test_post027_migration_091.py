"""Frame namespace rebuild and versioned adoption of the publication journal."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, event, inspect

from core.schema import bootstrap
from core.schema.migrator import (
    MIGRATION_TABLE, MigrationError, apply_dedicated_python_migration, apply_python_migration,
)
from tests.test_contracts import test_spool_purchase_evidence
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_timelapse_bootstrap_validation import M, P, SPACE, history, seed
from tests.test_contracts.test_timelapse_publication_retained import phase_fixture

delivery = import_module('core.schema.migrations.090_spoolman_delivery')
migration = import_module('core.schema.migrations.091_timelapse_frame_retirement')


@pytest.fixture(autouse=True)
def through_091(monkeypatch):
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'api_tokens')
    monkeypatch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'print_jobs',
                        bootstrap.RAW_REQUIRED_COLUMNS['print_jobs'] - {'archive_deleted_at'})
    later = {'core.schema.migrations.093_print_started_alert', 'core.schema.migrations.094_plug_energy_open', 'core.schema.migrations.095_ams_reported_units', 'core.schema.migrations.096_power_unsent', 'core.schema.migrations.097_store_orders', 'core.schema.migrations.098_power_attested', 'core.schema.migrations.099_timelapse_archive', 'core.schema.migrations.100_library_folders', 'core.schema.migrations.101_ams_drying', 'core.schema.migrations.102_timelapse_original', 'core.schema.migrations.103_printer_firmware', 'core.schema.migrations.104_timelapse_removal', 'core.schema.migrations.105_pctg', 'core.schema.migrations.106_printer_availability', 'core.schema.migrations.107_plug_energy_source', 'core.schema.migrations.108_system_alert_type', 'core.schema.migrations.109_printer_pause_log', 'core.schema.migrations.110_slot_reports', 'core.schema.migrations.111_traceability_fields', 'core.schema.migrations.112_filament_corrections', 'core.schema.migrations.113_plate_plans', 'core.schema.migrations.114_ams_evidence_v2', 'core.schema.migrations.115_drop_folders', 'core.schema.migrations.116_job_name_match', 'core.schema.migrations.117_restricted_print_names', 'core.schema.migrations.118_power_circuits', 'core.schema.migrations.119_printer_connection_issue', 'core.schema.migrations.120_plug_wake_failed', 'core.schema.migrations.121_file_print_record', 'core.schema.migrations.122_library_list_indexes', 'core.schema.migrations.123_archive_deleted'}
    monkeypatch.setattr(bootstrap, 'apply_python_migration',
                        lambda db, name: name not in later and apply_python_migration(db, name))
    monkeypatch.setattr(bootstrap, 'apply_dedicated_python_migration',
                        lambda target, name: name not in later and name != 'core.schema.migrations.092_timelapse_publication_recovery'
                        and apply_dedicated_python_migration(target, name))
    monkeypatch.setattr(bootstrap, 'RAW_REQUIRED_TABLES', bootstrap.RAW_REQUIRED_TABLES - {'timelapse_leftovers', 'plug_energy_open', 'store_order_lines', 'store_sync_state', 'power_operation_observations', 'timelapse_archive_copies', 'library_folders', 'library_folder_files', 'printer_firmware', 'timelapse_removal_confirmations', 'printer_availability', 'plug_energy_reading', 'printer_pause_log'})
    field_tables = {"power_circuits", "power_circuit_printers", "traceability_field_definitions", "traceability_field_values", "traceability_certificate_layouts", "filament_corrections", "plate_plans"}
    monkeypatch.setattr(bootstrap, "RAW_REQUIRED_TABLES", bootstrap.RAW_REQUIRED_TABLES - field_tables)
    for table in field_tables:
        monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, table)
    monkeypatch.setattr(bootstrap, 'RAW_REQUIRED_COLUMNS', dict(bootstrap.RAW_REQUIRED_COLUMNS))
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'timelapse_leftovers')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'plug_energy_open')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'store_order_lines')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'store_sync_state')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'power_operation_observations')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'timelapse_archive_copies')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'plug_energy_reading')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'printer_pause_log')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'printers')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'printer_availability')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'printer_firmware')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'timelapse_removal_confirmations')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'library_folders')
    monkeypatch.delitem(bootstrap.RAW_REQUIRED_COLUMNS, 'library_folder_files')
    monkeypatch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'power_target_operations',
                        bootstrap.RAW_REQUIRED_COLUMNS['power_target_operations'] - {'attested_by', 'attested_by_name', 'attested_at'})
    monkeypatch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'ams_telemetry',
                  frozenset('id printer_id ams_unit humidity temperature recorded_at humidity_percent'.split()))
    monkeypatch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'timelapse_publications',
                        bootstrap.RAW_REQUIRED_COLUMNS['timelapse_publications'] - {'abandoned_at', 'abandoned_reason'})


def bootstrap_089(engine, monkeypatch):
    with monkeypatch.context() as patch:
        regular = bootstrap.apply_python_migration
        dedicated = bootstrap.apply_dedicated_python_migration
        patch.setattr(bootstrap, 'apply_python_migration',
                      lambda db, name: name != delivery.__name__ and regular(db, name))
        patch.setattr(bootstrap, 'apply_dedicated_python_migration',
                      lambda target, name: name != migration.__name__ and dedicated(target, name))
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, delivery.TABLE, frozenset(delivery.LEGACY.outbox.c.keys()))
        patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, SPACE, bootstrap.RAW_REQUIRED_COLUMNS[SPACE] - {'retiring_reason'})
        applied = bootstrap.bootstrap_database(engine)['applied']
        assert applied[-2:] == ['python:089-print-attempt-evidence', 'orm-baseline:1']


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize('pending_purchase', [False, True])
def test_delivery_then_frame_upgrade_and_adoption(native_engine, monkeypatch, pending_purchase):
    engine = native_engine
    sqlite = engine.dialect.name == 'sqlite'
    purchase = test_spool_purchase_evidence.M.MIGRATION_ID
    guard_sql = "SELECT sql FROM sqlite_master WHERE name='filament_cost_events_insert_guard'"
    old = delivery.LEGACY.outbox
    with monkeypatch.context() as patch:
        if pending_purchase and sqlite:
            test_spool_purchase_evidence.prior024_standalone_fixture.__wrapped__(patch)
        bootstrap_089(engine, monkeypatch)
        if pending_purchase and not sqlite:
            # PostgreSQL requires 025's referenced table for 039's FK. Leave
            # the physical table and guard installed, with 025 unledgered.
            with engine.begin() as db:
                db.execute(MIGRATION_TABLE.delete().where(MIGRATION_TABLE.c.migration_id == purchase))
            test_spool_purchase_evidence.prior024_standalone_fixture.__wrapped__(patch)
        seed(engine)
        phase_fixture(engine, 'complete')
        with engine.begin() as db:
            delivery.LEGACY.validate(db)
            M.validate(db)
            db.execute(old.insert().values(id='prior', print_job_id=1, spool_id=2, spoolman_spool_id=3,
                                           grams_used=4.5, state='pending'))
            row = db.execute(old.select()).one()
            if sqlite:
                assert inspect(db).has_table('spool_purchase_evidence') == (not pending_purchase)
                guard = db.exec_driver_sql(guard_sql).scalar_one()
                assert 'spool_purchase_evidence' in guard
        upgraded = bootstrap.bootstrap_database(engine)
        assert upgraded['applied'] == [delivery.MIGRATION_ID, migration.MIGRATION_ID]
        with engine.connect() as db:
            assert db.execute(old.select()).one() == row
            assert db.exec_driver_sql('SELECT legacy FROM filament_delivery_outbox').scalar_one()
            assert db.exec_driver_sql('SELECT namespace_id, phase, retiring_reason FROM timelapse_frame_namespaces').one() == (
                'namespace', 'bound', None)
            if sqlite:
                assert db.exec_driver_sql(guard_sql).scalar_one() == guard
            assert (purchase in db.execute(MIGRATION_TABLE.select()).scalars()) == (not pending_purchase)

    if pending_purchase:
        upgraded = bootstrap.bootstrap_database(engine)
        assert upgraded['applied'] == [purchase]
    # Both successor shapes must also be recognized by the original migrations.
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE timelapse_frame_namespaces SET phase='retiring' WHERE namespace_id='namespace'")
        db.exec_driver_sql("INSERT INTO filament_delivery_outbox(id,spool_id,spoolman_spool_id,grams_used,state) "
                           "VALUES ('correction',2,3,-1,'pending')")
        deliveries = db.exec_driver_sql('SELECT * FROM filament_delivery_outbox ORDER BY id').all()
        frames = db.exec_driver_sql('SELECT * FROM timelapse_frame_namespaces').all()
        MIGRATION_TABLE.drop(db)
    adopted = bootstrap.bootstrap_database(engine)
    assert adopted['applied'][-3:] == [delivery.MIGRATION_ID, migration.MIGRATION_ID, 'orm-baseline:1']
    assert adopted['schema_fingerprint'] == upgraded['schema_fingerprint']
    assert bootstrap.bootstrap_database(engine)['applied'] == []
    with engine.connect() as db:
        assert db.exec_driver_sql('SELECT * FROM filament_delivery_outbox ORDER BY id').all() == deliveries
        assert db.exec_driver_sql('SELECT * FROM timelapse_frame_namespaces').all() == frames


def references(db):
    objects = db.exec_driver_sql("""
        SELECT type, name, tbl_name, sql FROM sqlite_master
        WHERE tbl_name = ? OR instr(sql, ?) OR instr(sql, 'odin_frame_namespaces_091')
        ORDER BY type, name
    """, (SPACE, SPACE)).all()
    keys = db.exec_driver_sql("""
        SELECT m.name, f.* FROM sqlite_master m JOIN pragma_foreign_key_list(m.name) f
        WHERE m.type = 'table' AND (m.name = ? OR f."table" = ? OR f."table" = 'odin_frame_namespaces_091')
        ORDER BY m.name, f.id, f.seq
    """, (SPACE, SPACE)).all()
    return objects, keys


def rebuild(monkeypatch, adopted):
    engine = create_engine('sqlite://')
    try:
        with monkeypatch.context() as patch:
            if not adopted:
                test_spool_purchase_evidence.prior024_standalone_fixture.__wrapped__(patch)

            dedicated = bootstrap.apply_dedicated_python_migration

            def through_090(target, module):
                return False if module == migration.__name__ else dedicated(target, module)

            patch.setattr(bootstrap, 'apply_dedicated_python_migration', through_090)
            patch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, SPACE, bootstrap.RAW_REQUIRED_COLUMNS[SPACE] - {'retiring_reason'})
            bootstrap.bootstrap_database(engine)
        with engine.begin() as db:
            assert inspect(db).has_table('spool_purchase_evidence') == adopted
            db.exec_driver_sql('CREATE VIEW namespace_view AS SELECT namespace_id FROM timelapse_frame_namespaces')
            db.exec_driver_sql(f'PRAGMA legacy_alter_table={int(adopted)}')
            before, keys = references(db)
        assert apply_dedicated_python_migration(engine, migration.__name__)
        with engine.connect() as db:
            assert db.exec_driver_sql('PRAGMA legacy_alter_table').scalar_one() == int(adopted)
            after, rebuilt_keys = references(db)
            assert keys == rebuilt_keys
            assert {row[0] for row in keys} == {
                SPACE, 'timelapse_frame_bindings', 'timelapse_publications', 'timelapse_retirement_members',
            }
            assert {row[0] for row in after} == {'table', 'index', 'trigger', 'view'}
            assert {row[:3] for row in before} <= {row[:3] for row in after}
            assert all('odin_frame_namespaces_091' not in str(row) for row in after)
            db.exec_driver_sql('SELECT * FROM namespace_view').all()
            return after, rebuilt_keys
    finally:
        engine.dispose()


def test_rebuild_preserves_references_with_and_without_purchase_evidence(monkeypatch):
    assert rebuild(monkeypatch, adopted=False) == rebuild(monkeypatch, adopted=True)


@pytest.fixture
def journal():
    engine = create_engine('sqlite://')
    try:
        history(engine, 'complete')
        yield engine
    finally:
        engine.dispose()


def test_failed_rename_restores_pragma_and_old_journal(journal):
    @event.listens_for(journal, 'before_cursor_execute')
    def fail_rename(conn, cursor, sql, params, context, many):
        if sql.startswith('ALTER TABLE odin_frame_namespaces_091'):
            raise RuntimeError('rename interrupted')

    with pytest.raises(RuntimeError, match='rename interrupted'):
        apply_dedicated_python_migration(journal, migration.__name__)
    with journal.begin() as db:
        assert db.exec_driver_sql('PRAGMA legacy_alter_table').scalar_one() == 0
        M.validate(db)


@pytest.mark.parametrize('expanded', [False, True])
def test_unledgered_journal_adopts_its_own_version(journal, expanded):
    with journal.begin() as db:
        if expanded:
            migration.apply(db)
            db.exec_driver_sql("UPDATE timelapse_frame_namespaces SET phase='retiring' WHERE namespace_id='namespace'")
        before = db.exec_driver_sql('SELECT * FROM timelapse_frame_namespaces ORDER BY namespace_id').all()
        assert before
        for module in (P, M):
            assert apply_python_migration(db, module.__name__)
            assert not apply_python_migration(db, module.__name__)
        assert db.exec_driver_sql('SELECT * FROM timelapse_frame_namespaces ORDER BY namespace_id').all() == before


@pytest.mark.parametrize('damage, error', [
    ('recorded_without_ddl', 'Publication columns differ'),
    ('column_only', 'Publication checks differ'),
    ('extra_column', 'Publication columns differ'),
    ('missing_guard', 'Membership trigger missing'),
])
def test_adoption_requires_exact_version(journal, damage, error):
    with journal.begin() as db:
        if damage == 'recorded_without_ddl':
            MIGRATION_TABLE.create(db)
            db.execute(MIGRATION_TABLE.insert().values(
                migration_id=migration.MIGRATION_ID, checksum='fixture', dialect='sqlite'))
        elif damage == 'column_only':
            db.exec_driver_sql('ALTER TABLE timelapse_frame_namespaces ADD COLUMN retiring_reason TEXT')
        else:
            migration.apply(db)
            if damage == 'extra_column':
                db.exec_driver_sql('ALTER TABLE timelapse_frame_namespaces ADD COLUMN drift TEXT')
            else:
                db.exec_driver_sql('DROP TRIGGER timelapse_frame_namespaces_membership_update')
        with pytest.raises(MigrationError, match=error):
            apply_python_migration(db, P.__name__)
            apply_python_migration(db, M.__name__)
