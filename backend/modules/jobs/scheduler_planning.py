"""Capacity planning and guarded assignment for the scheduler."""
from datetime import datetime, timezone
from typing import Optional, Dict, Tuple
from sqlalchemy import text
from sqlalchemy.orm import Session
from core.base import JobStatus
from core.registry import registry
from core.order_production import prepare_job_write, reconcile_job_write
from modules.printers.models import Printer
from modules.jobs.models import Job


def _sqlite_outer_transaction(db):
    """Take the SQLite writer lock before committing to a placement.

    pysqlite issues no BEGIN for SAVEPOINT, so a savepoint opened outside a
    transaction commits when released and a discarded run could not undo it.
    Taken at the first assignment write, where a generic assignment would take
    the writer lock anyway; read-only planning before it keeps no writer lock."""
    if db.get_bind().dialect.name == 'sqlite':
        raw = db.connection().connection.driver_connection
        if not raw.in_transaction:
            db.execute(text('BEGIN IMMEDIATE'))


class LicenseSelectionChanged(RuntimeError):
    """An assigned printer left the license selection before this run committed."""


class CapacityChanged(RuntimeError):
    """Another planner reserved slots after this run read the schedule."""


class SchedulerPlanning:
    def run(self, db: Session, start_date: Optional[datetime] = None) -> "SchedulerResult":
        """Run once; if the license selection changed under the run, discard it and run again once."""
        for attempt in range(2):
            try:
                return self._run_once(db, start_date)
            except (CapacityChanged, LicenseSelectionChanged) as exc:
                reason = ("The printer schedule changed" if isinstance(exc, CapacityChanged)
                          else "The license selection changed")
                db.rollback()
        from modules.jobs.scheduler import SchedulerResult
        result = SchedulerResult(success=False)
        result.errors.append(f'{reason} during scheduling; nothing was scheduled. Run the scheduler again.')
        return result

    def assign_new_job(self, db: Session, job_id: int) -> dict:
        """Stage one newly inserted job's placement in its creator's transaction."""
        for _ in range(2):
            try:
                with db.begin_nested():
                    result = self._run_once(db, only_job_id=job_id)
                if result.assignments:
                    fit = result.assignments[0]
                    return {"status": "scheduled", "printer_id": fit.printer_id, "printer_name": fit.printer_name}
                return {"status": "pending", "waiting_reason": result.waiting_reason}
            except LicenseSelectionChanged:
                continue
        return {"status": "pending", "waiting_reason": "The available printers changed during scheduling."}

    def _run_once(self, db: Session, start_date: Optional[datetime] = None, *, only_job_id=None) -> "SchedulerResult":
        """
        Plan the pending queue. With only_job_id, persist only that placement
        and leave the transaction and the new job's admission to the caller.

        Args:
            db: Database session
            start_date: Scheduling horizon start (defaults to now)

        Returns:
            SchedulerResult with assignments and metrics
        """
        from modules.jobs.scheduler import (SchedulerResult, PrinterState, SlotAssignment,
            _printer_authority, evaluate_submission_compatibility, needs_person_between_jobs, SKIP_MESSAGES)
        result = SchedulerResult(success=True)
        from core import license_lock
        if only_job_id is None and license_lock.enabled():
            # Start from a clean transaction boundary: no lock the caller holds (the
            # policy row in particular) is carried into this run's job-row locking.
            db.commit()

        # Serialize concurrent PostgreSQL planners before reading occupied slots.
        # SQLite already holds the writer lock for a newly inserted Quick Print job.
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(1330071889, 1)"))

        # Default start to now, rounded up to next slot
        planning_now = start_date or datetime.now(timezone.utc)
        if start_date is None:
            start_date = self._round_up_to_next_slot(planning_now)

        # All generic production parents are locked in one sorted batch before
        # cleanup or assignment can dirty a child. Education keeps its own CAS.
        if only_job_id is None:
            candidates = list(db.execute(text("""
                SELECT id FROM jobs WHERE status IN ('pending','scheduled')
            """)).scalars())
            generic_ids = [jid for jid in candidates if not self._is_education_job(db, jid)]
            production_orders = prepare_job_write(db, generic_ids) if generic_ids else []
            self._cleanup_stale_schedules(db, candidate_ids=candidates)
        else:
            production_orders = prepare_job_write(db, [only_job_id])

        # Calculate total slots in horizon
        total_slots = self.config.horizon_days * 24 * (60 // self.slot_minutes)

        # Load printers
        raw_authorities = {
            row.id: _printer_authority(row.org_id, row.shared, row.is_active)
            for row in db.execute(text('SELECT id,org_id,shared,is_active FROM printers'))
        }
        claimed_printers = set(db.execute(text('SELECT printer_id FROM printer_dispatch_claims')).scalars())
        from core.printer_maintenance import hold_reason
        from modules.printers.services import automatic_dispatch_unsupported_reason as dispatch_unsupported_reason
        from modules.printers.services import bambu_model_name, dispatch_refusal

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
            result.success = False
            result.errors.append("No active printers found")
            if only_job_id is not None:
                result.waiting_reason = SKIP_MESSAGES["no_active_printers"]
                return result
            eligible = list(db.execute(text("SELECT id FROM jobs WHERE status='pending' AND hold IS FALSE "
                "AND (charged_to_user_id IS NOT NULL OR submitted_by IS NOT NULL) "
                "AND NOT EXISTS (SELECT 1 FROM education_submissions s WHERE s.job_id=jobs.id)")).scalars())
            result.skipped_count = len(eligible)
            return self._finish_run(db, result, len(eligible), [(jid, "no_active_printers") for jid in eligible])
        
        # Initialize printer states
        printer_states: Dict[int, PrinterState] = {
            p.id: PrinterState(p, raw_authorities[p.id]) for p in printers
        }

        # Precompute the attended-slot mask once for printers that require manual starts.
        attended_enabled = self._attended_enabled()
        attended_mask = None
        if attended_enabled and any(needs_person_between_jobs(p) for p in printers):
            from core.attended_hours import attended_intervals
            horizon_end = self._slot_to_time(total_slots, start_date)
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

        # Track slot usage: {(printer_id, slot_index): job_id or "SETUP"}
        usage_map: Dict[Tuple[int, int], str] = {}
        
        if attended_mask is not None:
            from modules.printers.services import uncleared_printers
            manual = [p for p in printers if needs_person_between_jobs(p)]
            for pid in uncleared_printers(db, manual):
                ready = self._printer_ready_slot(planning_now, start_date, total_slots)
                for slot in range(min(ready, total_slots)):
                    usage_map[(pid, slot)] = "CLEAR"

        # Load locked jobs first (Completed, Printing, AND Scheduled)
        # This prevents double-booking!
        occupied = db.query(Job).filter(
            Job.status.in_([JobStatus.COMPLETED, JobStatus.PRINTING, JobStatus.SCHEDULED]),
            Job.printer_id.isnot(None),
            Job.scheduled_start.isnot(None)
        )
        locked_jobs = occupied.all()
        recheck_capacity = only_job_id is None and db.get_bind().dialect.name == "sqlite"
        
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
                result.errors.append(f'Printer {job.printer_id} has job {job.id} with unknown quantity; capacity cannot be established')
                continue
            duration_slots = max(1, int(job.effective_duration * (60 / self.slot_minutes)))
            end_slot = start_slot + duration_slots
            
            # Mark slots as used
            for s in range(max(0, start_slot), min(total_slots, end_slot)):
                usage_map[(job.printer_id, s)] = str(job.id)
            
            # Update printer state
            if job.colors_list:
                state.colors = [c.lower() for c in job.colors_list]
            state.job_count += 1
            state.last_item = job.item_name
            state.last_end_slot = max(state.last_end_slot, end_slot)

            if (
                attended_enabled
                and job.status in (JobStatus.PRINTING, JobStatus.SCHEDULED)
                and needs_person_between_jobs(state.printer)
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
                if effective_end > (start_date.replace(tzinfo=timezone.utc) if start_date.tzinfo is None else start_date):
                    ready_slot = self._printer_ready_slot(effective_end, start_date, total_slots)
                    for s in range(max(0, end_slot), min(total_slots, ready_slot)):
                        usage_map.setdefault((job.printer_id, s), "CLEAR")
                    state.last_end_slot = max(state.last_end_slot, ready_slot)

        # Get pending jobs to schedule
        pending_jobs = db.query(Job).filter(
            Job.status == JobStatus.PENDING,
            Job.hold.is_(False),
        )
        if only_job_id is None:
            pending_jobs = pending_jobs.filter(Job.id.in_(candidates))
        pending_jobs = pending_jobs.order_by(
            # Same queue order as GET /jobs: priority, then drag position within
            # the priority (unplaced last), then age.
            Job.priority, Job.queue_position.is_(None), Job.queue_position, Job.created_at, Job.id
        ).populate_existing().all()
        
        from modules.jobs.education_order import education_order
        education_ids = set(db.execute(text("SELECT job_id FROM education_submissions")).scalars())
        pending_jobs = education_order(pending_jobs, education_ids)
        if only_job_id is not None:
            # Project earlier jobs into the capacity map, without writing them.
            end = next(i for i, job in enumerate(pending_jobs) if job.id == only_job_id)
            pending_jobs = pending_jobs[:end + 1]

        # Use the same selected payload as dispatch: an explicit job file, the
        # model's primary file, then its latest variant. A newer variant must not
        # change the machine requirement of a job using an older file.
        from core.dispatch_payload_selection import SELECTED_PRINT_FILE_JOIN_SQL
        from sqlalchemy import bindparam
        job_model_requirements = {}
        if pending_jobs:
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- only the canonical constant join is interpolated; job IDs are bound
            rows = db.execute(text(f"""
                SELECT j.id, pf.printer_model FROM jobs j
                LEFT JOIN models m ON m.id=j.model_id
                LEFT JOIN education_submissions s ON s.job_id=j.id
                LEFT JOIN print_files pf ON {SELECTED_PRINT_FILE_JOIN_SQL}
                WHERE j.id IN :ids
            """).bindparams(bindparam("ids", expanding=True)),
                {"ids": [job.id for job in pending_jobs]})
            job_model_requirements = dict(rows.all())

        # Record outcomes only for jobs ultimately left pending and not held.
        skipped = []
        # Schedule each job
        education_policy = registry.get_provider("EducationPolicyProvider")
        for job in pending_jobs:
            project_only = only_job_id is not None and job.id != only_job_id
            assigned = db.get(Printer, job.printer_id) if job.printer_id is not None else None
            unsupported = scheduling_refusal(assigned) if assigned is not None else None
            if unsupported:
                result.skipped_count += 1
                skipped.append((job.id, 'printer_dispatch_unsupported'))
                result.errors.append(unsupported)
                continue
            if job.effective_duration is None:
                result.skipped_count += 1
                skipped.append((job.id, "unknown_quantity"))
                result.errors.append(f'Could not schedule job {job.id}: quantity is unknown')
                continue
            education_context = None
            approved_printer_id = None
            if self._is_education_job(db, job.id):
                if education_policy is None:
                    result.skipped_count += 1
                    skipped.append((job.id, "policy_unavailable"))
                    result.errors.append(
                        f"Could not schedule Education job {job.id}: policy unavailable"
                    )
                    continue
                education_context = education_policy.scheduler_context(db, job_id=job.id)
                if not education_context:
                    result.skipped_count += 1
                    skipped.append((job.id, "policy_context_unavailable"))
                    result.errors.append(
                        f"Could not schedule Education job {job.id}: policy context unavailable"
                    )
                    continue
                if not education_context.get("authorized"):
                    changed = not project_only and education_policy.reconcile_schedule_denial(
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
                    continue
                approved_printer_id = int(education_context["approved_printer_id"])
                compatibility = evaluate_submission_compatibility(
                    db,
                    org_id=int(education_context["org_id"]),
                    print_file_id=int(education_context["print_file_id"]),
                    printer_id=approved_printer_id,
                )
                if not compatibility or not compatibility.get("compatible"):
                    reason = self._compatibility_denial_reason(compatibility)
                    changed = not project_only and education_policy.reconcile_schedule_denial(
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
                    continue

            # Generic specific-printer pin, chosen explicitly by a user and kept
            # across resets. A missing/inactive pinned printer leaves the job
            # pending with a visible reason (never placed elsewhere).
            # A deleted pin waits for a new choice (never retargeted onto a reused id);
            # a legacy unparseable target is no pin. The reason is the alert reason.
            from modules.jobs.pinning import job_pin, job_issue, BLOCKING
            if education_context is None:
                pin, issue = job_pin(job), job_issue(db, job)
                from core.print_file_binding import job_file_id, target_printer
                bound = target_printer(db, job_file_id(db, job.model_id, job.print_file_id))
                if bound is not None:
                    if pin is not None and pin != bound:
                        result.skipped_count += 1
                        skipped.append((job.id, "upload_binding_mismatch"))
                        result.errors.append(f"Could not schedule job {job.id}: print file is bound to printer {bound}")
                        continue
                    approved_printer_id = bound
                if pin is not None:
                    approved_printer_id = pin
                if issue in BLOCKING:
                    result.skipped_count += 1
                    skipped.append((job.id, issue))
                    result.errors.append(
                        f"Could not schedule job {job.id}: pinned printer {pin if pin is not None else ''} is unavailable ({issue})")
                    continue

            payload_snapshot = None
            if education_context is None:
                from core.scheduler_payload_authority import capture, assignment_guard
                payload_snapshot = capture(db, job.id)
                if payload_snapshot is None:
                    result.skipped_count += 1
                    skipped.append((job.id, "current_state_changed"))
                    result.errors.append(f'Could not schedule job {job.id}: payload authority could not be verified')
                    continue

            best_fit = self._find_best_fit(
                job=job,
                printer_states=printer_states,
                usage_map=usage_map,
                start_date=start_date,
                total_slots=total_slots,
                # Education already passed the provenance-aware compatibility
                # evaluator above. Its canonical aliases must not be rejected
                # by the legacy display-model string comparison; keep the pin.
                required_printer_model=(
                    None if education_context is not None
                    else job_model_requirements.get(job.id)
                ),
                required_printer_id=approved_printer_id or (job.printer_id if project_only else None),
                material_plan=material_plan,
                attended_mask=attended_mask,
            )
            
            if best_fit:
                if project_only:
                    self._apply_assignment(job=job, fit=best_fit, printer_states=printer_states,
                                           usage_map=usage_map, start_date=start_date, total_slots=total_slots)
                    continue
                if recheck_capacity:
                    # A Quick Print can commit while a full run is still reading.
                    # Once SQLite grants the writer lock, newly occupied slots
                    # require a fresh plan; subsequent assignments own that lock.
                    _sqlite_outer_transaction(db)
                    known = {placed.id for placed in locked_jobs}
                    if any(row.id not in known for row in occupied.with_entities(Job.id)):
                        raise CapacityChanged()
                    recheck_capacity = False
                if education_context is not None:
                    advanced = education_policy.advance_schedule(
                        db,
                        submission_id=int(education_context["id"]),
                        job_id=job.id,
                        printer_id=int(best_fit["printer_id"]),
                        expected_revision=int(education_context["lifecycle_revision"]),
                    )
                    if not advanced:
                        result.skipped_count += 1
                        skipped.append((job.id, "revision_changed"))
                        result.errors.append(
                            f"Could not schedule Education job {job.id}: revision changed"
                        )
                        continue
                else:
                    payload_guard, payload_parameters = assignment_guard(payload_snapshot)
                    from modules.jobs.state_machine import transition_job
                    changed = transition_job(db, job.id, JobStatus.SCHEDULED, "scheduler",
                        extra_fields={"printer_id": best_fit['printer_id'], "scheduled_start": best_fit['start_time'],
                                      "scheduled_end": best_fit['end_time'], "match_score": best_fit['match_score']},
                        where=f"""hold IS FALSE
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
                                'quantity':job.quantity, 'tenant':job.charged_to_org_id, 'enabled':True,
                                'owner':printer_states[best_fit['printer_id']].authority['org_id'],
                                'sharing':printer_states[best_fit['printer_id']].authority['stored_shared']}) or None
                    if changed is None:
                        db.expire(job)
                        result.skipped_count += 1
                        skipped.append((job.id, "current_state_changed"))
                        result.errors.append(f'Could not schedule job {job.id}: current state changed')
                        continue
                    db.expire(job)
                # Reserve projected capacity only after the database accepted it.
                self._apply_assignment(job=job, fit=best_fit,
                                       printer_states=printer_states, usage_map=usage_map,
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
                fixed = printer_states.get(approved_printer_id) if approved_printer_id is not None else None
                material_reason = material_plan.reason(job.id, fixed.name if fixed else None)
                skipped.append((job.id, "material_mismatch" if material_reason else "no_fit"))
                req = job_model_requirements.get(job.id)
                if job.id == only_job_id:
                    result.waiting_reason = material_reason or (
                        f"No {bambu_model_name(req)} printer is available for this file." if req else SKIP_MESSAGES["no_fit"])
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
        if only_job_id is not None:
            if result.assignments and license_lock.enabled():
                license_recheck()
            if not result.assignments and not result.waiting_reason:
                result.waiting_reason = SKIP_MESSAGES[dict(skipped)[only_job_id]]
            return result
        return self._finish_run(db, result, len(pending_jobs), skipped,
                                before_commit=license_recheck if result.assignments and license_lock.enabled() else None)

