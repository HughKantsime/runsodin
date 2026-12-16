"""Exercise both FORCE-only cleanups through the live preserved029 supervisor.

Stop at the first schema dump, before any archive data is needed. Its deliberate
failure must reach the parent even if PostgreSQL refuses the child's forced DROP.
A successful *parent* cleanup alone would hide the regression.

PostgreSQL gives the same refusal for an autovacuum worker and for a superuser's
session. Autovacuum comes and goes by itself (test_drop_database_autovacuum_postgres
covers a real worker), so here a superuser's session holds the database until the
refusal is in the server log.
"""
from concurrent.futures import ThreadPoolExecutor
import importlib
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError

from core.schema import pre026_restore_contract as contracts, preserved029
from modules.system import postgres_backup_service as backup, pre026_restore_stage as stage, restore_artifacts
from modules.system.historical029 import runner
from tests.test_contracts.test_drop_database_autovacuum_postgres import _docker, maintenance_url  # noqa: F401
from tests.test_contracts.test_preserved029_bundle import _ledger_sql, isolated, runner_code


@pytest.fixture(scope='module', autouse=True)
def unpacked_old_sources():
    """The process keeps one unpacked copy of each old release. Unpack them before a
    test moves the temporary folder into its own, which pytest deletes after it."""
    for path in sorted(Path(preserved029.__file__).parents[1].glob('preserved*/integrity.py')):
        importlib.import_module('core.schema.' + path.parent.name + '.integrity').check_package()


# The frozen child has a closed environment. Like pg_dump, take the database
# from --dbname and use libpq's inherited authentication.
_DUMP = """
from pathlib import Path
import sys, time
import psycopg

here = Path(__file__)
with psycopg.connect(sys.argv[sys.argv.index('--dbname') + 1], autocommit=True) as db:
    here.with_name('dumping.part').write_text(db.info.dbname)
here.with_name('dumping.part').rename(here.with_name('dumping'))
deadline = time.monotonic() + 60
while not here.with_name('held').exists() and time.monotonic() < deadline:
    time.sleep(0.05)
raise SystemExit(1)
"""


def _archive(tmp_path, monkeypatch, era):
    tables = list(contracts.INVENTORY['tables'] if era == 25 else contracts.INVENTORY026['tables'])
    if era == 27:
        tables.append('power_target_operations')
        ids = sorted(preserved029.ledger_ids())
    else:
        ledger = contracts.EXPECTED_POSTGRES_LEDGER if era == 25 else contracts.EXPECTED_POSTGRES_LEDGER026
        ids = [row[0] for row in ledger]
    toc = '\n'.join(f'{i}; 1259 1 TABLE public {name} owner' for i, name in enumerate(tables, 1))
    restore = f"import sys\nsys.stdout.write({toc!r} if '--list' in sys.argv else {_ledger_sql(ids)!r})"
    for name, script in (('pg_restore', restore), ('pg_dump', _DUMP)):
        tool = tmp_path / name
        tool.write_text(f'#!{sys.executable} -I\n{script}\n')
        tool.chmod(0o700)
    monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])
    archive = tmp_path / 'old.dump'
    archive.write_bytes(b'x' * 200)
    return archive


@pytest.mark.parametrize('era', [25, 26, 27])
def test_probe_reaches_expected_frozen_contract(tmp_path, monkeypatch, era):
    _archive(tmp_path, monkeypatch, era)
    app = tmp_path / 'app'
    app.write_text('unused-test-only')
    app.chmod(0o600)
    result = isolated(runner_code("""
r.prepare_sources()
from pathlib import Path
from core.schema.pre026_restore_contract import schema_version
from modules.system.pre026_restore_stage import identify_contract
contract = identify_contract(Path('old.dump'), 'postgresql://test@localhost/target', 'app', Path.cwd())
print(27 if contract is None else schema_version(contract))
"""), cwd=tmp_path, env={'PATH': os.environ['PATH'], 'ODIN_DATA_DIR': str(tmp_path),
                        'JWT_SECRET_KEY': 'unused-test-only'})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(era)


def _child_force_refused(log, name):
    # Match the error and statement from the same backend on the *stage*.
    # The live parent's later DROP uses the postgres database instead.
    prefix = re.compile(r'^(\d+ odin_validate_[0-9a-f]{20}) (\w+) (ERROR|STATEMENT): +(.+)')
    statement = f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'
    refused = set()
    for line in log.splitlines():
        match = prefix.match(line)
        if not match:
            continue
        backend, state, kind, detail = match.groups()
        if kind == 'STATEMENT' and backend in refused and detail == statement:
            return True
        refused.discard(backend)
        if kind == 'ERROR' and state == '42501' and 'permission denied to terminate process' in detail:
            refused.add(backend)
    return False


def test_refusal_matches_only_the_same_backend_despite_interleaved_logs():
    name = 'odin_validate_' + 'b' * 20
    stage_db = 'odin_validate_' + 'a' * 20
    log = (f'10 {stage_db} 42501 ERROR:  permission denied to terminate process\n'
           f'11 {stage_db} 00000 LOG:  unrelated\n'
           f'10 {stage_db} 42501 HINT:  another role\n')
    statement = f'{stage_db} 42501 STATEMENT:  DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'
    assert not _child_force_refused(log + '11 ' + statement, name)
    assert _child_force_refused(log + '10 ' + statement, name)


def test_live_entry_point_keeps_the_frozen_control_check(tmp_path):
    control = tmp_path / 'control'
    control.write_text('{"action":"other"}')
    control.chmod(0o600)
    child = subprocess.run([sys.executable, '-I', runner.__file__, str(control)], cwd=tmp_path,
                           capture_output=True, text=True, timeout=30)
    assert child.returncode == 78 and not child.stdout
    assert child.stderr == 'preserved029-refused:Preserved029Error:Preserved029 control shape differs\n'


_CHILD = 'odin_validate_' + 'c' * 20
_TARGET = 'odin_validate_' + 'd' * 20
_CREATE = f'CREATE DATABASE "{_CHILD}"'
_PLAIN = f'DROP DATABASE IF EXISTS "{_CHILD}"'
_FORCE = _PLAIN + ' WITH (FORCE)'


def _refuse(state):
    error = RuntimeError('private driver detail')
    error.sqlstate = state
    raise ProgrammingError(None, None, error)


@pytest.fixture
def statements(monkeypatch):
    # Use real SQLAlchemy dispatch, replacing only the final driver operation.
    engine = create_engine('sqlite:///:memory:')
    runner.install_cleanup(engine, dict(database=':memory:', target_url='postgresql://pg/' + _TARGET),
                           restore_artifacts.drop_database)
    seen = []
    failures = []

    @event.listens_for(engine, 'do_execute')
    def driver(cursor, statement, parameters, context):
        seen.append(statement)
        if statement.startswith('DROP') and failures:
            _refuse(failures.pop(0))
        return True

    monkeypatch.setattr(time, 'sleep', lambda seconds: None)
    try:
        with engine.connect() as connection:
            yield connection.exec_driver_sql, seen, failures
    finally:
        engine.dispose()


def test_successful_stage_survives_refusal_and_does_not_drop_twice(statements):
    execute, seen, failures = statements
    failures.extend(['42501', '55006', '42501'])
    execute(_CREATE)
    execute(_FORCE)
    with pytest.raises(ValueError):
        execute(_FORCE)
    assert seen == [_CREATE, _FORCE, _PLAIN, _FORCE, _PLAIN]


@pytest.mark.parametrize('name', ['customer', _TARGET, _CHILD, 'odin_validate_' + 'a' * 21])
def test_unowned_or_invalid_drop_never_reaches_postgres(statements, name):
    execute, seen, _ = statements
    with pytest.raises(ValueError):
        execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    assert not seen


@pytest.mark.parametrize('state,attempts,expected', [
    ('42501', 10, runner.HistoricalCleanupFailed), ('42601', 1, ProgrammingError),
])
def test_only_known_refusals_are_retried(statements, state, attempts, expected):
    execute, seen, failures = statements
    failures.extend([state] * 12)
    execute(_CREATE)
    with pytest.raises(expected) as error:
        execute(_FORCE)
    if expected is runner.HistoricalCleanupFailed:
        assert str(error.value) == 'ProgrammingError'
    assert seen == [_CREATE] + ([_FORCE, _PLAIN] * 5)[:attempts]


def test_exhausted_cleanup_does_not_replace_an_earlier_failure(statements):
    execute, seen, failures = statements
    failures.extend(['42501'] * 10)
    execute(_CREATE)
    with pytest.raises(backup.BackupValidationError, match='pg_dump'):
        try:
            raise backup.BackupValidationError('pg_dump')
        finally:
            execute(_FORCE)
    assert seen == [_CREATE] + [_FORCE, _PLAIN] * 5


def test_parent_reports_exhausted_cleanup_without_driver_details(tmp_path, monkeypatch, caplog, restore_temp_root):
    from unittest.mock import MagicMock
    from core import database_config

    engine = MagicMock()
    engine.execution_options.return_value = engine
    monkeypatch.setattr(database_config, 'create_database_engine', lambda *a, **kw: engine)
    monkeypatch.setattr(stage, 'identify_contract', lambda *a: stage.PRESERVED029)
    monkeypatch.setattr(backup, '_require_distinct_maintenance_secret', lambda *a: None)

    def refused(engine, name, **kwargs):
        kwargs['drop']({_CHILD, _TARGET})
        raise preserved029.Preserved029Refused('HistoricalCleanupFailed', 'ProgrammingError')

    monkeypatch.setattr(stage, '_restore029_into_stage', refused)
    archive = tmp_path / 'archive'
    archive.touch()
    with pytest.raises(backup.PostgreSQLClientFailed) as error:
        with stage.prepared_archive(archive, 'postgresql://app@pg/' + _TARGET, 'postgresql://test@pg/postgres',
                                    None, None, tmp_path):
            pytest.fail('A failed validation must not yield the archive')
    assert str(error.value) == 'ODIN could not finish checking this old backup. Your data was not changed. Try again.'
    assert 'ProgrammingError' in caplog.text and 'postgresql://' not in caplog.text
    ddl = [call.args[0] for call in engine.connect.return_value.__enter__.return_value.exec_driver_sql.call_args_list]
    assert ddl[-1] == _FORCE and all(_TARGET not in sql for sql in ddl)
    assert not restore_artifacts.journal_entries(tmp_path)


@pytest.mark.postgresql
@pytest.mark.parametrize('persistent', [False, True])
def test_stage_cleanup_after_postgres_refusal(maintenance_url, tmp_path, restore_temp_root, persistent):
    url, container = maintenance_url
    engine = create_engine(url, isolation_level='AUTOCOMMIT')
    child = 'odin_validate_' + uuid.uuid4().hex[:20]
    target = 'odin_validate_' + uuid.uuid4().hex[:20]
    maintenance = tmp_path / 'maintenance'
    maintenance.write_text(engine.url.password)
    maintenance.chmod(0o600)
    base = preserved029.credentialless(engine.url)
    config = dict(database=base.database, target_url=str(base.set(database=target)))
    runner.install_cleanup(engine, config, restore_artifacts.drop_database)

    def change_owner(owner):
        result = _docker('exec', container, 'psql', '-U', 'postgres', '-v', 'ON_ERROR_STOP=1',
                         '-c', f'ALTER DATABASE "{child}" OWNER TO {owner}')
        assert result.returncode == 0, result.stderr

    admin = create_engine(url, isolation_level='AUTOCOMMIT')
    try:
        with admin.connect() as parent, engine.connect() as conn:
            parent.exec_driver_sql(f'CREATE DATABASE "{target}"')
            inventory = text('SELECT datname, oid FROM pg_database ORDER BY datname')
            before = parent.execute(inventory).all()
            conn.exec_driver_sql(f'CREATE DATABASE "{child}"')
            restore_artifacts.record(tmp_path, child)
            # Changing ownership gives a deterministic 42501 even on a quiet server.
            # Release it for the first plain DROP, or only after the helper gives up.
            plain = f'DROP DATABASE IF EXISTS "{child}"'
            attempts = []

            @event.listens_for(engine, 'do_execute')
            def before_driver(cursor, statement, parameters, context):
                attempts.append(statement)
                if not persistent and statement == plain:
                    change_owner('odin_maintenance')

            change_owner('postgres')
            force = plain + ' WITH (FORCE)'
            if persistent:
                try:
                    with pytest.raises(runner.HistoricalCleanupFailed, match='^ProgrammingError$'):
                        conn.exec_driver_sql(force)
                finally:
                    change_owner('odin_maintenance')
            else:
                conn.exec_driver_sql(force)
                assert parent.execute(inventory).all() == before
            assert attempts == [force, plain] * (5 if persistent else 1)
            swept = restore_artifacts.sweep_stale(tmp_path, str(base), str(maintenance), older_than=0)
            assert swept['databases'] == [child]
            assert parent.execute(inventory).all() == before
            assert not restore_artifacts.journal_entries(tmp_path)
    finally:
        engine.dispose()
        admin.dispose()


def _wait(condition, seconds=60):
    deadline = time.monotonic() + seconds
    while not (value := condition()):
        assert time.monotonic() < deadline, 'Timed out'
        time.sleep(0.05)
    return value


def _hold_until_refused(container, folder):
    """Keep a superuser in the stage's database from the dump until its DROP is refused."""
    def psql(database, sql):
        return _docker('exec', container, 'psql', '-U', 'postgres', '-d', database, '-tAc', sql)

    _wait((folder / 'dumping').exists)
    child = (folder / 'dumping').read_text()
    holder = threading.Thread(target=psql, args=(child, 'SELECT pg_sleep(60)'))
    holder.start()
    sessions = f"FROM pg_stat_activity WHERE datname='{child}' AND usename='postgres'"
    try:
        _wait(lambda: psql('postgres', 'SELECT count(*) ' + sessions).stdout.strip() == '1')
        (folder / 'held').touch()
        _wait(lambda: _child_force_refused(_docker('logs', container).stderr, child), 30)
    finally:
        psql('postgres', 'SELECT pg_terminate_backend(pid) ' + sessions)
        holder.join(30)
    return child


@pytest.mark.postgresql
@pytest.mark.parametrize('era', [25, 26, 27])
def test_historical_cleanup_preserves_dump_failure_after_a_refused_drop(
    maintenance_url, restore_temp_root, tmp_path, monkeypatch, era,
):
    url, container = maintenance_url
    archive = _archive(tmp_path, monkeypatch, era)
    app, maintenance = tmp_path / 'app', tmp_path / 'maintenance'
    for path, value in ((app, 'unused-test-only'), (maintenance, make_url(url).password)):
        path.write_text(value)
        path.chmod(0o600)
    base = preserved029.credentialless(make_url(url))
    target = 'odin_validate_' + uuid.uuid4().hex[:20]
    engine = create_engine(url, isolation_level='AUTOCOMMIT')
    try:
        with ThreadPoolExecutor(1) as pool, engine.connect() as conn:
            conn.exec_driver_sql(f'CREATE DATABASE "{target}"')
            inventory = text('SELECT datname, oid FROM pg_database ORDER BY datname')
            before = conn.execute(inventory).all()
            holding = pool.submit(_hold_until_refused, container, tmp_path)
            with pytest.raises(backup.BackupValidationError) as error:
                with stage.prepared_archive(archive, str(base.set(database=target)), str(base),
                                            str(app), str(maintenance), tmp_path):
                    pytest.fail('The schema dump was deliberately stopped')
            assert conn.execute(inventory).all() == before
            assert not restore_artifacts.journal_entries(tmp_path)
            assert holding.result(60) != target
            assert isinstance(error.value, backup.PostgreSQLClientFailed), str(error.value)
            assert error.value.retryable and 'pg_dump' in str(error.value)
    finally:
        engine.dispose()
