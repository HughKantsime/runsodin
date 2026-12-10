"""Released 2.10.0 sources stay isolated and upgrade additively to the live schema."""
import hashlib
import importlib
import json
from pathlib import Path
import shutil

import pytest
from sqlalchemy import create_engine
from core.schema import bootstrap_database, preserved029, preserved066, preserved086
from core.schema.preserved086.integrity import check_package, Preserved086Error

_ERA_CHECKS = ('078_job_not_before_printer_bed_clear', '085_printer_reservations', '086_plate_clear_gate')


def _fake_archive(tmp_path, monkeypatch, ids):
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup
    archive = tmp_path / 'old.dump'
    archive.write_bytes(b'x' * 128)
    monkeypatch.setattr(backup, '_run_pg_tool', lambda *a: '')
    monkeypatch.setattr(backup, '_toc_inventory', lambda *a: None)
    monkeypatch.setattr(stage, 'archive_ledger_ids', lambda *a: ids)
    return archive


def _future_registry(monkeypatch):
    """Before a later migration ships, a through-086 ledger is the current one."""
    from core.schema import bootstrap
    if bootstrap.POST027_MIGRATIONS[-1][0] == 'python:086-plate-clear-gate':
        monkeypatch.setattr(bootstrap, 'POST027_MIGRATIONS', bootstrap.POST027_MIGRATIONS +
                            (('python:099-future-synthetic', 'core.schema.migrations.099_future'),))


def test_released_2100_exact_ledger_and_twenty_migrations():
    from ops.database_parity.post027_restore_native import RELEASED086_MIGRATIONS

    bundle, manifest = check_package()
    releases = json.loads((Path(preserved086.__file__).parents[1] / 'released_post027_ledgers.json').read_text())['releases']
    through066 = preserved066.ledger_ids()
    through086 = preserved086.ledger_ids()
    assert through086 == preserved029.ledger_ids() | set(releases['2.10.0'])
    assert len(RELEASED086_MIGRATIONS) == 20
    assert releases['2.10.0'] == releases['2.9.0'] + list(RELEASED086_MIGRATIONS)
    assert through086 == through066 | set(RELEASED086_MIGRATIONS)
    assert manifest['source_commit'] == '0a36ed934a0f0072fedf380558a114e9b49802f9'
    assert manifest['profile'] == 'restore-086'
    assert all(hashlib.sha256((bundle/name).read_bytes()).hexdigest() == digest for name, digest in manifest['sources'].items())


def test_through_086_routes_to_preserved086_and_through_066_still_to_preserved066(tmp_path, monkeypatch):
    from modules.system import pre026_restore_stage as stage

    through086 = preserved086.ledger_ids()
    archive = _fake_archive(tmp_path, monkeypatch, through086)
    from core.schema import bootstrap
    if bootstrap.POST027_MIGRATIONS[-1][0] == 'python:086-plate-clear-gate':
        assert stage.identify_contract(archive, 'unused', None, tmp_path) is None
    _future_registry(monkeypatch)
    assert stage.identify_contract(archive, 'unused', None, tmp_path) is stage.PRESERVED086
    monkeypatch.setattr(stage, 'archive_ledger_ids', lambda *a: preserved066.ledger_ids())
    assert stage.identify_contract(archive, 'unused', None, tmp_path) is stage.PRESERVED066


@pytest.mark.parametrize('applied', [1, 10, 19])
def test_train_builds_between_066_and_086_stay_refused_by_name(tmp_path, monkeypatch, applied):
    from modules.system import pre026_restore_stage as stage
    from modules.system.backup_service import BackupValidationError
    from ops.database_parity.post027_restore_native import RELEASED086_MIGRATIONS

    ids = frozenset(preserved066.ledger_ids() | set(RELEASED086_MIGRATIONS[:applied]))
    archive = _fake_archive(tmp_path, monkeypatch, ids)
    _future_registry(monkeypatch)
    with pytest.raises(BackupValidationError, match='intermediate post-027 build'):
        stage.identify_contract(archive, 'unused', None, tmp_path)


_SQLITE_ARCHIVE_SETUP = '''
os.environ['DATABASE_URL'] = 'sqlite:///' + sys.argv[2]
sys.argv[1] = str(bundle)
'''


def test_isolated_released_boot_then_live_keeps_plate_clear_and_reservations(tmp_path):
    from tests.test_contracts.preserved_restore_helpers import run_frozen
    from core.schema.bootstrap import POST027_MIGRATIONS
    from ops.database_parity.post027_restore_native import RELEASED086_ARCHIVE_SOURCE, verify_released086_data

    path = tmp_path/'released.db'
    result = run_frozen(Path(preserved086.__file__).with_name('runner.py'),
                        _SQLITE_ARCHIVE_SETUP + RELEASED086_ARCHIVE_SOURCE, path)
    assert result.returncode == 0, result.stderr
    assert set(json.loads(result.stdout.splitlines()[-1])) == preserved086.ledger_ids()
    engine = create_engine('sqlite:///' + str(path))
    try:
        frozen = preserved086.ledger_ids()
        first = bootstrap_database(engine)
        assert first['applied'] == [mid for mid, _ in POST027_MIGRATIONS if mid not in frozen]
        second = bootstrap_database(engine)
        assert second['applied'] == [] and second['schema_fingerprint'] == first['schema_fingerprint']
        with engine.connect() as c:
            verify_released086_data(c)
            for name in _ERA_CHECKS:
                importlib.import_module('core.schema.migrations.' + name).validate(c)
    finally:
        engine.dispose()


@pytest.mark.parametrize('table,column,message', [
    ('printers', 'wait_for_plate_clear', 'printers.wait_for_plate_clear column shape differs'),
    ('printers', 'bed_clear_minutes', 'printers.bed_clear_minutes column shape differs'),
    ('jobs', 'not_before', 'jobs.not_before column shape differs'),
    ('printer_reservations', 'note', 'Printer reservation columns differ'),
])
def test_released_archive_builder_rejects_schema_drift_before_emitting_ledger(tmp_path, table, column, message):
    from ops.database_parity.post027_restore_native import RELEASED086_ARCHIVE_SOURCE
    from tests.test_contracts.preserved_restore_helpers import run_frozen

    # Exercise the builder on SQLite with the release's validators. Damage the
    # schema after the last fixture insert, past bootstrap's own validation.
    setup = _SQLITE_ARCHIVE_SETUP + '''
from sqlalchemy import event, Engine
@event.listens_for(Engine, 'after_cursor_execute')
def damage_fixture(conn, cursor, statement, parameters, context, executemany):
    if statement.startswith('INSERT INTO printer_reservations('):
        cursor.execute(sys.argv[3])
'''
    damage = f'ALTER TABLE {table} RENAME COLUMN {column} TO lost'
    result = run_frozen(Path(preserved086.__file__).with_name('runner.py'),
                        setup + RELEASED086_ARCHIVE_SOURCE, tmp_path/'archive.db', damage)
    assert result.returncode != 0
    assert message in result.stderr
    assert 'python:086-plate-clear-gate' not in result.stdout


@pytest.mark.parametrize('changed', [
    'manifest.json', 'overlay/core/schema/bootstrap.py',
    'overlay/core/schema/migrations/086_plate_clear_gate.py',
])
def test_tamper_refused(tmp_path, changed):
    source = Path(preserved086.__file__).parent
    target = tmp_path/'preserved086'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path/'preserved066').symlink_to(source.parent/'preserved066', target_is_directory=True)
    with (target/changed).open('ab') as f:
        f.write(b'\n# altered\n')
    with pytest.raises(Preserved086Error, match='manifest differs|overlay integrity differs'):
        check_package(target)


def test_base_tamper_refused(tmp_path):
    source = Path(preserved086.__file__).parent
    target = tmp_path/'preserved086'
    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
    base = tmp_path/'preserved066'
    shutil.copytree(source.parent/'preserved066', base, ignore=shutil.ignore_patterns('__pycache__'))
    (tmp_path/'preserved065').symlink_to(source.parent/'preserved065', target_is_directory=True)
    with (base/'manifest.json').open('ab') as f:
        f.write(b'\n')
    with pytest.raises(Preserved086Error, match='base integrity differs'):
        check_package(target)


def test_child_parent_protocol_matches():
    import ast
    tree = ast.parse(Path(preserved086.__file__).with_name('runner.py').read_text())
    eras = {node.value.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == 'era' for t in node.targets)
            and isinstance(node.value, ast.Constant)}
    assert eras == {86}
    assert preserved086._ACK.fullmatch(b'preserved086-validated:86\n')


def test_stale_086_work_and_confirmed_child_journal_are_cleaned(tmp_path, monkeypatch):
    import os
    import time
    from modules.system import restore_artifacts as artifacts
    monkeypatch.setattr(artifacts.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(artifacts, "_POSIX_TEMP_DIRS", (tmp_path,))
    journal = artifacts.journal_dir(tmp_path)
    child = journal/('.odin-preserved086-'+'a'*20)
    child.mkdir(mode=0o700)
    confirmed = 'odin_validate_'+'b'*20
    intended = 'odin_validate_'+'c'*20
    (child/confirmed).write_text('')
    (child/(intended+'.intent')).write_text('')
    work = tmp_path/('.odin-preserved086-'+'d'*20)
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


def test_released086_restore_closure_imports_only_frozen_sources():
    from tests.test_contracts.preserved_restore_helpers import run_frozen, RESTORE_CLOSURE
    result = run_frozen(Path(preserved086.__file__).with_name('runner.py'), RESTORE_CLOSURE)
    assert result.returncode == 0, result.stderr
    assert 'closure-imported' in result.stdout


@pytest.mark.parametrize('message,archive_refusal', [
    ('Preserved086 stage ledger differs: owned fixture', True),
    ('Preserved086 package hash differs', False),
])
def test_parent_side_errors_are_classified(tmp_path, monkeypatch, message, archive_refusal):
    from unittest.mock import MagicMock
    from core import database_config
    from modules.system import pre026_restore_stage as stage, postgres_backup_service as backup, restore_artifacts
    archive = tmp_path / 'owned.dump'
    archive.write_bytes(b'owned fixture')
    monkeypatch.setattr(stage, 'identify_contract', lambda *a: stage.PRESERVED086)
    monkeypatch.setattr(backup, '_require_distinct_maintenance_secret', lambda *a: None)
    monkeypatch.setattr(backup, '_maintenance_urls', lambda *a: ('unused', 'unused'))
    engine = MagicMock()
    engine.execution_options.return_value = engine
    monkeypatch.setattr(database_config, 'create_database_engine', lambda *a, **k: engine)
    for name in ('sweep_stale', 'record', 'forget', 'drop_database'):
        monkeypatch.setattr(restore_artifacts, name, lambda *a, **k: None)
    def refuse(*a, **k):
        raise preserved086.Preserved086Error(message)
    monkeypatch.setattr(preserved086, 'restore_into_stage', refuse)
    expected = backup.ArchiveRefused if archive_refusal else backup.RestoreEnvironmentError
    with pytest.raises(expected, match=message):
        with stage.prepared_archive(archive, 'postgresql://localhost/target', 'postgresql://localhost/maintenance', None, None, tmp_path):
            pytest.fail('Invalid preserved stage must not be yielded')
