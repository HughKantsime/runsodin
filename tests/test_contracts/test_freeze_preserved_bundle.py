"""Freezing a release accepts its entire migration tail and refuses ledger drift."""
import pytest

from ops.database_parity import freeze_preserved_bundle as freeze


@pytest.fixture
def released(monkeypatch):
    base = ['sql:base', 'python:057-slot-feed-policy']
    tail = ['python:058-filament-catalogue', 'python:059-six-materials',
            'python:060-print-files-stored-path-index']
    monkeypatch.setattr(freeze, 'resolve_commit', lambda commit: commit)
    monkeypatch.setattr(freeze, 'verify_release', lambda *a: base[1:] + tail)
    monkeypatch.setattr(freeze, 'base_manifest', lambda era: {'ledger_ids': base, 'sources': {}})
    monkeypatch.setattr(freeze, 'selected_paths', lambda commit: [])
    monkeypatch.setattr(freeze, 'independent_ledger', lambda sources: base + tail)
    return base, tail


def test_freeze_accepts_all_three_released_migrations(released):
    base, tail = released
    manifest, overlay = freeze.build('owned', '2.3.0', 60, 57, migration=tail[-1])
    assert manifest['ledger_ids'] == sorted(base + tail)
    assert overlay == {}


@pytest.mark.parametrize('change', ['missing_base', 'missing_middle', 'extra'])
def test_freeze_refuses_independent_ledger_drift(released, monkeypatch, change):
    base, tail = released
    ledger = base + tail
    if change == 'missing_base': ledger.remove(base[0])
    elif change == 'missing_middle': ledger.remove(tail[1])
    else: ledger.append('python:061-unreleased')
    monkeypatch.setattr(freeze, 'independent_ledger', lambda sources: ledger)
    with pytest.raises(freeze.FreezeError, match='Released ledger'):
        freeze.build('owned', '2.3.0', 60, 57, migration=tail[-1])


def test_freeze_refuses_nonprefix_base(released, monkeypatch):
    base, tail = released
    monkeypatch.setattr(freeze, 'verify_release', lambda *a: [tail[0], base[1], *tail[1:]])
    with pytest.raises(freeze.FreezeError, match='registry does not extend'):
        freeze.build('owned', '2.3.0', 60, 57, migration=tail[-1])


def test_wrapper_preserves_larger_numbers_containing_the_base_era():
    source = 'file.read(1048576), 2104, era=1040, restore1040'
    assert freeze._wrapper(source, 119, 104) == source


@pytest.mark.parametrize('leftover', ['era=104', '(104)', 'Preserved104', 'restore104', ' 104 '])
def test_wrapper_refuses_base_era_left_after_substitution(leftover):
    with pytest.raises(freeze.FreezeError, match='Wrapper still names era 104'):
        freeze._check_wrapper(leftover, 104)


def test_generated_child_temp_is_private_only_in_future_eras(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    import subprocess
    from core.schema.preserved066 import integrity

    current = freeze.SCHEMA / 'preserved066'
    manifest = json.loads((current / 'manifest.json').read_bytes())
    frozen = freeze.control_files(manifest, 66, 65, migration='python:066-maintenance-task-targets')
    for name, raw in frozen.items():
        assert raw == (current / name).read_bytes()

    future_manifest = {**manifest, 'profile': 'restore-067', 'ledger_ids': [*manifest['ledger_ids'], 'python:067-future']}
    future = freeze.control_files(future_manifest, 67, 66, migration='python:067-future')
    monkeypatch.setattr(integrity, 'Preserved067Error', RuntimeError, raising=False)
    namespace = {'__package__': 'core.schema.preserved066', '__file__': str(tmp_path / '__init__.py')}
    exec(future['__init__.py'], namespace)
    work = tmp_path / 'work'
    journal = tmp_path / 'journal'
    work.mkdir()
    journal.mkdir()

    def launch(argv, *, env, **kwargs):
        temp = Path(env['TMPDIR'])
        assert temp.is_dir() and temp.is_relative_to(work)
        (temp / 'left-by-child').touch()
        raise RuntimeError('child stopped')

    monkeypatch.setattr(subprocess, 'Popen', launch)
    with pytest.raises(RuntimeError, match='child stopped'):
        namespace['_supervised']({}, namespace['monotonic']() + 30, journal=journal, work=work,
                                 keep=set(), drop=None, existing=set)
    assert not work.exists()


def test_twenty_migration_era_lists_every_addition_and_keeps_private_child_temp():
    import json

    current = freeze.SCHEMA / 'preserved086'
    manifest = json.loads((current / 'manifest.json').read_bytes())
    frozen = freeze.control_files(manifest, 86, 66, migration='python:086-plate-clear-gate')
    for name, raw in frozen.items():
        assert raw == (current / name).read_bytes()
    additions = sorted(set(manifest['ledger_ids']) - set(freeze.base_manifest(66)['ledger_ids']))
    assert len(additions) == 20 and additions[0] == 'python:067-printer-offline-alert'
    assert '{' + ', '.join(repr(item) for item in additions) + '}' in frozen['integrity.py'].decode()
    parent = frozen['__init__.py'].decode()
    assert "'TMPDIR':str(control_path.parent)}" in parent and "prefix='preserved086-parent-',dir=work)" in parent

    # The next era inherits the private child temp from 086 without re-applying it.
    future_manifest = {**manifest, 'profile': 'restore-087', 'ledger_ids': [*manifest['ledger_ids'], 'python:087-future']}
    future = freeze.control_files(future_manifest, 87, 86, migration='python:087-future')
    assert future['__init__.py'].decode().count("'TMPDIR':str(control_path.parent)}") == 1
    assert "ERA_MIGRATION}" in future['integrity.py'].decode()


def test_released090_controls_reproduce_four_migrations_on_the_086_base():
    manifest = freeze.base_manifest(90)
    frozen = freeze.control_files(manifest, 90, 86, migration='python:090-spoolman-delivery')
    for name, raw in frozen.items():
        assert raw == (freeze.SCHEMA / 'preserved090' / name).read_bytes()
    additions = sorted(set(manifest['ledger_ids']) - set(freeze.base_manifest(86)['ledger_ids']))
    assert len(additions) == 4 and additions[0] == 'python:087-alert-external-handoffs'
    assert '{' + ', '.join(repr(item) for item in additions) + '}' in frozen['integrity.py'].decode()


def test_released104_controls_reproduce_fourteen_migrations_on_the_090_base():
    manifest = freeze.base_manifest(104)
    frozen = freeze.control_files(manifest, 104, 90, migration='python:104-timelapse-removal')
    for name, raw in frozen.items():
        assert raw == (freeze.SCHEMA / 'preserved104' / name).read_bytes()
    additions = sorted(set(manifest['ledger_ids']) - set(freeze.base_manifest(90)['ledger_ids']))
    assert len(additions) == 14 and additions[0] == 'python:091-timelapse-frame-retirement'
    assert '{' + ', '.join(repr(item) for item in additions) + '}' in frozen['integrity.py'].decode()


def test_released119_controls_reproduce_fifteen_migrations_on_the_104_base():
    manifest = freeze.base_manifest(119)
    frozen = freeze.control_files(manifest, 119, 104, migration='python:119-printer-connection-issue')
    for name, raw in frozen.items():
        assert raw == (freeze.SCHEMA / 'preserved119' / name).read_bytes()
    additions = sorted(set(manifest['ledger_ids']) - set(freeze.base_manifest(104)['ledger_ids']))
    assert len(additions) == 15 and additions[0] == 'python:105-pctg'
    assert '{' + ', '.join(repr(item) for item in additions) + '}' in frozen['integrity.py'].decode()


@pytest.mark.parametrize('anchor', ["'PYTHONDONTWRITEBYTECODE':'1'}", "prefix='preserved066-parent-')"])
@pytest.mark.parametrize('copies', [0, 2])
def test_future_wrapper_requires_each_anchor_once(monkeypatch, anchor, copies):
    from pathlib import Path

    wrapper = freeze.SCHEMA / 'preserved066' / '__init__.py'
    read_text = Path.read_text

    def changed_base(path, *args, **kwargs):
        source = read_text(path, *args, **kwargs)
        if path == wrapper:
            return source.replace(anchor, anchor * copies)
        return source

    monkeypatch.setattr(Path, 'read_text', changed_base)
    manifest = freeze.base_manifest(66)
    with pytest.raises(freeze.FreezeError) as error:
        freeze.control_files(manifest, 67, 66, migration='python:067-future')
    assert anchor.replace('066', '067') in str(error.value)
