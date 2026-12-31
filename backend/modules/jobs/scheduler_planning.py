"""Capacity planning and guarded assignment for the scheduler."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Tuple
from sqlalchemy import literal_column, text
from sqlalchemy.orm import Session
from core.base import JobStatus
from core import printer_availability
from core.printer_presence import heartbeat_time
from core.registry import registry
from core.scheduler_settings import auto_dispatch_enabled, get_skip_offline_hours
from core.order_production import prepare_job_write, reconcile_job_write
from modules.printers.models import Printer
from modules.jobs.models import Job
from modules.jobs import power_circuits, real_print_times
from modules.jobs.occupancy import booking_conflict, lock_booking_printer, sqlite_writer


def file_requirements(db, job_ids):
    """Use dispatch's selected file for both placement and pending-job explanations."""
    from core.dispatch_payload_selection import SELECTED_PRINT_FILE_JOIN_SQL
    from sqlalchemy import bindparam
    if not job_ids:
        return {}
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- only the canonical constant join is interpolated; job IDs are bound
    rows = db.execute(text(f"""
        SELECT j.id, pf.printer_model, pf.nozzle_diameter, pf.id AS file_id, s.id AS submission_id,
               pf.org_id AS file_org, m.org_id AS model_org
        FROM jobs j
        LEFT JOIN models m ON m.id=j.model_id
        LEFT JOIN education_submissions s ON s.job_id=j.id
        LEFT JOIN print_files pf ON {SELECTED_PRINT_FILE_JOIN_SQL}
        WHERE j.id IN :ids
    """).bindparams(bindparam("ids", expanding=True)), {"ids": job_ids})
    return {row.id: row for row in rows}


def nozzle_wait(required, checks, *, loaded_only=False):
    """A printer passing this check but lacking a free slot means capacity is the issue."""
    if not checks or None in checks.values():
        return None
    sizes = {size for report in checks.values() for size in report.split(', ')}
    installed = ', '.join(sorted(sizes, key=float))
    required = f'{float(required):g}'
    nozzle = {"required": required, "installed": installed}
    printers = "Matching printers"
    if loaded_only:
        nozzle["scope"] = "loaded"
        printers = "The matching printers that have the filament loaded"
    return {"detail": f"This file was sliced for a {required} mm nozzle. {printers} have {installed} mm installed.",
            "nozzle": nozzle}


def plug_wake_failed(printer):
    if printer.plug_wake_failed_at is None:
        return False
    seen = heartbeat_time(printer.last_seen)
    return seen is None or seen < heartbeat_time(printer.plug_wake_failed_at)


def _long_offline(printer, now, hours):
    if not hours or printer.last_seen is None:
        return False
    if printer.plug_type and printer.plug_auto_on is True and not plug_wake_failed(printer):
        return False
    seen = heartbeat_time(printer.last_seen)
    return seen is not None and heartbeat_time(now) - seen > timedelta(hours=hours)


class LicenseSelectionChanged(RuntimeError):
    """An assigned printer left the license selection before this run committed."""


@dataclass
class _Candidate:
    job: Job
    education_context: Optional[dict]
    approved_printer_id: Optional[int]
    payload_snapshot: Optional[dict]
    fit: Optional[dict] = None
    blocked_windows: dict = field(default_factory=dict)
    hours_refusals: dict = field(default_factory=dict)
    circuit_refusals: dict = field(default_factory=dict)
    nozzle_checks: dict = field(default_factory=dict)
    cache: dict = field(default_factory=dict)


def _slot_capacity(options, taken_job=None, taken_printer=None):
    """Maximum simultaneous starts, optionally after removing one job and printer."""
    owners = {}

    def place(job, seen):
        for printer in options[job]:
            if printer == taken_printer or printer in seen:
                continue
            seen.add(printer)
            if printer not in owners or place(owners[printer], seen):
                owners[printer] = job
                return True
        return False

    for job in options:
        if job != taken_job:
            place(job, set())
    return len(owners)


def _attended_fits(waiting):
    """Each job's preferred fit that preserves the most starts at the earliest slot."""
    fits = [[fit for _, fit, _ in c.cache.values() if fit] for c in waiting]
    slot = min(f["job_start_slot"] for row in fits for f in row)
    options = {i: {f["printer_id"]: f for f in row if f["job_start_slot"] == slot} for i, row in enumerate(fits)}
    capacity = _slot_capacity(options)
    for i, choices in options.items():
        for fit in sorted(choices.values(), key=lambda f: f["score"], reverse=True):
            if 1 + _slot_capacity(options, i, fit["printer_id"]) == capacity:
                yield i, fit
                break


def _attended_candidates(jobs, education_ids, prepare, find_fit, standing, printer_states, now, print_plan):
    """Fill only generic slots, one at a time, against the last accepted assignment."""
    from modules.jobs.scheduler_job_order import age_cutoff, age_key

    cutoff = age_cutoff(now)

    def rank(job, fit):
        clear = printer_states[fit["printer_id"]].printer.bed_clear_minutes
        hours = print_plan.hours(fit["printer_id"], job.known_duration)
        return (*age_key(job, cutoff), hours is None, standing(fit["start_time"], hours, clear))

    generic = (job for job in jobs if job.id not in education_ids)
    following = next(generic, None)
    waiting = []
    skipped = set()

    def window(priority):
        nonlocal following
        for candidate in waiting:
            yield candidate.job, candidate
        while following is not None and following.effective_priority == priority:
            original = following
            following = next(generic, None)
            yield original, prepare(original)

    for job in jobs:
        if job.id in education_ids:
            candidate = prepare(job)
            if candidate is not None:
                find_fit(candidate)
            yield candidate
            continue
        if job.id in skipped:
            continue
        ready = []
        for original, candidate in window(job.effective_priority):
            if candidate is not None:
                find_fit(candidate)
            if candidate is None or not candidate.fit:
                # Return skips immediately, but consume their own queue positions
                # so a later skip cannot move an Education job ahead of this slot.
                skipped.add(original.id)
                yield candidate
                continue
            ready.append(candidate)
            if len(ready) == 25:
                break
        waiting = ready
        if job.id in skipped or not waiting:
            continue
        winner, fit = min(_attended_fits(waiting), key=lambda pair: rank(waiting[pair[0]].job, pair[1]))
        candidate = waiting.pop(winner)
        candidate.fit = fit
        yield candidate


class SchedulerPlanning:
    def run(self, db: Session, start_date: Optional[datetime] = None) -> "SchedulerResult":
        """Run once; if the license selection changed under the run, discard it and run again once."""
        for attempt in range(2):
            try:
                return self._run_once(db, start_date)
            except LicenseSelectionChanged:
                db.rollback()
        from modules.jobs.scheduler import SchedulerResult
        result = SchedulerResult(success=False)
        result.errors.append('The license selection changed during scheduling; nothing was scheduled. Run the scheduler again.')
        return result

    def _run_once(self, db: Session, start_date: Optional[datetime] = None) -> "SchedulerResult":
        """
        Run the scheduler on all pending jobs.

        Args:
            db: Database session
            start_date: Scheduling horizon start (defaults to now)

        Returns:
            SchedulerResult with assignments and metrics
        """
        from modules.jobs.scheduler import (SKIP_MESSAGES, SchedulerResult, PrinterState, SlotAssignment,
            _printer_authority, evaluate_submission_compatibility, needs_person_between_jobs)
        result = SchedulerResult(success=True)
        from core import license_lock
        if license_lock.enabled():
            # Start from a clean transaction boundary: no lock the caller holds (the
            # policy row in particular) is carried into this run's job-row locking.
            db.commit()

        self.sending = auto_dispatch_enabled(db)
        # Default start to now, rounded up to next slot
        planning_now = start_date or datetime.now(timezone.utc)
        if start_date is None:
            start_date = self._round_up_to_next_slot(planning_now)

        # All generic production parents are locked in one sorted batch before
        # cleanup or assignment can dirty a child. Education keeps its own CAS.
        candidates = list(db.execute(text("""
            SELECT id FROM jobs WHERE status IN ('pending','scheduled')
        """)).scalars())
        generic_ids = [identifier for identifier in candidates if not self._is_education_job(db, identifier)]
        production_orders = prepare_job_write(db, generic_ids) if generic_ids else []


        # Calculate total slots in horizon
        total_slots = self.config.horizon_days * 24 * (60 // self.slot_minutes)

        # Load printers
        raw_authorities = {
            row.id: _printer_authority(row.org_id, row.shared, row.is_active)
            for row in db.execute(text('SELECT id,org_id,shared,is_active FROM printers'))
        }
        from core import printer_reservations as calendar
        horizon_end = self._slot_to_time(total_slots, start_date)
        reservations = calendar.windows(db, raw_authorities, start_date, horizon_end)
        schedules = printer_availability.load(db, raw_authorities, start_date, horizon_end)
        self.print_plan = result.print_plan = real_print_times.load(db, raw_authorities)
        power = power_circuits.PlanningLoad(db, planning_now, self.print_plan)
        circuits = power.circuits
        displaced = self._displaced_bookings(db, candidates, reservations, schedules, planning_now, power)
        released = self._cleanup_stale_schedules(db, candidate_ids=candidates, displaced=displaced,
                                                 power=power, parents_prepared=True)
        claimed_printers = set(db.execute(text('SELECT printer_id FROM printer_dispatch_claims')).scalars())
        from core.printer_maintenance import hold_reason
        from modules.printers.services import automatic_dispatch_unsupported_reason as dispatch_unsupported_reason
        from modules.printers.services import dispatch_refusal

        def scheduling_refusal(printer):
            return dispatch_unsupported_reason(printer) or dispatch_refusal(db, printer.id, printer.api_type)

        printers = [p for p in db.query(Printer).filter(Printer.is_active.is_(True)).all()
                    if raw_authorities.get(p.id) is not None and p.id not in claimed_printers
                    and not hold_reason(db, p.id) and not scheduling_refusal(p)]
        from core import license_lock
        if license_lock.enabled():
            # New work goes only to printers in the license selection. Jobs pinned
            # to a locked printer stay pending; they are never moved elsewhere.
            # A plain stored read (no reconcile, no lock): the policy row is locked
            # only by the final check, after this run's job-row locks.
            policy = license_lock.stored_snapshot(db)
            if policy is not None:
                printers = [p for p in printers if license_lock.printer_allowed(policy, p.id, 'N')]
        if not printers:
            # Stale cleanup may have made an atomic Education lifecycle
            # correction even when there is no printer available for new work.
            if released:
                reconcile_job_write(db, production_orders)
            result.success = False
            result.errors.append("No active printers found")
            from modules.jobs.not_before import sql_cutoff
            cutoff = sql_cutoff(self.automatic_at, db.get_bind().dialect.name) if self.automatic_at else None
            eligible = list(db.execute(text("SELECT id FROM jobs WHERE status='pending' AND hold IS FALSE "
                "AND (:manual OR not_before IS NULL OR not_before<=:cutoff) "
                "AND (charged_to_user_id IS NOT NULL OR submitted_by IS NOT NULL) "
                "AND NOT EXISTS (SELECT 1 FROM education_submissions s WHERE s.job_id=jobs.id)"),
                {"manual": cutoff is None, "cutoff": cutoff}).scalars())
            result.skipped_count = len(eligible)
            return self._finish_run(db, result, len(eligible),
                                    [(jid, "no_active_printers") for jid in eligible], released=released)
        
        # Initialize printer states
        printer_states: Dict[int, PrinterState] = {
            p.id: PrinterState(p, raw_authorities[p.id]) for p in printers
        }

        # Precompute the attended-slot mask once for printers that require manual starts.
        attended_enabled = self._attended_enabled()
        attended_mask = None
        if attended_enabled and any(needs_person_between_jobs(p, self.sending) for p in printers):
            from core.attended_hours import attended_intervals
            intervals = attended_intervals(
                start_date, horizon_end, self.config.attended_hours, self.config.attended_timezone
            )
            attended_mask = [False] * total_slots
            iv_idx = 0
            for slot in range(total_slots):
                slot_dt = self._slot_to_time(slot, start_date)
                if slot_dt.tzinfo is None:
                    slot_dt = slot_dt.replace(tzinfo=timezone.utc)
                while iv_idx < len(intervals) and intervals[iv_idx][1] <= slot_dt:
                    iv_idx += 1
                if iv_idx < len(intervals) and intervals[iv_idx][0] <= slot_dt < intervals[iv_idx][1]:
                    attended_mask[slot] = True
        
        # Material routing (scheduler_materials): one slots query and one jobs query per run.
        from modules.jobs.scheduler_materials import MaterialPlan
        material_plan = MaterialPlan.load(db, printer_states)

        usage_map = self._booked_capacity(db, printer_states, planning_now, start_date, total_slots, result.errors)

        # Keep their bookings and materials for explaining skips, but never offer
        # these printers to the assignment search (including attended ordering).
        offline_hours = get_skip_offline_hours(db)
        offline_states = {}
        if offline_hours:
            presence_now = self.automatic_at or datetime.now(timezone.utc)
            for printer in printers:
                if _long_offline(printer, presence_now, offline_hours):
                    offline_states[printer.id] = printer_states.pop(printer.id)

        # Get pending jobs to schedule
        from modules.jobs.scheduler_job_order import ORM_QUEUE_ORDER, load_job_order, ordered_jobs
        pending = db.query(Job).filter(
            Job.status == JobStatus.PENDING,
            Job.hold.is_(False),
            Job.id.in_(candidates)
        ).order_by(ORM_QUEUE_ORDER).populate_existing()
        if self.automatic_at is not None:
            # Manual runs may book a future start. Automatic runs wait until it is due.
            pending = pending.filter(Job.not_before.is_(None) | (Job.not_before <= self.automatic_at))
        postgres = db.get_bind().dialect.name == 'postgresql'
        if postgres:
            # Edits may commit during the unlocked fit search. Accept the fit
            # only for the same job version that supplied its planning inputs.
            job_version = literal_column("jobs.xmin::text")
            rows = pending.add_columns(job_version).all()
            versions = {job.id: version for job, version in rows}
            pending_jobs = [job for job, _ in rows]
        else:
            pending_jobs = pending.all()
        
        education_ids = set(db.execute(text("SELECT job_id FROM education_submissions")).scalars())
        order = load_job_order(db, planning_now, hours=self.config.attended_hours or {}, zone=self.config.attended_timezone)
        # Attended finishes depend on the actual slot. Preserve native queue ties until the fit search.
        pending_jobs = ordered_jobs(db, pending_jobs, education_ids, mode="queue" if order.standing else order.mode)

        requirements = file_requirements(db, [job.id for job in pending_jobs])
        # One transaction can book several destinations. If every job has a
        # pin, avoid contending on circuits none of those jobs can use.
        from modules.jobs.pinning import job_pin
        targets = {job_pin(job) if job.id not in education_ids else None for job in pending_jobs}
        booking_printers = printer_states if None in targets else printer_states.keys() & targets

        # Record outcomes only for jobs ultimately left pending and not held.
        skipped = []
        # Schedule each job
        education_policy = registry.get_provider("EducationPolicyProvider")
        from core.farm_time import farm_zone
        zone = farm_zone(db) if reservations else None
        members = calendar.memberships(db, pending_jobs) if reservations else {}

        def prepare(job):
            assigned = db.get(Printer, job.printer_id) if job.printer_id is not None else None
            unsupported = scheduling_refusal(assigned) if assigned is not None else None
            if unsupported:
                result.skipped_count += 1
                skipped.append((job.id, 'printer_dispatch_unsupported'))
                result.errors.append(unsupported)
                return None
            if job.effective_duration is None:
                result.skipped_count += 1
                skipped.append((job.id, "unknown_quantity"))
                result.errors.append(f'Could not schedule job {job.id}: quantity is unknown')
                return None
            education_context = None
            approved_printer_id = None
            if self._is_education_job(db, job.id):
                if education_policy is None:
                    result.skipped_count += 1
                    skipped.append((job.id, "policy_unavailable"))
                    result.errors.append(
                        f"Could not schedule Education job {job.id}: policy unavailable"
                    )
                    return None
                education_context = education_policy.scheduler_context(db, job_id=job.id)
                if not education_context:
                    result.skipped_count += 1
                    skipped.append((job.id, "policy_context_unavailable"))
                    result.errors.append(
                        f"Could not schedule Education job {job.id}: policy context unavailable"
                    )
                    return None
                if not education_context.get("authorized"):
                    power.recheck(db, booking_printers)
                    changed = education_policy.reconcile_schedule_denial(
                        db,
                        submission_id=int(education_context["id"]),
                        job_id=job.id,
                        expected_revision=int(education_context["lifecycle_revision"]),
                        reason="scheduler_policy_denied",
                    )
                    if changed:
                        self._mark_reconciled_job(job)
                    result.skipped_count += 1
                    skipped.append((job.id, "policy_denied"))
                    result.errors.append(
                        f"Could not schedule Education job {job.id}: policy denied"
                    )
                    return None
                approved_printer_id = int(education_context["approved_printer_id"])
                compatibility = evaluate_submission_compatibility(
                    db,
                    org_id=int(education_context["org_id"]),
                    print_file_id=int(education_context["print_file_id"]),
                    printer_id=approved_printer_id,
                )
                if not compatibility or not compatibility.get("compatible"):
                    reason = self._compatibility_denial_reason(compatibility)
                    power.recheck(db, booking_printers)
                    changed = education_policy.reconcile_schedule_denial(
                        db,
                        submission_id=int(education_context["id"]),
                        job_id=job.id,
                        expected_revision=int(education_context["lifecycle_revision"]),
                        reason=reason,
                    )
                    if changed:
                        self._mark_reconciled_job(job)
                    result.skipped_count += 1
                    skipped.append((job.id, "compatibility_denied"))
                    result.errors.append(
                        f"Could not schedule Education job {job.id}: {reason}"
                    )
                    return None

            # Generic specific-printer pin, chosen explicitly by a user and kept
            # across resets. A missing/inactive pinned printer leaves the job
            # pending with a visible reason (never placed elsewhere).
            # A deleted pin waits for a new choice (never retargeted onto a reused id);
            # a legacy unparseable target is no pin. The reason is the alert reason.
            from modules.jobs.pinning import job_issue, BLOCKING
            if education_context is None:
                pin, issue = job_pin(job), job_issue(db, job)
                from core.print_file_binding import job_file_id, target_printer
                bound = target_printer(db, job_file_id(db, job.model_id, job.print_file_id))
                if bound is not None:
                    if pin is not None and pin != bound:
                        result.skipped_count += 1
                        skipped.append((job.id, "upload_binding_mismatch"))
                        result.errors.append(f"Could not schedule job {job.id}: print file is bound to printer {bound}")
                        return None
                    approved_printer_id = bound
                if pin is not None:
                    approved_printer_id = pin
                if issue in BLOCKING:
                    result.skipped_count += 1
                    skipped.append((job.id, issue))
                    result.errors.append(
                        f"Could not schedule job {job.id}: pinned printer {pin if pin is not None else ''} is unavailable ({issue})")
                    return None

            payload_snapshot = None
            if education_context is None:
                from core.scheduler_payload_authority import capture
                payload_snapshot = capture(db, job.id)
                if payload_snapshot is None:
                    result.skipped_count += 1
                    skipped.append((job.id, "current_state_changed"))
                    result.errors.append(f'Could not schedule job {job.id}: payload authority could not be verified')
                    return None

            return _Candidate(job, education_context, approved_printer_id, payload_snapshot)

        def search(candidate, states, materials, *, blocked_windows=None, fit_cache=None):
            job = candidate.job
            file = requirements.get(job.id) if candidate.education_context is None else None
            return self._find_best_fit(
                job=job,
                printer_states=states,
                usage_map=usage_map,
                start_date=start_date,
                total_slots=total_slots,
                # Education already passed the provenance-aware compatibility
                # evaluator above. Its canonical aliases must not be rejected
                # by the legacy display-model string comparison; keep the pin.
                required_printer_model=file.printer_model if file else None,
                required_nozzle=file.nozzle_diameter if file else None,
                nozzle_checks=candidate.nozzle_checks if blocked_windows is not None else None,
                required_printer_id=candidate.approved_printer_id,
                material_plan=materials, reservations=reservations, members=members, blocked_windows=blocked_windows,
                attended_mask=attended_mask, fit_cache=fit_cache, schedules=schedules,
                circuits=circuits, circuit_refusals=candidate.circuit_refusals if blocked_windows is not None else None,
                hours_refusals=candidate.hours_refusals if blocked_windows is not None else None,
            )

        def find_fit(candidate):
            # The slot search records only windows that rejected an otherwise usable slot.
            candidate.blocked_windows.clear()
            candidate.fit = search(candidate, printer_states, material_plan, blocked_windows=candidate.blocked_windows,
                                   fit_cache=candidate.cache if order.standing else None)

        def offline_explains_skip(candidate):
            if candidate.approved_printer_id is not None:
                return candidate.approved_printer_id in offline_states
            if not offline_states:
                return False
            if not printer_states:
                return True
            # In a mixed fleet, check for a usable slot without changing the
            # material refusals recorded by the assignment search.
            materials = MaterialPlan(material_plan.mode, material_plan.needed, material_plan.loaded)
            return search(candidate, offline_states, materials) is not None

        if order.standing:
            work = _attended_candidates(pending_jobs, education_ids, prepare, find_fit,
                                        order.standing, printer_states, planning_now, self.print_plan)
        else:
            work = map(prepare, pending_jobs)
        for candidate in work:
            if candidate is None:
                continue
            if not order.standing:
                find_fit(candidate)
            job = candidate.job
            education_context = candidate.education_context
            approved_printer_id = candidate.approved_printer_id
            best_fit, blocked_windows = candidate.fit, candidate.blocked_windows
            if best_fit:
                printer = printer_states[best_fit["printer_id"]].printer
                # Hold the shared circuit lock outside the per-job savepoint.
                if not postgres:
                    sqlite_writer(db)
                power.recheck(db, booking_printers)
                # Roll back a refused attempt's row locks. Successful assignments
                # keep both rows locked until the run commits.
                attempt = db.begin_nested() if postgres else None
                if postgres:
                    if (lock_booking_printer(db, printer.id, skip_locked=True) is None
                            or power.joined_since_check(db, printer.id)):
                        attempt.rollback()
                        result.skipped_count += 1
                        skipped.append((job.id, "printer_busy"))
                        result.errors.append(f"Could not schedule job {job.id}: the printer's schedule is being changed")
                        continue
                    locked_version = (db.query(job_version).filter(Job.id == job.id)
                                      .with_for_update(skip_locked=True).scalar())
                    if locked_version is None:
                        attempt.rollback()
                        result.skipped_count += 1
                        skipped.append((job.id, "job_busy"))
                        result.errors.append(f"Could not schedule job {job.id}: job is being edited")
                        continue
                    if locked_version != versions[job.id]:
                        attempt.rollback()
                        result.skipped_count += 1
                        skipped.append((job.id, "current_state_changed"))
                        result.errors.append(f"Could not schedule job {job.id}: current state changed")
                        continue
                if self._slot_conflict_end(db, job.id, printer, best_fit, start_date, total_slots, schedules,
                                           circuits=circuits) is not None:
                    if attempt is not None:
                        attempt.rollback()
                    result.skipped_count += 1
                    skipped.append((job.id, "slot_taken"))
                    result.errors.append(f"Could not schedule job {job.id}: the printer slot is already booked")
                    continue
                if education_context is not None:
                    advanced = education_policy.advance_schedule(
                        db,
                        submission_id=int(education_context["id"]),
                        job_id=job.id,
                        printer_id=int(best_fit["printer_id"]),
                        expected_revision=int(education_context["lifecycle_revision"]),
                        planned_slot=(best_fit["start_time"], best_fit["end_time"], best_fit["match_score"]),
                    )
                    if not advanced:
                        if attempt is not None:
                            attempt.rollback()
                        result.skipped_count += 1
                        skipped.append((job.id, "revision_changed"))
                        result.errors.append(
                            f"Could not schedule Education job {job.id}: revision changed"
                        )
                        continue
                else:
                    from modules.jobs.not_before import sql_cutoff
                    from core.scheduler_payload_authority import assignment_guard
                    payload_guard, payload_parameters = assignment_guard(candidate.payload_snapshot)
                    # A concurrent start-time edit must also pass the automatic cutoff.
                    latest_start = sql_cutoff(best_fit['start_time'], db.get_bind().dialect.name)
                    if self.automatic_at is not None:
                        latest_start = min(latest_start, sql_cutoff(self.automatic_at, db.get_bind().dialect.name))
                    from modules.jobs.state_machine import transition_job
                    changed = transition_job(db, job.id, JobStatus.SCHEDULED, "scheduler",
                        extra_fields={"printer_id": best_fit['printer_id'], "scheduled_start": best_fit['start_time'],
                                      "scheduled_end": best_fit['end_time'], "match_score": best_fit['match_score']},
                        where=f"""hold IS FALSE
                          AND (not_before IS NULL OR not_before <= :planned_start)
                          AND quantity=:quantity
                          AND {payload_guard}
                          AND NOT EXISTS (SELECT 1 FROM printer_dispatch_claims dc WHERE dc.printer_id=:printer)
                          AND (charged_to_org_id=:tenant OR (charged_to_org_id IS NULL AND CAST(:tenant AS INTEGER) IS NULL))
                          AND EXISTS (SELECT 1 FROM printers p WHERE p.id=:printer
                            AND p.is_active=:enabled
                            AND (p.org_id=:owner OR (p.org_id IS NULL AND CAST(:owner AS INTEGER) IS NULL))
                            AND (p.shared=:sharing OR (p.shared IS NULL AND CAST(:sharing AS BOOLEAN) IS NULL))
                            AND (p.org_id IS NULL OR p.org_id=jobs.charged_to_org_id OR p.shared=:enabled))
                          AND NOT EXISTS (SELECT 1 FROM education_submissions s WHERE s.job_id=jobs.id)""",
                        params={'printer':best_fit['printer_id'], **payload_parameters, 'id': job.id,
                                'planned_start': latest_start,
                                'quantity':job.quantity, 'tenant':job.charged_to_org_id, 'enabled':True,
                                'owner':printer_states[best_fit['printer_id']].authority['org_id'],
                                'sharing':printer_states[best_fit['printer_id']].authority['stored_shared']}) or None
                    if changed is None:
                        if attempt is not None:
                            attempt.rollback()
                        db.expire(job)
                        result.skipped_count += 1
                        skipped.append((job.id, "current_state_changed"))
                        result.errors.append(f'Could not schedule job {job.id}: current state changed')
                        continue
                    db.expire(job)
                if attempt is not None:
                    attempt.commit()
                # Reserve projected capacity only after the database accepted it.
                self._apply_assignment(job=job, fit=best_fit,
                                       printer_states=printer_states, usage_map=usage_map, circuits=circuits,
                                       start_date=start_date, total_slots=total_slots)
                if education_context is not None:
                    # The Education policy already wrote this transition in SQL.
                    from modules.jobs.state_machine import align_identity
                    align_identity(job, JobStatus.SCHEDULED, printer_id=best_fit['printer_id'],
                                   scheduled_start=best_fit['start_time'], scheduled_end=best_fit['end_time'],
                                   match_score=best_fit['match_score'])

                # Track metrics
                result.scheduled_count += 1
                result.total_match_score += best_fit["match_score"]
                result.total_duration += job.effective_duration
                if best_fit["requires_setup"]:
                    result.setup_blocks += 1
                
                # Record assignment
                result.assignments.append(SlotAssignment(
                    printer_id=best_fit["printer_id"],
                    printer_name=best_fit["printer_name"],
                    job_id=job.id,
                    start_slot=best_fit["start_slot"],
                    end_slot=best_fit["end_slot"],
                    start_time=best_fit["start_time"],
                    end_time=best_fit["end_time"],
                    match_score=best_fit["match_score"]
                ))
            else:
                result.skipped_count += 1
                if offline_explains_skip(candidate):
                    duration = "1 hour" if offline_hours == 1 else f"{offline_hours} hours"
                    message = SKIP_MESSAGES["printer_offline_long"].format(duration=duration)
                    result.waiting_reasons[job.id] = message
                    result.skip_details[job.id] = {"reason": "printer_offline_long", "hours": offline_hours}
                    result.errors.append(f"Could not schedule job {job.id}: {message}")
                    # A literal: test_planner_skip_reasons_have_messages reads the reasons from the source.
                    skipped.append((job.id, "printer_offline_long"))
                    continue
                fixed = printer_states.get(approved_printer_id) if approved_printer_id is not None else None
                material_reason = material_plan.reason(job.id, fixed.name if fixed else None)
                if blocked_windows:
                    conflict = min(blocked_windows.values(), key=lambda row: row.ends_at)
                    message = SKIP_MESSAGES["printer_reserved"].format(until=calendar.end_clock(conflict, zone, planning_now))
                    result.waiting_reasons[job.id] = message
                    result.errors.append(f"Could not schedule job {job.id}: {message}")
                    skipped.append((job.id, "printer_reserved"))
                    continue
                denied = candidate.hours_refusals.values()
                if denied and all(denied):
                    too_long = all(r.code == "longer_than_available_hours" for r in denied)
                    skipped.append((job.id, "longer_than_available_hours" if too_long else "outside_available_hours"))
                    reason = "longer_than_available_hours" if too_long else "outside_available_hours"
                    result.skip_details[job.id] = {"reason": reason}
                    result.errors.append(f"Could not schedule job {job.id}: {SKIP_MESSAGES[reason]}")
                    continue
                if candidate.circuit_refusals:
                    name = next(iter(candidate.circuit_refusals.values()))
                    message = SKIP_MESSAGES["circuit_limit"].format(name=name)
                    result.waiting_reasons[job.id] = message
                    result.skip_details[job.id] = {"reason": "circuit_limit", "name": name}
                    result.errors.append(f"Could not schedule job {job.id}: {message}")
                    skipped.append((job.id, "circuit_limit"))
                    continue
                file = requirements.get(job.id)
                if file and (wait := nozzle_wait(file.nozzle_diameter, candidate.nozzle_checks,
                                                loaded_only=material_plan.refused_any(job.id))):
                    skipped.append((job.id, "nozzle_mismatch"))
                    result.errors.append(f"Could not schedule job {job.id} ({job.item_name}): {wait['detail']}")
                    continue
                skipped.append((job.id, "material_mismatch" if material_reason else "no_fit"))
                req = file.printer_model if file else None
                if material_reason:
                    result.errors.append(f"Could not schedule job {job.id} ({job.item_name}): {material_reason}")
                elif req:
                    result.errors.append(f"Could not schedule job {job.id} ({job.item_name}): requires {req} printer, none available")
                else:
                    result.errors.append(f"Could not schedule job {job.id}: {job.item_name}")
        
        def license_recheck():
            # Fresh check (deadline included) under the policy lock, taken last: after
            # the assignment and skipped-job alert row locks, the order printer
            # deletion uses (job rows, then policy). Held only to the commit.
            # A printer that left the selection discards the whole run.
            final = license_lock.locked_snapshot(db)
            if final is None or any(not license_lock.printer_allowed(final, a.printer_id, 'N')
                                    for a in result.assignments):
                raise LicenseSelectionChanged()
        # Reconcile in the same transaction as all generic state writes.
        reconcile_job_write(db, production_orders)
        return self._finish_run(db, result, len(pending_jobs), skipped, released=released,
                                before_commit=license_recheck if result.assignments and license_lock.enabled() else None)

    def _printing_windows(self, db, printer_id=None):
        from collections import defaultdict
        from core.attended_hours import printer_ready_at
        from core.printer_reservations import utc
        from modules.jobs.scheduler import needs_person_between_jobs

        rows = db.query(Printer, Job.scheduled_start, Job.scheduled_end).join(Job, Job.printer_id == Printer.id).filter(
            Job.status == JobStatus.PRINTING, Job.scheduled_start.isnot(None), Job.scheduled_end.isnot(None))
        if printer_id is not None:
            rows = rows.filter(Printer.id == printer_id)
        windows = defaultdict(list)
        for printer, start, end in rows:
            if self._attended_enabled() and needs_person_between_jobs(printer, self.sending):
                end = printer_ready_at(end, self.config.attended_hours, self.config.attended_timezone,
                                       bed_clear_minutes=printer.bed_clear_minutes)
            windows[printer.id].append((utc(start), utc(end) if end is not None else datetime.max))
        return windows

    def _displaced_bookings(self, db, candidate_ids, reservations, schedules, now, power=None):
        """Lock and recheck bookings displaced by a reservation, missed window or running print."""
        from core import printer_reservations as calendar

        printing = self._printing_windows(db)
        circuits = power.circuits if power else {}
        calendar_printers = reservations.keys() | printing.keys() | schedules.keys()
        printers = calendar_printers | circuits.keys()
        if not printers:
            return set()
        scheduled = db.query(Job).filter(Job.id.in_(candidate_ids), Job.status == JobStatus.SCHEDULED,
            Job.printer_id.in_(printers), Job.scheduled_start.isnot(None), Job.scheduled_end.isnot(None))
        candidates = scheduled.order_by(Job.id).all()
        members = calendar.memberships(db, candidates) if reservations else {}

        def conflict(job, windows, groups, runs, schedule):
            start, finish = calendar.utc(job.scheduled_start), calendar.utc(job.scheduled_end)
            hours = self.print_plan.hours(job.printer_id, job.known_duration)
            if hours:
                finish = max(finish, start + timedelta(hours=hours))
            if any(began < finish and start < ready for began, ready in runs):
                return True
            if schedule:
                if start > calendar.utc(now):
                    refused = printer_availability.refusal(schedule, start, finish)
                else:
                    end = printer_availability.expected_end(now, hours)
                    refused = printer_availability.refusal(schedule, now, end, grace=printer_availability.START_GRACE)
                if refused:
                    return True
            uid = calendar.job_user(job)
            return calendar.reservation_blocks(windows, uid, groups.get(uid), start, finish)

        displaced = set()
        for old in candidates:
            if old.printer_id not in calendar_printers:
                continue
            if not conflict(old, reservations.get(old.printer_id, ()), members, printing.get(old.printer_id, ()),
                            schedules.get(old.printer_id)):
                continue
            if power:
                power.recheck(db, printers)
            sqlite_writer(db)
            pid = old.printer_id
            if lock_booking_printer(db, pid, skip_locked=True) is None:
                continue
            job = scheduled.filter(Job.id == old.id, Job.printer_id == pid).with_for_update(
                skip_locked=True).populate_existing().first()
            if not job:
                continue
            current = calendar.windows(db, [job.printer_id], job.scheduled_start).get(job.printer_id, ())
            runs = self._printing_windows(db, job.printer_id).get(job.printer_id, ())
            check_at = max(calendar.utc(now), calendar.utc(job.scheduled_start))
            schedule = printer_availability.load(db, [job.printer_id], check_at, check_at).get(job.printer_id)
            if conflict(job, current, calendar.memberships(db, [job]) if current else {}, runs, schedule):
                displaced.add(job.id)
        if circuits:
            power_circuits.displace(db, scheduled, candidates, power, displaced)
        return displaced

    def find_replacement_slot(self, db, job, now, *, locked_printer=None):
        """Search the assigned printer without releasing or rewriting any other booking."""
        from core.printer_maintenance import hold_reason
        from modules.jobs.scheduler import PrinterState

        from modules.jobs.occupancy import lock_replacement_printer
        printer = locked_printer
        if printer is None or printer.id != job.printer_id:
            printer = lock_replacement_printer(db, job.printer_id)
        if printer is None or not printer.is_active or hold_reason(db, printer.id):
            return None
        if _long_offline(printer, now, get_skip_offline_hours(db)):
            return None
        self.sending = auto_dispatch_enabled(db)
        self.print_plan = real_print_times.load(db, [printer.id])
        start = self._round_up_to_next_slot(now)
        if start < now:
            start = self._slot_to_time(1, start)
        total = self.config.horizon_days * 24 * (60 // self.slot_minutes)
        schedules = printer_availability.load(db, [printer.id], start, self._slot_to_time(total, start))
        circuits = power_circuits.load(db, now, exclude_job=job.id)
        search_start = 0
        for _ in range(2):
            states = {printer.id: PrinterState(printer)}
            occupied = self._booked_capacity(db, states, now, start, total, [], exclude_job=job.id)
            fit = self._find_best_fit(job, states, occupied, start, total, search_start=search_start, schedules=schedules, circuits=circuits)
            if fit is None:
                return None
            conflict_end = self._slot_conflict_end(db, job.id, printer, fit, start, total, schedules, refit=True)
            if conflict_end is None:
                return fit
            search_start = conflict_end
        return None

    def _slot_conflict_end(self, db, job_id, printer, fit, start, total, schedules, *, refit=False, circuits=None):
        """Re-read stored bookings and return the first grid slot after their conflict."""
        from modules.jobs.not_before import utc
        from modules.jobs.scheduler import needs_person_between_jobs

        attended = self._attended_enabled() and needs_person_between_jobs(printer, self.sending)
        first = fit["start_slot"]  # Includes setup, when required.
        last = (min(total, self._printer_ready_slot(fit["end_time"], start, total, printer.bed_clear_minutes))
                if attended else fit["end_slot"])
        since = self._slot_to_time(first, start)
        job = db.get(Job, job_id)
        hours = self.print_plan.hours(printer.id, job.effective_duration)
        physical_end = max(utc(fit["end_time"]), utc(fit["start_time"]) + timedelta(hours=hours))

        def ready_at(end):
            if attended and (refit or utc(end) > utc(start)):
                return self._slot_to_time(self._printer_ready_slot(end, start, total, printer.bed_clear_minutes), start)
            return end

        earliest_end = since
        if attended:
            earliest_end = None if refit else start
        conflict = booking_conflict(db, job, printer.id, since, self._slot_to_time(last, start),
                                    reservation_end=physical_end, ready_at=ready_at, circuits=circuits, print_start=fit["start_time"],
                                    earliest_end=earliest_end, schedules=schedules)
        if conflict is None:
            return None
        return total if conflict.until is None else self._time_to_slot_ceil(conflict.until, start)

    def _booked_capacity(self, db, printer_states, planning_now, start_date, total_slots, errors, *, exclude_job=None):
        from modules.jobs.scheduler import needs_person_between_jobs
        attended_enabled = self._attended_enabled()
        # Track slot usage: {(printer_id, slot_index): job_id or "SETUP"}
        usage_map: Dict[Tuple[int, int], str] = {}

        if attended_enabled:
            from modules.printers.services import uncleared_printers
            manual = [state.printer for state in printer_states.values() if needs_person_between_jobs(state.printer, self.sending)]
            for pid in uncleared_printers(db, manual, print_plan=self.print_plan):
                ready = self._printer_ready_slot(planning_now, start_date, total_slots, printer_states[pid].printer.bed_clear_minutes)
                for slot in range(min(ready, total_slots)):
                    usage_map[(pid, slot)] = "CLEAR"

        # Load locked jobs first (Completed, Printing, AND Scheduled)
        # This prevents double-booking!
        locked_jobs = db.query(Job).filter(
            Job.status.in_([JobStatus.COMPLETED, JobStatus.PRINTING, JobStatus.SCHEDULED]),
            Job.printer_id.isnot(None),
            Job.scheduled_start.isnot(None)
        )
        if exclude_job is not None:
            locked_jobs = locked_jobs.filter(Job.id != exclude_job, Job.printer_id.in_(printer_states))

        for job in locked_jobs:
            if job.printer_id not in printer_states:
                continue
            state = printer_states[job.printer_id]
            start_slot = self._time_to_slot(job.scheduled_start, start_date)
            if job.effective_duration is None:
                if job.status == JobStatus.COMPLETED:
                    # Completed history cannot occupy future capacity solely
                    # because its original production count is unknown.
                    continue
                # A scheduled/printing job of unknown duration cannot free any
                # projected capacity safely. Keep this printer unavailable.
                for slot in range(total_slots):
                    usage_map[(job.printer_id, slot)] = str(job.id)
                errors.append(f'Printer {job.printer_id} has job {job.id} with unknown quantity; capacity cannot be established')
                continue
            hours = self.print_plan.hours(job.printer_id, job.effective_duration)
            if self.print_plan.times is None:
                end_slot = start_slot + self.print_plan.slots(hours, self.slot_minutes)
            else:
                # A manual or immediate start may fall between grid lines.
                end_slot = self._time_to_slot_ceil(job.scheduled_start + timedelta(hours=hours), start_date)
            occupied_until = end_slot
            if job.scheduled_end is not None and (exclude_job is not None or job.status != JobStatus.COMPLETED):
                # A manually booked slot can end between grid lines or exceed its estimate.
                occupied_until = max(end_slot, self._time_to_slot_ceil(job.scheduled_end, start_date))

            # Mark slots as used
            for s in range(max(0, start_slot), min(total_slots, occupied_until)):
                usage_map[(job.printer_id, s)] = str(job.id)

            # Update printer state
            if job.colors_list:
                state.colors = [c.lower() for c in job.colors_list]
            state.job_count += 1
            state.last_item = job.item_name
            state.last_end_slot = max(state.last_end_slot, occupied_until)

            if (
                attended_enabled
                and job.status in (JobStatus.PRINTING, JobStatus.SCHEDULED)
                and needs_person_between_jobs(state.printer, self.sending)
            ):
                computed_end = self._slot_to_time(end_slot, start_date)
                if computed_end.tzinfo is None:
                    computed_end = computed_end.replace(tzinfo=timezone.utc)
                exact_end = job.scheduled_end
                if exact_end is not None:
                    if exact_end.tzinfo is None:
                        exact_end = exact_end.replace(tzinfo=timezone.utc)
                    effective_end = max(computed_end, exact_end)
                else:
                    effective_end = computed_end
                horizon_start = start_date.replace(tzinfo=timezone.utc) if start_date.tzinfo is None else start_date
                if (exclude_job is not None or effective_end > horizon_start
                        or (job.status == JobStatus.PRINTING and exact_end is not None)):
                    ready_slot = self._printer_ready_slot(effective_end, start_date, total_slots, state.printer.bed_clear_minutes)
                    for s in range(max(0, end_slot), min(total_slots, ready_slot)):
                        usage_map.setdefault((job.printer_id, s), "CLEAR")
                    state.last_end_slot = max(state.last_end_slot, ready_slot)
        return usage_map
