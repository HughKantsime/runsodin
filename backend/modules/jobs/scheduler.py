"""
O.D.I.N. — Scheduler Engine

This is the brain of the operation - it assigns pending jobs to printers
while optimizing for minimal filament changes.

Ported from the Google Apps Script logic with improvements.
"""

from datetime import datetime, timedelta, timezone
import math
from threading import Lock
from typing import List, Dict, Optional, Tuple
from dataclasses import dataclass, field
from sqlalchemy.orm import Session
from sqlalchemy import text

from core.base import JobStatus, AlertType, AlertSeverity
from core import printer_availability
from core.registry import registry
from core.order_production import prepare_job_write, reconcile_job_write
from modules.printers.models import Printer
from modules.printers.services import evaluate_submission_compatibility, known_nozzle_misfit, matches_protocol_target
from modules.jobs.models import Job, SchedulerRun
from modules.jobs.real_print_times import Plan


SKIP_MESSAGES = {
    'printer_dispatch_unsupported': 'This printer does not support automatic dispatch. Kobra S1 requires an explicit Start next confirmation.',
    "upload_binding_mismatch": "The file is bound to a different printer.",
    "unknown_quantity": "Set the job quantity before scheduling. The job remains queued.",
    "longer_than_available_hours": "Longer than the printer's available hours",
    "outside_available_hours": "Outside the printer's available hours.",
    "circuit_limit": "Waiting for power: the circuit {name} is at its limit.",
    "printer_reserved": "Printer reserved until {until}",
    "printer_offline_long": "Planning skips printers that have been offline for more than {duration}, and no other printer can take this job.",
    "no_fit": "No compatible printer has capacity within the scheduling horizon. Check job requirements and printer availability.",
    "nozzle_mismatch": "No matching printer has the nozzle size this file needs.",
    "material_mismatch": "No eligible printer has the filament this job needs loaded (a job pinned to one printer only counts that printer). Load that material, or change Filament routing under Settings > General > Scheduler Settings; the job remains queued.",
    "no_active_printers": "No active printers are available. Check which printers are enabled; the job remains queued.",
    "policy_unavailable": "The Education scheduling policy is unavailable. Check server diagnostics before scheduling.",
    "policy_context_unavailable": "The Education approval context could not be validated. Review the submission before scheduling.",
    "policy_denied": "The current Education policy does not authorize scheduling. Review the submission approval.",
    "compatibility_denied": "The approved printer no longer meets the submission requirements. Review compatibility and approval.",
    "revision_changed": "The approval changed during scheduling. Review its current state before scheduling again.",
    "current_state_changed": "The job changed during scheduling. Review its current state before scheduling again.",
    "job_busy": "The job is being edited. It will be checked on the next scheduling run.",
    "printer_busy": "The printer's schedule is being changed. The job will be checked on the next scheduling run.",
    "slot_taken": "Another booking took this printer slot. The job will be checked on the next scheduling run.",
    "pinned_printer_inactive": "The printer this job is pinned to is inactive. Re-activate it or change the job's printer; the job remains queued.",
    "pinned_printer_missing": "The printer this job is pinned to no longer exists. Choose another printer; the job remains queued.",
    "pinned_printer_deleted": "The printer this job was pinned to was deleted. Choose another printer; the job remains queued.",
    "pinned_printer_inaccessible": "Your organization can no longer use the printer this job is pinned to. Choose another printer; the job remains queued.",
}


def needs_person_between_jobs(printer, sending=None) -> bool:
    """Manual dispatch requires a person to start each job on this printer."""
    if sending is None:
        from core.scheduler_settings import auto_dispatch_enabled
        sending = auto_dispatch_enabled()
    return not sending


def _printer_identity(printer) -> str:
    """The printer's model identity: auto-detected machine_type wins over the
    (possibly stale, user-entered) model; model only when machine_type is empty."""
    machine_type = (getattr(printer, 'machine_type', None) or '').strip()
    return machine_type or (getattr(printer, 'model', None) or '').strip()


def _same_printer_model(printer_identity: str, required_model: str) -> bool:
    """True only when the file's sliced-for model and the printer are the same machine.

    Both sides resolve through the single Bambu model table
    (core.printer_identity.canonical_machine over printer_models.BAMBU_MODEL_IDS).
    Fails closed: when either side is unknown to the table it never matches a
    different model; only a byte-identical identifier (case-insensitive) counts.
    """
    from core.printer_identity import canonical_machine
    installed_raw = str(printer_identity or '').strip()
    required_raw = str(required_model or '').strip()
    installed, required = canonical_machine(installed_raw), canonical_machine(required_raw)
    if installed is not None and required is not None:
        return installed == required
    if installed is not None or required is not None:
        return False
    return bool(installed_raw) and installed_raw.casefold() == required_raw.casefold()


@dataclass
class SchedulerConfig:
    """Configuration for the scheduler."""
    blackout_start_hour: int = 22
    blackout_start_minute: int = 30
    blackout_end_hour: int = 5
    blackout_end_minute: int = 30
    blackout_timezone: Optional[str] = None  # IANA zone of the clock times above; None = UTC
    setup_duration_slots: int = 1  # 15-min slots for color change
    slot_duration_minutes: int = 15
    horizon_days: int = 7
    attended_hours: Optional[dict] = None  # When someone is at the printers (None / disabled = always attended)
    attended_timezone: str = "UTC"  # Farm time zone for weekly attended-hours windows
    
    @classmethod
    def from_saved_settings(cls, db):
        from core.scheduler_settings import get_blackout, get_blackout_timezone
        from core.attended_hours import get_attended_hours
        from core.farm_time import farm_zone_source
        start, end = get_blackout(db)
        return cls.from_time_strings(
            blackout_start=start,
            blackout_end=end,
            blackout_timezone=get_blackout_timezone(db),
            attended_hours=get_attended_hours(db),
            attended_timezone=farm_zone_source(db)[0],
        )

    @classmethod
    def from_time_strings(cls, blackout_start: str = "22:30", blackout_end: str = "05:30", **kwargs):
        """Create config from HH:MM time strings."""
        start_h, start_m = map(int, blackout_start.split(":"))
        end_h, end_m = map(int, blackout_end.split(":"))
        return cls(
            blackout_start_hour=start_h,
            blackout_start_minute=start_m,
            blackout_end_hour=end_h,
            blackout_end_minute=end_m,
            **kwargs
        )


@dataclass
class SlotAssignment:
    """Represents a job assigned to a time slot."""
    printer_id: int
    printer_name: str
    job_id: int
    start_slot: int
    end_slot: int
    start_time: datetime
    end_time: datetime
    is_setup: bool = False
    match_score: int = 0


@dataclass 
class SchedulerResult:
    """Result of a scheduler run."""
    # Reuse the run snapshot for explanations without changing serialized metrics.
    print_plan = Plan()
    success: bool
    scheduled_count: int = 0
    skipped_count: int = 0
    setup_blocks: int = 0
    total_match_score: int = 0
    total_duration: float = 0
    assignments: List[SlotAssignment] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    waiting_reasons: Dict[int, str] = field(default_factory=dict)
    skip_details: Dict[int, dict] = field(default_factory=dict)
    
    @property
    def avg_match_score(self) -> float:
        if self.scheduled_count == 0:
            return 0
        return self.total_match_score / self.scheduled_count
    
    @property
    def avg_duration(self) -> float:
        if self.scheduled_count == 0:
            return 0
        return self.total_duration / self.scheduled_count


def _printer_authority(org_id, shared, active):
    """Decode database permission flags without permissive ORM coercion."""
    def flag(value, nullable=False):
        if value is None and nullable: return False
        if type(value) is bool: return value
        if type(value) is int and value in (0, 1): return bool(value)
        return None
    enabled = flag(active)
    sharing = flag(shared, True)
    if enabled is not True or sharing is None:
        return None
    if org_id is not None and (type(org_id) is not int or org_id <= 0):
        return None
    return {'org_id': org_id, 'shared': sharing, 'stored_shared': shared}


class PrinterState:
    """Tracks the current state of a printer during scheduling."""
    
    def __init__(self, printer: Printer, authority=None):
        self.printer = printer
        self.authority = authority or _printer_authority(printer.org_id, printer.shared, printer.is_active)
        self.id = printer.id
        self.name = printer.name
        self.colors = [c.lower() for c in printer.loaded_colors] if printer.loaded_colors else []
        self.job_count = 0
        self.last_item: Optional[str] = None
        self.last_end_slot: int = 0
    
    def update_colors(self, new_colors: List[str]):
        """Update loaded colors after a job."""
        self.colors = [c.lower() for c in new_colors] if new_colors else []


from modules.jobs.scheduler_planning import SchedulerPlanning


class Scheduler(SchedulerPlanning):
    """
    The main scheduler that assigns jobs to printers.
    
    Key optimization: minimize filament changes by batching similar-color jobs.
    Color matching is a PREFERENCE, not a requirement - jobs always get scheduled.
    """
    
    def __init__(self, config: Optional[SchedulerConfig] = None, *, automatic_at=None):
        self.sending = None
        self.print_plan = Plan()
        self.automatic_at = automatic_at
        self.config = config or SchedulerConfig()
        self.slot_minutes = self.config.slot_duration_minutes
        
    def _time_to_slot(self, dt: datetime, start_date: datetime) -> int:
        """Convert a datetime to a slot index; persisted naive times are UTC."""
        # SQLite reloads DateTime columns without tzinfo. Scheduling writes UTC,
        # so restore that interpretation without changing aware timestamp offsets.
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=timezone.utc)
        delta = dt - start_date
        return int(delta.total_seconds() / (self.slot_minutes * 60))
    
    def _slot_to_time(self, slot: int, start_date: datetime) -> datetime:
        """Convert a slot index to a datetime."""
        return start_date + timedelta(minutes=slot * self.slot_minutes)
    
    def _round_up_to_next_slot(self, dt: datetime) -> datetime:
        """Round up to the next slot boundary."""
        minutes = dt.minute
        remainder = minutes % self.slot_minutes
        if remainder != 0:
            dt = dt + timedelta(minutes=self.slot_minutes - remainder)
        return dt.replace(second=0, microsecond=0)
    
    def _time_to_slot_ceil(self, dt: datetime, start_date: datetime) -> int:
        """Convert a datetime to the earliest slot index at or after ``dt``."""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=timezone.utc)
        delta = dt - start_date
        return int(math.ceil(delta.total_seconds() / (self.slot_minutes * 60)))

    def _attended_enabled(self) -> bool:
        return bool(self.config.attended_hours and self.config.attended_hours.get("enabled"))

    def _printer_ready_slot(self, end_time: datetime, start_date: datetime, total_slots: int, bed_clear_minutes=None) -> int:
        """Slot index when a printer is free for the next job after a print ends at ``end_time``."""
        from core.attended_hours import printer_ready_at

        ready_dt = printer_ready_at(
            end_time,
            self.config.attended_hours,
            self.config.attended_timezone, bed_clear_minutes=bed_clear_minutes,
        )
        if ready_dt is None:
            return total_slots
        return self._time_to_slot_ceil(ready_dt, start_date)

    def _is_blackout_time(self, dt: datetime) -> bool:
        """Check if a time falls within the blackout window.

        Delegates to the shared predicate in core.scheduler_settings so the scheduler,
        waiting reasons, and auto-dispatch (B136) apply the exact same rule.
        """
        from core.scheduler_settings import is_blackout_time

        start = f"{self.config.blackout_start_hour:02d}:{self.config.blackout_start_minute:02d}"
        end = f"{self.config.blackout_end_hour:02d}:{self.config.blackout_end_minute:02d}"
        return is_blackout_time(dt, start, end, self.config.blackout_timezone)
    
    def _calculate_color_score(self, loaded_colors: List[str], required_colors: List[str]) -> int:
        """
        Calculate how well a printer's loaded colors match a job's requirements.
        Returns 0-100 score (100 = perfect match).
        """
        if not required_colors:
            return 50  # Neutral score for jobs with no color requirements
            
        loaded_set = set(c.lower() for c in loaded_colors) if loaded_colors else set()
        required_set = set(c.lower() for c in required_colors)
        
        if not required_set:
            return 50
            
        matched = len(required_set & loaded_set)
        total_required = len(required_set)
        
        # Score is percentage of required colors that are loaded
        return int((matched / total_required) * 100)
    
    def _requires_setup(self, loaded_colors: List[str], required_colors: List[str]) -> bool:
        """Check if a color change is needed."""
        if not required_colors:
            return False  # No colors required = no setup needed
            
        loaded_set = set(c.lower() for c in loaded_colors) if loaded_colors else set()
        required_set = set(c.lower() for c in required_colors)
        
        return not required_set.issubset(loaded_set)
    
    def _find_first_available_slot(
        self,
        printer_id: int,
        duration_slots: int,
        usage_map: Dict[Tuple[int, int], str],
        start_date: datetime,
        total_slots: int,
        search_start: int = 0,
        must_start_attended: bool = False,
        attended_mask: Optional[List[bool]] = None,
        setup_slots: int = 0,
        bed_clear_minutes: Optional[int] = None,
        reservations=(), user_id=None, group_id=None, print_hours=0, blocked_windows=None, availability=None,
        circuit=None, circuit_refusals=None,
    ) -> Optional[int]:
        """Find the first available slot for a job on a specific printer."""
        def slot_is_attended(slot: int) -> bool:
            if attended_mask is not None:
                return attended_mask[slot]
            from core.attended_hours import is_attended
            return is_attended(
                self._slot_to_time(slot, start_date), self.config.attended_hours, self.config.attended_timezone
            )

        for start_slot in range(search_start, total_slots - duration_slots + 1):
            start_time = self._slot_to_time(start_slot, start_date)
            
            # Skip blackout times for the START of the job
            if self._is_blackout_time(start_time):
                continue

            # The operator must be present for setup and for the actual print start.
            if must_start_attended:
                if not slot_is_attended(start_slot):
                    continue
                if setup_slots and not slot_is_attended(start_slot + setup_slots):
                    continue

            end_slot = start_slot + duration_slots
            if any((printer_id, s) in usage_map for s in range(start_slot, end_slot)):
                continue
            if must_start_attended:
                end_time = self._slot_to_time(end_slot, start_date)
                ready_slot = min(total_slots, self._printer_ready_slot(end_time, start_date, total_slots, bed_clear_minutes))
                if any((printer_id, s) in usage_map for s in range(end_slot, ready_slot)):
                    continue
            if reservations or availability:
                from core.printer_reservations import reservation_blocks
                # A partial last slot still occupies the printer.
                end_time = max(self._slot_to_time(end_slot, start_date),
                               self._slot_to_time(start_slot + setup_slots, start_date) + timedelta(hours=print_hours))
                conflict = reservation_blocks(reservations or (), user_id, group_id, start_time, end_time)
                if conflict:
                    if blocked_windows is not None:
                        blocked_windows[conflict.id] = conflict
                    continue
                if printer_availability.refusal(availability, start_time, end_time):
                    continue
            if circuit:
                printing = self._slot_to_time(start_slot + setup_slots, start_date)
                finish = max(self._slot_to_time(end_slot, start_date), printing + timedelta(hours=print_hours))
                if circuit.refusal(printer_id, printing, finish):
                    if circuit_refusals is not None:
                        circuit_refusals[printer_id] = circuit.name
                    continue
            return start_slot

        return None
    
    @staticmethod
    def _is_education_job(db: Session, job_id: int) -> bool:
        """Return whether a job is owned by the Education workflow."""
        return db.execute(
            text("SELECT 1 FROM education_submissions WHERE job_id=:job_id LIMIT 1"),
            {"job_id": job_id},
        ).fetchone() is not None

    @staticmethod
    def _compatibility_denial_reason(compatibility: dict | None) -> str:
        """Build a bounded, non-secret scheduler reason from compatibility codes."""
        if not compatibility:
            return "compatibility_unavailable"
        codes = sorted(
            {
                str(reason.get("code") or "compatibility_denied")[:64]
                for reason in compatibility.get("reasons", [])
            }
        )
        return ",".join(codes)[:160] or "compatibility_denied"

    @staticmethod
    def _mark_reconciled_job(job: Job) -> None:
        """Keep the ORM identity map aligned with a central-policy reconciliation (no write)."""
        from modules.jobs.state_machine import align_identity
        align_identity(job, JobStatus.SUBMITTED, printer_id=None, scheduled_start=None,
                       scheduled_end=None, match_score=None)

    def _cleanup_stale_schedules(self, db: Session, candidate_ids=None, displaced=(), power=None,
                                 *, parents_prepared=False) -> int:
        """Reset stale schedules while preserving Education lifecycle policy."""
        cutoff = datetime.now(timezone.utc) - timedelta(hours=2)
        # Before Education persisted its fit, a scheduled submission could have no
        # start to compare with the cutoff. Recover it through the usual guarded reset.
        untimed_education = Job.scheduled_start.is_(None) & Job.id.in_(
            text("SELECT job_id FROM education_submissions WHERE status='scheduled'"))
        needs_replan = (Job.scheduled_start < cutoff) | untimed_education
        if displaced:
            needs_replan = needs_replan | Job.id.in_(displaced)
        query = db.query(Job).filter(Job.status == JobStatus.SCHEDULED, needs_replan)
        if candidate_ids is not None:
            query = query.filter(Job.id.in_(candidate_ids))
        stale = query.populate_existing().all()
        # Full runs already own and reconcile the parents of all candidates.
        parents = []
        if not parents_prepared:
            generic_ids = [job.id for job in stale if not self._is_education_job(db, job.id)]
            if generic_ids:
                parents = prepare_job_write(db, generic_ids)
        circuits = power.circuits if power else {}
        if stale and power:
            power.recheck(db, circuits.keys() | {job.printer_id for job in stale})
        policy = registry.get_provider("EducationPolicyProvider")
        reset_count = 0

        def release(circuit, job_id):
            nonlocal reset_count
            reset_count += 1
            if circuit:
                circuit.release(job_id)

        for job in stale:
            job_id = job.id
            circuit = circuits.get(job.printer_id) if circuits else None
            if self._is_education_job(db, job.id):
                # An Education job must never fall through to generic cleanup. If
                # its provider is unavailable, leave it scheduled and fail closed.
                if policy is None:
                    continue
                context = policy.scheduler_context(db, job_id=job.id)
                if not context:
                    continue
                printer_id = context.get("approved_printer_id")
                compatibility = None
                if context.get("authorized") and printer_id is not None:
                    compatibility = evaluate_submission_compatibility(
                        db,
                        org_id=int(context["org_id"]),
                        print_file_id=int(context["print_file_id"]),
                        printer_id=int(printer_id),
                    )
                if compatibility and compatibility.get("compatible"):
                    changed = policy.reset_stale_schedule(
                        db,
                        submission_id=int(context["id"]),
                        job_id=job.id,
                        printer_id=int(printer_id),
                        expected_revision=int(context["lifecycle_revision"]),
                    )
                    if changed:
                        from modules.jobs.state_machine import align_identity
                        align_identity(job, JobStatus.PENDING, printer_id=int(printer_id),
                                       scheduled_start=None, scheduled_end=None, match_score=None)
                        release(circuit, job_id)
                    continue

                reason = (
                    "scheduler_policy_denied"
                    if not context.get("authorized")
                    else self._compatibility_denial_reason(compatibility)
                )
                changed = policy.reconcile_schedule_denial(
                    db,
                    submission_id=int(context["id"]),
                    job_id=job.id,
                    expected_revision=int(context["lifecycle_revision"]),
                    reason=reason,
                )
                if changed:
                    self._mark_reconciled_job(job)
                    release(circuit, job_id)
                continue

            from modules.jobs.state_machine import transition_job
            changed = transition_job(db, job.id, JobStatus.PENDING, "scheduler",
                from_states=(JobStatus.SCHEDULED,),
                extra_fields={"printer_id": None, "scheduled_start": None,
                              "scheduled_end": None, "match_score": None},
                where="(scheduled_start < :cutoff OR :displaced) AND NOT EXISTS "
                      "(SELECT 1 FROM education_submissions s WHERE s.job_id=jobs.id) "
                      "AND NOT EXISTS (SELECT 1 FROM printer_dispatch_claims dc WHERE dc.job_id=jobs.id)",
                params={'cutoff': cutoff, 'displaced': job.id in displaced})
            db.expire(job)
            if changed:
                release(circuit, job_id)
        if reset_count:
            db.flush()
        reconcile_job_write(db, parents)
        return reset_count

    def _finish_run(self, db: Session, result: SchedulerResult, total_jobs: int, skipped, *, released, before_commit=None):
        from modules.notifications.alert_dispatcher import lock_queue_alert, stage_alert, deliver_staged_alert
        from modules.jobs.auto_plan import planner
        from modules.notifications.services import resolve_queue_skips
        external_skips = {}
        automatic = self.automatic_at is not None
        plans = []
        for job_id, reason in sorted(skipped, key=lambda item: item[0]):
            result.waiting_reasons.setdefault(job_id, SKIP_MESSAGES.get(reason, "The job could not be scheduled. It remains queued."))
            if reason in ("job_busy", "printer_busy"):
                continue  # Transient contention is reported in this run's waiting reasons.
            if not lock_queue_alert(db, job_id, AlertType.QUEUE_SKIPPED, skip_locked=True):
                continue
            row = db.execute(text("SELECT item_name,charged_to_user_id,submitted_by FROM jobs "
                "WHERE id=:id AND status='pending' AND hold IS FALSE"), {"id": job_id}).mappings().first()
            if not row:
                continue
            creator = row["charged_to_user_id"] or row["submitted_by"]
            if creator is None:
                continue
            if automatic and planner.external_skips.get(job_id) == (creator, reason):
                external_skips[job_id] = (creator, reason)
                continue
            plan = stage_alert(db, AlertType.QUEUE_SKIPPED, AlertSeverity.WARNING,
                f"Job could not be scheduled: {row['item_name'] or 'Untitled'}",
                result.waiting_reasons[job_id],
                job_id=job_id, metadata=result.skip_details.get(job_id, {"reason": reason}),
                target_user_ids=[creator], automatic_skip=automatic,
                superseded=job_id in planner.external_skips)
            if plan is not None:
                plans.append(plan)
                if automatic and not plan.alerts_created:
                    external_skips[job_id] = (creator, reason)
        if result.assignments:
            resolve_queue_skips(db, [a.job_id for a in result.assignments])
        if not automatic or result.scheduled_count or released:
            notes = "; ".join(result.errors[:5])
            if automatic:
                notes = "Automatic planning. " + notes
            db.add(SchedulerRun(total_jobs=total_jobs, scheduled_count=result.scheduled_count,
                skipped_count=result.skipped_count, setup_blocks=result.setup_blocks,
                avg_match_score=result.avg_match_score, avg_job_duration=result.avg_duration,
                notes=notes.strip() or None))
        if before_commit is not None:
            before_commit()  # after every row lock this run takes; may raise to discard the run
        db.commit()
        if result.assignments:
            from modules.printers.services import defer_bookings
            defer_bookings(db.get_bind(), (a.printer_id for a in result.assignments), sending=self.sending)
        # Only committed outcomes may suppress later automatic deliveries.
        if automatic:
            # A job left out of this run, such as a held one, keeps its record.
            waiting = set(db.execute(text("SELECT id FROM jobs WHERE status='pending'")).scalars()) if planner.external_skips else ()
            examined = {job_id for job_id, reason in skipped if reason not in ("job_busy", "printer_busy")}
            kept = {i: skip for i, skip in planner.external_skips.items() if i in waiting and i not in examined}
            planner.external_skips = {**kept, **external_skips}
        elif planner.external_skips:
            for assignment in result.assignments:
                planner.external_skips.pop(assignment.job_id, None)
            for job_id, reason in skipped:
                if job_id in planner.external_skips and planner.external_skips[job_id][1] != reason:
                    planner.external_skips.pop(job_id, None)
        for plan in plans:
            deliver_staged_alert(db, plan)
        return result

    def _find_best_fit(
        self,
        job: Job,
        printer_states: Dict[int, PrinterState],
        usage_map: Dict[Tuple[int, int], str],
        start_date: datetime,
        total_slots: int,
        required_printer_model: Optional[str] = None,
        required_printer_id: Optional[int] = None,
        material_plan=None,
        attended_mask: Optional[List[bool]] = None,
        search_start: int = 0,
        reservations=None, members=None, blocked_windows=None, fit_cache=None,
        schedules=None, hours_refusals=None, circuits=None, circuit_refusals=None,
        required_nozzle=None, nozzle_checks=None,
    ) -> Optional[Dict]:
        """
        Find the best printer and time slot for a job.
        
        Strategy:
        1. Find first available slot on EACH printer
        2. Score each option (color match is a bonus, not requirement)
        3. Pick the best scored option
        
        Returns dict with assignment details or None if no fit found.
        """
        candidates = []
        if job.effective_duration is None:
            return None

        required_colors = job.colors_list or []
        required_tags = job.required_tags or []
        if job.not_before:
            search_start = max(search_start, self._time_to_slot_ceil(job.not_before, start_date))

        from core.dispatch_identity import ownership_refusal
        from modules.printers.services import automatic_dispatch_unsupported_reason as dispatch_unsupported_reason
        from core.controlled_parts import dispatch_refusal
        from sqlalchemy.orm import object_session
        db = object_session(job)
        from core import printer_reservations as calendar
        if reservations is None:
            reservations = calendar.windows(db, printer_states, start_date, self._slot_to_time(total_slots, start_date))
            members = calendar.memberships(db, [job]) if reservations else {}
        if schedules is None:
            schedules = printer_availability.load(db, printer_states, start_date, self._slot_to_time(total_slots, start_date))
        for printer_id, state in printer_states.items():
            # Only a successful assignment changes capacity, colors or load. Cache
            # negative results too, along with the windows that prevented a fit.
            circuit = circuits.get(printer_id) if circuits else None
            revision = (state.job_count, circuit.version if circuit else None)
            conflicts = blocked_windows
            if fit_cache is not None:
                cached = fit_cache.get(printer_id)
                if cached and cached[0] == revision:
                    if cached[1] is not None:
                        candidates.append(cached[1])
                    blocked_windows.update(cached[2])
                    continue
                conflicts = {}
                fit_cache[printer_id] = (revision, None, conflicts)
            from core.controlled_scheduler import refusal
            if refusal(db, job.id, printer_id):
                continue
            if dispatch_unsupported_reason(state.printer):
                continue
            if state.authority is None or ownership_refusal(
                    {'charged_to_org_id': job.charged_to_org_id}, state.authority):
                continue
            if required_printer_id is not None and printer_id != required_printer_id:
                continue

            # Model constraint for model-specific files: the printer's identity
            # (auto-detected machine_type, else model) must be the same machine
            # through the Bambu model table. Fail closed: a printer with no
            # identity at all never receives a model-specific file.
            if required_printer_model:
                identity = _printer_identity(state.printer)
                if not identity or not _same_printer_model(identity, required_printer_model):
                    continue

            # Tag constraint: skip printers missing required tags
            if required_tags:
                printer_tags = state.printer.tags or []
                if not all(t in printer_tags for t in required_tags):
                    continue

            # Target type constraint: filter by machine_type or protocol
            job_target_type = getattr(job, 'target_type', 'specific') or 'specific'
            job_target_filter = getattr(job, 'target_filter', None)
            if job_target_type == 'model' and job_target_filter:
                # Same single model table as file matching (X1C == "Bambu Lab X1 Carbon" == BL-P001).
                identity = _printer_identity(state.printer)
                if not identity or not _same_printer_model(identity, job_target_filter):
                    continue
            elif job_target_type == 'protocol' and job_target_filter:
                printer_protocol = getattr(state.printer, 'api_type', None)
                if not matches_protocol_target(printer_protocol, job_target_filter):
                    continue

            # Material routing (scheduler_materials): `require` drops a known mismatch.
            if material_plan is not None and material_plan.excludes(job.id, printer_id):
                continue

            if required_printer_id is None and required_nozzle is not None:
                mismatch = known_nozzle_misfit(required_nozzle, state.printer)
                if nozzle_checks is not None:
                    nozzle_checks[printer_id] = mismatch
                if mismatch is not None:
                    continue

            # Calculate color match score (0-100)
            color_score = self._calculate_color_score(state.colors, required_colors)
            requires_setup = self._requires_setup(state.colors, required_colors)
            
            setup_slots = self.config.setup_duration_slots if requires_setup else 0
            hours = self.print_plan.hours(printer_id, job.effective_duration)
            duration_slots = self.print_plan.slots(hours, self.slot_minutes)
            schedule = schedules.get(printer_id)
            if hours_refusals is not None and schedules:
                duration = (timedelta(minutes=setup_slots * self.slot_minutes)
                            + max(timedelta(hours=hours), timedelta(minutes=duration_slots * self.slot_minutes)))
                hours_refusals[printer_id] = printer_availability.refusal(schedule, start_date, start_date + duration)
            # Find first available slot on this printer
            start_slot = self._find_first_available_slot(
                printer_id=printer_id,
                duration_slots=duration_slots + setup_slots,
                usage_map=usage_map,
                start_date=start_date,
                total_slots=total_slots,
                search_start=search_start,
                bed_clear_minutes=state.printer.bed_clear_minutes,
                reservations=reservations.get(printer_id), user_id=calendar.job_user(job), blocked_windows=conflicts,
                group_id=members.get(calendar.job_user(job)), print_hours=hours,
                setup_slots=setup_slots, availability=schedule, circuit=circuit, circuit_refusals=circuit_refusals,
                must_start_attended=self._attended_enabled() and needs_person_between_jobs(state.printer, self.sending),
                attended_mask=attended_mask,
            )
            
            if fit_cache is not None:
                blocked_windows.update(conflicts)
            if start_slot is None:
                continue  # No space on this printer
            
            # Calculate actual job start (after setup if needed)
            job_start_slot = start_slot + setup_slots
            job_start_time = self._slot_to_time(job_start_slot, start_date)
            end_slot = job_start_slot + duration_slots
            end_time = self._slot_to_time(end_slot, start_date)
            
            # Calculate priority score
            # Higher score = better fit
            score = 0
            
            # Color match bonus (0-100 points)
            score += color_score

            # Material match (`prefer` only; 0 otherwise)
            if material_plan is not None:
                score += material_plan.bonus(job.id, printer_id)
            
            # No setup needed bonus
            if not requires_setup:
                score += 50
            
            # With printer-specific lengths, prefer an earlier finish at the same
            # weight as an earlier start. Setup is already scored separately.
            score -= start_slot * 0.1
            if self.print_plan.times:
                score -= (hours - job.effective_duration) * (60 / self.slot_minutes) * 0.1
            
            # Spread load across printers (slight penalty for busy printers)
            score -= state.job_count * 5
            
            # Priority bonus (higher priority jobs = lower number = more important)
            score += (5 - job.effective_priority) * 10
            
            candidates.append({
                "printer_id": printer_id,
                "printer_name": state.name,
                "start_slot": start_slot,
                "job_start_slot": job_start_slot,
                "end_slot": end_slot,
                "start_time": job_start_time,
                "end_time": end_time,
                "requires_setup": requires_setup,
                "match_score": color_score,
                "score": score
            })
            if fit_cache is not None:
                fit_cache[printer_id] = (revision, candidates[-1], conflicts)
        
        if not candidates:
            return None
        
        # Sort by score (highest first) and return best
        candidates.sort(key=lambda x: x["score"], reverse=True)
        return candidates[0]
    
    def _apply_assignment(
        self,
        job: Job,
        fit: Dict,
        printer_states: Dict[int, PrinterState],
        usage_map: Dict[Tuple[int, int], str],
        start_date: Optional[datetime] = None,
        total_slots: Optional[int] = None,
        circuits=None,
    ):
        """Apply a job assignment to the state tracking structures."""
        printer_id = fit["printer_id"]
        state = printer_states[printer_id]
        
        if circuits and printer_id in circuits:
            hours = self.print_plan.hours(printer_id, job.effective_duration)
            finish = max(fit["end_time"], fit["start_time"] + timedelta(hours=hours))
            circuits[printer_id].book(printer_id, fit["start_time"], finish, job.id)
        # Mark setup slots if needed
        if fit["requires_setup"]:
            for s in range(fit["start_slot"], fit["job_start_slot"]):
                usage_map[(printer_id, s)] = "SETUP"
        
        # Mark job slots
        for s in range(fit["job_start_slot"], fit["end_slot"]):
            usage_map[(printer_id, s)] = str(job.id)
        
        # Update printer state
        if job.colors_list:
            state.colors = [c.lower() for c in job.colors_list]
        state.job_count += 1
        state.last_item = job.item_name
        state.last_end_slot = fit["end_slot"]

        # When attended hours are on, the printer is not free until someone can clear the bed.
        if (
            self._attended_enabled()
            and needs_person_between_jobs(state.printer, self.sending)
            and start_date is not None
            and total_slots is not None
        ):
            ready_slot = self._printer_ready_slot(fit["end_time"], start_date, total_slots, state.printer.bed_clear_minutes)
            for s in range(max(0, fit["end_slot"]), min(total_slots, ready_slot)):
                usage_map.setdefault((printer_id, s), "CLEAR")
            state.last_end_slot = max(state.last_end_slot, ready_slot)


_run_lock = Lock()


def run_scheduler(db: Session, config: Optional[SchedulerConfig] = None, *, automatic_at=None) -> Optional[SchedulerResult]:
    """Serialize runs within the app worker. A background tick never waits for a run."""
    if not _run_lock.acquire(blocking=False):
        if automatic_at is not None:
            return None
        # Never wait while holding a transaction the running planner may need.
        db.commit()
        _run_lock.acquire()
    try:
        return Scheduler(config or SchedulerConfig.from_saved_settings(db), automatic_at=automatic_at).run(db)
    finally:
        _run_lock.release()
