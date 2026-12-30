"""Released 2.14.0 sources stay isolated and upgrade additively to the live schema."""
import hashlib
import importlib
import json
from pathlib import Path
import shutil

import pytest
from sqlalchemy import create_engine
from core.schema import bootstrap_database, preserved029, preserved104, preserved119
from core.schema.preserved119.integrity import check_package, Preserved119Error
from ops.database_parity.post027_restore_native import RELEASED119_CHECKS

from .test_post027_release_gate import validated_release_ledgers
from .test_controlled_postgres import native_pg


def _fake_archive(tmp_path, monkeypatch, ids):
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup
    archive = tmp_path / 'old.dump'
    archive.write_bytes(b'x' * 128)
    monkeypatch.setattr(backup, '_run_pg_tool', lambda *a: '')
    monkeypatch.setattr(backup, '_toc_inventory', lambda *a: None)
    monkeypatch.setattr(stage, 'archive_ledger_ids', lambda *a: ids)
    return archive


def test_released_2140_exact_ledger_and_fifteen_migrations():
    from ops.database_parity.post027_restore_native import RELEASED119_MIGRATIONS

    bundle, manifest = check_package()
    releases = json.loads((Path(preserved119.__file__).parents[1] / 'released_post027_ledgers.json').read_text())['releases']
    through104 = preserved104.ledger_ids()
    through119 = preserved119.ledger_ids()
    assert through119 == preserved029.ledger_ids() | set(releases['2.14.0'])
    assert len(RELEASED119_MIGRATIONS) == 15
    assert releases['2.14.0'] == releases['2.13.0'] + list(RELEASED119_MIGRATIONS)
    assert through119 == through104 | set(RELEASED119_MIGRATIONS)
    assert manifest['source_commit'] == '7d21e061fa5cf60f9ec8ccfe924941424413cb2f'
    assert manifest['profile'] == 'restore-119'
    assert all(hashlib.sha256((bundle/name).read_bytes()).hexdigest() == digest for name, digest in manifest['sources'].items())


def test_through_119_routes_to_preserved119_and_through_104_still_to_preserved104(
        tmp_path, monkeypatch, validated_release_ledgers):
    from modules.system import pre026_restore_stage as stage

    through119 = preserved119.ledger_ids()
    archive = _fake_archive(tmp_path, monkeypatch, through119)
    assert stage.identify_contract(archive, 'unused', None, tmp_path) is stage.PRESERVED119
    monkeypatch.setattr(stage, 'archive_ledger_ids', lambda *a: preserved104.ledger_ids())
    assert stage.identify_contract(archive, 'unused', None, tmp_path) is stage.PRESERVED104


def test_train_builds_before_and_after_119_stay_refused_by_name(tmp_path, monkeypatch, validated_release_ledgers):
    from modules.system import pre026_restore_stage as stage
    from modules.system.backup_service import BackupValidationError
    from ops.database_parity.post027_restore_native import RELEASED119_MIGRATIONS

    base = preserved104.ledger_ids()
    for applied in range(1, len(RELEASED119_MIGRATIONS)):
        ids = base | set(RELEASED119_MIGRATIONS[:applied])
        archive = _fake_archive(tmp_path, monkeypatch, ids)
        with pytest.raises(BackupValidationError, match='intermediate post-027 build'):
            stage.identify_contract(archive, 'unused', None, tmp_path)

    from core.schema.bootstrap import POST027_MIGRATIONS
    through119 = preserved119.ledger_ids()
    tail = [mid for mid, _ in POST027_MIGRATIONS if mid not in through119]
    for applied in range(1, len(tail)):
        ids = through119 | set(tail[:applied])
        archive = _fake_archive(tmp_path, monkeypatch, ids)
        with pytest.raises(BackupValidationError, match='intermediate post-027 build'):
            stage.identify_contract(archive, 'unused', None, tmp_path)


_SQLITE_ARCHIVE_SETUP = '''
os.environ['DATABASE_URL'] = 'sqlite:///' + sys.argv[2]
sys.argv[1] = str(bundle)
'''


def test_isolated_released_boot_then_live_keeps_released119_data(tmp_path):
    path = tmp_path/'released.db'
    engine = create_engine('sqlite:///' + str(path))
    try:
        _check_upgrade(engine, _SQLITE_ARCHIVE_SETUP, path)
    finally:
        engine.dispose()


@pytest.mark.postgresql
def test_isolated_released119_postgres_upgrade(native_pg, tmp_path):
    credential = tmp_path/'credential'
    credential.write_text(native_pg.url.password)
    credential.chmod(0o600)
    setup = '''
os.environ.update(DATABASE_URL=sys.argv[2], DATABASE_PASSWORD_FILE=sys.argv[3])
sys.argv[1] = str(bundle)
'''
    _check_upgrade(native_pg, setup, native_pg.url._replace(password=None), credential)


def _check_upgrade(engine, setup, *args):
    from tests.test_contracts.preserved_restore_helpers import run_frozen
    from core.schema.bootstrap import POST027_MIGRATIONS
    from ops.database_parity.post027_restore_native import RELEASED119_ARCHIVE_SOURCE, verify_released119_data

    result = run_frozen(Path(preserved119.__file__).with_name('runner.py'),
                        setup + RELEASED119_ARCHIVE_SOURCE, *args)
    assert result.returncode == 0, result.stderr
    assert set(json.loads(result.stdout.splitlines()[-1])) == preserved119.ledger_ids()
    frozen = preserved119.ledger_ids()
    first = bootstrap_database(engine)
    assert first['applied'] == [mid for mid, _ in POST027_MIGRATIONS if mid not in frozen]
    second = bootstrap_database(engine)
    assert second['applied'] == [] and second['schema_fingerprint'] == first['schema_fingerprint']
    with engine.begin() as c:
        verify_released119_data(c)
        for name in RELEASED119_CHECKS:
            importlib.import_module('core.schema.migrations.' + name).validate(c)


@pytest.mark.parametrize('table,column,message', [
    ('printer_availability', 'weekly', 'Printer availability schema differs'),
    ('printer_pause_log', 'process', 'Printer pause log schema differs'),
    ('filament_slots', 'reported_type', 'filament_slots.reported_type column differs'),
    ('traceability_field_definitions', 'label', 'Traceability schema differs'),
    ('filament_corrections', 'note', 'Filament correction schema differs'),
    ('plate_plans', 'spacing_mm', 'Plate plan schema differs'),
    ('ams_report_trays', 'material', 'AMS columns or constraints differ'),
    ('api_tokens', 'drop_folder', 'Migration column is missing: api_tokens.drop_folder'),
    ('power_circuits', 'limit_watts', 'Power circuit schema differs'),
    ('printers', 'connection_issue', 'printers.connection_issue column differs'),
])
def test_released_archive_builder_rejects_schema_drift_before_emitting_ledger(tmp_path, table, column, message):
    from ops.database_parity.post027_restore_native import RELEASED119_ARCHIVE_SOURCE
    from tests.test_contracts.preserved_restore_helpers import run_frozen

    # Exercise the builder on SQLite with the release's validators. Damage the
    # schema after the last fixture insert, past bootstrap's own validation.
    setup = _SQLITE_ARCHIVE_SETUP + '''
from sqlalchemy import event, Engine
@event.listens_for(Engine, 'after_cursor_execute')
def damage_fixture(conn, cursor, statement, parameters, context, executemany):
    if statement.startswith('INSERT INTO power_circuit_printers('):
        cursor.execute(sys.argv[3])
'''
    damage = f'ALTER TABLE {table} RENAME COLUMN {column} TO lost'
    result = run_frozen(Path(preserved119.__file__).with_name('runner.py'),
                        setup + RELEASED119_ARCHIVE_SOURCE, tmp_path/'archive.db', damage)
    assert result.returncode != 0
    assert message in result.stderr
    assert 'python:119-printer-connection-issue' not in result.stdout


@pytest.mark.parametrize('changed', [
    'manifest.json', 'overlay/core/schema/bootstrap.py',
    'overlay/core/schema/migrations/119_printer_connection_issue.py',
])
def test_tamper_refused(tmp_path, changed):
    source = Path(preserved119.__file__).parent
    target = tmp_path/'preserved119'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path/'preserved104').symlink_to(source.parent/'preserved104', target_is_directory=True)
    with (target/changed).open('ab') as f:
        f.write(b'\n# altered\n')
    with pytest.raises(Preserved119Error, match='manifest differs|overlay integrity differs'):
        check_package(target)


def test_base_tamper_refused(tmp_path):
    source = Path(preserved119.__file__).parent
    target = tmp_path/'preserved119'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    base = tmp_path/'preserved104'
    shutil.copytree(source.parent/'preserved104', base, ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path/'preserved090').symlink_to(source.parent/'preserved090', target_is_directory=True)
    with (base/'manifest.json').open('ab') as f:
        f.write(b'\n')
    with pytest.raises(Preserved119Error, match='base integrity differs'):
        check_package(target)


def test_child_parent_protocol_matches():
    import ast
    tree = ast.parse(Path(preserved119.__file__).with_name('runner.py').read_text())
    eras = {node.value.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == 'era' for t in node.targets)
            and isinstance(node.value, ast.Constant)}
    assert eras == {119}
    assert preserved119._ACK.fullmatch(b'preserved119-validated:119\n')


def test_stale_119_work_and_confirmed_child_journal_are_cleaned(tmp_path, restore_temp_root):
    from .preserved_restore_helpers import assert_stale_restore_cleanup

    assert_stale_restore_cleanup("119", tmp_path / "backups", restore_temp_root)


def test_released119_restore_closure_imports_only_frozen_sources():
    from tests.test_contracts.preserved_restore_helpers import run_frozen, RESTORE_CLOSURE
    result = run_frozen(Path(preserved119.__file__).with_name('runner.py'), RESTORE_CLOSURE)
    assert result.returncode == 0, result.stderr
    assert 'closure-imported' in result.stdout


@pytest.mark.parametrize('error,expected', [
    (Preserved119Error('Preserved119 stage ledger differs: owned fixture'), 'ArchiveRefused'),
    (Preserved119Error('Preserved119 package hash differs'), 'RestoreEnvironmentError'),
    (preserved119.Preserved119Refused('Invalid', 'damaged archive', 'archive'), 'ArchiveRefused'),
    (preserved119.Preserved119Refused('Timeout', 'client timed out', 'retry'), 'PostgreSQLClientFailed'),
    (preserved119.Preserved119Refused('Unavailable', 'missing client'), 'RestoreEnvironmentError'),
])
def test_stage_errors_are_classified(tmp_path, monkeypatch, error, expected):
    from unittest.mock import MagicMock
    from core import database_config
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup, restore_artifacts
    archive = tmp_path / 'owned.dump'
    archive.write_bytes(b'owned fixture')
    monkeypatch.setattr(stage, 'identify_contract', lambda *a: stage.PRESERVED119)
    monkeypatch.setattr(backup, '_require_distinct_maintenance_secret', lambda *a: None)
    monkeypatch.setattr(backup, '_maintenance_urls', lambda *a: ('unused', 'unused'))
    engine = MagicMock()
    engine.execution_options.return_value = engine
    monkeypatch.setattr(database_config, 'create_database_engine', lambda *a, **k: engine)
    for name in ('sweep_stale', 'record', 'forget', 'drop_database'):
        monkeypatch.setattr(restore_artifacts, name, lambda *a, **k: None)
    def refuse(*a, **k):
        raise error
    monkeypatch.setattr(preserved119, 'restore_into_stage', refuse)
    with pytest.raises(getattr(backup, expected), match=str(error)):
        with stage.prepared_archive(archive, 'postgresql://localhost/target', 'postgresql://localhost/maintenance', None, None, tmp_path):
            pytest.fail('Invalid preserved stage must not be yielded')
