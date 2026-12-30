"""
O.D.I.N. — Print Archive

Auto-captures a print archive record when a job completes.
Called from printer_events.job_completed().
"""

import logging
import threading
from uuid import uuid4

from core.spoolman_settings import get_spoolman_url
from core.db_compat import sql
from core.physical_print import CLOSED_UNKNOWN
from core.restart_questions import ENDED_UNKNOWN
# Resolved at call time: never a stale get_db bound at import.
from core.db_live import live_get_db as get_db

log = logging.getLogger("odin.archive")


_UNKNOWN_OUTCOMES = (CLOSED_UNKNOWN, ENDED_UNKNOWN)
_ARCHIVABLE = ("status IN ('completed','failed','cancelled') "
               "AND archive_deleted_at IS NULL "
               "AND NOT (ended_at IS NULL AND COALESCE(error_code,'') IN (?,?))")
_MISSING_ARCHIVE = (" FROM print_jobs pj WHERE " + _ARCHIVABLE +
                    " AND NOT EXISTS(SELECT 1 FROM print_archives a WHERE a.print_job_id=pj.id)")


def create_print_archive(print_job_id: int, printer_id: int | None, success: bool,
                         result_status: str = None):
    """Create exactly one archive and account locally in one transaction.

    Provider delivery is queued durably; no request occurs inside this commit.
    Missing historical attribution produces an archive requiring reconciliation.
    """
    import json
    import math
    from core.db_compat import as_utc_datetime
    from .attempt_accounting import account_archive, prior_accounting_status
    try:
        from core.spool_weight_changes import notify_after_spool_commit
        with notify_after_spool_commit(), get_db() as conn:
            cur = conn.cursor()
            try:
                cur.execute("UPDATE print_jobs SET id=id WHERE id=? AND printer_id IS NOT DISTINCT FROM ? AND " + _ARCHIVABLE,  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- verified safe: concatenates only the module constants _ARCHIVABLE / _MISSING_ARCHIVE (fixed SQL text); every value is bound via ?
                            (print_job_id, printer_id, *_UNKNOWN_OUTCOMES))
                if cur.rowcount != 1:
                    conn.rollback()
                    return None
                cur.execute('SELECT id FROM print_archives WHERE print_job_id=? ORDER BY id', (print_job_id,))
                existing = cur.fetchone()
                if existing:
                    # Replay checks an existing original, never backfills legacy archives.
                    cur.execute('SELECT 1 FROM terminal_filament_measurements m JOIN print_jobs p ON p.economic_uid=m.attempt_uid WHERE p.id=?', (print_job_id,))
                    if cur.fetchone():
                        _retain_terminal_safely(conn, print_job_id, archive_id=existing[0])
                    conn.commit()
                    return existing[0]
                cur.execute('SELECT job_name,started_at,ended_at,scheduled_job_id,status,'
                            'spool_snapshot,filament_used_g,print_duration_seconds,error_code '
                            'FROM print_jobs WHERE id=?', (print_job_id,))
                pj = cur.fetchone()
                name, started, ended, scheduled, stored_status, snapshot_json, measured, duration, error_code = pj
                if result_status is not None and result_status != stored_status:
                    conn.rollback()
                    return None
                status = stored_status
                if duration is None and started and ended:
                    try:
                        duration = (as_utc_datetime(ended)-as_utc_datetime(started)).total_seconds()
                    except (ValueError, TypeError):
                        duration = None
                if duration is not None and (type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0):
                    duration = None
                deleted_name = None
                cur.execute('SELECT org_id FROM printers WHERE id=?', (printer_id,))
                printer = cur.fetchone()
                if printer is None:
                    printer_id = None  # The archive links only to a live printer.
                    cur.execute('SELECT deleted_printer_org_id,printer_name FROM print_jobs WHERE id=?', (print_job_id,))
                    org, deleted_name = cur.fetchone()
                else:
                    org = printer[0]
                user_id = cost = explicit_file = None
                job_present = scheduled is None
                if scheduled is not None:
                    cur.execute('SELECT submitted_by,estimated_cost,print_file_id,charged_to_org_id FROM jobs WHERE id=?', (scheduled,))
                    job = cur.fetchone()
                    if job:
                        job_present = True
                        user_id, cost, explicit_file = job[:3]
                        org = job[3] if job[3] is not None else org
                pf = None
                if explicit_file is not None:
                    cur.execute('SELECT id,thumbnail_b64,stored_path,filament_weight_grams,plate_count,org_id FROM print_files WHERE id=?', (explicit_file,))
                    pf = cur.fetchone()
                elif scheduled is not None:
                    cur.execute('SELECT id,thumbnail_b64,stored_path,filament_weight_grams,plate_count,org_id FROM print_files WHERE job_id=? ORDER BY id', (scheduled,))
                    files = cur.fetchall()
                    if len(files) == 1:
                        pf = files[0]
                if pf is not None and pf[5] is not None and pf[5] != org:
                    pf = None
                file_id, thumbnail, path, estimate, plates = pf[:5] if pf else (None, None, None, None, 1)
                # The start plan remains immutable on disk. A changed current
                # graph cannot authorize deductions from its historical tenant.
                captured = None
                accounting_snapshot = snapshot_json
                try:
                    captured = json.loads(snapshot_json) if isinstance(snapshot_json, str) else snapshot_json
                    plan = captured.get('material_plan') if isinstance(captured, dict) else None
                    if isinstance(plan, dict) and (not job_present or plan.get('org_id') != org
                            or (plan.get('print_file_id') is not None and plan.get('print_file_id') != file_id)):
                        captured = dict(captured)
                        captured['material_plan'] = dict(plan, state='unresolved', reason='archive_graph_changed', allocations=[])
                        accounting_snapshot = captured
                    elif isinstance(plan, dict) and 'mqtt_start_weights' in captured:
                        if plan.get('estimated_total') is not None:
                            estimate = plan['estimated_total']
                        elif plan.get('state') == 'complete' and plan.get('allocations'):
                            estimate = sum(item['estimated_grams'] for item in plan['allocations'])
                except (ValueError, TypeError, KeyError):
                    pass  # account_archive records an explicit invalid-snapshot reason.
                if status != 'completed' and isinstance(captured, dict) and 'mqtt_start_weights' in captured:
                    estimate = None  # A full slice cannot replace an incomplete AMS reading.
                grams = measured if measured is not None else estimate
                if grams is not None and (type(grams) not in (int, float) or not math.isfinite(grams) or grams < 0):
                    grams = None
                from core.restart_questions import load
                from core.dispatch_observation_executor import TransactionView
                # Ordinary print ends do not perform a restart-provenance lookup.
                snapshot_source = captured.get('source') if isinstance(captured, dict) else None
                restart = (load(TransactionView(conn), f"restart_print:{print_job_id}")
                           if error_code == 'Ended while unconfirmed; duration and filament use are unverified.'
                           or snapshot_source == 'bambu-operator-first-seen-mid-print' else None)
                unconfirmed = bool(restart and restart.get("outcome") == "ended_unconfirmed")
                midprint = bool(restart and restart.get("first_seen_mid_print"))
                from .ownership import capture_content_owner, printer_only_attempt_reason, printer_only_context
                current_owner = capture_content_owner(conn, scheduled)
                captured_owner = captured.get('content_owner') if isinstance(captured, dict) else None
                owner = dict(current_owner)
                if isinstance(captured_owner, dict):
                    owner = dict(captured_owner)
                    keys = ('state', 'org_id', 'scheduled_job_id', 'print_file_id', 'education_submission_id')
                    if any(owner.get(key) != current_owner.get(key) for key in keys):
                        owner.update(state='unresolved', source='source_graph_changed')
                    elif owner.get('state') == 'known':
                        owner['source'] = 'first_start'
                if owner.get('state') != 'known':
                    # Never attach metadata from a changed/foreign source to
                    # a historical ownership anchor.
                    file_id = thumbnail = path = cost = user_id = None
                owner_org = owner.get('org_id')
                owner_state = owner.get('state', 'unresolved')
                owner_source = owner.get('source', 'missing_job_file')
                education_id = owner.get('education_submission_id')
                cur.execute(  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- constant fragment: sql.returning_id() dialect helper (closed per-dialect output); values are bound
                    f"""INSERT INTO print_archives
                    (job_id,print_job_id,printer_id,user_id,print_name,status,started_at,completed_at,
                     actual_duration_seconds,filament_used_grams,cost_estimate,thumbnail_b64,file_path,print_file_id,plate_count,
                     org_id,ownership_state,ownership_source,education_submission_id,deleted_printer_name)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?){sql.returning_id()}""",
                    (scheduled,print_job_id,printer_id,user_id,name or 'Unknown',status,started,ended,
                     duration,grams,cost,thumbnail,path,file_id,plates or 1,
                     owner_org,owner_state,owner_source,education_id,deleted_name))
                archive_id = cur.fetchone()[0] if sql.is_postgres else cur.lastrowid
                if unconfirmed or midprint:
                    cur.execute('UPDATE print_archives SET actual_duration_seconds=NULL,filament_used_grams=NULL,cost_estimate=NULL,notes=? WHERE id=?',
                                ('First seen mid-print; full duration and filament use are unverified.' if midprint else 'Ended while unconfirmed; duration and filament use are unverified.', archive_id))
                    accounting_state, reason = 'unresolved', 'first_seen_mid_print' if midprint else 'ended_while_unconfirmed'
                else:
                    history_link = False
                    accounting_state, reason = 'unresolved', 'archive_ownership_unresolved'
                    if owner_state == 'unresolved' and current_owner['education_submission_id'] is None:
                        context = printer_only_context(conn, archive_id)
                        if context is not None:
                            prior = prior_accounting_status(conn, scheduled, print_job_id)
                            if prior is not None:
                                accounting_state, reason, _ = prior
                            else:
                                reason = printer_only_attempt_reason(conn, context)
                                history_link = reason is None
                    if owner_state == 'known' or history_link:
                        accounting_state, reason, _ = account_archive(conn, archive_id=archive_id,
                            print_job_id=print_job_id, printer_id=printer_id, snapshot_json=accounting_snapshot,
                            scheduled_job_id=scheduled, measured_grams=measured, success=status=='completed',
                            history_link=history_link)
                cur.execute('UPDATE print_archives SET accounting_state=?,accounting_reason=? WHERE id=?',
                            (accounting_state, reason, archive_id))
                _retain_terminal_safely(conn, print_job_id, archive_id=archive_id, ownership_known=owner_state=='known' and not (unconfirmed or midprint), reconciliation_reason=reason)
                conn.commit()
                return archive_id
            except BaseException:
                conn.rollback()
                raise
    except Exception as exc:
        log.error('Archive persistence failed for attempt %s (%s); reconciliation required',
                  print_job_id, type(exc).__name__)
        return None


def _retain_terminal_safely(conn, attempt_id, *, archive_id, **kwargs):
    """Financial capture failure must not discard physical accounting or delivery.

    PostgreSQL statement errors poison the transaction until rollback to savepoint.
    The archive's inventory accounting state is left alone: the order cost read
    reports an attempt without a retained cost row as unresolved.
    """
    from .measured_filament import retain_terminal
    cur = conn.cursor()
    cur.execute('SAVEPOINT measured_filament_capture')
    try:
        retain_terminal(conn, attempt_id, **kwargs)
    except Exception:
        cur.execute('ROLLBACK TO SAVEPOINT measured_filament_capture')
        log.warning('Measured filament capture unresolved for attempt %s (archive %s)', attempt_id, archive_id, exc_info=True)
    finally:
        cur.execute('RELEASE SAVEPOINT measured_filament_capture')


def _sync_spoolman_consumption(base, remote, grams, claim, stop_event):
    """Commit the hint at the PUT boundary, after DNS and before sending."""
    from modules.inventory.services import spoolman_server_id, usage_request

    result, weight = usage_request(base, remote, stop_event=stop_event)
    if result.state != "sent":
        return result

    def still_claimed():
        # DNS may have taken longer than the stale-claim interval.
        with get_db() as conn:
            server = spoolman_server_id(base)
            if not server or spoolman_server_id(get_spoolman_url(conn=conn)) != server:
                return False
            cur = conn.cursor()
            cur.execute("""UPDATE filament_delivery_outbox AS d SET upstream_used_before=?
                WHERE d.id=? AND d.state='in_flight' AND d.outcome_reason=? AND d.server_id=?
                AND (d.orphan_resend OR EXISTS (SELECT 1 FROM spools s WHERE s.id=d.spool_id
                    AND s.economic_birth_nonce IS NOT DISTINCT FROM d.spool_birth_nonce
                    AND s.spoolman_spool_id=d.spoolman_spool_id))""", (weight, *claim, server))
            recorded = cur.rowcount == 1
            conn.commit()
            return recorded

    return usage_request(base, remote, grams=grams, stop_event=stop_event, still_claimed=still_claimed)[0]


_OUTBOX_STATES = ("sent", "failed", "pending", "outcome_unknown")
STALE_CLAIM_MINUTES = 15
_delivery_stop = threading.Event()


def deliver_filament_outbox(limit: int = 100, *, stop_event=None, include_legacy=True) -> dict:
    """Claim one due row at a time. Only startup and job events drain old rows."""
    from modules.inventory.services import EARLIER_DELIVERY, Outcome, deliver_spoolman_usage, spoolman_server_id

    counts = dict.fromkeys((*_OUTBOX_STATES, "skipped"), 0)
    legacy_ids = []
    with get_db() as conn:
        base = get_spoolman_url(conn=conn)
        cur = conn.cursor()
        if not base:
            cur.execute("SELECT COUNT(*) FROM filament_delivery_outbox WHERE state='pending'")
            counts["skipped"] = cur.fetchone()[0]
            return counts
        if include_legacy:
            # Released rows get at most one attempt per drain, with no backoff.
            cur.execute("""SELECT id FROM filament_delivery_outbox WHERE legacy AND NOT legacy_hold
                AND server_id=? AND state='pending' AND grams_used<>0 ORDER BY created_at,id LIMIT ?""",
                (spoolman_server_id(base), limit))
            legacy_ids = [row[0] for row in cur.fetchall()]

    for index in range(limit):
        if stop_event is not None and stop_event.is_set():
            break
        legacy = index < len(legacy_ids)
        target = "d.legacy AND NOT d.legacy_hold AND d.id=?" if legacy else "NOT d.legacy"
        token = "claim:" + uuid4().hex
        with get_db() as conn:
            base = get_spoolman_url(conn=conn)
            if not base:
                break
            cur = conn.cursor()
            server = spoolman_server_id(base)
            # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- target is one of two literals above and EARLIER_DELIVERY is a module constant; every value is bound
            cur.execute(f"""UPDATE filament_delivery_outbox SET state='in_flight', attempts=attempts+1,
                    attempt_started_at=CURRENT_TIMESTAMP, next_attempt_at=NULL, upstream_used_before=NULL,
                    outcome_reason=?, updated_at=CURRENT_TIMESTAMP
                WHERE state='pending' AND legacy=? AND NOT legacy_hold
                  AND (next_attempt_at IS NULL OR next_attempt_at<=CURRENT_TIMESTAMP)
                  AND id=(SELECT d.id FROM filament_delivery_outbox d
                    WHERE d.state='pending' AND d.grams_used<>0 AND d.server_id=? AND {target}
                      AND (d.next_attempt_at IS NULL OR d.next_attempt_at<=CURRENT_TIMESTAMP)
                      AND NOT {EARLIER_DELIVERY}
                    ORDER BY COALESCE(d.created_at,'1970-01-01'),d.id LIMIT 1)
                RETURNING id, spoolman_spool_id, grams_used, print_job_id, attempts, spool_id, spool_birth_nonce, orphan_resend""",
                (token, legacy, server, legacy_ids[index]) if legacy else (token, legacy, server))
            row = cur.fetchone()
            conn.commit()
        if row is None:
            if legacy:
                continue
            break
        outbox_id, spoolman_id, grams, print_job_id, attempts, spool_id, nonce, orphan_resend = row
        claim = (outbox_id, token)
        try:
            if stop_event is not None and stop_event.is_set():
                outcome = Outcome("pending", "not_sent: stopped")
            elif legacy:
                outcome = Outcome(*deliver_spoolman_usage(spoolman_id, grams, stop_event=stop_event, base=base))
            else:
                outcome = _sync_spoolman_consumption(base, spoolman_id, grams, claim, stop_event)
        except Exception as exc:
            outcome = Outcome("outcome_unknown", f"delivery_error: {type(exc).__name__}")
        delivery_state, delivery_reason, retry_after = outcome
        with get_db() as conn:
            cur = conn.cursor()
            next_attempt = None
            if delivery_state == "pending" and not legacy:
                # Serialize a retry with link edits. An unlink during HTTP must
                # not put the old destination back on the queue.
                if not orphan_resend:
                    cur.execute("UPDATE spools SET id=id WHERE id=? RETURNING spoolman_spool_id,economic_birth_nonce", (spool_id,))
                    link = cur.fetchone()
                    if not link or link[0] != spoolman_id or link[1] != nonce:
                        delivery_state, delivery_reason = "failed", "unlinked"
                if delivery_state == "pending":
                    seconds = min(3600, max(retry_after, 60 * 2 ** min(attempts - 1, 6)))
                    # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- seconds is a number this function computes and caps at 3600; no text reaches the statement
                    cur.execute("SELECT " + sql.now_offset(f"+{seconds} seconds"))
                    next_attempt = cur.fetchone()[0]
            cur.execute("UPDATE filament_delivery_outbox SET state=?, outcome_reason=?, next_attempt_at=?, updated_at=CURRENT_TIMESTAMP "
                        "WHERE id=? AND state='in_flight' AND outcome_reason=?",
                        (delivery_state, delivery_reason, next_attempt, *claim))
            recorded = cur.rowcount == 1
            conn.commit()
        if not recorded:
            continue
        counts[delivery_state] += 1
        if delivery_state == "sent":
            log.info("Spoolman usage delivered: print_job=%s spoolman_spool=%s grams=%s", print_job_id, spoolman_id, grams)
        else:
            log.warning("Spoolman usage %s: print_job=%s spoolman_spool=%s grams=%s reason=%s",
                        delivery_state, print_job_id, spoolman_id, grams, delivery_reason)
    return counts


def _deliver_outbox_in_background(*, include_legacy=True):
    stop = _delivery_stop

    def run():
        try:
            deliver_filament_outbox(stop_event=stop, include_legacy=include_legacy)
        except Exception as exc:
            log.error("Spoolman outbox delivery run failed (%s); rows stay queued", type(exc).__name__)
    threading.Thread(target=run, daemon=True, name="spoolman-outbox").start()


def recover_stale_outbox_claims(max_age_minutes: int = STALE_CLAIM_MINUTES, *, include_legacy=True) -> int:
    """Only a new claim without a committed weight is provably unsent.
    The released legacy sender does not read a weight before its PUT.

    Only claims older than ``max_age_minutes`` (or without a start time) are touched. This also retires claims left by
    a thread whose result transaction failed in a still-running process.
    """
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE filament_delivery_outbox SET "
                    "state=CASE WHEN NOT legacy AND upstream_used_before IS NULL THEN 'pending' ELSE 'outcome_unknown' END, "
                    "outcome_reason=CASE WHEN NOT legacy AND upstream_used_before IS NULL "
                    "THEN 'not_sent: interrupted before send' ELSE 'interrupted_in_flight' END, updated_at=CURRENT_TIMESTAMP "
                    "WHERE state='in_flight' AND grams_used<>0 AND (? OR NOT legacy) "
                    f"AND (attempt_started_at IS NULL OR attempt_started_at < {sql.now_offset(f'-{int(max_age_minutes)} minutes')})", (include_legacy,))
        count = cur.rowcount or 0
        conn.commit()
    if count:
        log.warning("Spoolman outbox: recovered %s interrupted deliveries", count)
    return count


# ---------------------------------------------------------------------------
# Event bus integration
# ---------------------------------------------------------------------------

def _on_job_completed_event(event) -> None:
    """Auto-capture a print archive when a job finishes (success or failure)."""
    data = event.data
    print_job_id = data.get("print_job_id")
    printer_id = data.get("printer_id")
    success = data.get("success", True)
    if print_job_id is not None and printer_id is not None:
        try:
            create_print_archive(print_job_id, printer_id, success)
        except Exception as e:
            log.warning(f"Print archive capture failed via event bus: {e}")
        # The archive transaction has committed: deliver its queued consumption
        # (and any earlier retryable rows) to Spoolman off the monitor thread.
        _deliver_outbox_in_background()


def _on_job_cancelled_event(event) -> None:
    """Auto-capture a print archive when a job is cancelled."""
    data = event.data
    print_job_id = data.get("print_job_id")
    printer_id = data.get("printer_id")
    if print_job_id is not None and printer_id is not None:
        try:
            create_print_archive(print_job_id, printer_id, success=False,
                                 result_status="cancelled")
        except Exception as e:
            log.warning(f"Print archive capture (cancelled) failed via event bus: {e}")
        _deliver_outbox_in_background()


def register_subscribers(bus) -> None:
    """
    Register archive event handlers on the event bus.

    Called from modules/archives/__init__.py register_subscribers().
    """
    from core import events as ev

    global _delivery_stop
    _delivery_stop = threading.Event()
    bus.subscribe(ev.JOB_COMPLETED, _on_job_completed_event)
    bus.subscribe(ev.JOB_FAILED, _on_job_completed_event)
    bus.subscribe(ev.JOB_CANCELLED, _on_job_cancelled_event)
    log.debug("archive subscribed to event bus")
    try:
        recovered = recover_missing_archives()
        if recovered["attempted"]:
            log.info("Archive startup recovery: %s of %s attempts persisted", recovered["recovered"], recovered["attempted"])
        if recovered["pending_count"]:
            log.warning("Archive recovery backlog: %s attempts; next cursor %s", recovered["pending_count"], recovered["next_after_id"])
    except Exception as exc:
        log.error("Archive startup recovery unavailable (%s); terminal attempts retained", type(exc).__name__)
    try:
        recover_stale_outbox_claims()
        _deliver_outbox_in_background()
    except Exception as exc:
        log.error("Spoolman outbox startup delivery unavailable (%s); rows stay queued", type(exc).__name__)


def recover_stale_archives():
    """Give monitors ten minutes to archive, then catch up in bounded pages."""
    cursor = recovered = 0
    for _ in range(20):
        page = recover_missing_archives(after_attempt_id=cursor, min_age_minutes=10)
        if not page['attempted']:
            break
        cursor = page['next_after_id']
        recovered += page['recovered']
    if recovered:
        _deliver_outbox_in_background()


def recover_missing_archives(limit: int = 100, *, after_attempt_id: int = 0, min_age_minutes: int = 0):
    """Recover a bounded batch from durable terminal rows, with no provider I/O.

    Failed persistence remains in this query for a later recovery attempt.
    """
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('Archive recovery limit must be 1 through 100')
    if type(after_attempt_id) is not int or after_attempt_id < 0:
        raise ValueError('Archive recovery cursor must be a nonnegative attempt ID')
    if type(min_age_minutes) is not int or min_age_minutes < 0:
        raise ValueError('Archive recovery age must be a nonnegative number of minutes')
    missing = _MISSING_ARCHIVE
    if min_age_minutes:
        ended = 'datetime(pj.ended_at)' if sql.is_sqlite else 'pj.ended_at'
        missing += f" AND {ended} <= {sql.now_offset(f'-{min_age_minutes} minutes')}"
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT pj.id,pj.printer_id,pj.status" + missing +  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- verified safe: fixed SQL with validated integer age via sql.now_offset and bound cursor and limit
                    " AND pj.id>? ORDER BY pj.id LIMIT ?", (*_UNKNOWN_OUTCOMES, after_attempt_id, limit))
        pending = cur.fetchall()
    recovered = 0
    for attempt_id, printer_id, status in pending:
        if create_print_archive(attempt_id, printer_id, status == 'completed', result_status=status) is not None:
            recovered += 1
    with get_db() as conn:
        remaining = conn.execute("SELECT COUNT(*)" + missing, _UNKNOWN_OUTCOMES).fetchone()[0]  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query -- verified safe: fixed SQL with validated integer age via sql.now_offset
    return {'attempted': len(pending), 'recovered': recovered, 'pending_count': remaining,
            'next_after_id': pending[-1][0] if pending else None}
