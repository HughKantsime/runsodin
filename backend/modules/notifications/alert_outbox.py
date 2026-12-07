"""Transactional outbox for job create/approval alerts (table: migration 034).

``enqueue`` writes one small row inside the caller's transaction, so the alert is
recorded atomically with the job change at the cost of one INSERT. After the commit,
``dispatch`` claims the row and, in one transaction of its own, deletes it and stages
the alert fan-out (alert rows, preference seeding, deferred-delivery records): the
alert and the claim commit together, so a row yields exactly one alert however often
it is dispatched. External delivery (push, email, webhook) follows that commit, best
effort. A staged external handoff left by a stop is replayed at least once. A stop
after acceptance and before cleanup can send the same copy twice.

A row left by a crash or a failed dispatch is replayed by ``sweep`` at startup and
periodically. A failed dispatch increments ``attempts``; after MAX_ATTEMPTS the row is
no longer retried, kept DEAD_LETTER_RETENTION_DAYS for inspection, then pruned.
"""
from __future__ import annotations

import importlib
import json
import logging
from datetime import datetime, timedelta, timezone
from itertools import islice
from weakref import WeakKeyDictionary

from sqlalchemy import String, bindparam, text
from sqlalchemy.orm import Session

from core.base import AlertSeverity, AlertType

logger = logging.getLogger("odin.alert_outbox")

_migration = importlib.import_module("core.schema.migrations.034_alert_outbox")
TABLE = _migration.TABLE
KINDS = _migration.KINDS
MAX_ATTEMPTS = 5
REPLAY_AFTER_SECONDS = 5
MAX_SWEEP_CANDIDATES = 100
# A full page of individually quiet phones must not hide later work every pass.
# This scan position is disposable. Only the database lease owns a send.
_device_scan = WeakKeyDictionary()
_FIRST_QUEUE_TIME = datetime.min.replace(tzinfo=timezone.utc)
# Rows that exhausted their attempts are kept this long for inspection, then pruned.
DEAD_LETTER_RETENTION_DAYS = 30


def enqueue(db: Session, job_id: int, kind: str, actor_user_id) -> int:
    """Record the alert a job change owes, inside the caller's transaction."""
    if kind not in KINDS:
        raise ValueError("Unknown outbox alert kind")
    from core.db_compat import execute_insert_returning_id
    return execute_insert_returning_id(
        db, "INSERT INTO alert_outbox (job_id, alert_kind, actor_user_id) VALUES (:job, :kind, :actor)",
        {"job": job_id, "kind": kind, "actor": actor_user_id})


def _alert_for(db, kind, job, actor):
    """(type, title, message, recipients) for an outbox row, from current rows."""
    from modules.notifications.alert_dispatcher import get_job_approval_reviewer_ids
    name = job["item_name"] or "Untitled"
    actor_name = (actor or {}).get("username")
    if kind == "job_submitted":
        if actor is None:
            return None
        return (AlertType.JOB_SUBMITTED, f"Job awaiting approval: {name}",
                f"{actor_name or 'A user'} submitted a print job", get_job_approval_reviewer_ids(db, dict(actor)))
    if kind == "queue_added":
        if actor is None:
            return None
        return (AlertType.QUEUE_ADDED, f"Job added to queue: {name}", "", [actor["id"]])
    if kind == "job_approved":
        if job["submitted_by"] is None:
            return None
        return (AlertType.JOB_APPROVED, f"Job approved: {name}", f"Approved by {actor_name or 'an approver'}",
                [job["submitted_by"]])
    raise ValueError("Unknown outbox alert kind")


def dispatch(engine, outbox_id: int) -> bool:
    """Claim one outbox row and stage its alert exactly once. True when this call staged it."""
    from core.dispatch_connection import dispatch_scope, dispatch_transaction
    from core.schema.bootstrap import import_all_models
    from modules.notifications.alert_dispatcher import _deliver_staged_alert, stage_alert
    import_all_models()  # The completion summary below is this path's first ORM use.
    plan = None
    try:
        with dispatch_scope(engine):
            summary = None
            try:
                with dispatch_transaction(engine) as read_conn, Session(bind=read_conn) as read_db:
                    kind = read_db.execute(text('SELECT alert_kind FROM alert_outbox WHERE id=:id'), {'id':outbox_id}).scalar_one_or_none()
                    uid = None
                    if kind and kind.startswith('terminal:'):
                        uid = read_db.execute(text('SELECT economic_uid FROM print_jobs WHERE id=:id'), {'id':int(kind.split(':',1)[1])}).scalar_one_or_none()
                    if uid:
                        from core.interfaces.completion import build_summary
                        summary = build_summary(read_db, uid)
            except Exception:
                logger.warning("Completion summary unavailable; preserving original terminal alert")
            with dispatch_transaction(engine) as connection, Session(bind=connection) as db:
                row = db.execute(text("SELECT job_id, alert_kind, actor_user_id FROM alert_outbox WHERE id=:id"),
                                 {"id": outbox_id}).mappings().first()
                if row is None:
                    return False
                # The claim: deleting the row commits with the alert rows, so a second
                # dispatcher of the same row finds nothing to claim.
                if db.execute(text("DELETE FROM alert_outbox WHERE id=:id"), {"id": outbox_id}).rowcount != 1:
                    return False
                if row['alert_kind'].startswith('terminal:'):
                    plan = _stage_terminal(db, row, outbox_id, summary=summary)
                else:
                    job = db.execute(text("SELECT id, item_name, submitted_by FROM jobs WHERE id=:id"),
                                     {"id": row["job_id"]}).mappings().first()
                    actor = None
                    if row["actor_user_id"] is not None:
                        actor = db.execute(text("SELECT id, username, role, group_id FROM users WHERE id=:id"),
                                           {"id": row["actor_user_id"]}).mappings().first()
                    alert = _alert_for(db, row["alert_kind"], job, actor) if job is not None else None
                    if alert is not None:
                        alert_type, title, message, recipients = alert
                        plan = stage_alert(db, alert_type, AlertSeverity.INFO, title, message,
                                           job_id=job["id"], target_user_ids=recipients, handoff_source="outbox")
                db.flush()
            if plan is not None:
                # Legacy delivery owns several independent dispatch transactions
                # (scope, WebSocket persistence and push cleanup). Do not wrap
                # those in another transaction on the shared connection.
                with Session(bind=engine) as delivery_db:
                    _deliver_staged_alert(delivery_db, plan)
        return True
    except Exception:
        logger.warning("Alert outbox dispatch failed for row %s; it will be replayed", outbox_id)
        try:
            with engine.begin() as connection:
                connection.execute(text("UPDATE alert_outbox SET attempts = attempts + 1 WHERE id=:id"), {"id": outbox_id})
        except Exception:
            logger.warning("Alert outbox attempt count not recorded for row %s", outbox_id)
        return False


def sweep(engine, *, older_than_seconds: float = REPLAY_AFTER_SECONDS, limit: int = 100, startup: bool = False) -> int:
    """Replay outbox rows a crash or a failed dispatch left behind. Returns rows staged."""
    from sqlalchemy import inspect
    if not inspect(engine).has_table(TABLE):
        return 0
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=older_than_seconds)
    expired = {"max": MAX_ATTEMPTS, "expired": now - timedelta(days=DEAD_LETTER_RETENTION_DAYS)}
    with engine.connect() as connection:  # read first: an idle sweep takes no write lock
        prune = connection.execute(text("SELECT 1 FROM alert_outbox WHERE attempts >= :max AND created_at < :expired LIMIT 1"),
                                   expired).first() is not None
    if prune:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM alert_outbox WHERE attempts >= :max AND created_at < :expired"), expired)
    from modules.notifications import external_handoffs, quiet_hours
    from modules.notifications.first_layer import dispatch_pending
    if startup:
        with engine.begin() as conn:
            external_handoffs.release_stopped_leases(conn, now)
    if limit <= 0:
        return 0
    # Select a bounded page of sends and a bounded page of digest transfers.
    # Replay checks each row's policy again before acting on it.
    native_after, native_id = _device_scan.get(engine, (_FIRST_QUEUE_TIME, ""))
    params = {
        "native_after": native_after, "native_id": native_id, "cutoff": cutoff, "now": now,
        "stale": now - timedelta(days=1), "max": MAX_ATTEMPTS,
        "max_replays": external_handoffs.MAX_ATTEMPTS, "limit": MAX_SWEEP_CANDIDATES,
        "defer_limit": min(limit, MAX_SWEEP_CANDIDATES),
    }
    open_scopes, critical_scopes = [], []
    with engine.connect() as conn:
        scopes = conn.execute(text("SELECT DISTINCT org_id FROM alert_external_handoffs "
                                   "WHERE created_at<=:cutoff AND lease_until<=:now"), params).scalars().all()
        for org_id in scopes:
            scope = "system" if org_id is None else str(org_id)
            try:
                if not quiet_hours.should_suppress_notification(org_id=org_id, db=conn, raise_on_error=True):
                    open_scopes.append(scope)
                elif quiet_hours.critical_bypasses_quiet_hours("critical", org_id, conn):
                    critical_scopes.append(scope)
            except Exception as exc:
                conn.rollback()
                logger.warning("Quiet hours unavailable for scope %s (%s)", scope, type(exc).__name__)
        query = text("""
            WITH candidates AS (
                SELECT created_at AS queued, 0 AS source, id AS job_row, '' AS row_key, NULL AS claim, 0 AS defer_priority
                FROM alert_outbox WHERE attempts < :max AND created_at <= :cutoff
                UNION ALL SELECT updated_at, 1, 0, key, CAST(value AS TEXT), 0 FROM system_config
                WHERE key LIKE 'printer.first!_layer!_fired.%' ESCAPE '!' AND CAST(value AS TEXT) LIKE '{%'
                AND updated_at <= :cutoff
                UNION ALL SELECT created_at, 2, 0, id, NULL, CASE
                    WHEN created_at < :stale OR attempts >= :max_replays OR admin_database_alert
                    OR COALESCE(CAST(org_id AS TEXT), 'system') IN :open_scopes
                    OR (severity='critical' AND COALESCE(CAST(org_id AS TEXT), 'system') IN :critical_scopes)
                    THEN 0 WHEN channel IN ('email','push') THEN 1 ELSE 2 END
                FROM alert_external_handoffs WHERE created_at <= :cutoff AND lease_until <= :now
                AND (channel <> 'native' OR created_at < :stale OR (created_at, id) > (:native_after, :native_id))
            ), ready AS (
                SELECT * FROM candidates WHERE defer_priority=0 ORDER BY queued, source, job_row, row_key LIMIT :limit
            ), quiet AS (
                SELECT * FROM candidates WHERE defer_priority=1 ORDER BY queued, row_key LIMIT :defer_limit
            )
            SELECT * FROM ready UNION ALL SELECT * FROM quiet ORDER BY queued, source, job_row, row_key
        """).bindparams(bindparam("open_scopes", type_=String, expanding=True),
                        bindparam("critical_scopes", type_=String, expanding=True))
        rows = conn.execute(query, {**params, "open_scopes": open_scopes, "critical_scopes": critical_scopes}).all()
    staged = 0
    last_quiet_device = None
    for row in rows:
        if row.source == 2:
            try:
                result = external_handoffs.replay(engine, row.row_key, datetime.now(timezone.utc))
            except Exception as exc:
                logger.warning("External handoff %s could not be replayed (%s)", row.row_key, type(exc).__name__)
                continue
            if result is None:
                last_quiet_device = (row.queued, row.row_key)
                continue
            staged += result
            # Digest transfers have their own bounded page. A scope that reopened
            # after selection still spends a send slot.
            if result or not row.defer_priority:
                limit -= 1
        elif row.source == 0:
            staged += dispatch(engine, row.job_row)
            limit -= 1
        else:
            for attempt in islice(json.loads(row.claim)["pending"], limit):
                staged += dispatch_pending(engine, row.row_key, int(attempt))
                limit -= 1
        if limit == 0:
            break
    if (last_quiet_device is not None and limit > 0
            and sum(row.defer_priority == 0 for row in rows) == MAX_SWEEP_CANDIDATES):
        _device_scan[engine] = last_quiet_device
    else:
        _device_scan.pop(engine, None)
    return staged


SWEEP_INTERVAL_SECONDS = 30


async def run_sweeper(interval: float = SWEEP_INTERVAL_SECONDS) -> None:
    """Lifespan task: replay left-behind rows at startup, then every ``interval`` seconds.

    Startup waives the queue age threshold. A confirmed stopped owner releases its handoff leases.
    Later sweeps skip rows younger than REPLAY_AFTER_SECONDS. Job staging consumes its
    claim exactly once. An interrupted external handoff may repeat."""
    import asyncio
    from core.db import current_engine
    older_than = 0.0
    while True:
        try:
            replayed = await asyncio.to_thread(sweep, current_engine(), older_than_seconds=older_than, startup=older_than == 0)
            if replayed:
                logger.info("Alert outbox replayed %d row(s)", replayed)
        except Exception:
            logger.warning("Alert outbox sweep failed; it runs again at the next interval")
        older_than = REPLAY_AFTER_SECONDS
        await asyncio.sleep(interval)


_deliveries = []


def register_delivery(callback):
    if callback not in _deliveries:
        _deliveries.append(callback)


def deliver_mobile(db, plan):
    import sys
    from core.schema.bootstrap import import_all_models
    from core.interfaces.terminal_delivery import register_mobile_delivery
    import_all_models()  # Device queries configure every mapper, also in monitor daemons.
    register_mobile_delivery(sys.modules[__name__])
    for callback in tuple(_deliveries):
        try:callback(db, plan)
        except Exception as exc:logger.warning("Mobile alert delivery failed after confirmed commit (%s)", type(exc).__name__)


def _stage_terminal(db, row, outbox_id, *, summary=None):
    """Resolve the immutable physical claim; never send for a recycled print ID."""
    from modules.notifications.alert_dispatcher import stage_alert
    physical_id = int(row['alert_kind'].split(':', 1)[1])
    attempt = db.execute(text("SELECT s.outcome,s.delivery_state,s.printer_id,s.job_id,p.job_name,r.name FROM job_summary_outbox s JOIN print_jobs p ON p.economic_uid=s.print_attempt_uid AND p.economic_birth_nonce=s.attempt_birth LEFT JOIN printers r ON r.id=s.printer_id WHERE p.id=:id AND s.job_id=:job"), {'id':physical_id,'job':row['job_id']}).first()
    if attempt is None:
        return None
    outcome, state, printer_id, job_id, name, printer_name = attempt
    # The saved payload can still carry a deleted printer's numeric ID. Its
    # former audience cannot be resolved through a replacement printer.
    if printer_id is None:
        return None
    state = json.loads(state)
    if state.get('alert_outbox_id') != outbox_id:
        return None
    payload = state.get('alert_payload')
    if payload is None:
        # Crash before post-commit dispatch: the transaction already saved enough
        # facts to deliver without trusting an in-memory monitor callback.
        complete = outcome == 'completed'
        cancelled = outcome == 'cancelled'
        payload = dict(alert_type=AlertType.PRINT_COMPLETE if complete else AlertType.PRINT_CANCELLED if cancelled else AlertType.PRINT_FAILED,
                       severity=AlertSeverity.INFO if complete else AlertSeverity.WARNING if cancelled else AlertSeverity.CRITICAL,
                       title=f"Print {'Complete' if complete else 'Cancelled' if cancelled else 'Failed'}: {name or 'Unknown'}",
                       message=f"{'Finished' if complete else 'Cancelled' if cancelled else 'Failed'} on {printer_name or 'printer'}",
                       printer_id=printer_id, job_id=state.get('alert_job_id',job_id))
    else:
        payload['alert_type'] = AlertType.PRINT_CANCELLED if outcome == 'cancelled' else AlertType(payload['alert_type'])
        payload['severity'] = AlertSeverity(payload['severity'])
    if outcome == 'cancelled':
        payload['severity'] = AlertSeverity.WARNING
    if summary is not None:
        payload['metadata'] = {**(payload.get('metadata') or {}), 'summary': summary}
        if outcome != 'cancelled':
            payload['message'] = summary['text']
    payload['metadata'] = {**(payload.get('metadata') or {}), 'job_name': name}
    return stage_alert(db, **payload, handoff_source="outbox")
