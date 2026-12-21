"""Equivalence and failure boundaries on the owned 512 MB PostgreSQL server."""
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import DBAPIError

from core.schema import bootstrap, bootstrap_database
from tests.test_contracts import _bootstrap_postgres as pg
from tests.test_contracts._bootstrap_template import template
from tests.test_contracts.test_bootstrap_template import ready
from tests.test_contracts.test_education_classes_migration import pg_engine


pytestmark = pytest.mark.postgresql


def _reset(engine):
    with engine.begin() as db:
        db.exec_driver_sql('DROP SCHEMA public CASCADE')
        db.exec_driver_sql('CREATE SCHEMA public')
    with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as db:
        db.exec_driver_sql('CHECKPOINT')


def _pristine(engine):
    engine.dispose()
    with pg._admin(engine) as admin:
        admin.exec_driver_sql('DROP DATABASE IF EXISTS postgres')
        admin.exec_driver_sql('CREATE DATABASE postgres TEMPLATE template0 STRATEGY FILE_COPY')


def _oid(engine):
    with engine.connect() as db:
        return db.exec_driver_sql("SELECT oid FROM pg_database WHERE datname=current_database()").scalar_one()


@pytest.fixture(scope='module')
def warm(ready, pg_engine):
    # As in the SQLite wrapper tests, exercise both paths even in an all-real run.
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv('ODIN_TEST_BOOTSTRAP', raising=False)
        _reset(pg_engine)
        result = bootstrap_database(pg_engine)
        assert result['applied']
        return result


@pytest.fixture
def fresh(warm, pg_engine, monkeypatch):
    monkeypatch.delenv('ODIN_TEST_BOOTSTRAP', raising=False)
    _reset(pg_engine)
    return pg_engine


@pytest.fixture
def real(fresh, monkeypatch):
    spy = Mock(wraps=template.real)
    monkeypatch.setattr(template, 'real', spy)
    return spy


@pytest.mark.parametrize('pristine', [True, False])
def test_verify_fresh_database(fresh, real, monkeypatch, pristine, warm):
    if pristine:
        _pristine(fresh)
        first = bootstrap_database(fresh)
        real.assert_called_once_with(fresh, None)  # different public owner and grants
        first['applied'].clear()
        real.reset_mock()
        _pristine(fresh)
    monkeypatch.setenv('ODIN_TEST_BOOTSTRAP', 'verify')
    before = _oid(fresh)
    url = fresh.url
    fresh._odin_power_bootstrapped = False
    with fresh.connect() as db:
        start = db.exec_driver_sql('SELECT clock_timestamp()').scalar_one()
    assert bootstrap_database(fresh) == warm
    assert fresh._odin_power_bootstrapped and fresh.url is url
    assert _oid(fresh) != before
    real.assert_called_once()
    assert real.call_args.args[0] is not fresh
    with fresh.connect() as db:
        assert db.exec_driver_sql('SELECT min(applied_at) FROM odin_schema_migrations').scalar_one() >= start
        assert db.exec_driver_sql("SELECT count(*) FROM pg_database WHERE datname ~ '^odin_verify_'").scalar_one() == 0


@pytest.mark.parametrize('case', ['nonempty', 'session', 'marker', 'migration', 'root', 'real'])
def test_bypass_runs_real_on_original_database(fresh, real, request, monkeypatch, case):
    root = None
    before = _oid(fresh)
    if case == 'nonempty':
        with fresh.begin() as db:
            db.exec_driver_sql('CREATE TABLE retained(id integer)')
    elif case == 'session':
        other = create_engine(fresh.url)
        request.addfinalizer(other.dispose)
        other.connect().close()  # pooled, still connected on the server
    elif case == 'marker':
        request.node.add_marker('real_bootstrap')
    elif case == 'migration':
        migration = import_module('core.schema.migrations.065_mfa_last_totp_step')
        monkeypatch.setattr(migration, 'validate', Mock(wraps=migration.validate))
    elif case == 'root':
        root = Path(bootstrap.__file__).resolve().parents[2]
    elif case == 'real':
        monkeypatch.setenv('ODIN_TEST_BOOTSTRAP', 'real')
    assert bootstrap_database(fresh, backend_root=root)['applied']
    real.assert_called_once_with(fresh, root)
    assert _oid(fresh) == before
    if case == 'migration':
        assert migration.validate.called


@pytest.mark.parametrize('sql', [
    'CREATE SEQUENCE retained', "CREATE TYPE retained AS ENUM ('a')",
    'CREATE FUNCTION retained() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$',
    'CREATE OPERATOR public.=== (LEFTARG=int, RIGHTARG=int, FUNCTION=int4eq)',
    'CREATE EXTENSION hstore', 'CREATE SCHEMA retained',
    'ALTER DATABASE postgres SET statement_timeout = 10000',
    'ALTER DATABASE postgres CONNECTION LIMIT 10',
    'REVOKE CONNECT ON DATABASE postgres FROM PUBLIC',
])
def test_catalog_bypasses(fresh, real, sql):
    before = _oid(fresh)
    try:
        with fresh.begin() as db:
            db.exec_driver_sql(sql)
        real.return_value = {'real': True}
        assert bootstrap_database(fresh) is real.return_value
        real.assert_called_once_with(fresh, None)
        assert _oid(fresh) == before
    finally:
        _pristine(fresh)


@pytest.mark.parametrize('case', ['listener', 'connect', 'checkout', 'unowned'])
def test_engine_bypasses_before_copy(fresh, real, case, request):
    engine = fresh
    if case == 'checkout':
        request.addfinalizer(engine.connect().close)
    elif case == 'unowned':
        engine = create_engine(fresh.url)
        request.addfinalizer(engine.dispose)
    else:
        name = 'connect' if case == 'connect' else 'before_cursor_execute'
        def observe(*args):
            pass
        event.listen(engine, name, observe)
        request.addfinalizer(lambda: event.remove(engine, name, observe))
    real.return_value = {'real': True}
    assert bootstrap_database(engine) is real.return_value
    real.assert_called_once_with(engine, None)


def test_failed_template_rename_leaves_no_pending_database(fresh):
    before = _oid(fresh)
    fresh.dispose()
    with pg._admin(fresh) as admin:
        # A destination name collision must clean up the already-created copy.
        with pytest.raises(DBAPIError) as error:
            pg._publish(admin, 'postgres')
        assert error.value.orig.sqlstate == '42P04'
        assert not admin.exec_driver_sql("SELECT 1 FROM pg_database WHERE datname ~ '^odin_build_'").first()
    assert _oid(fresh) == before


def test_refused_drop_preserves_database(fresh, real, monkeypatch):
    before = _oid(fresh)
    replace = pg._replace
    other = create_engine(fresh.url)

    def raced(admin, name):
        # Connect after the eligibility query so PostgreSQL itself refuses DROP.
        with other.connect():
            return replace(admin, name)

    spy = Mock(side_effect=raced)
    monkeypatch.setattr(pg, '_replace', spy)
    try:
        assert bootstrap_database(fresh)['applied']
        spy.assert_called_once()
        real.assert_called_once_with(fresh, None)
        assert _oid(fresh) == before
    finally:
        other.dispose()


def test_create_failure_after_drop_propagates(fresh, real, monkeypatch):
    replace = pg._replace
    monkeypatch.setattr(pg, '_replace', lambda admin, name: replace(admin, 'missing_template'))
    try:
        with pytest.raises(DBAPIError, match='missing_template'):
            bootstrap_database(fresh)
        real.assert_not_called()
        with pg._admin(fresh) as admin:
            assert not admin.exec_driver_sql("SELECT 1 FROM pg_database WHERE datname='postgres'").first()
    finally:
        _pristine(fresh)


def test_result_copy_and_repeat_bootstrap(fresh, real, warm):
    first = bootstrap_database(fresh)
    first['applied'].clear()
    _reset(fresh)
    second = bootstrap.bootstrap_database(fresh)
    assert second is not first and second == warm and second['applied']
    real.assert_not_called()
    assert bootstrap_database(fresh)['applied'] == []
    real.assert_called_once_with(fresh, None)


def test_verify_identifies_difference_and_cleans_up(fresh, real, monkeypatch):
    monkeypatch.setenv('ODIN_TEST_BOOTSTRAP', 'verify')
    verify = pg._verify

    def different(admin, engine, reset, result, bootstrap):
        with engine.begin() as db:
            db.exec_driver_sql("INSERT INTO system_config(key,value) VALUES('verify_difference','1')")
        verify(admin, engine, reset, result, bootstrap)

    monkeypatch.setattr(pg, '_verify', different)
    with pytest.raises(AssertionError, match=r'system_config.*row \d+'):
        bootstrap_database(fresh)
    real.assert_called_once()
    with fresh.connect() as db:
        assert not db.exec_driver_sql("SELECT 1 FROM pg_database WHERE datname ~ '^odin_verify_'").first()


def test_sixty_copies_in_one_container(fresh, real, warm):
    previous = _oid(fresh)
    for _ in range(60):
        _reset(fresh)
        assert bootstrap_database(fresh) == warm
        current = _oid(fresh)
        assert current != previous
        previous = current
    real.assert_not_called()
