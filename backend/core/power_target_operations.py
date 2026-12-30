"""Private 027 transaction primitives, not command/authorization permits.

The later activation layer must validate genuine authority, live target ownership,
confirmed durable commits and actual owned worker/release evidence. Nothing here
starts a process, sends a command, commits or adopts an uncertain operation.
"""
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
from uuid import uuid4
from core import power_target_operation_schema as schema
from core.bounded_table_lock import lock_tables
from core.schema.migrator import MigrationError
from core.power_sender_deadline import SenderDeadline

class PowerStorageError(RuntimeError): pass


@dataclass(frozen=True)
class PowerFacts:
    printer_id: int
    target_key: str
    config_key: str
    destination_key: str
    purpose: str
    physical_job_id: int | None = None
    scheduled_job_id: int | None = None
    observation_key: str | None = None
    request_nonce: str | None = None
    actor_user_id: int | None = None
    auth_kind: str | None = None
    authority_key: str | None = None


_SEAL = object()


@dataclass(frozen=True)
class _StorageOwner:
    operation_nonce: str
    owner_nonce: str = field(repr=False)
    process_id: int = field(repr=False)
    seal: object = field(repr=False, compare=False)
    deadline: SenderDeadline | None = None


def _history(executor, *, settling=False, startup=False):
    from importlib import import_module
    migration = import_module('core.schema.migrations.027_power_target_operations')
    migration._source()
    path = Path(migration.__file__)
    wanted = (hashlib.sha256(path.read_bytes()).hexdigest(), schema.dialect(executor))
    row = schema.one(executor,'SELECT checksum,dialect FROM odin_schema_migrations WHERE migration_id=?',(schema.MIGRATION_ID,))
    if row is None or tuple(row) != wanted: raise PowerStorageError('Recorded power storage required')
    current = import_module('core.schema.migrations.096_power_unsent')
    row = schema.one(executor, 'SELECT checksum,dialect FROM odin_schema_migrations WHERE migration_id=?',
                     (current.MIGRATION_ID,))
    if not startup and wanted[1] == 'postgresql':
        # The pinned validator takes this same lock with NOWAIT.
        lock_tables(executor, (schema.TABLE,), 'SHARE ROW EXCLUSIVE')
    if row is None:
        # The isolated 027 storage contract still requires its exact old guard.
        schema.validate(executor)
        return
    if tuple(row) != (hashlib.sha256(Path(current.__file__).read_bytes()).hexdigest(), wanted[1]):
        raise PowerStorageError('Recorded power guard required')
    attested = import_module('core.schema.migrations.098_power_attested')
    row = schema.one(executor, 'SELECT checksum,dialect FROM odin_schema_migrations WHERE migration_id=?',
                     (attested.MIGRATION_ID,))
    if row is not None:
        if tuple(row) != (hashlib.sha256(Path(attested.__file__).read_bytes()).hexdigest(), wanted[1]):
            raise PowerStorageError('Recorded power guard required')
        current = attested
    if settling:
        # Bootstrap checks all retained history. Do not rescan completed rows
        # under the journal lock for each startup batch.
        current.validate_boundary(executor)
    else:
        current.validate(executor)
    return current is attested


class _AdmissionHistory:
    """Successful journal validation for a single PostgreSQL staging transaction."""
    def __init__(self):
        self._transaction = None


def _check_history(conn, admission):
    if (type(admission) is not _AdmissionHistory or conn.dialect.name != 'postgresql'
            or conn.in_nested_transaction()):
        _history(conn)
        return
    # The pinned validator holds SHARE ROW EXCLUSIVE to transaction end.
    # A different transaction (even on the same connection) must validate again.
    transaction = conn.get_transaction()
    if transaction is None or transaction is not admission._transaction:
        _history(conn)
        admission._transaction = transaction


def _valid(facts):
    if type(facts) is not PowerFacts: raise PowerStorageError('Closed power facts required')
    if facts.printer_id is None or any(getattr(facts,n) is None for n in ('target_key','config_key','destination_key')): raise PowerStorageError('Required original power facts missing')
    for value in (facts.printer_id,facts.physical_job_id,facts.scheduled_job_id,facts.actor_user_id):
        if value is not None and (type(value) is not int or not 0<value<=schema.MAX): raise PowerStorageError('Invalid original power ID')
    for value,width in ((facts.target_key,64),(facts.config_key,64),(facts.destination_key,64),(facts.observation_key,64),(facts.authority_key,64),(facts.request_nonce,32)):
        if value is not None and (type(value) is not str or re.fullmatch('[0-9a-f]{'+str(width)+'}',value) is None): raise PowerStorageError('Invalid power equality key')
    automatic = facts.purpose in ('observed_on','cooldown_off')
    manual = facts.purpose in ('manual_on','manual_off','manual_toggle')
    if not automatic and not manual: raise PowerStorageError('Unsupported power purpose')
    if automatic:
        if facts.physical_job_id is None or facts.observation_key is None or any(v is not None for v in (facts.request_nonce,facts.actor_user_id,facts.auth_kind,facts.authority_key)): raise PowerStorageError('Automatic observation facts required')
    else:
        if any(v is not None for v in (facts.physical_job_id,facts.scheduled_job_id,facts.observation_key)) or any(v is None for v in (facts.request_nonce,facts.actor_user_id,facts.auth_kind,facts.authority_key)) or facts.auth_kind not in ('session_jwt','bearer_jwt','scoped_api_key','legacy_global_api_key'): raise PowerStorageError('Manual original request facts required')


def _lookup_replay(executor, facts):
    """Storage comparison only; caller must revalidate selected credential first."""
    _valid(facts)
    has_attestation = _history(executor)
    if facts.request_nonce is None: return None
    names = tuple(PowerFacts.__dataclass_fields__)
    marker = 'attested_at' if has_attestation else 'NULL'
    row = schema.one(executor,'SELECT '+','.join(names)+',state,outcome,'+marker+' FROM '+schema.TABLE+' WHERE request_nonce=?',(facts.request_nonce,))
    if row is None: return None
    if tuple(row[:len(names)]) != tuple(getattr(facts,n) for n in names): raise PowerStorageError('Power request nonce conflicts')
    if row[-1] is not None: raise PowerStorageError('A cleared command cannot be replayed')
    if row[-3] != 'complete' or row[-2] == 'not_sent': raise PowerStorageError('Original power operation is not completed')
    return row[-2]  # Retained reported outcome; no current observation/cache/command.


def _stage_operation(executor, facts, *, deadline=None, admission=None):
    _valid(facts)
    _check_history(executor, admission)
    if facts.request_nonce is not None and schema.one(executor,'SELECT 1 FROM '+schema.TABLE+' WHERE request_nonce=?',(facts.request_nonce,)):
        raise PowerStorageError('Power request nonce already retained')
    operation = uuid4().hex; owner = uuid4().hex
    names = ('operation_nonce','owner_nonce',*PowerFacts.__dataclass_fields__,'state','revision')
    values = (operation,owner,*(getattr(facts,n) for n in PowerFacts.__dataclass_fields__),'preparing',0)
    schema.execute(executor,'INSERT INTO '+schema.TABLE+'('+','.join(names)+') VALUES('+','.join('?' for _ in names)+')',values)
    return _StorageOwner(operation,owner,os.getpid(),_SEAL,deadline)


def _stage_transition(executor, owner, expected_revision, expected_state, state, *, outcome=None, reason=None, admission=None):
    """Stage storage CAS. This private marker is NOT an OS quiescence receipt."""
    if type(owner) is not _StorageOwner or owner.seal is not _SEAL or owner.process_id!=os.getpid(): raise PowerStorageError('Original process storage ownership required')
    if type(expected_revision) is not int or not 0<=expected_revision<schema.MAX: raise PowerStorageError('Invalid power revision')
    allowed = {'preparing':('command_started','release_pending','cleanup_uncertain'),'command_started':('release_pending','cleanup_uncertain'),'release_pending':('complete','cleanup_uncertain')}
    if state not in allowed.get(expected_state,()): raise PowerStorageError('Unsupported power transition')
    if state=='release_pending' and outcome not in ('on_observed','off_observed','not_sent'): raise PowerStorageError('Exact retained outcome required')
    if state!='release_pending' and outcome is not None: raise PowerStorageError('Outcome assignment differs')
    reasons = ('commit_uncertain','start_uncertain','command_uncertain','worker_uncertain','ipc_uncertain','target_uncertain','authority_drift','storage_unavailable')
    if (state=='cleanup_uncertain' and reason not in reasons) or (state!='cleanup_uncertain' and reason is not None): raise PowerStorageError('Exact uncertainty reason required')
    _check_history(executor, admission)
    timestamp = schema.one(executor,'SELECT pg_catalog.clock_timestamp()' if schema.dialect(executor)=='postgresql' else "SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')")[0]
    assignments = ['state=?','revision=revision+1','changed_at=?']; values=[state,timestamp]
    phase = {'command_started':'command_started_at','release_pending':'release_pending_at','complete':'completed_at'}.get(state)
    if phase: assignments.append(phase+'=?'); values.append(timestamp)
    if state=='release_pending': assignments.append('outcome=?'); values.append(outcome)
    if state=='cleanup_uncertain': assignments.append('cleanup_reason=?'); values.append(reason)
    result = schema.execute(executor,'UPDATE '+schema.TABLE+' SET '+','.join(assignments)+' WHERE operation_nonce=? AND owner_nonce=? AND revision=? AND state=?',(*values,owner.operation_nonce,owner.owner_nonce,expected_revision,expected_state))
    if result.rowcount!=1: raise PowerStorageError('Original power CAS changed')
    return expected_revision+1


def _audit_close(conn, printer_id, state, reason):
    from core.audit import log_audit
    from sqlalchemy.orm import Session
    # The outer connection owns the transaction. A fresh session has no
    # request actor, even when a user request triggered this system action.
    # Join an existing savepoint too. The default creates a second savepoint
    # whose rollback on session close would discard just the audit entry.
    with Session(bind=conn, join_transaction_mode='rollback_only') as db:
        log_audit(db, 'power_operation_closed', 'printer', printer_id,
                  {'actor': 'system', 'from_state': state, 'reason': reason})
        db.commit()  # rollback_only finishes the session without committing conn.


def _finish_unsent(conn, owner, printer_id, *, state='preparing', revision=0):
    revision = _stage_transition(conn, owner, revision, state, 'release_pending', outcome='not_sent')
    _stage_transition(conn, owner, revision, 'release_pending', 'complete')
    _audit_close(conn, printer_id, state, 'The command ended before anything was sent.')


def _settlement_times(conn):
    from datetime import datetime, timedelta
    pg = schema.dialect(conn) == 'postgresql'
    now = schema.one(conn, 'SELECT pg_catalog.clock_timestamp()' if pg else
                     "SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')")[0]
    cutoff = (now if pg else datetime.fromisoformat(now)) - timedelta(seconds=35)
    return now, cutoff if pg else cutoff.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _settle_rows(conn, rows):
    """Under the validated journal boundary, never adopt another sender's authority."""
    if not rows:
        return 0
    now, cutoff = _settlement_times(conn)
    closed = 0
    for row in rows:
        if row.changed_at > now:
            continue
        state = row.state
        if state in ('preparing', 'release_pending'):
            entered = row.created_at if state == 'preparing' else row.release_pending_at
            if entered >= cutoff:
                continue
        elif state != 'cleanup_uncertain' or row.command_started_at is not None:
            continue

        key = (row.operation_nonce, row.owner_nonce, row.revision, state)
        if state == 'preparing':
            # Age avoids interrupting a live owner. Winning this CAS is what
            # prevents that owner from ever committing command_started.
            result = schema.execute(conn, """
                UPDATE power_target_operations SET state='release_pending', outcome='not_sent',
                    revision=revision+1, changed_at=?, release_pending_at=?
                WHERE operation_nonce=? AND owner_nonce=? AND revision=? AND state=?
                  AND command_started_at IS NULL""", (now, now, *key))
            if result.rowcount != 1:
                continue
            key = (row.operation_nonce, row.owner_nonce, row.revision + 1, 'release_pending')

        if state == 'cleanup_uncertain':
            result = schema.execute(conn, """
                UPDATE power_target_operations SET state='complete', revision=revision+1,
                    changed_at=?, completed_at=?, release_pending_at=COALESCE(release_pending_at,?),
                    outcome='not_sent', cleanup_reason=NULL
                WHERE operation_nonce=? AND owner_nonce=? AND revision=? AND state=?
                  AND command_started_at IS NULL""", (now, now, now, *key))
        else:
            result = schema.execute(conn, """
                UPDATE power_target_operations SET state='complete', revision=revision+1,
                    changed_at=?, completed_at=?
                WHERE operation_nonce=? AND owner_nonce=? AND revision=? AND state=?""", (now, now, *key))
        if result.rowcount != 1:
            continue
        reason = ('The plug reply was already recorded.' if state == 'release_pending' and row.outcome != 'not_sent'
                  else 'No command was sent to the plug.')
        _audit_close(conn, row.printer_id, state, reason)
        closed += 1
    return closed


_BATCH_SIZE = 200
_STARTUP_WARNING = 'Smart plug history could not be checked at startup.'
_CANDIDATES = """
    FROM power_target_operations
    WHERE state<>'complete' AND changed_at<=:now AND (
        (state='preparing' AND created_at<:cutoff) OR
        (state='release_pending' AND release_pending_at<:cutoff) OR
        (state='cleanup_uncertain' AND command_started_at IS NULL))
"""


def settle(engine):
    """Close one batch. A competing writer may win before we take the lock."""
    import logging
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError
    try:
        with engine.begin() as conn:
            # Bound even the first read if DDL holds an exclusive lock.
            if conn.dialect.name == 'postgresql':
                bound = int(conn.exec_driver_sql("SELECT setting FROM pg_settings WHERE name='lock_timeout'").scalar_one())
                if bound == 0 or bound > 2000:
                    conn.exec_driver_sql("SET LOCAL lock_timeout='2000ms'")
            now, cutoff = _settlement_times(conn)
            params = dict(now=now, cutoff=cutoff)
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- _CANDIDATES is a module constant; the times are bound
            if not conn.scalar(text("SELECT 1 " + _CANDIDATES + " LIMIT 1"), params):
                return 0
            _history(conn, settling=True, startup=True)
            # Select the batch under the lock. An owner advancing during the
            # probe must not consume a slot and prematurely end the startup loop.
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- _CANDIDATES is a module constant; the times and limit are bound
            rows = conn.execute(text("SELECT * " + _CANDIDATES + " ORDER BY changed_at, operation_nonce LIMIT :limit"),
                                dict(params, limit=_BATCH_SIZE)).all()
            return _settle_rows(conn, rows)
    except OperationalError as exc:
        if getattr(exc.orig, 'sqlstate', None) == '55P03':  # PostgreSQL NOWAIT
            logging.getLogger(__name__).warning(_STARTUP_WARNING)
            return 0
        raise


def settle_at_startup(engine):
    """Leave any failed cleanup for the next dispatch or manual command."""
    import logging
    try:
        while settle(engine) == _BATCH_SIZE:
            pass  # Each call commits and releases the journal lock.
    except Exception:
        logging.getLogger(__name__).warning(_STARTUP_WARNING)
