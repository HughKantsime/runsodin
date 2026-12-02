"""Released 2.9.0 sources stay isolated and upgrade additively to the live schema."""
import hashlib
import importlib
import json
from pathlib import Path
import shutil

import pytest
from sqlalchemy import create_engine
from core.schema import bootstrap_database, preserved029, preserved065, preserved066
from core.schema.preserved066.integrity import check_package, Preserved066Error


def test_released_290_exact_ledger_and_routing(tmp_path, monkeypatch):
    from core.schema import bootstrap
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup

    bundle, manifest = check_package()
    releases = json.loads((Path(preserved066.__file__).parents[1] / 'released_post027_ledgers.json').read_text())['releases']
    through065 = preserved065.ledger_ids()
    through066 = preserved066.ledger_ids()
    assert through066 == preserved029.ledger_ids() | set(releases['2.9.0'])
    assert through066 == through065 | {'python:066-maintenance-task-targets'}
    assert manifest['source_commit'] == '9b5961533f1ee538a28a54f32a93ffbdf2ef9c60'
    assert all(hashlib.sha256((bundle/name).read_bytes()).hexdigest() == digest for name, digest in manifest['sources'].items())

    archive = tmp_path / 'old.dump'
    archive.write_bytes(b'x' * 128)
    monkeypatch.setattr(backup, '_run_pg_tool', lambda *a: '')
    monkeypatch.setattr(backup, '_toc_inventory', lambda *a: None)
    monkeypatch.setattr(stage, 'archive_ledger_ids', lambda *a: through066)
    if bootstrap.POST027_MIGRATIONS[-1][0] == 'python:066-maintenance-task-targets':
        assert stage.identify_contract(archive, 'unused', None, tmp_path) is None
        monkeypatch.setattr(bootstrap, 'POST027_MIGRATIONS', bootstrap.POST027_MIGRATIONS +
                            (('python:099-future-synthetic', 'core.schema.migrations.099_future'),))
    assert stage.identify_contract(archive, 'unused', None, tmp_path) is stage.PRESERVED066
    monkeypatch.setattr(stage, 'archive_ledger_ids', lambda *a: through065)
    assert stage.identify_contract(archive, 'unused', None, tmp_path) is stage.PRESERVED065


_SQLITE_ARCHIVE_SETUP = '''
os.environ['DATABASE_URL'] = 'sqlite:///' + sys.argv[2]
sys.argv[1] = str(bundle)
'''


def test_isolated_released_boot_then_live_keeps_maintenance_targets(tmp_path):
    from tests.test_contracts.preserved_restore_helpers import run_frozen
    from core.schema.bootstrap import POST027_MIGRATIONS
    from ops.database_parity.post027_restore_native import RELEASED066_ARCHIVE_SOURCE, verify_released066_data

    path = tmp_path/'released.db'
    result = run_frozen(Path(preserved066.__file__).with_name('runner.py'),
                        _SQLITE_ARCHIVE_SETUP + RELEASED066_ARCHIVE_SOURCE, path)
    assert result.returncode == 0, result.stderr
    assert set(json.loads(result.stdout.splitlines()[-1])) == preserved066.ledger_ids()
    engine = create_engine('sqlite:///' + str(path))
    try:
        frozen = preserved066.ledger_ids()
        first = bootstrap_database(engine)
        assert first['applied'] == [mid for mid, _ in POST027_MIGRATIONS if mid not in frozen]
        second = bootstrap_database(engine)
        assert second['applied'] == [] and second['schema_fingerprint'] == first['schema_fingerprint']
        with engine.connect() as c:
            verify_released066_data(c)
            importlib.import_module('core.schema.migrations.066_maintenance_task_targets').validate(c)
    finally:
        engine.dispose()


@pytest.mark.parametrize('column', ['applies_to', 'applies_to_values'])
def test_released_archive_builder_rejects_schema_drift_before_emitting_ledger(tmp_path, column):
    from ops.database_parity.post027_restore_native import RELEASED066_ARCHIVE_SOURCE
    from tests.test_contracts.preserved_restore_helpers import run_frozen

    # Exercise the builder on SQLite with the release's validators. Damage the
    # schema after the last fixture insert, past bootstrap's own validation.
    setup = _SQLITE_ARCHIVE_SETUP + '''
from sqlalchemy import event, Engine
@event.listens_for(Engine, 'after_cursor_execute')
def damage_fixture(conn, cursor, statement, parameters, context, executemany):
    if statement.startswith('INSERT INTO maintenance_tasks(id,name,applies_to,applies_to_values)'):
        cursor.execute(sys.argv[3])
'''
    damage = f'ALTER TABLE maintenance_tasks RENAME COLUMN {column} TO lost'
    result = run_frozen(Path(preserved066.__file__).with_name('runner.py'),
                        setup + RELEASED066_ARCHIVE_SOURCE, tmp_path/'archive.db', damage)
    assert result.returncode != 0
    assert f'Maintenance task column {column} differs' in result.stderr
    assert 'python:066-maintenance-task-targets' not in result.stdout


@pytest.mark.parametrize('changed', [
    'manifest.json', 'overlay/core/schema/bootstrap.py',
    'overlay/core/schema/migrations/066_maintenance_task_targets.py',
])
def test_tamper_refused(tmp_path, changed):
    source = Path(preserved066.__file__).parent
    target = tmp_path/'preserved066'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path/'preserved065').symlink_to(source.parent/'preserved065', target_is_directory=True)
    with (target/changed).open('ab') as f:
        f.write(b'\n# altered\n')
    with pytest.raises(Preserved066Error, match='manifest differs|overlay integrity differs'):
        check_package(target)


def test_child_parent_protocol_matches():
    import ast
    tree = ast.parse(Path(preserved066.__file__).with_name('runner.py').read_text())
    eras = {node.value.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == 'era' for t in node.targets)
            and isinstance(node.value, ast.Constant)}
    assert eras == {66}
    assert preserved066._ACK.fullmatch(b'preserved066-validated:66\n')


def test_stale_066_work_and_confirmed_child_journal_are_cleaned(tmp_path, monkeypatch):
    import os
    import time
    from modules.system import restore_artifacts as artifacts
    monkeypatch.setattr(artifacts.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(artifacts, "_POSIX_TEMP_DIRS", (tmp_path,))
    journal = artifacts.journal_dir(tmp_path)
    child = journal/('.odin-preserved066-'+'a'*20)
    child.mkdir(mode=0o700)
    confirmed = 'odin_validate_'+'b'*20
    intended = 'odin_validate_'+'c'*20
    (child/confirmed).write_text('')
    (child/(intended+'.intent')).write_text('')
    work = tmp_path/('.odin-preserved066-'+'d'*20)
    work.mkdir()
    unrelated = tmp_path/'keep-me'
    unrelated.mkdir()
    old = time.time()-7*3600
    for path in (child/confirmed, child/(intended+'.intent'), child, work, unrelated):
        os.utime(path, (old, old))
    asked = []
    result = artifacts.sweep_stale(tmp_path, 'unused', None, drop=lambda names: asked.extend(names) or names)
    assert asked == [confirmed] and result['databases'] == [confirmed]
    assert not child.exists() and not work.exists() and unrelated.exists()


def test_released066_restore_closure_imports_only_frozen_sources():
    from tests.test_contracts.preserved_restore_helpers import run_frozen, RESTORE_CLOSURE
    result = run_frozen(Path(preserved066.__file__).with_name('runner.py'), RESTORE_CLOSURE)
    assert result.returncode == 0, result.stderr
    assert 'closure-imported' in result.stdout


@pytest.mark.parametrize('message,archive_refusal', [
    ('Preserved066 stage ledger differs: owned fixture', True),
    ('Preserved066 package hash differs', False),
])
def test_parent_side_errors_are_classified(tmp_path, monkeypatch, message, archive_refusal):
    from unittest.mock import MagicMock
    from core import database_config
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup, restore_artifacts
    archive = tmp_path / 'owned.dump'
    archive.write_bytes(b'owned fixture')
    monkeypatch.setattr(stage, 'identify_contract', lambda *a: stage.PRESERVED066)
    monkeypatch.setattr(backup, '_require_distinct_maintenance_secret', lambda *a: None)
    monkeypatch.setattr(backup, '_maintenance_urls', lambda *a: ('unused', 'unused'))
    engine = MagicMock()
    engine.execution_options.return_value = engine
    monkeypatch.setattr(database_config, 'create_database_engine', lambda *a, **k: engine)
    for name in ('sweep_stale', 'record', 'forget', 'drop_database'):
        monkeypatch.setattr(restore_artifacts, name, lambda *a, **k: None)
    def refuse(*a, **k):
        raise preserved066.Preserved066Error(message)
    monkeypatch.setattr(preserved066, 'restore_into_stage', refuse)
    expected = backup.ArchiveRefused if archive_refusal else backup.RestoreEnvironmentError
    with pytest.raises(expected, match=message):
        with stage.prepared_archive(archive, 'postgresql://localhost/target', 'postgresql://localhost/maintenance', None, None, tmp_path):
            pytest.fail('Invalid preserved stage must not be yielded')
