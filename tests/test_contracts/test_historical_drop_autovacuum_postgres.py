"""Exercise both FORCE-only cleanups through the live preserved029 supervisor.

Stop at the first schema dump, before any archive data is needed. Its deliberate
failure must reach the parent even if PostgreSQL refuses the child's forced DROP.
A successful *parent* cleanup alone would hide the regression.
"""
import os
import re
import sys
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from core.schema import pre026_restore_contract as contracts, preserved029
from modules.system import postgres_backup_service as backup, pre026_restore_stage as stage, restore_artifacts
from tests.test_contracts.test_drop_database_autovacuum_postgres import _docker, maintenance_url  # noqa: F401
from tests.test_contracts.test_preserved029_bundle import _ledger_sql, isolated, runner_code


# The frozen child has a closed environment. Like pg_dump, take the database
# from --dbname and use libpq's inherited authentication.
_DUMP = """
from pathlib import Path
import sys, time
import psycopg

with psycopg.connect(sys.argv[sys.argv.index('--dbname') + 1], autocommit=True) as db:
    db.execute("CREATE TABLE vacuum_probe AS SELECT g, md5(g::text) FROM generate_series(1,300000) g")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        # An ordinary login cannot read another session's type or table, only its
        # database. Nothing but autovacuum can be in this one besides ourselves.
        if db.execute('''
            SELECT 1 FROM pg_stat_activity
            WHERE datname = current_database() AND pid <> pg_backend_pid()
        ''').fetchone():
            Path(__file__).with_name('vacuum').write_text(db.info.dbname)
            break
        time.sleep(0.1)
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


def _child_force_refused(container, name):
    # Match the error and statement from the same backend on the *stage*.
    # The live parent's later DROP uses the postgres database instead.
    output = _docker('logs', container)
    prefix = r'(\d+ odin_validate_[0-9a-f]{20} 42501 )'
    statement = f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'
    return bool(re.search(r'^' + prefix + r'ERROR: +permission denied to terminate process[^\n]*\n'
                          r'(?:\1(?:DETAIL|HINT):[^\n]*\n)*\1STATEMENT: +' + re.escape(statement) + r'$',
                          output.stderr, re.MULTILINE))


@pytest.mark.postgresql
@pytest.mark.parametrize('era', [25, 26, 27])
def test_historical_cleanup_preserves_dump_failure_under_autovacuum(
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
        with engine.connect() as conn:
            conn.exec_driver_sql(f'CREATE DATABASE "{target}"')
            inventory = text('SELECT datname, oid FROM pg_database ORDER BY datname')
            before = conn.execute(inventory).all()
            with pytest.raises(backup.BackupValidationError) as error:
                with stage.prepared_archive(archive, str(base.set(database=target)), str(base),
                                            str(app), str(maintenance), tmp_path):
                    pytest.fail('The schema dump was deliberately stopped')
            assert conn.execute(inventory).all() == before
            assert not restore_artifacts.journal_entries(tmp_path)
            marker = tmp_path / 'vacuum'
            assert marker.exists(), f'No vacuum observed during schema dump: {error.value}'
            child = marker.read_text()
            assert child != target and _child_force_refused(container, child)
            assert isinstance(error.value, backup.PostgreSQLClientFailed), str(error.value)
            assert error.value.retryable and 'pg_dump' in str(error.value)
    finally:
        engine.dispose()
