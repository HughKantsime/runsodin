"""Display facts for already-visible jobs: nozzle/slot selections and what each job is waiting for."""
import json
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import set_committed_value
from core.rbac import check_org_access
from core.printer_display_facts import read_facts, may_read, nozzle_side


def recovery_printers(db, printers, actor):
    """Only point an admin to a retained claim within their recovery authority."""
    from sqlalchemy import column, func, table
    from core.controlled_parts import allowed
    from core.dispatch_claim_schema import PrinterDispatchClaim as Claim
    from core.dispatch_receipt_schema import DispatchAttemptReceipt as Receipt
    from core.dispatch_recovery import capture, authorized
    from core.rbac import is_scoped_token, token_scope_granted
    from core.rbac_policy import action_roles
    from modules.jobs.models import Job
    if not printers or actor.get('role') != 'admin':
        return set()
    if is_scoped_token(actor) and not all(token_scope_granted(actor.get('_token_scopes', []), scope)
                                          for scope in ('read:printers', 'write:printers')):
        return set()
    # A failed hint query must leave the caller's transaction usable on PostgreSQL.
    try:
        with db.begin_nested():
            if actor.get('group_id') is not None and 'admin' not in action_roles(db, 'printers.dispatch_recovery'):
                return set()
            # Accepted claims stay in place until the monitor sees the print end.
            prints = table('print_jobs', column('id'), column('printer_id'), column('scheduled_job_id'),
                           column('ended_at'), column('status'))
            active_print = (db.query(Receipt.claim_token)
                            .join(prints, prints.c.id == Receipt.observed_print_job_id)
                            .join(Job, Job.id == prints.c.scheduled_job_id)
                            .filter(Claim.state == 'accepted', Receipt.claim_token == Claim.token,
                                    Job.id == Claim.job_id, Job.hold.is_not(True),
                                    prints.c.printer_id == Claim.printer_id, prints.c.ended_at.is_(None),
                                    func.lower(prints.c.status).not_in(('completed', 'cancelled', 'failed')))
                            .exists())
            claimed = db.query(Claim.printer_id).filter(Claim.printer_id.in_(printers), ~active_print).all()
    except Exception:
        return set()
    result = set()
    for (printer_id,) in claimed:
        try:
            with db.begin_nested():
                evidence = capture(db, printer_id, actor, authority_only=True)
                if not evidence or not evidence['claim'] or not evidence['job']:
                    continue
                authorized(db, evidence, actor)
                permitted = allowed(db, 'job', evidence['job']['id'], actor)
            if permitted:
                result.add(printer_id)
        except Exception:
            continue
    return result


_recovery_printers = recovery_printers


def add_order_labels(db, jobs, actor):
    from modules.orders.services import visible_order_labels
    labels = visible_order_labels(db, {j.order_item_id for j in jobs if j.order_item_id is not None}, actor)
    for job in jobs:
        job.order_id, job.order_label = labels.get(job.order_item_id, (None, None))


def with_order_label(db, job, actor):
    """Job writes return the updated row without the queue's other display facts."""
    add_order_labels(db, [job], actor)
    return job


def enrich_job_facts(db, jobs, actor, *, include_next=False, settings=None):
    """Enrich visible jobs with display facts. Optional settings map keys to raw stored text."""
    from sqlalchemy import or_
    from modules.printers.models import Printer
    from modules.jobs.pinning import job_pin, preload_pin_printer_states
    from modules.printers.printer_models import bambu_nozzle_count
    from modules.jobs.waiting_reason import add_waiting_reasons, may_lack_a_printer
    add_order_labels(db, jobs, actor)
    # Pins may differ from the current assignment. Load both before filtering
    # display visibility so pin issues retain inactive/inaccessible/missing states.
    ids = {pid for j in jobs for pid in (j.printer_id, job_pin(j))} - {None}
    # A pending job may be waiting for a printer that can run it: the same single
    # printer read then also brings every active printer (still one read per list).
    fleet = any(may_lack_a_printer(job) for job in jobs)
    wanted = or_(Printer.id.in_(ids), Printer.is_active.is_(True)) if fleet else Printer.id.in_(ids)
    loaded = db.query(Printer).options(selectinload(Printer.filament_slots)).filter(wanted).all() if ids or fleet else []
    from modules.jobs import real_print_times
    print_plan = real_print_times.load(db, [p.id for p in loaded]) if loaded else real_print_times.Plan()
    printers = [p for p in loaded if p.id in ids]
    by_id = {p.id: p for p in printers}
    # JobResponse also expands the assigned printer. Seed that relationship
    # without marking it dirty or issuing another lazy read during serialization.
    for job in jobs:
        set_committed_value(job, 'printer', by_id.get(job.printer_id))
    printers = [p for p in printers if may_read(actor, 'printers')
                and (check_org_access(actor, p.org_id) or p.shared)]
    facts = read_facts(db, printers)
    visible = {p.id: p for p in printers}
    # Pick from the complete queues, then mark only rows visible on this page.
    # A hidden winner must never promote the next visible job.
    if include_next:
        from modules.printers.services import next_on_printers
        targets = {job.id: job.printer_id or job_pin(job) for job in jobs
                   if job.status in ('pending', 'scheduled', 'submitted')}
        picks = next_on_printers(db.connection(), set(targets.values()) & visible.keys(), print_plan=print_plan)
        for job in jobs:
            pick = picks.get(targets.get(job.id))
            job.next_on_printer = pick[1] if pick and pick[0] == job.id else None

    from modules.jobs.no_start import no_start_states
    from modules.jobs.print_failure import jobs_with_completed_reject
    blocked = jobs_with_completed_reject(db, [j.id for j in jobs if j.status == 'failed'])
    no_starts = no_start_states(db, jobs)
    from modules.printers.services import (CC2_DISPATCH_REFUSAL, dispatch_unsupported_reason,
                                           enrich_response_opt_ins, is_kobra_s1)
    enrich_response_opt_ins(db, [p for p in printers if p.api_type == 'elegoo_cc2'])
    scheduled = {job.printer_id for job in jobs if job.status == 'scheduled'}
    # Offer Dispatch for send-capable models even when a runtime gate currently refuses it.
    unavailable = {p.id for p in printers if p.id in scheduled and (
        not p.api_type or (not is_kobra_s1(p) and dispatch_unsupported_reason(p, check_rack=False)))}
    recovery = _recovery_printers(db, list(visible), actor)
    # The recovery savepoints invalidate the session pin cache. Seed it from the
    # unfiltered batch after those reads, before waiting reasons and serialization.
    preload_pin_printer_states(db, ids, by_id.values())
    for job in jobs:
        job.outcome_correction_blocked = job.id in blocked
        job.dispatch_unavailable = job.printer_id in unavailable
        # The scheduler never books the stock CC2. Offer its manual send on assigned pending jobs.
        assigned = visible.get(job.printer_id)
        job.experimental_manual_dispatch = bool(assigned and assigned.api_type == 'elegoo_cc2'
                                                and job.status in ('pending', 'scheduled'))
        job.experimental_dispatch_disabled_reason = (
            CC2_DISPATCH_REFUSAL.partition(': ')[2]
            if job.experimental_manual_dispatch and not assigned.experimental_send_jobs else None)
        job.no_start_state = no_starts.get(job.id)
        job.printer_has_dispatch_claim = job.printer_id in recovery
        job.ams_slot_nozzles = []
        printer_id = job.printer_id or job_pin(job)
        printer = visible.get(printer_id)
        if printer is None or bambu_nozzle_count(printer.machine_type or printer.model) != 2:
            continue
        mapping = job.ams_mapping
        if isinstance(mapping, str):
            try:
                mapping = json.loads(mapping)
            except ValueError:
                continue
        if not isinstance(mapping, list):
            continue
        bindings = facts.get(printer_id, {}).get('slot_extruders', {})
        for source, tray in enumerate(mapping):
            if type(tray) is int and 0 <= tray < 24:
                extruder = bindings.get(str(tray + 1))
                job.ams_slot_nozzles.append({'source_index': source, 'slot_number': tray + 1,
                    'nozzle': nozzle_side(extruder)})
    from core.attended_hours import completed_deadline, compute_finish_facts, get_attended_hours
    from core.farm_time import farm_zone_source
    from modules.printers.services import running_job_ends

    attended_cfg = get_attended_hours(db, settings=settings)
    zone_name = farm_zone_source(db, settings=settings)[0]
    printing_pairs = [
        (j.id, j.printer_id)
        for j in jobs
        if getattr(j.status, "value", j.status) == "printing"
    ]
    live_ends = running_job_ends(db, printing_pairs) if printing_pairs else {}
    active_statuses = ("pending", "scheduled", "printing", "paused")
    for job in jobs:
        status_val = getattr(job.status, "value", job.status)
        job.expected_end = live_ends.get(job.id, job.scheduled_end)
        if status_val in active_statuses:
            dur_h = print_plan.hours(job.printer_id or job_pin(job), job.effective_duration)
            if dur_h is None and job.scheduled_start is not None and job.scheduled_end is not None:
                s = job.scheduled_start
                e = job.scheduled_end
                if (s.tzinfo is None) != (e.tzinfo is None):
                    from datetime import timezone as _tz
                    s = s.replace(tzinfo=_tz.utc) if s.tzinfo is None else s.astimezone(_tz.utc)
                    e = e.replace(tzinfo=_tz.utc) if e.tzinfo is None else e.astimezone(_tz.utc)
                dur_h = max(0.0, (e - s).total_seconds() / 3600.0)
            finish_info = compute_finish_facts(job.expected_end, job.due_date, dur_h, attended_cfg, zone_name)
        else:
            finish_info = {"finish_attended": None, "ready_at": None,
                           "deadline_state": completed_deadline(status_val, job.actual_end, job.due_date)}
        job.finish_attended = finish_info["finish_attended"]
        job.ready_at = finish_info["ready_at"]
        job.deadline_state = finish_info["deadline_state"]
    return add_waiting_reasons(db, jobs, actor, settings=settings, print_plan=print_plan,
                               active_printers=[p for p in loaded if p.is_active is True] if fleet else None)
