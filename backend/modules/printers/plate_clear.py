"""Plate-clear confirmation that does not need a waiting job.

`POST /printers/{id}/plate-cleared` used to write nothing unless a job was in
waiting_plate_clear, so `plate_clear_confirmed_at` stayed empty on farms that clear plates
by hand. Confirmations use the job timeline when linked to a job, or one guarded
printer-owned system_config value for a print started at the printer.
"""
import json
import uuid
from datetime import datetime, timezone
from itertools import groupby
from operator import attrgetter
from typing import NamedTuple, Optional

from sqlalchemy import bindparam, text

from core.audit import log_audit
from core.printer_display_facts import plate_clear_key, stored_plate_clear_times
from core.printer_utils import is_printing_state
from core.rbac import check_org_access

_ENDED = "('completed','failed','cancelled')"


def as_utc(value) -> Optional[datetime]:
    """Stored times are naive UTC or ISO strings (SQLite); None when unreadable."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class FinishedPrint(NamedTuple):
    ended: datetime
    identifier: int
    monitored: bool
    archived: bool
    print_id: Optional[int]
    job_id: Optional[int]


def select_plate_clear(db, printer_ids, *, order=None, now=None, strict=False, order_factory=None):
    """One selection shared by the read and writer, batched across printers.

    Select before applying reader visibility: hiding the first waiting job must
    never make the control advertise a different job or promise nothing starts.
    """
    from modules.jobs.services import QUEUE_ORDER_SQL, load_job_order, not_before, ordered_jobs, row_duration

    ids = list(printer_ids)
    if not ids:
        return {}, {}, set()
    waiting = {}
    rows = db.execute(text(
            "SELECT j.id,j.printer_id,j.priority,j.queue_position,j.created_at,j.not_before,j.quantity,"
            "j.duration_hours,m.build_time_hours,s.id AS education_submission_id,p.bed_clear_minutes "
            "FROM jobs j LEFT JOIN models m ON m.id=j.model_id LEFT JOIN printers p ON p.id=j.printer_id "
            "LEFT JOIN education_submissions s ON s.job_id=j.id "
            "WHERE j.printer_id IN :ids AND CAST(j.status AS TEXT)='waiting_plate_clear' "
            "ORDER BY j.printer_id, " + QUEUE_ORDER_SQL)
            .bindparams(bindparam("ids", expanding=True)), {"ids": ids}).all()
    now = now or not_before.now_utc()
    if rows and order is None:
        order = order_factory() if order_factory else load_job_order(db, now, printer_ids=ids)
    for printer_id, group in groupby(rows, key=attrgetter("printer_id")):
        candidates = list(group)
        # Plate-clear historically used raw queue order even for Education jobs.
        education_ids = {r.id for r in candidates if r.education_submission_id is not None} if order.mode != "queue" else ()
        waiting[printer_id] = ordered_jobs(db, candidates, education_ids, now=now, duration=row_duration,
                                           order=order, printer_id=printer_id, bed_clear_minutes=candidates[0].bed_clear_minutes)[0].id
    busy = set(db.execute(text(
        "SELECT printer_id FROM jobs WHERE printer_id IN :ids AND status IN ('printing','paused') "
        "UNION SELECT printer_id FROM print_jobs WHERE printer_id IN :ids AND status='running'")
        .bindparams(bindparam("ids", expanding=True)), {"ids": ids}).scalars())
    # Monitor end times decide linked prints; retain operator-finished jobs when
    # the monitor closed their print with an unknown end (the B11 selection).
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- static status list; printer ids are bound
    recent = db.execute(text(
        "WITH physical AS (SELECT id FROM printers WHERE id IN :ids AND wait_for_plate_clear IS TRUE) "
        "SELECT p.printer_id,p.id,p.ended_at,p.id,p.scheduled_job_id,s.archived_at FROM print_jobs p "
        f"LEFT JOIN education_submissions s ON s.job_id=p.scheduled_job_id WHERE p.printer_id IN :ids AND p.status IN {_ENDED} "
        "AND p.ended_at IS NOT NULL AND (s.archived_at IS NULL OR p.printer_id IN (SELECT id FROM physical)) "
        "UNION ALL SELECT j.printer_id,j.id,j.actual_end,NULL,j.id,s.archived_at FROM jobs j "
        "LEFT JOIN education_submissions s ON s.job_id=j.id "
        f"WHERE j.printer_id IN :ids AND j.status IN {_ENDED} AND j.actual_end IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM print_jobs p WHERE p.scheduled_job_id=j.id AND p.ended_at IS NOT NULL) "
        "AND (s.archived_at IS NULL OR j.printer_id IN (SELECT id FROM physical))").bindparams(
            bindparam("ids", expanding=True)), {"ids": ids}).all()
    latest = {}
    for pid, identifier, raw, print_id, job_id, archived_at in recent:
        ended = as_utc(raw)
        if ended is None:
            if strict:
                raise ValueError("Unknown print end")
            continue
        # Only the ordering key and a physical end survive archival.
        candidate = FinishedPrint(ended, identifier, print_id is not None, archived_at is not None,
                                  print_id if archived_at is None else None, job_id if archived_at is None else None)
        if pid not in latest or candidate[:3] > latest[pid][:3]:
            latest[pid] = candidate
    return waiting, latest, busy


def current_plate_confirmations(db, printers, actor, *, strict=False, stored=None):
    """Current confirmations for the writer and physical state, without exposing job details."""
    from core.controlled_parts import any_read_restrictions
    from core.rbac import get_org_scope
    from modules.printers.integration_floor import visible_clauses

    ids = [p.id for p in printers]
    if not ids:
        return {}
    clauses, params = visible_clauses(actor, get_org_scope(actor), any_read_restrictions(db), 'j')
    if stored is None:
        stored = stored_plate_clear_times(db, ids, actor)
    known = {pid: as_utc(at) for pid, at in stored.items()}
    # A confirmation can become hidden on archive. Its time still counts for an opted-in bed.
    physical = [p.id for p in printers if getattr(p, "wait_for_plate_clear", False)]
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- source-owned visibility clauses; every value is bound
    rows = db.execute(text(
        "SELECT e.printer_id,e.occurred_at FROM job_timeline_events e JOIN jobs j ON j.id=e.job_id "
        "WHERE e.printer_id IN :ids AND e.kind='bed_clear_confirmed' "
        "AND (e.printer_id IN :physical OR (" + ' AND '.join(clauses) + "))")
        .bindparams(bindparam('ids', expanding=True), bindparam('physical', expanding=True)),
        {**params, 'ids': ids, 'physical': physical})
    for pid, raw in rows:
        at = as_utc(raw)
        if at is not None and (known.get(pid) is None or at > known[pid]):
            known[pid] = at
    starts = db.execute(text(
        "SELECT printer_id,actual_start FROM jobs WHERE printer_id IN :ids AND actual_start IS NOT NULL "
        "UNION ALL SELECT printer_id,started_at FROM print_jobs WHERE printer_id IN :ids AND started_at IS NOT NULL")
        .bindparams(bindparam('ids', expanding=True)), {'ids': ids})
    for pid, raw in starts:
        begun = as_utc(raw)
        confirmed = known.get(pid)
        if confirmed is None:
            continue
        # Some starts are recorded to the second. Within that second the
        # unattended path cannot prove which event happened first.
        if strict and (begun is None or begun >= confirmed.replace(microsecond=0)):
            del known[pid]
        elif begun is not None and begun > confirmed:
            del known[pid]
    return known


def plate_clear_states(db, printers, actor, *, selection=None, include_candidate=True, order=None, now=None,
                       print_plan=None, stored=None, settings=None, schedules=None, sending=None):
    """Reader-owned job visibility and names; physical plate state needs no job name.

    Optional settings map keys to raw stored text."""
    from core.controlled_parts import any_read_restrictions
    from core.display_names import display_names
    from core.printer_display_facts import may_read
    from core.rbac import get_org_scope
    from modules.printers.integration_floor import visible_clauses

    from core.scheduler_settings import auto_dispatch_enabled, is_in_quiet_hours
    from modules.printers.dispatch_loading import preview_jobs
    from modules.printers.dispatch_support import automatic_dispatch_unsupported_reason

    from modules.jobs.services import load_job_order, not_before
    now = now or not_before.now_utc()
    printer_ids = [p.id for p in printers]

    def current_order():
        # Most fleet reads have neither waiting jobs nor a dispatch preview.
        nonlocal order
        if order is None:
            order = load_job_order(db, now, printer_ids=printer_ids, print_plan=print_plan, settings=settings)
        return order

    legacy, latest, busy = selection or select_plate_clear(db, printer_ids, order_factory=current_order, now=now)
    waiting = dict(legacy)
    if stored is None and settings is not None:
        stored = stored_plate_clear_times(db, printer_ids, actor, settings)
    cleared = current_plate_confirmations(db, printers, actor, stored=stored)
    needed = {}
    preview = []
    if include_candidate and sending is None:
        sending = auto_dispatch_enabled(db, settings=settings)
    for printer in printers:
        pid = printer.id
        active = (pid in busy or is_printing_state(printer.gcode_state)
                  or str(printer.gcode_state or '').strip().upper() in ('PAUSE', 'PAUSED'))
        last = latest.get(pid)
        confirmed = cleared.get(pid)
        needed[pid] = not active and (pid in legacy or (last is not None and
                       (confirmed is None or confirmed < last.ended)))
        if (include_candidate and needed[pid] and getattr(printer, "wait_for_plate_clear", False) and pid not in legacy
                and printer.is_active and sending
                and not automatic_dispatch_unsupported_reason(printer)):
            preview.append(printer)
    if preview and not is_in_quiet_hours(db, None, settings):
        from core.printer_maintenance import enrich_maintenance
        enrich_maintenance(db, preview, settings)
        ids = {p.id for p in preview if p.maintenance['state'] != 'hold'}
        if ids:
            waiting.update(preview_jobs(db.connection(), ids, order=current_order(), now=now, schedules=schedules))

    visible = set()
    names = {}
    job_ids = set(waiting.values()) | {row.job_id for row in latest.values() if row.job_id is not None}
    if job_ids and may_read(actor, 'jobs'):
        clauses, params = visible_clauses(actor, get_org_scope(actor), any_read_restrictions(db), 'j')
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- source-owned visibility clauses; every value is bound
        visible = set(db.execute(text('SELECT j.id FROM jobs j WHERE j.id IN :ids AND ' + ' AND '.join(clauses))
            .bindparams(bindparam('ids', expanding=True)), {**params, 'ids': list(job_ids)}).scalars())
        names = display_names(db, 'job', [jid for jid in waiting.values() if jid in visible], actor,
                              visibility_checked=True)
    result = {}
    for printer in printers:
        last = latest.get(printer.id)
        visible_end = last and not last.archived and (last.job_id is None or last.job_id in visible)
        job_id = waiting.get(printer.id)
        result[printer.id] = {
            'needed': needed[printer.id],
            'has_waiting_job': job_id is not None,
            'releases_job': {'id': job_id, 'name': names[job_id]} if job_id in names else None,
            'last_print_ended_at': last.ended if visible_end else None,
        }
    return result


def automatic_plate_wait(conn, printer_id):
    """Read physical state on the dispatch connection, including at locked admission."""
    from sqlalchemy.orm import Session
    from modules.printers.models import Printer
    with Session(bind=conn) as db:
        printer = db.get(Printer, printer_id)
        if printer is not None and printer.wait_for_plate_clear:
            return plate_clear_states(db, [printer], {"role": "admin", "group_id": None},
                                      include_candidate=False)[printer_id]["needed"]
    return False


def record_plate_clear(db, printer, actor) -> Optional[datetime]:
    """Record the confirmation for `printer`; the caller commits.

    Returns its time, or None when there is nothing to confirm: the printer is printing or
    paused, it has no finished print, or that print belongs to another organization.
    """
    state = str(printer.gcode_state or "").strip().upper()
    if is_printing_state(printer.gcode_state) or state in ("PAUSE", "PAUSED"):
        return None
    if not check_org_access(actor, printer.org_id):
        return None
    _, latest, busy = select_plate_clear(db, [printer.id])
    if printer.id in busy or printer.id not in latest:
        return None
    last = latest[printer.id]
    ended, print_id, job_id = last.ended, last.print_id, last.job_id
    from core.controlled_parts import allowed
    org_id = printer.org_id
    if job_id is not None:
        job = db.execute(text("SELECT charged_to_org_id FROM jobs WHERE id=:id"), {"id": job_id}).first()
        if job is None or not check_org_access(actor, job[0]) or not allowed(db, "job", job_id, actor):
            return None
        org_id = job[0]
    known = current_plate_confirmations(db, [printer], actor).get(printer.id)
    if known is not None and known >= ended:
        return known
    now = datetime.now(timezone.utc)
    user_id = actor.get("id") if isinstance(actor, dict) and type(actor.get("id")) is int else None
    token_id = actor.get("_token_id") if isinstance(actor, dict) and type(actor.get("_token_id")) is int else None
    if job_id is not None:
        db.execute(text(
            "INSERT INTO job_timeline_events(id,job_id,printer_id,org_id,kind,detail,actor_user_id,actor_token_id,occurred_at) "
            "VALUES(:id,:job,:printer,:org,'bed_clear_confirmed',:detail,:user,:token,:at)"),
            {"id": uuid.uuid4().hex, "job": job_id, "printer": printer.id, "org": org_id,
             "detail": json.dumps({"source": "plate_cleared", "waiting_job": False}),
             "user": user_id, "token": token_id, "at": now})
    else:
        # Use the stored creation value, as display facts do, to guard against reused ids.
        created_at = db.execute(text("SELECT created_at FROM printers WHERE id=:p"), {"p": printer.id}).scalar_one()
        db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,:value) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value"),
                   {"key": plate_clear_key(printer.id), "value": json.dumps({"at": now.isoformat(),
                    "print_job_id": print_id, "org_id": org_id, "printer_created_at": str(created_at)})})
    details = {"printer_id": printer.id, "actor_token_id": token_id}
    if print_id is not None or job_id is not None:
        details.update(print_job_id=print_id, job_id=job_id)
    log_audit(db, "printer.plate_clear_confirmed", "printer", printer.id, details)
    from modules.printers.idle_start import remember
    remember(db, printer, actor, now)
    return now
