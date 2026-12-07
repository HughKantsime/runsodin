"""Independent additive term policy migration, upgrade and drift contracts."""
import importlib
import pytest
from sqlalchemy import create_engine, text
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
M = importlib.import_module('core.schema.migrations.053_term_retention')


def test_previous_head_upgrades_without_touching_rows(tmp_path, monkeypatch):
    from core.schema import bootstrap as boot
    original = boot.POST027_MIGRATIONS
    engine = create_engine('sqlite:///' + str(tmp_path / 'old.db'))
    with pytest.MonkeyPatch.context() as bootstrap_patch:
        bootstrap_patch.setattr(boot, 'POST027_MIGRATIONS', tuple(
            (migration_id, name) for migration_id, name in original if migration_id != M.MIGRATION_ID))
        # Only suppress new-table validation while constructing the old shape.
        bootstrap_patch.setattr(boot, 'RAW_REQUIRED_TABLES', boot.RAW_REQUIRED_TABLES - set(M.COLUMNS))
        bootstrap_patch.setattr(boot, 'RAW_REQUIRED_COLUMNS', {k:v for k,v in boot.RAW_REQUIRED_COLUMNS.items() if k not in M.COLUMNS})
        bootstrap_database(engine)
        with engine.begin() as c:
            c.execute(text("INSERT INTO groups(id,name) VALUES(91,'kept')"))
    assert bootstrap_database(engine)['applied'] == [M.MIGRATION_ID]
    assert bootstrap_database(engine)['applied'] == []
    with engine.connect() as c:
        assert c.execute(text('SELECT name FROM groups WHERE id=91')).scalar() == 'kept'
        M.validate(c)
    engine.dispose()


def test_wrong_existing_shape_refused_without_ledger(tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path / 'drift.db'))
    with engine.begin() as c:
        c.exec_driver_sql('CREATE TABLE education_term_policies(id INTEGER PRIMARY KEY)')
    with pytest.raises(MigrationError, match='column shape'):
        bootstrap_database(engine)
    with engine.connect() as c:
        assert not c.execute(text('SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id'), {'id': M.MIGRATION_ID}).first()
    engine.dispose()


def test_frozen046_isolated_boot_then_live_upgrade(tmp_path):
    import subprocess, sys
    from pathlib import Path
    from core.schema import preserved046
    runner = Path(preserved046.__file__).with_name('runner.py')
    code = '''
import runpy,sys
runpy.run_path(sys.argv[1],run_name='frozen046')['prepare_sources']()
from sqlalchemy import create_engine,text
from core.schema import bootstrap_database
engine=create_engine('sqlite:///'+sys.argv[2])
assert 'python:046-tray-identity' in bootstrap_database(engine)['applied']
assert bootstrap_database(engine)['applied']==[]
with engine.begin() as c:c.execute(text("INSERT INTO groups(id,name) VALUES(91,'frozen')"))
'''
    result = subprocess.run([sys.executable, '-I', '-c', code, str(runner), str(tmp_path/'frozen.db')],
                            capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stderr
    engine = create_engine('sqlite:///' + str(tmp_path/'frozen.db'))
    from core.schema.bootstrap import POST027_MIGRATIONS
    assert bootstrap_database(engine)['applied'] == [
        migration_id for migration_id, _ in POST027_MIGRATIONS
        if migration_id not in preserved046.ledger_ids()
    ]
    assert bootstrap_database(engine)['applied'] == []
    with engine.connect() as c:
        assert c.execute(text('SELECT name FROM groups WHERE id=91')).scalar() == 'frozen'
    engine.dispose()


@pytest.mark.parametrize('message', [
    'Preserved046 stage ledger differs: owned fixture',
    'Preserved046 package hash differs',
])
def test_restore_refuses_preserved046_before_stage_errors(tmp_path,monkeypatch,message):
    from unittest.mock import Mock
    from core.schema import preserved046
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup
    archive=tmp_path/'owned.dump';archive.write_bytes(b'owned fixture')
    monkeypatch.setattr(stage,'identify_contract',lambda *a:stage.PRESERVED046)
    child=Mock(side_effect=preserved046.Preserved046Error(message))
    monkeypatch.setattr(preserved046,'restore_into_stage',child)
    # Neither a ledger error nor a package error is reached: this era is refused first.
    with pytest.raises(backup.UnsupportedHistoricalArchive,match='This backup was made by ODIN'):
        with stage.prepared_archive(archive,'postgresql://localhost/target','postgresql://localhost/maintenance',None,None,tmp_path):
            pytest.fail('Unsupported historical archive must not be yielded')
    child.assert_not_called()


@pytest.mark.parametrize('changed', ['manifest.json', 'overlay/core/schema/migrations/046_tray_identity.py'])
def test_frozen046_tampering_is_refused(tmp_path, changed):
    from pathlib import Path
    import shutil
    from core.schema import preserved046
    from core.schema.preserved046.integrity import check_package, Preserved046Error
    source = Path(preserved046.__file__).parent
    target = tmp_path/'preserved046'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path/'preserved045').symlink_to(source.parent/'preserved045', target_is_directory=True)
    with (target/changed).open('ab') as handle: handle.write(b'\n# tampered\n')
    with pytest.raises(Preserved046Error, match='differs'): check_package(target)


@pytest.mark.parametrize('drift', ['foreign_key', 'primary_key'])
def test_constraint_drift_is_refused(tmp_path, drift):
    engine = create_engine('sqlite:///' + str(tmp_path / 'constraints.db'))
    bootstrap_database(engine)
    with engine.begin() as c:
        ddl = c.exec_driver_sql("SELECT sql FROM sqlite_master WHERE name='education_term_cleanup'").scalar()
        c.exec_driver_sql('DROP TABLE education_term_cleanup')
        if drift == 'foreign_key':
            ddl = ddl.replace('ON DELETE RESTRICT', 'ON DELETE CASCADE')
        else:
            ddl = ddl.replace('PRIMARY KEY(term_id,submission_id,kind)', 'PRIMARY KEY(submission_id,term_id,kind)')
        c.exec_driver_sql(ddl)
        with pytest.raises(MigrationError, match='constraints differ|primary key differs'):
            M.validate(c)
    engine.dispose()


def test_preserved046_orm_baseline_is_byte_exact():
    import json
    from pathlib import Path
    from core.schema import preserved046
    root = Path(preserved046.__file__).parent
    catalog = json.loads((root.parent/'orm_baselines.json').read_text())
    # 057, 058, 066 and 068 pin new model baselines. Every baseline released through 046
    # must still serialize to the frozen bytes without those additions.
    assert set(catalog) - set(json.loads((root/'overlay/core/schema/orm_baselines.json').read_text())) == {
        'slot_feed_policy_057_20261112', 'filament_catalogue_058_20261114', 'maintenance_task_targets_066',
        'maintenance_intervals_068', 'alert_send_claims_069', 'filament_record_072', 'spoolman_filament_id_073',
<<<<<<< ours
        'open_catalogue_074', 'custom_fields_075', 'spool_tags_076', 'label_designs_077', 'job_not_before_printer_bed_clear_078', 'slicer_arrival_079', 'serial_sequences_081', 'automation_hooks_082', 'label_subject_083', 'serial_packing_084', 'printer_reservations_085', 'plate_clear_gate_086'}
=======
        'open_catalogue_074', 'custom_fields_075', 'spool_tags_076', 'label_designs_077', 'job_not_before_printer_bed_clear_078', 'slicer_arrival_079', 'serial_sequences_081', 'automation_hooks_082', 'label_subject_083', 'serial_packing_084', 'printer_reservations_085', 'alert_external_handoffs_086'}
>>>>>>> theirs
    del catalog['slot_feed_policy_057_20261112']
    del catalog['filament_catalogue_058_20261114']
    del catalog['maintenance_task_targets_066']
    del catalog['maintenance_intervals_068']
    del catalog['alert_send_claims_069']
    del catalog['filament_record_072']
    del catalog['spoolman_filament_id_073']
    del catalog['open_catalogue_074']
    del catalog['custom_fields_075']
    del catalog['spool_tags_076']
    del catalog['label_designs_077']
    del catalog['job_not_before_printer_bed_clear_078']
    del catalog['slicer_arrival_079']
<<<<<<< ours
    del catalog['plate_clear_gate_086']
=======
    del catalog['alert_external_handoffs_086']
>>>>>>> theirs
    del catalog['printer_reservations_085']
    del catalog['serial_packing_084']
    del catalog['label_subject_083']
    del catalog['automation_hooks_082']
    del catalog['serial_sequences_081']
    assert (root/'overlay/core/schema/orm_baselines.json').read_bytes() == (json.dumps(catalog, indent=2) + '\n').encode()
