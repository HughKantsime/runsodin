from importlib import import_module

import pytest
from sqlalchemy.exc import IntegrityError

from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine


@pytest.mark.parametrize('native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)
def test_archive_original_upgrade(native_engine):
    old = import_module('core.schema.migrations.099_timelapse_archive')
    new = import_module('core.schema.migrations.102_timelapse_original')
    with native_engine.begin() as db:
        old.apply(db)
        db.execute(old.copies.insert().values(nonce='a', timelapse_id=1, digest='a'*64, byte_count=3,
                                              relative_name='name', phase='verified'))
        new.apply(db)
        new.apply(db)
        assert db.execute(new.copies.select()).one().original == 'present'
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(new.copies.update().values(original='missing'))
        db.execute(new.copies.update().values(original='removed'))
        new.after_restore(db)
        row = db.execute(new.copies.select()).one()
        assert row.original == 'removed' and row.phase == 'claimed'


def test_every_archive_migration_list_includes_original():
    """Enumerate migration lists, including preserved upgrade and restore inventories."""
    import ast
    from pathlib import Path
    from core.schema.bootstrap import POST027_MIGRATIONS

    root = Path(__file__).resolve().parents[2]
    paths = [root / 'backend/core/schema' / name for name in ('bootstrap.py', 'migrator.py')]
    paths.extend((root / 'tests').rglob('test_*.py'))
    old, new = 'python:099-timelapse-archive', 'python:102-timelapse-original'
    registrations = dict(POST027_MIGRATIONS)
    assert registrations[new] == 'core.schema.migrations.102_timelapse_original'
    found = set()
    for path in paths:
        source = path.read_text()
        if old not in source and registrations[old] not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, (ast.List, ast.Tuple, ast.Dict, ast.Set)):
                continue
            entries = node.keys if isinstance(node, ast.Dict) else node.elts
            entries = [item.elts[0] if isinstance(item, ast.Tuple) and item.elts else item for item in entries]
            values = [item.value for item in entries if isinstance(item, ast.Constant)]
            for previous, successor in ((old, new), (registrations[old], registrations[new])):
                if previous not in values or len(values) < 3:
                    continue
                found.add(path.name)
                assert successor in values, (path, node.lineno)
                if not isinstance(node, ast.Set):
                    assert values.index(previous) < values.index(successor), (path, node.lineno)
    assert {'bootstrap.py', 'migrator.py', 'test_live_restore_inventory.py',
            'test_preserved053_restore.py', 'test_preserved055_bundle.py',
            'test_preserved056_bundle.py', 'test_post027_migration_055.py',
            'test_hotfix_2047_migration_055.py', 'test_post027_migration_080.py',
            'test_post027_migration_091.py'} <= found
