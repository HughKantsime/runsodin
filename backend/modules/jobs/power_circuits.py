"""One shared print calendar per circuit. All instants here are naive UTC."""
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from sqlalchemy import text

from modules.jobs import not_before, real_print_times
from modules.jobs.scheduler_job_order import row_duration


def enabled():
    from license_manager import get_license
    return get_license().has_feature("power_circuits")


@dataclass(frozen=True)
class Refusal:
    name: str
    until: datetime | None

    @property
    def message(self):
        return f"Waiting for power: the circuit {self.name} is at its limit."


@dataclass
class Circuit:
    id: int
    name: str
    limit: int
    watts: dict[int, int] = field(default_factory=dict)
    intervals: list[tuple[int, datetime, datetime, int | None]] = field(default_factory=list)
    version: int = 0
    _blocked: dict = field(default_factory=dict)

    def book(self, pid, start, end, job_id=None):
        self.intervals.append((pid, not_before.utc(start), not_before.utc(end), job_id))
        self.version += 1
        self._blocked.clear()

    def release(self, job_id):
        self.intervals = [span for span in self.intervals if span[3] != job_id]
        self.version += 1
        self._blocked.clear()

    def printing(self, now):
        at = not_before.utc(now)
        return {pid for pid, start, end, _ in self.intervals if start <= at < end}

    def blocked(self, printer_id):
        """Sweep interval endpoints once per printer and version. Count a printer at most once."""
        if printer_id in self._blocked:
            return self._blocked[printer_id]
        events = defaultdict(list)
        for pid, start, end, _ in self.intervals:
            if pid != printer_id and start < end:
                events[start].append((pid, 1))
                events[end].append((pid, -1))
        active = defaultdict(int)
        load = self.watts[printer_id]
        since = datetime.min if load > self.limit else None
        result = []
        for at, changes in sorted(events.items()):
            for pid, change in changes:
                if not active[pid]:
                    load += self.watts[pid]
                active[pid] += change
                if not active[pid]:
                    load -= self.watts[pid]
            if load > self.limit and since is None:
                since = at
            elif load <= self.limit and since is not None:
                result.append((since, at))
                since = None
        if since is not None:
            result.append((since, datetime.max))
        self._blocked[printer_id] = result
        return result

    def refusal(self, pid, start, end=None):
        start = not_before.utc(start)
        duration = not_before.utc(end) - start if end else timedelta(microseconds=1)
        candidate = start
        for left, right in self.blocked(pid):
            if right <= candidate:
                continue
            if left - candidate >= duration:
                break
            if right == datetime.max:
                return Refusal(self.name, None)
            candidate = right
        if candidate != start:
            return Refusal(self.name, candidate)


def load(db, now, print_plan=None, *, exclude_job=None):
    """Read every member, including inactive, held and unlicensed printers and paused jobs."""
    if not enabled():
        return {}
    now = not_before.utc(now)
    by_id, by_printer = {}, {}
    rows = db.execute(text("""
        SELECT c.id, c.name, c.limit_watts, p.printer_id, p.print_watts, j.id AS job_id,
               j.status, j.actual_start, j.scheduled_start, j.scheduled_end,
               j.duration_hours, j.quantity, m.build_time_hours
        FROM power_circuit_printers p JOIN power_circuits c ON c.id=p.circuit_id
        LEFT JOIN jobs j ON j.printer_id=p.printer_id AND j.status IN ('scheduled','printing','paused')
        LEFT JOIN models m ON m.id=j.model_id
    """)).all()
    if not rows:
        return {}
    if print_plan is None and any(r.status in ("printing", "paused") for r in rows):
        print_plan = real_print_times.load(db, {r.printer_id for r in rows})
    for row in rows:
        pid = row.printer_id
        if row.id not in by_id:
            by_id[row.id] = Circuit(row.id, row.name, row.limit_watts)
        circuit = by_id[row.id]
        circuit.watts[pid] = row.print_watts
        by_printer[pid] = circuit
        if row.job_id is None or row.job_id == exclude_job:
            continue
        if row.status == "scheduled":
            if row.scheduled_start:
                circuit.book(pid, row.scheduled_start, row.scheduled_end or datetime.max, row.job_id)
            continue
        began = row.actual_start or row.scheduled_start
        start = not_before.utc(began) if began else now
        end = not_before.utc(row.scheduled_end) if row.scheduled_end else start
        hours = print_plan.hours(pid, row_duration(row))
        if began and hours:
            end = max(end, start + timedelta(hours=hours))
        circuit.book(pid, start, end if end > now else datetime.max)
    for row in db.execute(text("""
        SELECT r.printer_id, r.started_at, r.remaining_minutes FROM print_jobs r
        JOIN power_circuit_printers p ON p.printer_id=r.printer_id
        WHERE r.status='running' AND r.scheduled_job_id IS NULL
    """)):
        minutes = row.remaining_minutes
        end = now + timedelta(minutes=minutes) if minutes and minutes > 0 else datetime.max
        if row.printer_id in by_printer:
            by_printer[row.printer_id].book(row.printer_id, row.started_at or now, end)
    return by_printer


def notice(db, pid, now, previous=None, *, start=None, end=None, exclude_job=None):
    circuit = load(db, now, exclude_job=exclude_job).get(pid)
    if circuit and (blocked := circuit.refusal(pid, start or now, end)):
        return " ".join(filter(None, (previous, blocked.message)))
    return previous


class PlanningLoad:
    """Share the snapshot between search and booking. Refresh after a concurrent commit."""
    def __init__(self, db, now, plan):
        self.now, self.plan = now, plan
        self.postgres = db.get_bind().dialect.name == "postgresql"
        self.check = enabled()
        self.circuits = {}
        if self.check:
            self.version = self._version(db)
            self.circuits = load(db, now, plan)

    def _version(self, db):
        if self.postgres:
            return db.scalar(text("SELECT pg_current_snapshot()::text"))
        return db.scalar(text("PRAGMA data_version"))

    def recheck(self, db):
        if not self.check:
            return
        if self.postgres:
            # Different printers can share a limit. Serialize simultaneous planners
            # in circuit order before accepting an optimistic fit.
            db.execute(text("SELECT id FROM power_circuits ORDER BY id FOR UPDATE")).all()
        # SQLite already holds its writer lock. Updates by this connection don't
        # advance data_version and have already been applied to the in-memory load.
        if self.version != self._version(db):
            self.circuits.clear()
            self.circuits.update(load(db, self.now, self.plan))
        self.check = False


def displace(db, scheduled, candidates, power, displaced):
    """Discard latest conflicting bookings first. Keep the real load until cleanup succeeds."""
    from modules.jobs.models import Job
    from modules.jobs.occupancy import lock_booking_printer, sqlite_writer

    def blocked(job, circuit):
        return circuit.refusal(job.printer_id, job.scheduled_start, job.scheduled_end)

    circuits = power.circuits
    if not any(j.printer_id in circuits and blocked(j, circuits[j.printer_id]) for j in candidates):
        return
    sqlite_writer(db)
    power.recheck(db)
    projected = {}
    for circuit in circuits.values():
        if circuit.id not in projected:
            projected[circuit.id] = replace(circuit, _blocked={}, intervals=[
                span for span in circuit.intervals if span[3] not in displaced])

    def newest(job):
        stamp = job.updated_at or job.created_at
        return (not_before.utc(stamp) if stamp else datetime.min, job.id)

    for old in sorted(candidates, key=newest, reverse=True):
        pid = old.printer_id
        if old.id in displaced or pid not in circuits:
            continue
        circuit = projected[circuits[pid].id]
        if not blocked(old, circuit):
            continue
        job = scheduled.filter(Job.id == old.id).with_for_update(skip_locked=True).populate_existing().first()
        if (job and job.printer_id == pid and lock_booking_printer(db, pid, skip_locked=True) is not None
                and blocked(job, circuit)):
            displaced.add(job.id)
            circuit.release(job.id)
