"""The contract fixture shortcut must agree with the product's fresh bootstrap."""
import importlib
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import StaticPool

from core.schema import bootstrap, bootstrap_database, migrator
from tests.test_contracts._bootstrap_template import _constant_snapshot, template


@pytest.fixture(scope='module')
def ready(_build_bootstrap_template, tmp_path_factory):
    # Even an all-real run exercises the opt-in modes in these isolated tests.
    if template.path is None:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(template, 'path', None)
            template.build(tmp_path_factory.mktemp('wrapper-test'))
            yield
    else:
        yield


@pytest.fixture
def real(ready, monkeypatch):
    monkeypatch.delenv('ODIN_TEST_BOOTSTRAP', raising=False)
    spy = Mock(wraps=template.real)
    monkeypatch.setattr(template, 'real', spy)
    return spy


@pytest.fixture
def memory():
    engine = create_engine('sqlite://', poolclass=StaticPool)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.mark.parametrize('kind', ['file', 'memory'])
def test_verify_fresh_database(real, tmp_path, kind, monkeypatch):
    monkeypatch.setenv('ODIN_TEST_BOOTSTRAP', 'verify')
    if kind == 'file':
        engine = create_engine(f"sqlite:///{tmp_path / 'target.db'}")
    else:
        engine = create_engine('sqlite://', poolclass=StaticPool)

    @event.listens_for(engine, 'connect')
    def configure(raw, _):
        raw.execute('PRAGMA journal_mode=WAL')
        raw.execute('PRAGMA busy_timeout=1234')

    try:
        result = bootstrap_database(engine)
        assert result == template.result
        assert len(real.call_args_list) == 1
        assert real.call_args.args[0] is not engine  # independent verification database
        with engine.connect() as db:
            assert db.exec_driver_sql('PRAGMA foreign_keys').scalar_one() == 1
            assert db.exec_driver_sql('PRAGMA busy_timeout').scalar_one() == 1234
            assert db.exec_driver_sql('PRAGMA journal_mode').scalar_one() == ('wal' if kind == 'file' else 'memory')
            assert len(db.exec_driver_sql("SELECT odin_audit_sha256('test')").scalar_one()) == 64
    finally:
        engine.dispose()


@pytest.mark.parametrize('kind', ['file', 'memory'])
def test_copy_matches_same_kind_of_real_database(real, tmp_path, kind):
    def snapshot(label, initialize):
        engine = (create_engine(f"sqlite:///{tmp_path / label}") if kind == 'file'
                  else create_engine('sqlite://', poolclass=StaticPool))

        @event.listens_for(engine, 'connect')
        def configure(raw, _):
            raw.create_function('current_timestamp', 0, lambda: '2026-01-01 00:00:00')
            raw.execute('PRAGMA journal_mode=WAL')
            raw.execute('PRAGMA busy_timeout=1234')

        try:
            result = initialize(engine)
            with closing(engine.raw_connection()) as pooled:
                raw = pooled.driver_connection
                pragmas = [raw.execute(f'PRAGMA {name}').fetchone() for name in
                           ('user_version', 'foreign_keys', 'journal_mode', 'busy_timeout')]
                return result, list(raw.iterdump()), pragmas
        finally:
            engine.dispose()

    assert snapshot('copy.db', bootstrap_database) == snapshot('real.db', real)
    real.assert_called_once()


def test_result_is_a_deep_copy(real, memory):
    first = bootstrap_database(memory)
    first['applied'].clear()
    memory.dispose()
    second = bootstrap.bootstrap_database(memory)
    assert second['applied'] and second is not first
    real.assert_not_called()


@pytest.mark.parametrize('sql', [
    'CREATE TABLE retained(id INTEGER)', 'CREATE VIEW retained AS SELECT 1',
    'CREATE TEMP TABLE retained(id INTEGER)', 'PRAGMA user_version=3',
])
def test_nonempty_uses_real(real, memory, sql):
    with memory.begin() as db:
        db.exec_driver_sql(sql)
    bootstrap_database(memory)
    real.assert_called_once_with(memory, None)


def test_second_bootstrap_uses_real(real, memory):
    assert bootstrap_database(memory)['applied']
    assert bootstrap_database(memory)['applied'] == []
    # Reflection warnings during the real restart must not disable later copies.
    memory.dispose()
    assert bootstrap_database(memory) == template.result
    real.assert_called_once_with(memory, None)


def test_explicit_backend_root_uses_real(real, memory):
    root = Path(bootstrap.__file__).resolve().parents[2]
    bootstrap_database(memory, backend_root=root)
    real.assert_called_once_with(memory, root)


def test_postgresql_uses_real_before_checkout(real):
    engine = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'))
    real.side_effect = None
    real.return_value = {'dialect': 'postgresql'}
    assert bootstrap_database(engine) is real.return_value
    real.assert_called_once_with(engine, None)


@pytest.mark.parametrize('opt_out', ['marker', 'real'])
def test_explicit_opt_out(real, memory, request, monkeypatch, opt_out):
    if opt_out == 'marker':
        request.node.add_marker('real_bootstrap')
    else:
        monkeypatch.setenv('ODIN_TEST_BOOTSTRAP', 'real')
    assert bootstrap_database(memory)['applied']
    real.assert_called_once_with(memory, None)


@pytest.mark.parametrize(('module', 'attribute'), [
    (bootstrap, 'validate_schema'), (migrator, 'ensure_ledger'),
    (importlib.import_module('core.schema.migrations.065_mfa_last_totp_step'), 'validate'),
])
def test_patched_validator_executes_on_target(real, memory, monkeypatch, module, attribute):
    patched = Mock(wraps=getattr(module, attribute))
    monkeypatch.setattr(module, attribute, patched)
    assert bootstrap_database(memory)['applied']
    real.assert_called_once_with(memory, None)
    assert patched.called


def test_changed_model_input_uses_real(real, memory):
    from sqlalchemy import Column, Integer, Table
    table = Table('unregistered_test_table', bootstrap.Base.metadata, Column('id', Integer, primary_key=True))
    try:
        with pytest.raises(migrator.MigrationError, match='manifest is not pinned'):
            bootstrap_database(memory)
        real.assert_called_once_with(memory, None)
    finally:
        bootstrap.Base.metadata.remove(table)


def test_verify_reports_first_differing_row(real, memory, tmp_path, monkeypatch):
    # Corrupt a private copy. No test can change the session template.
    path = tmp_path / 'altered.sqlite'
    with closing(sqlite3.connect(template.path)) as source, closing(sqlite3.connect(path)) as target:
        source.backup(target)
        with target:
            target.execute('UPDATE job_id_high_water SET high_water=111')
    monkeypatch.setattr(template, 'path', path)
    monkeypatch.setenv('ODIN_TEST_BOOTSTRAP', 'verify')
    with pytest.raises(AssertionError, match=r'job_id_high_water.*row 0'):
        bootstrap_database(memory)
    real.assert_called_once()


def test_mutated_validation_inventory_uses_real(real, memory, monkeypatch):
    monkeypatch.setitem(bootstrap.RAW_REQUIRED_COLUMNS, 'jobs', frozenset({'missing_probe_column'}))
    with pytest.raises(RuntimeError, match='missing_probe_column'):
        bootstrap_database(memory)
    real.assert_called_once_with(memory, None)


def _assert_restored_uses_copy(real, memory):
    real.assert_called_once_with(memory, None)
    real.reset_mock()
    memory.dispose()  # The next checkout must be an empty database.
    assert bootstrap_database(memory) == template.result
    real.assert_not_called()


def test_restored_dictionary_order_uses_copy(real, memory):
    columns = bootstrap.RAW_REQUIRED_COLUMNS
    original = columns.copy()
    first, second = list(columns)[:2]
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.delitem(columns, first)
            patch.setitem(columns, second, frozenset())
            bootstrap_database(memory)
        assert columns == original and list(columns) != list(original)
        _assert_restored_uses_copy(real, memory)
    finally:
        columns.clear()
        columns.update(original)


def test_changed_dictionary_value_uses_real_until_restored(real, memory):
    columns = bootstrap.RAW_REQUIRED_COLUMNS
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(columns, 'timelapse_leftovers', columns['timelapse_leftovers'] - {'id'})
        bootstrap_database(memory)
    _assert_restored_uses_copy(real, memory)


def test_added_set_member_uses_real_until_restored(real, memory):
    nullable = importlib.import_module('core.schema.migrations.053_term_retention').NULLABLE
    nullable.add('extra_probe_column')
    try:
        bootstrap_database(memory)
    finally:
        nullable.remove('extra_probe_column')
    _assert_restored_uses_copy(real, memory)


def test_swapped_list_items_use_real_until_restored(real, memory):
    migration = importlib.import_module('core.schema.migrations.053_term_retention')
    keys = migration.KEYS['education_term_cleanup']
    keys[0], keys[1] = keys[1], keys[0]
    try:
        with pytest.raises(migrator.MigrationError, match='primary key differs'):
            bootstrap_database(memory)
    finally:
        keys[0], keys[1] = keys[1], keys[0]
    _assert_restored_uses_copy(real, memory)


def test_snapshot_keeps_unequal_members_that_print_alike():
    class Alike(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            return self is other

        def __repr__(self):
            return "'id'"

    one = {'id'}
    assert _constant_snapshot(one) != _constant_snapshot(one | {Alike('extra')})
    assert _constant_snapshot({'t': 'id'}) != _constant_snapshot({'t': 'id', Alike('u'): 'id'})


def test_snapshot_of_a_cycle_or_unhashable_type_falls_back_to_text():
    cycle = {'a': frozenset({'id'})}
    before = _constant_snapshot(cycle)
    cycle['self'] = cycle
    assert _constant_snapshot(cycle) == repr(cycle) != before

    class Meta(type):
        __hash__ = None

    class Columns(frozenset, metaclass=Meta):
        pass

    value = {'t': Columns({'id'})}
    assert _constant_snapshot(value) == repr(value)


def test_engine_listener_sees_migrations(real, memory):
    statements = []

    @event.listens_for(memory, 'before_cursor_execute')
    def observe(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith('CREATE TABLE'):
            statements.append(statement)

    bootstrap_database(memory)
    real.assert_called_once_with(memory, None)
    assert statements


def test_bypass_preserves_checked_out_static_pool_transaction(real, memory):
    with memory.connect() as owner:
        owner.exec_driver_sql('CREATE TABLE retained(value INTEGER)')
        owner.exec_driver_sql('INSERT INTO retained VALUES(7)')
        real.side_effect = lambda *_: owner.exec_driver_sql('SELECT value FROM retained').scalar_one()
        assert bootstrap_database(memory) == 7
        real.assert_called_once_with(memory, None)
        assert owner.connection.driver_connection.in_transaction


def test_singleton_thread_pool_transaction_matches_real(real, monkeypatch):
    def run(mode):
        monkeypatch.setenv('ODIN_TEST_BOOTSTRAP', mode)
        engine = create_engine('sqlite://')
        try:
            with engine.connect() as owner:
                owner.exec_driver_sql('BEGIN')
                owner.exec_driver_sql('CREATE TABLE retained(value INTEGER)')
                owner.exec_driver_sql('INSERT INTO retained VALUES(7)')

                outcome = bootstrap_database(engine)
                transactions = owner.in_transaction(), owner.connection.driver_connection.in_transaction
                rows = owner.exec_driver_sql('SELECT value FROM retained').all()
                return outcome, transactions, rows
        finally:
            engine.dispose()

    assert run('real') == run('')
    assert real.call_count == 2


@pytest.mark.parametrize('target', ['corrupt', 'readonly'])
def test_unusable_target_raises_real_error(real, tmp_path, monkeypatch, target):
    path = tmp_path / 'target.db'
    if target == 'corrupt':
        path.write_bytes(b'This file is not a SQLite database.')
        url = f'sqlite:///{path}'
    else:
        path.touch()
        url = f'sqlite:///{path.as_uri()}?mode=ro&uri=true'

    def error(mode):
        monkeypatch.setenv('ODIN_TEST_BOOTSTRAP', mode)
        engine = create_engine(url)
        try:
            with pytest.raises(DBAPIError) as caught:
                bootstrap_database(engine)
            return type(caught.value), caught.value.orig.sqlite_errorcode
        finally:
            engine.dispose()

    assert error('real') == error('')
    assert real.call_count == 2


def test_backup_failure_after_first_page_propagates(real, memory):
    with memory.connect() as db:
        assert db.exec_driver_sql('PRAGMA max_page_count=2').scalar_one() == 2
    with pytest.raises(sqlite3.DatabaseError) as caught:
        bootstrap_database(memory)
    assert caught.value.sqlite_errorcode == sqlite3.SQLITE_FULL
    real.assert_not_called()
