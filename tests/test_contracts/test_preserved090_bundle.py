"""Released 2.11.0 sources stay isolated and upgrade additively to the live schema."""
import hashlib
import importlib
import json
from pathlib import Path
import shutil

import pytest
from sqlalchemy import create_engine
from core.schema import bootstrap_database, preserved029, preserved086, preserved090
from core.schema.preserved090.integrity import check_package, Preserved090Error
from ops.database_parity.post027_restore_native import RELEASED090_CHECKS


def _fake_archive(tmp_path, monkeypatch, ids):
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup
    archive = tmp_path / 'old.dump'
    archive.write_bytes(b'x' * 128)
    monkeypatch.setattr(backup, '_run_pg_tool', lambda *a: '')
    monkeypatch.setattr(backup, '_toc_inventory', lambda *a: None)
    monkeypatch.setattr(stage, 'archive_ledger_ids', lambda *a: ids)
    return archive


def _future_registry(monkeypatch):
    """Before a later migration ships, a through-090 ledger is the current one."""
    from core.schema import bootstrap
    if bootstrap.POST027_MIGRATIONS[-1][0] == 'python:090-spoolman-delivery':
        monkeypatch.setattr(bootstrap, 'POST027_MIGRATIONS', bootstrap.POST027_MIGRATIONS +
                            (('python:999-future-synthetic', 'core.schema.migrations.999_future'),))


def test_released_2110_exact_ledger_and_four_migrations():
    from ops.database_parity.post027_restore_native import RELEASED090_MIGRATIONS

    bundle, manifest = check_package()
    releases = json.loads((Path(preserved090.__file__).parents[1] / 'released_post027_ledgers.json').read_text())['releases']
    through086 = preserved086.ledger_ids()
    through090 = preserved090.ledger_ids()
    assert through090 == preserved029.ledger_ids() | set(releases['2.11.0'])
    assert len(RELEASED090_MIGRATIONS) == 4
    assert releases['2.11.0'] == releases['2.10.0'] + list(RELEASED090_MIGRATIONS)
    assert through090 == through086 | set(RELEASED090_MIGRATIONS)
    assert manifest['source_commit'] == 'bf5c8dff42b0c3ec263a0f8cfae0cc42f0ad69b8'
    assert manifest['profile'] == 'restore-090'
    assert all(hashlib.sha256((bundle/name).read_bytes()).hexdigest() == digest for name, digest in manifest['sources'].items())


def test_through_090_routes_to_preserved090_and_through_086_still_to_preserved086(tmp_path, monkeypatch):
    from modules.system import pre026_restore_stage as stage

    through090 = preserved090.ledger_ids()
    archive = _fake_archive(tmp_path, monkeypatch, through090)
    from core.schema import bootstrap
    if bootstrap.POST027_MIGRATIONS[-1][0] == 'python:090-spoolman-delivery':
        assert stage.identify_contract(archive, 'unused', None, tmp_path) is None
    _future_registry(monkeypatch)
    assert stage.identify_contract(archive, 'unused', None, tmp_path) is stage.PRESERVED090
    monkeypatch.setattr(stage, 'archive_ledger_ids', lambda *a: preserved086.ledger_ids())
    assert stage.identify_contract(archive, 'unused', None, tmp_path) is stage.PRESERVED086


@pytest.mark.parametrize('applied', [1, 2, 3])
def test_train_builds_between_086_and_090_stay_refused_by_name(tmp_path, monkeypatch, applied):
    from modules.system import pre026_restore_stage as stage
    from modules.system.backup_service import BackupValidationError
    from ops.database_parity.post027_restore_native import RELEASED090_MIGRATIONS

    ids = frozenset(preserved086.ledger_ids() | set(RELEASED090_MIGRATIONS[:applied]))
    archive = _fake_archive(tmp_path, monkeypatch, ids)
    _future_registry(monkeypatch)
    with pytest.raises(BackupValidationError, match='intermediate post-027 build'):
        stage.identify_contract(archive, 'unused', None, tmp_path)


_SQLITE_ARCHIVE_SETUP = '''
os.environ['DATABASE_URL'] = 'sqlite:///' + sys.argv[2]
sys.argv[1] = str(bundle)
'''


def test_isolated_released_boot_then_live_keeps_handoffs_attempt_evidence_and_spoolman(tmp_path):
    from tests.test_contracts.preserved_restore_helpers import run_frozen
    from core.schema.bootstrap import POST027_MIGRATIONS
    from ops.database_parity.post027_restore_native import RELEASED090_ARCHIVE_SOURCE, verify_released090_data

    path = tmp_path/'released.db'
    result = run_frozen(Path(preserved090.__file__).with_name('runner.py'),
                        _SQLITE_ARCHIVE_SETUP + RELEASED090_ARCHIVE_SOURCE, path)
    assert result.returncode == 0, result.stderr
    assert set(json.loads(result.stdout.splitlines()[-1])) == preserved090.ledger_ids()
    engine = create_engine('sqlite:///' + str(path))
    try:
        frozen = preserved090.ledger_ids()
        first = bootstrap_database(engine)
        assert first['applied'] == [mid for mid, _ in POST027_MIGRATIONS if mid not in frozen]
        second = bootstrap_database(engine)
        assert second['applied'] == [] and second['schema_fingerprint'] == first['schema_fingerprint']
        with engine.connect() as c:
            verify_released090_data(c)
            for name in RELEASED090_CHECKS:
                importlib.import_module('core.schema.migrations.' + name).validate(c)
    finally:
        engine.dispose()


@pytest.mark.parametrize('table,column,message', [
    ('alert_external_handoffs', 'title', 'External handoff table shape differs'),
    ('print_attempt_evidence', 'payload', 'Print attempt evidence table differs'),
    ('filament_delivery_outbox', 'server_id', 'Migration column is missing: filament_delivery_outbox.server_id'),
])
def test_released_archive_builder_rejects_schema_drift_before_emitting_ledger(tmp_path, table, column, message):
    from ops.database_parity.post027_restore_native import RELEASED090_ARCHIVE_SOURCE
    from tests.test_contracts.preserved_restore_helpers import run_frozen

    # Exercise the builder on SQLite with the release's validators. Damage the
    # schema after the last fixture insert, past bootstrap's own validation.
    setup = _SQLITE_ARCHIVE_SETUP + '''
from sqlalchemy import event, Engine
@event.listens_for(Engine, 'after_cursor_execute')
def damage_fixture(conn, cursor, statement, parameters, context, executemany):
    if statement.startswith('INSERT INTO filament_delivery_outbox(id,spool_id,'):
        cursor.execute(sys.argv[3])
'''
    damage = f'ALTER TABLE {table} RENAME COLUMN {column} TO lost'
    result = run_frozen(Path(preserved090.__file__).with_name('runner.py'),
                        setup + RELEASED090_ARCHIVE_SOURCE, tmp_path/'archive.db', damage)
    assert result.returncode != 0
    assert message in result.stderr
    assert 'python:090-spoolman-delivery' not in result.stdout


@pytest.mark.parametrize('changed', [
    'manifest.json', 'overlay/core/schema/bootstrap.py',
    'overlay/core/schema/migrations/090_spoolman_delivery.py',
])
def test_tamper_refused(tmp_path, changed):
    source = Path(preserved090.__file__).parent
    target = tmp_path/'preserved090'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path/'preserved086').symlink_to(source.parent/'preserved086', target_is_directory=True)
    with (target/changed).open('ab') as f:
        f.write(b'\n# altered\n')
    with pytest.raises(Preserved090Error, match='manifest differs|overlay integrity differs'):
        check_package(target)


def test_base_tamper_refused(tmp_path):
    source = Path(preserved090.__file__).parent
    target = tmp_path/'preserved090'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    base = tmp_path/'preserved086'
    shutil.copytree(source.parent/'preserved086', base, ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path/'preserved066').symlink_to(source.parent/'preserved066', target_is_directory=True)
    with (base/'manifest.json').open('ab') as f:
        f.write(b'\n')
    with pytest.raises(Preserved090Error, match='base integrity differs'):
        check_package(target)


def test_child_parent_protocol_matches():
    import ast
    tree = ast.parse(Path(preserved090.__file__).with_name('runner.py').read_text())
    eras = {node.value.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == 'era' for t in node.targets)
            and isinstance(node.value, ast.Constant)}
    assert eras == {90}
    assert preserved090._ACK.fullmatch(b'preserved090-validated:90\n')


def test_stale_090_work_and_confirmed_child_journal_are_cleaned(tmp_path, restore_temp_root):
    from .preserved_restore_helpers import assert_stale_restore_cleanup

    assert_stale_restore_cleanup("090", tmp_path / "backups", restore_temp_root)


def test_released090_restore_closure_imports_only_frozen_sources():
    from tests.test_contracts.preserved_restore_helpers import run_frozen, RESTORE_CLOSURE
    result = run_frozen(Path(preserved090.__file__).with_name('runner.py'), RESTORE_CLOSURE)
    assert result.returncode == 0, result.stderr
    assert 'closure-imported' in result.stdout


@pytest.mark.parametrize('error,expected', [
    (Preserved090Error('Preserved090 stage ledger differs: owned fixture'), 'ArchiveRefused'),
    (Preserved090Error('Preserved090 package hash differs'), 'RestoreEnvironmentError'),
    (preserved090.Preserved090Refused('Invalid', 'damaged archive', 'archive'), 'ArchiveRefused'),
    (preserved090.Preserved090Refused('Timeout', 'client timed out', 'retry'), 'PostgreSQLClientFailed'),
    (preserved090.Preserved090Refused('Unavailable', 'missing client'), 'RestoreEnvironmentError'),
])
def test_stage_errors_are_classified(tmp_path, monkeypatch, error, expected):
    from unittest.mock import MagicMock
    from core import database_config
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup, restore_artifacts
    archive = tmp_path / 'owned.dump'
    archive.write_bytes(b'owned fixture')
    monkeypatch.setattr(stage, 'identify_contract', lambda *a: stage.PRESERVED090)
    monkeypatch.setattr(backup, '_require_distinct_maintenance_secret', lambda *a: None)
    monkeypatch.setattr(backup, '_maintenance_urls', lambda *a: ('unused', 'unused'))
    engine = MagicMock()
    engine.execution_options.return_value = engine
    monkeypatch.setattr(database_config, 'create_database_engine', lambda *a, **k: engine)
    for name in ('sweep_stale', 'record', 'forget', 'drop_database'):
        monkeypatch.setattr(restore_artifacts, name, lambda *a, **k: None)
    def refuse(*a, **k):
        raise error
    monkeypatch.setattr(preserved090, 'restore_into_stage', refuse)
    with pytest.raises(getattr(backup, expected), match=str(error)):
        with stage.prepared_archive(archive, 'postgresql://localhost/target', 'postgresql://localhost/maintenance', None, None, tmp_path):
            pytest.fail('Invalid preserved stage must not be yielded')
