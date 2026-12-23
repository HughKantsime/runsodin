"""Released 2.13.0 sources stay isolated and upgrade additively to the live schema."""
import hashlib
import importlib
import json
from pathlib import Path
import shutil

import pytest
from sqlalchemy import create_engine
from core.schema import bootstrap_database, preserved029, preserved090, preserved104
from core.schema.preserved104.integrity import check_package, Preserved104Error
from ops.database_parity.post027_restore_native import RELEASED104_CHECKS

from .test_post027_release_gate import validated_release_ledgers


def _fake_archive(tmp_path, monkeypatch, ids):
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup
    archive = tmp_path / 'old.dump'
    archive.write_bytes(b'x' * 128)
    monkeypatch.setattr(backup, '_run_pg_tool', lambda *a: '')
    monkeypatch.setattr(backup, '_toc_inventory', lambda *a: None)
    monkeypatch.setattr(stage, 'archive_ledger_ids', lambda *a: ids)
    return archive


def _future_registry(monkeypatch):
    """Before a later migration ships, a through-104 ledger is the current one."""
    from core.schema import bootstrap
    if bootstrap.POST027_MIGRATIONS[-1][0] == 'python:104-timelapse-removal':
        monkeypatch.setattr(bootstrap, 'POST027_MIGRATIONS', bootstrap.POST027_MIGRATIONS +
                            (('python:999-future-synthetic', 'core.schema.migrations.999_future'),))


def test_released_2130_exact_ledger_and_fourteen_migrations():
    from ops.database_parity.post027_restore_native import RELEASED104_MIGRATIONS

    bundle, manifest = check_package()
    releases = json.loads((Path(preserved104.__file__).parents[1] / 'released_post027_ledgers.json').read_text())['releases']
    through090 = preserved090.ledger_ids()
    through104 = preserved104.ledger_ids()
    assert through104 == preserved029.ledger_ids() | set(releases['2.13.0'])
    assert len(RELEASED104_MIGRATIONS) == 14
    assert releases['2.13.0'] == releases['2.11.0'] + list(RELEASED104_MIGRATIONS)
    assert through104 == through090 | set(RELEASED104_MIGRATIONS)
    assert manifest['source_commit'] == 'f4e33a4b02633a4613cd3e3932da22b8c9f5b693'
    assert manifest['profile'] == 'restore-104'
    assert all(hashlib.sha256((bundle/name).read_bytes()).hexdigest() == digest for name, digest in manifest['sources'].items())


def test_through_104_routes_to_preserved104_and_through_090_still_to_preserved090(
        tmp_path, monkeypatch, validated_release_ledgers):
    from modules.system import pre026_restore_stage as stage

    through104 = preserved104.ledger_ids()
    archive = _fake_archive(tmp_path, monkeypatch, through104)
    from core.schema import bootstrap
    if bootstrap.POST027_MIGRATIONS[-1][0] == 'python:104-timelapse-removal':
        assert stage.identify_contract(archive, 'unused', None, tmp_path) is None
    _future_registry(monkeypatch)
    assert stage.identify_contract(archive, 'unused', None, tmp_path) is stage.PRESERVED104
    monkeypatch.setattr(stage, 'archive_ledger_ids', lambda *a: preserved090.ledger_ids())
    assert stage.identify_contract(archive, 'unused', None, tmp_path) is stage.PRESERVED090


def test_train_builds_before_and_after_104_stay_refused_by_name(tmp_path, monkeypatch, validated_release_ledgers):
    from modules.system import pre026_restore_stage as stage
    from modules.system.backup_service import BackupValidationError
    from ops.database_parity.post027_restore_native import RELEASED104_MIGRATIONS

    base = preserved090.ledger_ids()
    for applied in range(1, len(RELEASED104_MIGRATIONS)):
        ids = base | set(RELEASED104_MIGRATIONS[:applied])
        archive = _fake_archive(tmp_path, monkeypatch, ids)
        with pytest.raises(BackupValidationError, match='intermediate post-027 build'):
            stage.identify_contract(archive, 'unused', None, tmp_path)

    archive = _fake_archive(tmp_path, monkeypatch, preserved104.ledger_ids() | {'python:105-pctg'})
    with pytest.raises(BackupValidationError, match='intermediate post-027 build'):
        stage.identify_contract(archive, 'unused', None, tmp_path)


_SQLITE_ARCHIVE_SETUP = '''
os.environ['DATABASE_URL'] = 'sqlite:///' + sys.argv[2]
sys.argv[1] = str(bundle)
'''


def test_isolated_released_boot_then_live_keeps_released104_data(tmp_path):
    from tests.test_contracts.preserved_restore_helpers import run_frozen
    from core.schema.bootstrap import POST027_MIGRATIONS
    from ops.database_parity.post027_restore_native import RELEASED104_ARCHIVE_SOURCE, verify_released104_data

    path = tmp_path/'released.db'
    result = run_frozen(Path(preserved104.__file__).with_name('runner.py'),
                        _SQLITE_ARCHIVE_SETUP + RELEASED104_ARCHIVE_SOURCE, path)
    assert result.returncode == 0, result.stderr
    assert set(json.loads(result.stdout.splitlines()[-1])) == preserved104.ledger_ids()
    engine = create_engine('sqlite:///' + str(path))
    try:
        frozen = preserved104.ledger_ids()
        first = bootstrap_database(engine)
        assert first['applied'] == [mid for mid, _ in POST027_MIGRATIONS if mid not in frozen]
        second = bootstrap_database(engine)
        assert second['applied'] == [] and second['schema_fingerprint'] == first['schema_fingerprint']
        with engine.begin() as c:
            assert c.exec_driver_sql("SELECT phase FROM timelapse_archive_copies WHERE nonce='released099'").scalar_one() == 'verified'
            importlib.import_module('core.schema.migrations.102_timelapse_original').after_restore(c)
            verify_released104_data(c)
            for name in RELEASED104_CHECKS:
                importlib.import_module('core.schema.migrations.' + name).validate(c)
    finally:
        engine.dispose()


@pytest.mark.parametrize('table,column,message', [
    ('plug_energy_open', 'meter_epoch', 'Open plug energy table shape differs'),
    ('store_order_lines', 'title', 'Store order schema differs for store_order_lines'),
    ('timelapse_archive_copies', 'original_changed_at', 'Timelapse archive schema differs'),
    ('library_folders', 'excludes', 'Library folder schema differs for library_folders'),
    ('ams_telemetry', 'dry_status', 'AMS drying column shape differs: dry_status'),
    ('printer_firmware', 'new_version', 'Printer firmware schema differs'),
    ('timelapse_removal_confirmations', 'pending', 'Recording folder confirmation schema differs'),
])
def test_released_archive_builder_rejects_schema_drift_before_emitting_ledger(tmp_path, table, column, message):
    from ops.database_parity.post027_restore_native import RELEASED104_ARCHIVE_SOURCE
    from tests.test_contracts.preserved_restore_helpers import run_frozen

    # Exercise the builder on SQLite with the release's validators. Damage the
    # schema after the last fixture insert, past bootstrap's own validation.
    setup = _SQLITE_ARCHIVE_SETUP + '''
from sqlalchemy import event, Engine
@event.listens_for(Engine, 'after_cursor_execute')
def damage_fixture(conn, cursor, statement, parameters, context, executemany):
    if statement.startswith('INSERT INTO timelapse_removal_confirmations('):
        cursor.execute(sys.argv[3])
'''
    damage = f'ALTER TABLE {table} RENAME COLUMN {column} TO lost'
    result = run_frozen(Path(preserved104.__file__).with_name('runner.py'),
                        setup + RELEASED104_ARCHIVE_SOURCE, tmp_path/'archive.db', damage)
    assert result.returncode != 0
    assert message in result.stderr
    assert 'python:104-timelapse-removal' not in result.stdout


@pytest.mark.parametrize('changed', [
    'manifest.json', 'overlay/core/schema/bootstrap.py',
    'overlay/core/schema/migrations/104_timelapse_removal.py',
])
def test_tamper_refused(tmp_path, changed):
    source = Path(preserved104.__file__).parent
    target = tmp_path/'preserved104'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path/'preserved090').symlink_to(source.parent/'preserved090', target_is_directory=True)
    with (target/changed).open('ab') as f:
        f.write(b'\n# altered\n')
    with pytest.raises(Preserved104Error, match='manifest differs|overlay integrity differs'):
        check_package(target)


def test_base_tamper_refused(tmp_path):
    source = Path(preserved104.__file__).parent
    target = tmp_path/'preserved104'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    base = tmp_path/'preserved090'
    shutil.copytree(source.parent/'preserved090', base, ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path/'preserved086').symlink_to(source.parent/'preserved086', target_is_directory=True)
    with (base/'manifest.json').open('ab') as f:
        f.write(b'\n')
    with pytest.raises(Preserved104Error, match='base integrity differs'):
        check_package(target)


def test_child_parent_protocol_matches():
    import ast
    tree = ast.parse(Path(preserved104.__file__).with_name('runner.py').read_text())
    eras = {node.value.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == 'era' for t in node.targets)
            and isinstance(node.value, ast.Constant)}
    assert eras == {104}
    assert preserved104._ACK.fullmatch(b'preserved104-validated:104\n')


def test_stale_104_work_and_confirmed_child_journal_are_cleaned(tmp_path, restore_temp_root):
    from .preserved_restore_helpers import assert_stale_restore_cleanup

    assert_stale_restore_cleanup("104", tmp_path / "backups", restore_temp_root)


def test_released104_restore_closure_imports_only_frozen_sources():
    from tests.test_contracts.preserved_restore_helpers import run_frozen, RESTORE_CLOSURE
    result = run_frozen(Path(preserved104.__file__).with_name('runner.py'), RESTORE_CLOSURE)
    assert result.returncode == 0, result.stderr
    assert 'closure-imported' in result.stdout


@pytest.mark.parametrize('error,expected', [
    (Preserved104Error('Preserved104 stage ledger differs: owned fixture'), 'ArchiveRefused'),
    (Preserved104Error('Preserved104 package hash differs'), 'RestoreEnvironmentError'),
    (preserved104.Preserved104Refused('Invalid', 'damaged archive', 'archive'), 'ArchiveRefused'),
    (preserved104.Preserved104Refused('Timeout', 'client timed out', 'retry'), 'PostgreSQLClientFailed'),
    (preserved104.Preserved104Refused('Unavailable', 'missing client'), 'RestoreEnvironmentError'),
])
def test_stage_errors_are_classified(tmp_path, monkeypatch, error, expected):
    from unittest.mock import MagicMock
    from core import database_config
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup, restore_artifacts
    archive = tmp_path / 'owned.dump'
    archive.write_bytes(b'owned fixture')
    monkeypatch.setattr(stage, 'identify_contract', lambda *a: stage.PRESERVED104)
    monkeypatch.setattr(backup, '_require_distinct_maintenance_secret', lambda *a: None)
    monkeypatch.setattr(backup, '_maintenance_urls', lambda *a: ('unused', 'unused'))
    engine = MagicMock()
    engine.execution_options.return_value = engine
    monkeypatch.setattr(database_config, 'create_database_engine', lambda *a, **k: engine)
    for name in ('sweep_stale', 'record', 'forget', 'drop_database'):
        monkeypatch.setattr(restore_artifacts, name, lambda *a, **k: None)
    def refuse(*a, **k):
        raise error
    monkeypatch.setattr(preserved104, 'restore_into_stage', refuse)
    with pytest.raises(getattr(backup, expected), match=str(error)):
        with stage.prepared_archive(archive, 'postgresql://localhost/target', 'postgresql://localhost/maintenance', None, None, tmp_path):
            pytest.fail('Invalid preserved stage must not be yielded')
