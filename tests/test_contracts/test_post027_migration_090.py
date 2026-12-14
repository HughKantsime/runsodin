"""Frame namespace rebuild and versioned adoption of the publication journal."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, event, inspect

from core.schema import bootstrap
from core.schema.migrator import (
    MIGRATION_TABLE, MigrationError, apply_dedicated_python_migration, apply_python_migration,
)
from tests.test_contracts import test_spool_purchase_evidence
from tests.test_contracts.test_timelapse_bootstrap_validation import M, P, SPACE, history

migration = import_module('core.schema.migrations.090_timelapse_frame_retirement')


def references(db):
    objects = db.exec_driver_sql("""
        SELECT type, name, tbl_name, sql FROM sqlite_master
        WHERE tbl_name = ? OR instr(sql, ?) OR instr(sql, 'odin_frame_namespaces_090')
        ORDER BY type, name
    """, (SPACE, SPACE)).all()
    keys = db.exec_driver_sql("""
        SELECT m.name, f.* FROM sqlite_master m JOIN pragma_foreign_key_list(m.name) f
        WHERE m.type = 'table' AND (m.name = ? OR f."table" = ? OR f."table" = 'odin_frame_namespaces_090')
        ORDER BY m.name, f.id, f.seq
    """, (SPACE, SPACE)).all()
    return objects, keys


def rebuild(monkeypatch, adopted):
    engine = create_engine('sqlite://')
    try:
        with monkeypatch.context() as patch:
            if not adopted:
                test_spool_purchase_evidence.prior024_standalone_fixture.__wrapped__(patch)

            def through_089(target, module):
                return False if module == migration.__name__ else apply_dedicated_python_migration(target, module)

            patch.setattr(bootstrap, 'apply_dedicated_python_migration', through_089)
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
            assert all('odin_frame_namespaces_090' not in str(row) for row in after)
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
        if sql.startswith('ALTER TABLE odin_frame_namespaces_090'):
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
