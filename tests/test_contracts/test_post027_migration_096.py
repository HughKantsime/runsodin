"""Unsent operation exits, retained history and the migration 096 backup boundary."""
from importlib import import_module
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError

from core.power_target_operations import _settle_rows, _stage_transition, settle
from ops.database_parity.post027_restore_native import restore_pre096_power_guard, stage_power_history, stage_power_operation
from core.schema import bootstrap_database
from core.schema.migrator import apply_python_migration
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_power_operation_stuck_states import _advance_database


migration = import_module('core.schema.migrations.096_power_unsent')
current_guard = import_module('core.schema.migrations.098_power_attested')


def _history(c):
    return c.execute(text('SELECT * FROM power_target_operations ORDER BY printer_id')).all()


def _check_restored(engine, before):
    with engine.begin() as c:
        current_guard.validate(c)
        after = _history(c)
        assert len(after) == 6
        for old, new in zip(before, after):
            if old.printer_id == 2:
                assert new.operation_nonce == old.operation_nonce
                assert new.state == 'complete' and new.outcome == 'not_sent'
                assert new.command_started_at is None and new.cleanup_reason is None
            else:
                assert new[:len(old)] == old
        assert c.scalar(text("SELECT count(*) FROM audit_logs WHERE action='power_operation_closed'")) == 1


def test_ledger_upgrade_keeps_every_row_and_refuses_sent_exit(native_engine):
    engine = native_engine
    assert migration.MIGRATION_ID in bootstrap_database(engine)['applied']
    with engine.begin() as c:
        restore_pre096_power_guard(c)
        stage_power_history(c)
        before = _history(c)
        assert apply_python_migration(c, migration.__name__)
        assert _history(c) == before
        with pytest.raises(IntegrityError, match='power operation transition differs'), c.begin_nested():
            c.execute(text("""UPDATE power_target_operations SET state='complete', revision=revision+1,
                completed_at=changed_at, release_pending_at=changed_at, cleanup_reason=NULL,
                outcome=NULL WHERE printer_id=2"""))
        for pid in (3, 4):
            # This shape satisfies the table CHECK. The transition guard itself
            # must prevent claiming that the previously started command was unsent.
            with pytest.raises(IntegrityError, match='power operation transition differs'), c.begin_nested():
                c.execute(text("""UPDATE power_target_operations SET state='complete', revision=revision+1,
                    completed_at=changed_at, release_pending_at=changed_at, cleanup_reason=NULL,
                    outcome='not_sent' WHERE printer_id=:pid"""), {'pid': pid})
        assert _history(c) == before
    assert bootstrap_database(engine)['applied'] == [current_guard.MIGRATION_ID]
    _check_restored(engine, before)
    assert bootstrap_database(engine)['applied'] == []
    _check_restored(engine, before)


def test_release_age_starts_when_reply_is_recorded(native_engine):
    engine = native_engine
    bootstrap_database(engine)
    with engine.begin() as c:
        owner = stage_power_operation(c, 1)
        _stage_transition(c, owner, 0, 'preparing', 'command_started')
    with _advance_database(engine, 60), engine.begin() as c:
        _stage_transition(c, owner, 1, 'command_started', 'release_pending', outcome='off_observed')
    with _advance_database(engine, 61):
        assert settle(engine) == 0
    with _advance_database(engine, 96):
        assert settle(engine) == 1
    with engine.connect() as c:
        row, = _history(c)
        assert row.state == 'complete' and row.outcome == 'off_observed'


def test_bootstrap_survives_busy_journal(tmp_path, monkeypatch, caplog):
    from core import filament_evidence_backfill
    path = tmp_path / 'busy.db'
    engine = create_engine('sqlite:///' + str(path), connect_args={'timeout': 0.05})
    bootstrap_database(engine)
    with engine.begin() as c:
        stage_power_operation(c, 1)
    writer = sqlite3.connect(path)
    backfill = filament_evidence_backfill.backfill

    def lock_after_schema(bound):
        backfill(bound)
        writer.execute('BEGIN IMMEDIATE')

    monkeypatch.setattr(filament_evidence_backfill, 'backfill', lock_after_schema)
    try:
        with _advance_database(engine, 36):
            assert bootstrap_database(engine)['applied'] == []
        assert writer.execute('SELECT state FROM power_target_operations').fetchone() == ('preparing',)
        assert caplog.text.count('Smart plug history could not be checked at startup.') == 1
    finally:
        writer.close()
    with _advance_database(engine, 36):
        assert settle(engine) == 1
    engine.dispose()


def test_supervised_backend_restart_closes_aged_preparing(native_engine, monkeypatch):
    from core import db
    from modules.printers import dispatch_background
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        stage_power_operation(c, 1)
    # A worker restart has a fresh engine and does not rerun the entrypoint.
    worker = native_engine.execution_options()
    monkeypatch.setattr(db, 'engine', worker)
    monkeypatch.setenv('SUPERVISOR_PROCESS_NAME', 'backend')
    monkeypatch.setenv('ODIN_DB_BOOTSTRAP_OWNER', '1')
    with _advance_database(worker, 36):
        dispatch_background.startup()
    with worker.connect() as c:
        row, = _history(c)
        assert (row.state, row.outcome, row.command_started_at) == ('complete', 'not_sent', None)
        assert c.scalar(text("SELECT count(*) FROM audit_logs WHERE action='power_operation_closed'")) == 1


@pytest.mark.parametrize('supervised', [True, False])
def test_startup_failure_is_logged_once_without_details(native_engine, monkeypatch, caplog, supervised):
    from core import audit, db
    from modules.printers import dispatch_background
    engine = native_engine
    bootstrap_database(engine)
    with engine.begin() as c:
        owner = stage_power_operation(c, 1)
        _stage_transition(c, owner, 0, 'preparing', 'cleanup_uncertain', reason='authority_drift')

    def fail(*args, **kwargs):
        raise RuntimeError('private audit details')

    monkeypatch.setattr(audit, 'log_audit', fail)
    # The supervised API has its own engine, separate from the entrypoint's.
    monkeypatch.setattr(db, 'engine', engine.execution_options() if supervised else engine)
    if supervised:
        monkeypatch.setenv('SUPERVISOR_PROCESS_NAME', 'backend')
        monkeypatch.setenv('ODIN_DB_BOOTSTRAP_OWNER', '1')
    else:
        monkeypatch.delenv('SUPERVISOR_PROCESS_NAME', raising=False)
    bootstrap_database(engine)
    message = 'Smart plug history could not be checked at startup.'
    assert caplog.text.count(message) == 1
    # Only the supervised worker starts separately from the entrypoint.
    starts = 2 if supervised else 1
    dispatch_background.startup()
    assert caplog.text.count(message) == starts
    # A standalone API start has no entrypoint bootstrap.
    monkeypatch.delenv('SUPERVISOR_PROCESS_NAME', raising=False)
    dispatch_background.startup()
    assert caplog.text.count(message) == starts + 1
    assert 'private audit details' not in caplog.text
    with engine.connect() as c:
        assert _history(c)[0].state == 'cleanup_uncertain'


def test_no_candidate_takes_no_writer_lock(native_engine):
    engine = native_engine
    bootstrap_database(engine)
    with engine.begin() as c:
        owner = stage_power_operation(c, 1)
        _stage_transition(c, owner, 0, 'preparing', 'command_started')
    statements = []

    @event.listens_for(engine, 'before_cursor_execute')
    def record(conn, cursor, sql, params, context, many):
        statements.append(sql.strip().upper())

    try:
        assert settle(engine) == 0
    finally:
        event.remove(engine, 'before_cursor_execute', record)
    assert not any(sql.startswith(('BEGIN IMMEDIATE', 'UPDATE ', 'LOCK TABLE')) for sql in statements)


def test_oldest_first_short_batches_and_indexed_plan(native_engine):
    engine = native_engine
    pg = engine.dialect.name == 'postgresql'
    bootstrap_database(engine)
    # Distinct entry times in reverse insertion order, through the normal INSERT guard.
    rows = []
    for pid in range(401, 0, -1):
        stamp = datetime(2020, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=pid)
        rows.append(dict(pid=pid, nonce=f'{pid:032x}', key=f'{pid:064x}',
                         stamp=stamp if pg else stamp.strftime('%Y-%m-%dT%H:%M:%S.000Z')))
    with engine.begin() as c:
        c.execute(text("""INSERT INTO power_target_operations
            (printer_id,operation_nonce,owner_nonce,target_key,config_key,destination_key,purpose,
             physical_job_id,observation_key,state,revision,created_at,changed_at)
            VALUES (:pid,:nonce,:nonce,:key,:key,:key,'observed_on',1,:key,'preparing',0,:stamp,:stamp)"""), rows)
    assert settle(engine) == 200
    with engine.connect() as c:
        assert [r.printer_id for r in _history(c) if r.state == 'complete'] == list(range(1, 201))

    batches = []

    @event.listens_for(engine, 'commit')
    def record_batch(c):
        batches.append(c.scalar(text("SELECT count(*) FROM audit_logs WHERE action='power_operation_closed'")))

    try:
        bootstrap_database(engine)
    finally:
        event.remove(engine, 'commit', record_batch)
    assert 400 in batches and batches[-1] == 401
    with engine.begin() as c:
        stage_power_operation(c, 402)
        c.exec_driver_sql('ANALYZE power_target_operations')
    queries = []

    @event.listens_for(engine, 'before_cursor_execute')
    def record_query(conn, cursor, sql, params, context, many):
        if 'FROM power_target_operations' in sql and sql.lstrip().startswith('SELECT'):
            queries.append((sql, params))

    try:
        with _advance_database(engine, 36):
            assert settle(engine) == 1
    finally:
        event.remove(engine, 'before_cursor_execute', record_query)
    assert queries
    with engine.connect() as c:
        for sql, params in queries:
            prefix = 'EXPLAIN ' if pg else 'EXPLAIN QUERY PLAN '
            plan = ' '.join(r[-1] for r in c.exec_driver_sql(prefix + sql, params))
            assert 'ptop_active_' in plan, plan


def test_owner_progress_before_lock_does_not_end_startup_early(native_engine, monkeypatch):
    from core import power_target_operations as power
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        owners = {pid: stage_power_operation(c, pid) for pid in (1, 2, 3)}
        first = c.scalar(text('SELECT printer_id FROM power_target_operations ORDER BY changed_at, operation_nonce'))

    # A live owner wins between the initial read and the journal lock. There
    # are still two other stale operations, one outside the original batch.
    monkeypatch.setattr(power, '_BATCH_SIZE', 2)
    history = power._history

    def compete(conn, **kwargs):
        monkeypatch.setattr(power, '_history', history)
        with native_engine.begin() as other:
            if other.dialect.name == 'sqlite':
                other.exec_driver_sql('PRAGMA foreign_keys=ON')
            _stage_transition(other, owners[first], 0, 'preparing', 'command_started')
        history(conn, **kwargs)

    monkeypatch.setattr(power, '_history', compete)
    with _advance_database(native_engine, 36):
        power.settle_at_startup(native_engine)
    with native_engine.connect() as c:
        assert {r.printer_id: r.state for r in _history(c)} == {
            pid: 'command_started' if pid == first else 'complete' for pid in owners}
        assert c.scalar(text("SELECT count(*) FROM audit_logs WHERE action='power_operation_closed'")) == 2


@pytest.mark.parametrize('state', ['release_pending', 'cleanup_uncertain'])
def test_lost_close_skips_stale_row_and_audits_only_winners(native_engine, state):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        for pid in (1, 2):
            owner = stage_power_operation(c, pid)
            kwargs = dict(outcome='not_sent') if state == 'release_pending' else dict(reason='authority_drift')
            _stage_transition(c, owner, 0, 'preparing', state, **kwargs)
        stale = _history(c)
        with _advance_database(native_engine, 36):
            assert _settle_rows(c, stale[:1]) == 1
            assert _settle_rows(c, stale) == 1
        assert [r.state for r in _history(c)] == ['complete', 'complete']
        assert c.scalars(text("SELECT entity_id FROM audit_logs WHERE action='power_operation_closed' "
                              "ORDER BY entity_id")).all() == [1, 2]


def test_backward_clock_skips_future_change_even_in_lazy_cleanup(native_engine):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        owner = stage_power_operation(c, 1)
        with _advance_database(native_engine, 60):
            _stage_transition(c, owner, 0, 'preparing', 'cleanup_uncertain', reason='authority_drift')
        stage_power_operation(c, 2)
        before = _history(c)
    with _advance_database(native_engine, 36):
        with native_engine.begin() as c:
            assert _settle_rows(c, before) == 1
            assert _history(c)[0] == before[0]
        assert settle(native_engine) == 0
    with _advance_database(native_engine, 61):
        assert settle(native_engine) == 1


def test_audit_failure_rolls_back_both_steps(native_engine, monkeypatch, caplog):
    from core import audit
    from core.dispatch_target_guard import unresolved_target
    engine = native_engine
    bootstrap_database(engine)
    with engine.begin() as c:
        stage_power_operation(c, 1)
        before = _history(c)

    with _advance_database(engine, 36), engine.begin() as c:
        assert not unresolved_target(engine, 1, 'a' * 64, connection=c)
        assert _history(c)[0].state == 'complete'
        assert c.scalar(text("SELECT count(*) FROM audit_logs WHERE action='power_operation_closed'")) == 1
        c.rollback()
    with engine.connect() as c:
        assert _history(c) == before
        assert c.scalar(text("SELECT count(*) FROM audit_logs WHERE action='power_operation_closed'")) == 0

    def fail(*args, **kwargs):
        raise RuntimeError('audit unavailable')

    monkeypatch.setattr(audit, 'log_audit', fail)
    with _advance_database(engine, 36):
        with pytest.raises(RuntimeError, match='audit unavailable'):
            settle(engine)
        with engine.begin() as c:
            assert unresolved_target(engine, 1, 'a' * 64, connection=c)
    assert caplog.messages.count('Smart plug history could not be checked.') == 1
    assert 'audit unavailable' not in caplog.text
    with engine.connect() as c:
        assert _history(c) == before


@pytest.mark.parametrize('previous', [True, False])
def test_sqlite_backup_and_restore_every_state(tmp_path, previous):
    from modules.system import backup_service as backup
    url = 'sqlite:///' + str(tmp_path / 'farm.db')
    engine = create_engine(url)
    bootstrap_database(engine)
    with engine.begin() as c:
        if previous:
            restore_pre096_power_guard(c)
        stage_power_history(c)
        before = _history(c)
    engine.dispose()
    candidate, _ = backup.create_online_backup(url)
    backup.stage_restore(candidate, url)
    backup.apply_pending_restore(url, pid_file=None)
    result = bootstrap_database(engine)
    assert result['applied'] == ([migration.MIGRATION_ID, current_guard.MIGRATION_ID] if previous else [])
    _check_restored(engine, before)
    engine.dispose()
    assert backup.finalize_pending_restore(url, pid_file=None)['status'] == 'restored'


def test_postgres_archive_accepts_only_the_matching_guard():
    from modules.system.backup_service import BackupValidationError
    from modules.system.postgres_canonical_executables import validate_schema_sql
    current = 'CREATE FUNCTION public.power_target_operation_guard() RETURNS trigger AS $$' + (
        current_guard.pg_functions()[migration.FUNCTION] + '$$ LANGUAGE plpgsql;')
    previous = current.replace(current_guard.pg_functions()[migration.FUNCTION],
                               migration.schema.pg_functions()[migration.FUNCTION])
    validate_schema_sql(previous, current, pre096=True)
    validate_schema_sql(current, current)
    with pytest.raises(BackupValidationError):
        validate_schema_sql(previous, current)
    with pytest.raises(BackupValidationError):
        validate_schema_sql(current, current, pre096=True)
    with pytest.raises(BackupValidationError):
        validate_schema_sql(previous.replace('OLD.revision+1', 'OLD.revision+2'), current, pre096=True)
