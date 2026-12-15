"""Attestation guards, restore and single-version startup gate."""
from importlib import import_module

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from core.power_target_operations import PowerStorageError, _lookup_replay, PowerFacts, _stage_transition
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError, apply_python_migration
from ops.database_parity.post027_restore_native import (
    historical_power_rows, restore_pre098_power_guard, stage_power_history, stage_power_operation,
)
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine


def _close(c, pid, fields=True):
    stamp = "clock_timestamp()" if c.dialect.name == 'postgresql' else "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
    now = c.scalar(text('SELECT ' + stamp))
    extra = ",attested_by=3,attested_by_name='admin',attested_at=:now" if fields else ''
    c.execute(text("""UPDATE power_target_operations SET state='complete',revision=revision+1,
        changed_at=:now, completed_at=:now, release_pending_at=coalesce(release_pending_at,:now),
        outcome=coalesce(outcome,'operator_attested'),cleanup_reason=NULL""" + extra +
        " WHERE printer_id=:pid"), dict(now=now, pid=pid))


def test_guard_and_upgrade(native_engine):
    engine = native_engine
    assert 'python:098-power-attested' in bootstrap_database(engine)['applied']
    migration = import_module('core.schema.migrations.098_power_attested')
    with engine.begin() as c:
        restore_pre098_power_guard(c)
        stage_power_history(c)
        owner = stage_power_operation(c, 7)
        _stage_transition(c, owner, 0, 'preparing', 'command_started')
        _stage_transition(c, owner, 1, 'command_started', 'release_pending', outcome='off_observed')
        _stage_transition(c, owner, 2, 'release_pending', 'cleanup_uncertain', reason='worker_uncertain')
        select = text('SELECT * FROM power_target_operations ORDER BY printer_id')
        before = c.execute(select).all()
        assert apply_python_migration(c, migration.__name__)
        assert [row[:-3] for row in c.execute(select)] == before
        with pytest.raises(IntegrityError), c.begin_nested():
            _close(c, 3)  # The database enforces command age on direct SQL too.
        historical_power_rows(c)
        _observe(c, 3)
        with pytest.raises(IntegrityError), c.begin_nested():
            _observe(c, 3)
        for pid in (1, 2, 5, 6):
            with pytest.raises(IntegrityError), c.begin_nested():
                _close(c, pid)
        for pid in (3, 4, 7):
            with pytest.raises(IntegrityError), c.begin_nested():
                _close(c, pid, fields=False)
            _close(c, pid)
            for field in ('attested_at','attested_by','attested_by_name'):
                with pytest.raises(IntegrityError), c.begin_nested():
                    c.execute(text(f'UPDATE power_target_operations SET {field}=NULL,revision=revision+1 WHERE printer_id=:p'), dict(p=pid))
        assert c.scalar(text("SELECT count(*) FROM power_operation_observations")) == 0
        last = c.execute(select).all()[-1]
        assert last.outcome == 'off_observed' and last.release_pending_at < last.attested_at
        migration.validate(c)
        _refuse_replay(c, 7)
    assert bootstrap_database(engine)['applied'] == []


def _observe(c, pid):
    c.execute(text("""INSERT INTO power_operation_observations
        (operation_nonce,host_boot_id,first_seen_boottime_ns)
        SELECT operation_nonce,:boot,1234567890123 FROM power_target_operations
        WHERE printer_id=:pid"""), dict(pid=pid, boot='a'*32))


def _refuse_replay(c, pid):
    row = c.execute(text('SELECT * FROM power_target_operations WHERE printer_id=:pid'), dict(pid=pid)).mappings().one()
    assert row['attested_by_name'] == 'admin' and row['attested_at'] == row['completed_at']
    with pytest.raises(PowerStorageError):
        _lookup_replay(c, PowerFacts(**{k: row[k] for k in PowerFacts.__dataclass_fields__}))


def test_097_backend_refuses_098(native_engine):
    # The 097 backend's existing bootstrap validates its own exact power schema at 027.
    bootstrap_database(native_engine)
    with native_engine.begin() as c, pytest.raises(MigrationError):
        import_module('core.schema.migrations.096_power_unsent').validate_legacy(c)


@pytest.mark.parametrize('version', [97, 98])
def test_sqlite_restore_before_and_after_attestation(tmp_path, version):
    from modules.system import backup_service as backup
    url = 'sqlite:///' + str(tmp_path / 'farm.db')
    engine = create_engine(url)
    bootstrap_database(engine)
    with engine.begin() as c:
        if version == 97:
            restore_pre098_power_guard(c)
        owner = stage_power_operation(c, 3)
        _stage_transition(c, owner, 0, 'preparing', 'command_started')
        if version == 98:
            pending = stage_power_operation(c, 4)
            _stage_transition(c, pending, 0, 'preparing', 'command_started')
            historical_power_rows(c)
            _close(c, 3)
            _observe(c, 4)
            observations = text("SELECT count(*) FROM power_operation_observations")
            assert c.scalar(observations) == 1
    engine.dispose()
    candidate, _ = backup.create_online_backup(url)
    backup.stage_restore(candidate, url)
    backup.apply_pending_restore(url, pid_file=None)
    bootstrap_database(engine)
    with engine.begin() as c:
        if version == 97:
            assert c.scalar(text("SELECT state FROM power_target_operations")) == 'command_started'
            historical_power_rows(c)
            _close(c, 3)
        else:
            assert c.scalar(observations) == 0
            _close(c, 4)
        _refuse_replay(c, 3)
    engine.dispose()
    assert backup.finalize_pending_restore(url, pid_file=None)['status'] == 'restored'
