"""
Job lifecycle event handlers.

Provides job_started(), job_completed(), update_job_progress() and the
monitor compatibility wrappers used by PrusaLink and Elegoo monitors.
"""

from core.base import AlertType, AlertSeverity

import logging
import time
from contextlib import contextmanager
from time import monotonic
from typing import Optional

from core.order_production import (prepare_job_write, reconcile_job_write, prepare_print_job_write,
                                   ProductionLinkageChanged, retry_production_linkage)
from core.db_utils import get_db
from modules.archives.services import capture_attempt_spools
from core.db_compat import sql
from core.event_bus import get_event_bus
from core.interfaces.event_bus import Event
from core import events as ev, pending_print_ends
from modules.notifications.printer_health import increment_care_counters
from modules.notifications.alert_dispatch import dispatch_alert, _start_bed_cooled_monitor, cancel_bed_cooled_monitor
from modules.notifications.error_handling import record_error

log = logging.getLogger("printer_events")

# Per-printer active print_job_id tracking for monitors that don't track it themselves
_active_print_jobs = {}  # printer_id -> print_job_id


def _education_policy():
    """Resolve the required cross-module provider without importing its implementation."""
    try:
        from core.registry import registry

        return registry.get_provider("EducationPolicyProvider")
    except Exception as exc:
        log.error("Education monitor policy unavailable: %s", exc)
        return None


@contextmanager
def _start_transaction():
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def job_started(
    printer_id: int,
    job_name: str,
    total_layers: int = None,
    scheduled_job_id: int = None,
    *,
    observed_elapsed: float = None,
    physical_job_id: str = None,
    witnessed: bool = False,
    _track: bool = False,
    _end_attempted: bool = False,
):
    """
    Called when a print job starts on any printer.
    Returns the print_jobs.id for tracking.

    observed_elapsed and physical_job_id are the evidence that this print could be a
    running row continuing through a restart. Without them, or with no real name or
    job id to compare, the start neither resumes nor closes anything.
    """
    from core.attempt_start_observation import start_writer
    from core.datetime_wire import to_storage_utc

    # Shared ends use whole seconds. A same-second finish must never predate its start.
    observed = pending_print_ends.now().replace(microsecond=0)
    # A monitor that just cancelled a replaced job already tried its end this poll.
    if not (_track and _end_attempted):
        clear = pending_print_ends.retry(printer_id, starting=True)
        if not clear and not _track:
            return None
    write = start_writer(_start_transaction, log, printer_id=printer_id, filename=job_name, job_name=job_name,
        physical_values={'started_at': to_storage_utc(observed), 'total_layers': total_layers,
                         **({'job_id': physical_job_id} if physical_job_id else {})},
        source='printer-event-first-start', witnessed=witnessed, observed_at=observed,
        allow_physical_resume=observed_elapsed is not None and bool(physical_job_id or (job_name and job_name != 'Unknown')),
        observed_elapsed=observed_elapsed, observed_job_id=physical_job_id)

    def publish(result):
        job_id = result.id
        cancel_bed_cooled_monitor(printer_id)
        if _track:
            _active_print_jobs[printer_id] = job_id
        if not result.fresh:
            if witnessed and not result.education_sensitive:
                from modules.notifications.print_started import notify_start
                notify_start(printer_id, job_id)
            return job_id

        from core.job_timeline import for_attempt
        for_attempt(job_id, "started")
        log.info("Job started on printer %s (print_jobs.id=%s)", printer_id, job_id)

        if result.education_sensitive:
            return job_id

        try:
            bus = get_event_bus()
            bus.publish(Event(
                event_type=ev.JOB_STARTED,
                source_module="notifications",
                data={
                    "printer_id": printer_id,
                    "job_name": job_name,
                    "print_job_id": job_id,
                    "witnessed": witnessed,
                },
            ))
        except Exception:
            log.warning("Committed print start event delivery failed; observation retained")
        return job_id

    if _track:
        _active_print_jobs.pop(printer_id, None)
        def replaced(identifier, observed_end, cancelled):
            finish_replaced_print(printer_id, identifier, observed_end, cancelled)

        return pending_print_ends.record_start(printer_id, job_name, physical_job_id, write, publish, replaced)
    # Callers without a monitor have no polling lifecycle.
    try:
        result = write()
        return publish(result) if result and result.id else None
    except Exception as error:
        log.error("Failed to record job start for printer %s (%s)", printer_id, type(error).__name__)
        return None


@retry_production_linkage
def job_completed(
    printer_id: int,
    print_job_id: int,
    success: bool = True,
    duration_seconds: float = None,
    fail_reason: str = None,
    *, observed_end=None, filament_used_g=None,
):
    """
    Called when a print job finishes on any printer.
    Updates care counters if successful.
    Creates alerts for completion/failure.
    """
    status = "completed" if success else "failed"
    committed_completion = False
    completion_job_id = None
    completion_metadata = None
    ended_at = observed_end.strftime('%Y-%m-%d %H:%M:%S') if observed_end else None

    try:
        with get_db() as conn:
            cur = conn.cursor()

            policy = _education_policy()
            if policy:
                education_result = policy.terminal_monitor_observation(
                    conn,
                    print_job_id=print_job_id,
                    printer_id=printer_id,
                    terminal_status=status,
                    ended_at=ended_at,
                    duration_seconds=duration_seconds,
                    error_code=fail_reason,
                )
                if education_result.get("education_owned") or education_result.get(
                    "education_reserved"
                ):
                    from core.job_terminal_observations import terminal_event
                    timeline_item = terminal_event(conn, print_job_id) if (education_result.get('physical_ended') or education_result.get('transitioned')) else None
                    conn.commit()
                    from core.job_timeline import enqueue
                    if timeline_item is not None:enqueue(timeline_item)
                    # Physical completion whenever the print really ended (also when
                    # Education refused the job transition); the job only if applied.
                    applied = (education_result.get('authorized') is True
                               and education_result.get('transitioned') is True)
                    physical = applied or education_result.get('physical_ended') is True
                    committed_completion = success is True and physical
                    completion_job_id = education_result.get('job_id') if applied else None
                    if physical:
                        _archive_physical_end(printer_id, print_job_id, status)
                    return education_result

            # Update print_jobs record
            from modules.jobs.services import adopt_at_end, completion_session, deduct_manual_print_end
            audit_rows = None
            # SQLite stores whole seconds. Keep the precise boundary for telemetry only.
            observed_seconds = observed_end.timestamp() if observed_end else time.time()
            if ended_at is None:
                ended_at = cur.execute('SELECT ' + sql.now()).fetchone()[0]
            adopted_job_id = adopt_at_end(conn, printer_id, print_job_id, ended_at)
            linked_id, production_orders = prepare_print_job_write(conn, print_job_id)
            current = cur.execute(
                'SELECT printer_id,status FROM print_jobs WHERE id=?', (print_job_id,)
            ).fetchone()
            if current is None or current[0] != printer_id or current[1] != 'running':
                return None

            cur.execute("UPDATE print_jobs SET status=?, ended_at=?, "
                        "filament_used_g=COALESCE(?,filament_used_g) WHERE id=?",
                        (status, ended_at, filament_used_g, print_job_id))

            # Get job details for alert
            cur.execute(
                "SELECT job_name, scheduled_job_id, ended_at, filament_used_g FROM print_jobs WHERE id = ?",
                (print_job_id,)
            )
            row = cur.fetchone()
            job_name = row[0] if row else "Unknown"
            scheduled_job_id = row[1] if row else None
            from core.dispatch_observations import _utc
            # jobs.actual_end is canonical naive UTC; PG physical ended_at is aware.
            ended_at = _utc(row[2]).replace(tzinfo=None)

            # Get printer name
            cur.execute("SELECT name, nickname FROM printers WHERE id = ?", (printer_id,))
            prow = cur.fetchone()
            printer_name = prow[1] or prow[0] if prow else f"Printer {printer_id}"

            # Update the linked job through the state machine: an observed end
            # never overwrites a terminal/unapproved/rejected job.
            job_applied = False
            if scheduled_job_id:
                from modules.jobs.services import transition_job
                job_applied = transition_job(cur, scheduled_job_id, status, 'monitor',
                                             extra_fields={'actual_end': ended_at})
                if job_applied and success:
                    audit_rows = deduct_manual_print_end(
                        conn, scheduled_job_id, printer_id, print_job_id, adopted_job_id,
                        observed_grams=row[3], archive_measurement=True)
                    # Charge the print's material and measured time to the
                    # owner's grams/hours quota in the completion transaction,
                    # only when this end actually completed the job.
                    from core.quota import record_print_consumption, qmark_runner
                    cur.execute("SAVEPOINT quota_consumption")
                    try:
                        record_print_consumption(
                            qmark_runner(cur), scheduled_job_id,
                            measured_hours=(duration_seconds / 3600.0) if duration_seconds else None,
                            attempt_key=f"print:{int(print_job_id)}")
                        cur.execute("RELEASE SAVEPOINT quota_consumption")
                    except Exception:
                        # Never drop an observed completion over accounting;
                        # the failure is logged loudly for reconciliation.
                        cur.execute("ROLLBACK TO SAVEPOINT quota_consumption")
                        log.exception("Quota consumption for job %s could not be recorded", scheduled_job_id)

            else:
                from core.observed_jobs import link_ended_print
                scheduled_job_id = link_ended_print(
                    conn, print_job_id,
                    duration_hours=round(duration_seconds / 3600, 4) if duration_seconds is not None else None)
                job_applied = scheduled_job_id is not None

            from core.job_terminal_observations import claim_terminal, terminal_event
            claim_terminal(conn, print_job_id, alert_job_id=scheduled_job_id if job_applied else None)
            timeline_item=terminal_event(conn, print_job_id)
            reconcile_job_write(conn, production_orders)
            if audit_rows:
                from core.audit import log_audit
                with completion_session(conn) as db:
                    for audit_row in audit_rows:
                        log_audit(db, *audit_row)
                    db.flush()
            conn.commit()
            from core.job_timeline import enqueue
            if timeline_item is not None:enqueue(timeline_item)
            # The physical print completion is always published (keyed by the print);
            # job-scoped effects only see the job when this end actually completed it.
            committed_completion = success is True
            completion_job_id = scheduled_job_id if job_applied else None
            completion_metadata = {'job_name': job_name, 'duration_seconds': duration_seconds}
        if observed_end is not None:
            _archive_physical_end(printer_id, print_job_id, status)
        # Job-scoped alerts and events name the job only when this end applied to
        # it; otherwise they are printer-scoped, like a printer-only print's.
        alert_job_id = scheduled_job_id if job_applied else None

        # Increment care counters if successful
        if success and duration_seconds:
            print_hours = duration_seconds / 3600.0
            increment_care_counters(printer_id, print_hours, 1)

        from core.job_terminal_observations import dispatch_terminal_alert

        # Create alert
        if success:
            dispatch_terminal_alert(print_job_id, dispatch_alert, attempt_uid=timeline_item['attempt'] if timeline_item else None,
                alert_type=AlertType.PRINT_COMPLETE,
                severity=AlertSeverity.INFO,
                title=f"Print Complete: {job_name}",
                message=f"Finished on {printer_name}",
                printer_id=printer_id,
                job_id=alert_job_id,
            )
        else:
            dispatch_terminal_alert(print_job_id, dispatch_alert, attempt_uid=timeline_item['attempt'] if timeline_item else None,
                alert_type=AlertType.PRINT_FAILED,
                severity=AlertSeverity.CRITICAL,
                title=f"Print Failed: {job_name}",
                message=f"Failed on {printer_name}" + (f": {fail_reason}" if fail_reason else ""),
                printer_id=printer_id,
                job_id=alert_job_id,
            )

            # Also record as error
            record_error(
                printer_id=printer_id,
                error_code="PRINT_FAILED",
                error_message=fail_reason or "Print failed",
                source="job",
                severity="error",
                create_alert=False,  # Already created above
            )

        log.info(f"Job {status} on printer {printer_id}: {job_name}")

        if not success:
            bus = get_event_bus()
            bus.publish(Event(
                event_type=ev.JOB_FAILED,
                source_module="notifications",
                data={
                    "printer_id": printer_id,
                    "job_name": job_name,
                    "status": status,
                    "print_job_id": print_job_id,
                    "scheduled_job_id": alert_job_id,
                    "success": success,
                    "duration_seconds": duration_seconds,
                },
            ))

        # Start bed-cooled monitoring if enabled and print was successful
        if success:
            _start_bed_cooled_monitor(printer_id, printer_name, print_job_id, observed_seconds)

    except ProductionLinkageChanged:
        raise
    except Exception:
        if observed_end is not None:
            raise
        log.error("Failed to record job completion for printer %s; reconciliation required", printer_id)
    finally:
        from core import db as core_db
        from core.dispatch_claims import retire_observed_terminal
        try:
            retire_observed_terminal(core_db.engine,printer_id=printer_id,print_job_id=print_job_id)
        finally:
            if committed_completion:
                from core.committed_terminal_events import publish_committed_completion
                publish_committed_completion(printer_id, print_job_id, completion_job_id,
                                             metadata=completion_metadata, source_module='notifications')


def _archive_physical_end(printer_id, print_job_id, status):
    """Standalone monitors have no API archive subscriber. Capture after commit."""
    try:
        from modules.archives.services import create_print_archive
        create_print_archive(print_job_id=print_job_id, printer_id=printer_id, success=(status == 'completed'),
                             result_status=status if status == 'cancelled' else None)
    except Exception as failure:
        log.warning("Failed to archive print %s (%s)", print_job_id, type(failure).__name__)


@retry_production_linkage
def job_cancelled(
    printer_id: int,
    print_job_id: int,
    *, observed_end=None,
):
    """
    Called when a print job is cancelled on any printer.
    Updates print_jobs status and publishes JOB_CANCELLED event.
    """
    ended_at = observed_end.strftime('%Y-%m-%d %H:%M:%S') if observed_end else None
    try:
        with get_db() as conn:
            cur = conn.cursor()

            policy = _education_policy()
            if policy:
                education_result = policy.terminal_monitor_observation(
                    conn,
                    print_job_id=print_job_id,
                    printer_id=printer_id,
                    terminal_status="cancelled",
                    ended_at=ended_at,
                )
                if education_result.get("education_owned") or education_result.get(
                    "education_reserved"
                ):
                    from core.job_terminal_observations import terminal_event
                    timeline_item = terminal_event(conn, print_job_id) if (education_result.get('physical_ended') or education_result.get('transitioned')) else None
                    conn.commit()
                    from core.job_timeline import enqueue
                    if timeline_item is not None:enqueue(timeline_item)
                    if ((education_result.get("authorized") is True and education_result.get("transitioned") is True)
                            or education_result.get("physical_ended") is True):
                        _archive_physical_end(printer_id, print_job_id, "cancelled")
                    return education_result

            from modules.jobs.services import adopt_at_end
            if ended_at is None:
                ended_at = cur.execute('SELECT ' + sql.now()).fetchone()[0]
            adopt_at_end(conn, printer_id, print_job_id, ended_at)
            linked_id, production_orders = prepare_print_job_write(conn, print_job_id)
            current = cur.execute(
                "SELECT printer_id,status FROM print_jobs WHERE id=?", (print_job_id,)
            ).fetchone()
            if current is None or current[0] != printer_id or current[1] != "running":
                return None

            cur.execute("UPDATE print_jobs SET status='cancelled', ended_at=? WHERE id=?",
                        (ended_at, print_job_id))

            cur.execute(
                "SELECT job_name, scheduled_job_id, ended_at FROM print_jobs WHERE id = ?",
                (print_job_id,)
            )
            row = cur.fetchone()
            job_name = row[0] if row else "Unknown"
            scheduled_job_id = row[1] if row else None
            from core.dispatch_observations import _utc
            # jobs.actual_end is canonical naive UTC; PG physical ended_at is aware.
            ended_at = _utc(row[2]).replace(tzinfo=None)

            cur.execute("SELECT name, nickname FROM printers WHERE id = ?", (printer_id,))
            prow = cur.fetchone()
            printer_name = prow[1] or prow[0] if prow else f"Printer {printer_id}"

            job_applied = False
            if scheduled_job_id:
                from modules.jobs.services import transition_job
                job_applied = transition_job(cur, scheduled_job_id, 'cancelled', 'monitor',
                                             extra_fields={'actual_end': ended_at})
            else:
                from core.observed_jobs import link_ended_print
                scheduled_job_id = link_ended_print(conn, print_job_id)
                job_applied = scheduled_job_id is not None
            alert_job_id = scheduled_job_id if job_applied else None

            from core.job_terminal_observations import claim_terminal, terminal_event
            claim_terminal(conn, print_job_id, alert_job_id=scheduled_job_id if job_applied else None, alert_cancelled=True)
            timeline_item=terminal_event(conn, print_job_id)
            reconcile_job_write(conn, production_orders)
            conn.commit()
            from core.job_timeline import enqueue
            if timeline_item is not None:enqueue(timeline_item)

        if observed_end is not None:
            _archive_physical_end(printer_id, print_job_id, "cancelled")
        from core.job_terminal_observations import dispatch_terminal_alert
        dispatch_terminal_alert(print_job_id, dispatch_alert, attempt_uid=timeline_item['attempt'] if timeline_item else None, legacy_cancelled=True,
            alert_type=AlertType.PRINT_CANCELLED, severity=AlertSeverity.WARNING,
            title=f"Print Cancelled: {job_name}", message=f"Cancelled on {printer_name}",
            printer_id=printer_id, job_id=alert_job_id)
        log.info(f"Job cancelled on printer {printer_id}: {job_name}")

        bus = get_event_bus()
        bus.publish(Event(
            event_type=ev.JOB_CANCELLED,
            source_module="notifications",
            data={
                "printer_id": printer_id,
                "job_name": job_name,
                "status": "cancelled",
                "print_job_id": print_job_id,
                "scheduled_job_id": alert_job_id,
                "success": False,
            },
        ))

    except ProductionLinkageChanged:
        raise
    except Exception:
        if observed_end is not None:
            raise
        log.error("Failed to record job cancellation for printer %s; reconciliation required", printer_id)
    finally:
        from core import db as core_db
        from core.dispatch_claims import retire_observed_terminal
        retire_observed_terminal(core_db.engine,printer_id=printer_id,print_job_id=print_job_id)


_last_committed_progress = {}  # print_job_id -> ((percent, minutes, layer), committed_at)


def update_job_progress(
    print_job_id: int,
    progress_percent: int = None,
    remaining_minutes: int = None,
    current_layer: int = None,
):
    """Update progress for an active print job."""
    values = (progress_percent, remaining_minutes, current_layer)
    # Periodically repair a reused job ID or progress changed by another writer.
    cached = _last_committed_progress.get(print_job_id)
    if cached and cached[0] == values and monotonic() - cached[1] < 60:
        return

    updates = []
    params = []

    if progress_percent is not None:
        updates.append("progress_percent = ?")
        params.append(progress_percent)
    if remaining_minutes is not None:
        updates.append("remaining_minutes = ?")
        params.append(remaining_minutes)
    if current_layer is not None:
        updates.append("current_layer = ?")
        params.append(current_layer)

    if not updates:
        return

    params.append(print_job_id)

    try:
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- verified safe — params bound via ?, f-string interpolates only sql.* dialect helpers or allowlisted symbols
                f"""UPDATE print_jobs SET {', '.join(updates)}
                    WHERE id = ?""",
                params
            )
            conn.commit()
            _last_committed_progress[print_job_id] = (values, monotonic())
            if len(_last_committed_progress) > 256:
                _last_committed_progress.clear()
    except Exception as e:
        log.error(f"Failed to update job progress for {print_job_id}: {e}")


# =============================================================================
# MONITOR COMPATIBILITY FUNCTIONS
# These are called by prusalink_monitor.py and elegoo_monitor.py
# and wrap the core job_started/job_completed/update_job_progress functions.
# =============================================================================

def on_print_start(printer_id: int, filename: str, total_layers: int = None,
                   layer_count: int = None, remaining_min: int = None,
                   *, observed_elapsed: float = None, physical_job_id: str = None, witnessed: bool = False,
                   end_attempted: bool = False):
    """Called by PrusaLink/Elegoo monitors when a print starts."""
    return job_started(
        printer_id=printer_id,
        job_name=filename,
        total_layers=total_layers or layer_count,
        observed_elapsed=observed_elapsed,
        physical_job_id=physical_job_id,
        witnessed=witnessed,
        _track=True,
        _end_attempted=end_attempted,
    )


def on_print_name_learned(printer_id: int, physical_job_id: Optional[str], filename: str,
                          replace: Optional[str] = None) -> bool:
    """Record a learned name for a running print with an unknown or provisional name."""
    if pending_print_ends.start_pending(printer_id) or pending_print_ends.pending(printer_id):
        return False
    if not isinstance(filename, str):
        return False
    name = filename.strip()
    if not name or name == "Unknown":
        return False
    from sqlalchemy import text
    from core.controlled_parts import policies
    from core.db import live_engine
    from core.restart_questions import reserved_name

    if reserved_name(name):
        return False
    uid = physical_job_id.strip() if isinstance(physical_job_id, str) and physical_job_id.strip() else None
    with live_engine.begin() as conn:
        if uid is not None:
            rows = conn.execute(
                text("SELECT id, filename, job_name, scheduled_job_id FROM print_jobs "
                     "WHERE printer_id = :pid AND status = 'running' AND job_id = :uid LIMIT 2"),
                {"pid": printer_id, "uid": uid},
            ).all()
        else:
            rows = conn.execute(
                text("SELECT id, filename, job_name, scheduled_job_id FROM print_jobs "
                     "WHERE printer_id = :pid AND status = 'running' LIMIT 2"),
                {"pid": printer_id},
            ).all()
        if len(rows) != 1:
            return False
        identifier, existing_filename, existing_name, scheduled_job_id = rows[0]
        if existing_name not in (None, "Unknown", replace):
            return False
        if reserved_name(existing_filename) or reserved_name(existing_name):
            return False
        if scheduled_job_id is not None and policies(conn, "print_job", identifier):
            return False
        if uid is not None:
            updated = conn.execute(
                text(
                    "UPDATE print_jobs "
                    "SET job_name = :name, "
                    "    filename = CASE WHEN filename IS NULL OR filename IN ('Unknown', :replace) THEN :name ELSE filename END "
                    "WHERE id = :id AND printer_id = :pid AND status = 'running' AND job_id = :uid "
                    "AND (job_name IS NULL OR job_name IN ('Unknown', :replace)) "
                    "AND NOT EXISTS (SELECT 1 FROM printer_dispatch_claims WHERE printer_id = :pid) "
                    "AND NOT EXISTS (SELECT 1 FROM dispatch_attempt_receipts WHERE observed_print_job_id = :id) "
                    "AND NOT EXISTS (SELECT 1 FROM education_submissions WHERE job_id = print_jobs.scheduled_job_id)"
                ),
                {"name": name, "id": identifier, "pid": printer_id, "uid": uid, "replace": replace},
            )
        else:
            updated = conn.execute(
                text(
                    "UPDATE print_jobs "
                    "SET job_name = :name, "
                    "    filename = CASE WHEN filename IS NULL OR filename IN ('Unknown', :replace) THEN :name ELSE filename END "
                    "WHERE id = :id AND printer_id = :pid AND status = 'running' "
                    "AND (job_name IS NULL OR job_name IN ('Unknown', :replace)) "
                    "AND NOT EXISTS (SELECT 1 FROM printer_dispatch_claims WHERE printer_id = :pid) "
                    "AND NOT EXISTS (SELECT 1 FROM dispatch_attempt_receipts WHERE observed_print_job_id = :id) "
                    "AND NOT EXISTS (SELECT 1 FROM education_submissions WHERE job_id = print_jobs.scheduled_job_id)"
                ),
                {"name": name, "id": identifier, "pid": printer_id, "replace": replace},
            )
        return updated.rowcount == 1


def _observe_end(printer_id, filename, status, *, duration=None, grams=None, reason=None):
    def finish(identifier, observed):
        _finish_print(printer_id, identifier, observed, status, duration, grams, reason)

    if pending_print_ends.keep_end(printer_id, finish) or pending_print_ends.pending(printer_id):
        return
    pj_id = _active_print_jobs.get(printer_id) or _resolve_education_print_job(printer_id, filename)
    if pj_id:
        finish(pj_id, pending_print_ends.now())


def _finish_print(printer_id, pj_id, observed, status, duration=None, grams=None, reason=None):
    _active_print_jobs.pop(printer_id, None)

    def write(observed_end):
        if status == 'cancelled':
            return job_cancelled(printer_id, pj_id, observed_end=observed_end)
        return job_completed(printer_id, pj_id, success=status == 'completed', duration_seconds=duration,
                             fail_reason=reason, observed_end=observed_end, filament_used_g=grams)

    pending_print_ends.observe(printer_id, pj_id, write, lambda: get_db(), observed=observed)


def on_print_complete(printer_id: int, filename: str,
                      duration_seconds: float = None, filament_used_g: float = None):
    _observe_end(printer_id, filename, 'completed', duration=duration_seconds, grams=filament_used_g)


def on_print_failed(printer_id: int, filename: str, reason: str = None):
    _observe_end(printer_id, filename, 'failed', reason=reason)


def on_print_cancelled(printer_id: int, filename: str = None):
    _observe_end(printer_id, filename, 'cancelled')


def _resolve_education_print_job(printer_id: int, filename=None) -> int | None:
    """Recover only a unique policy-linked running observation after restart."""
    policy = _education_policy()
    try:
        with get_db() as conn:
            result = policy.resolve_active_monitor_observation(conn, printer_id=printer_id) if policy else {}
        if result.get("authorized"):
            return int(result["print_job_id"])
        if result.get("education_owned"):
            log.error(
                "Education observation recovery refused for printer %s (ambiguous=%s)",
                printer_id,
                result.get("ambiguous", False),
            )
    except Exception as exc:
        log.error("Education observation recovery failed for printer %s: %s", printer_id, exc)
    # Generic monitors also reconcile a unique durable running observation.
    try:
        with get_db() as conn:
            from core.dispatch_observations import generic_observation_reserved, prepare_generic_observation
            if generic_observation_reserved(conn, printer_id=printer_id, observed_filename=filename):
                identifier=prepare_generic_observation(conn,printer_id=printer_id,observed_filename=filename)
                conn.commit()
                return identifier
            rows = conn.execute("SELECT p.id,p.filename,p.job_name FROM print_jobs p WHERE p.printer_id=? AND p.status='running' AND NOT EXISTS (SELECT 1 FROM education_submissions s WHERE s.job_id=p.scheduled_job_id) LIMIT 2", (printer_id,)).fetchall()
            if len(rows)!=1:return None
            if filename not in (None,'Unknown') and filename not in (rows[0][1],rows[0][2]):return None
            return rows[0][0]
    except Exception:
        log.warning("Generic terminal reconciliation unavailable")
        return None


def on_print_paused(printer_id: int, filename: str = None, reason: str = None):
    """Called by PrusaLink/Elegoo monitors when a print is paused."""
    if pending_print_ends.pending(printer_id) and not pending_print_ends.start_pending(printer_id):
        return
    from core.job_timeline import for_printer
    for_printer(printer_id, "paused", context={"filename": filename, "pause_reason": reason or ""})
    log.info(f"Print paused on printer {printer_id}")


def on_progress_update(printer_id: int, progress_percent: float,
                       current_layer: int = None, total_layers: int = None,
                       remaining_min: int = None):
    """Called by PrusaLink/Elegoo monitors for progress updates."""
    if pending_print_ends.start_pending(printer_id) or pending_print_ends.pending(printer_id):
        return
    pj_id = _active_print_jobs.get(printer_id)
    if pj_id:
        update_job_progress(
            print_job_id=pj_id,
            progress_percent=int(progress_percent) if progress_percent is not None else None,
            remaining_minutes=remaining_min,
            current_layer=current_layer,
        )



def on_print_resumed(printer_id: int):
    if pending_print_ends.pending(printer_id) and not pending_print_ends.start_pending(printer_id):
        return
    from core.job_timeline import for_printer
    for_printer(printer_id, 'resumed')


def reconcile_unconfirmed_end(printer_id, physical_job_id, *, unknown):
    """Withhold a terminal event if the printer cannot establish this attempt's outcome."""
    if pending_print_ends.start_pending(printer_id):
        if unknown:
            pending_print_ends.keep_end(printer_id, lambda identifier, observed:
                finish_replaced_print(printer_id, identifier, observed, False))
        return unknown
    if pending_print_ends.pending(printer_id):
        return True
    return _reconcile_end(printer_id, physical_job_id, unknown, _active_print_jobs.get(printer_id))


def finish_replaced_print(printer_id, identifier, observed, cancelled):
    if cancelled:
        _finish_print(printer_id, identifier, observed, 'cancelled')
    else:
        _active_print_jobs.pop(printer_id, None)
        pending_print_ends.observe(printer_id, identifier,
            lambda _: _reconcile_end(printer_id, None, True, identifier), lambda: get_db(), observed=observed)


def _reconcile_end(printer_id, physical_job_id, unknown, tracked):
    from sqlalchemy import text
    from core.db import live_engine
    from core.restart_questions import ENDED_UNKNOWN, now, reserved_name, save
    with live_engine.begin() as conn:
        rows = conn.execute(text("SELECT id,job_id,filename,job_name FROM print_jobs "
                                 "WHERE printer_id=:pid AND status='running' AND id=COALESCE(:tracked,id) LIMIT 2"),
                            {'pid': printer_id, 'tracked': tracked}).all()
        if len(rows) != 1:
            if not rows and tracked is not None:
                _active_print_jobs.pop(printer_id, None)
            return unknown or bool(rows) or tracked is not None
        identifier, recorded_job, filename, name = rows[0]
        if not unknown and not (physical_job_id and recorded_job and physical_job_id != recorded_job):
            return False
        # Leave protected attempts to their owner. An ordinary unknown end carries
        # no measured end time, usage, or terminal event for another print.
        if not (reserved_name(filename) or reserved_name(name)):
            closed = conn.execute(text(
                "UPDATE print_jobs SET status='cancelled',ended_at=NULL,error_code=:reason "
                "WHERE id=:id AND printer_id=:pid AND status='running' "
                "AND NOT EXISTS (SELECT 1 FROM printer_dispatch_claims WHERE printer_id=:pid) "
                "AND NOT EXISTS (SELECT 1 FROM dispatch_attempt_receipts WHERE observed_print_job_id=:id) "
                "AND NOT EXISTS (SELECT 1 FROM education_submissions WHERE job_id=print_jobs.scheduled_job_id)"
            ), {'reason': ENDED_UNKNOWN, 'pid': printer_id, 'id': identifier})
            if closed.rowcount:
                save(conn, f'restart_print:{identifier}', {
                    'outcome': 'ended_unconfirmed', 'duration_verified': False, 'usage_verified': False,
                    'reported_result': 'unknown', 'end_received_at': now()})
    _active_print_jobs.pop(printer_id, None)
    return True


def remember_physical_job_id(printer_id, physical_job_id):
    """A later status delta can supply the id that was absent at print start."""
    if pending_print_ends.start_pending(printer_id) or pending_print_ends.pending(printer_id):
        return
    from sqlalchemy import text
    from core.db import live_engine
    identifier = _active_print_jobs.get(printer_id)
    if identifier is not None:
        with live_engine.begin() as conn:
            conn.execute(text("UPDATE print_jobs SET job_id=:uid WHERE id=:id AND printer_id=:pid "
                              "AND status='running' AND job_id IS NULL"),
                         {'uid': physical_job_id, 'id': identifier, 'pid': printer_id})
