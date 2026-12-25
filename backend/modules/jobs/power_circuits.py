"""One shared print calendar per circuit. All instants here are naive UTC."""
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from modules.jobs import not_before, real_print_times
from modules.jobs.scheduler_job_order import row_duration


def enabled():
    from license_manager import get_license
    return get_license().has_feature("power_circuits")


CIRCUIT_LOCK = 71403114720481118


def lock(db, printer_ids=None):
    """Serialize writes before any job or printer lock. Circuit edits pass no filter."""
    from modules.jobs.occupancy import sqlite_writer
    conn = db.connection() if isinstance(db, Session) else db
    if conn.dialect.name == "sqlite":
        sqlite_writer(conn)
        return True
    if not enabled():
        return False
    if printer_ids is None:
        conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": CIRCUIT_LOCK})
        return True
    # The membership probe and conditional lock share one statement. A waiter
    # must read the actual load in a subsequent statement with a fresh snapshot.
    statement = text("""
        SELECT pg_advisory_xact_lock(:key) WHERE EXISTS (
            SELECT 1 FROM power_circuit_printers WHERE printer_id IN :ids)
    """).bindparams(bindparam("ids", expanding=True))
    ids = [pid for pid in printer_ids if pid is not None]
    return bool(ids) and conn.execute(statement, {"key": CIRCUIT_LOCK, "ids": ids}).first() is not None


def lock_for_edit(db, printer_ids):
    """Lock the circuit and report whether this edit involves a member."""
    if db.get_bind().dialect.name != "sqlite":
        return lock(db, printer_ids)
    if not enabled():
        return False
    # SQLite's writer lock alone says nothing about membership.
    lock(db, printer_ids)
    statement = text("SELECT 1 FROM power_circuit_printers WHERE printer_id IN :ids LIMIT 1").bindparams(
        bindparam("ids", expanding=True))
    return db.scalar(statement, {"ids": printer_ids}) is not None


def prepare_booking(db, job_id, printer_ids):
    """Keep production parents ahead of circuit, printer and job locks, as in the planner."""
    from core.order_production import prepare_job_write
    from modules.jobs.occupancy import sqlite_writer
    sqlite_writer(db)
    parents = prepare_job_write(db, [job_id])
    lock(db, printer_ids)
    return parents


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
    version: object = field(default_factory=object)
    _blocked: dict = field(default_factory=dict)

    def book(self, pid, start, end, job_id=None):
        self.intervals.append((pid, not_before.utc(start), not_before.utc(end), job_id))
        self.version = object()
        self._blocked.clear()

    def release(self, job_id):
        self.intervals = [span for span in self.intervals if span[3] != job_id]
        self.version = object()
        self._blocked.clear()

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
               CAST(j.status AS VARCHAR(20)) AS status, j.actual_start, j.scheduled_start, j.scheduled_end,
               j.duration_hours, j.quantity, m.build_time_hours, NULL AS remaining_minutes
        FROM power_circuit_printers p JOIN power_circuits c ON c.id=p.circuit_id
        LEFT JOIN jobs j ON j.printer_id=p.printer_id AND j.status IN ('scheduled','printing','paused')
        LEFT JOIN models m ON m.id=j.model_id
        UNION ALL
        SELECT c.id, c.name, c.limit_watts, p.printer_id, p.print_watts, NULL,
               'running', r.started_at, NULL, NULL, NULL, NULL, NULL, r.remaining_minutes
        FROM print_jobs r JOIN power_circuit_printers p ON p.printer_id=r.printer_id
        JOIN power_circuits c ON c.id=p.circuit_id
        WHERE r.status='running' AND r.scheduled_job_id IS NULL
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
        if row.status == "running":
            minutes = row.remaining_minutes
            end = now + timedelta(minutes=minutes) if minutes and minutes > 0 else datetime.max
            circuit.book(pid, row.actual_start or now, end)
            continue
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
    return by_printer


@dataclass
class LiveLoad:
    name: str
    limit: int
    watts: dict[int, int] = field(default_factory=dict)
    active: set[int] = field(default_factory=set)
    total: int = 0

    def refusal(self, pid):
        if self.total + (0 if pid in self.active else self.watts[pid]) > self.limit:
            return Refusal(self.name, None)


def live(db):
    """Count each active printer once, including starts with no known outcome."""
    if not enabled():
        return {}
    by_id, by_printer = {}, {}
    for row in db.execute(text("""
        SELECT c.id, c.name, c.limit_watts, p.printer_id, p.print_watts,
            (EXISTS (SELECT 1 FROM jobs j WHERE j.printer_id=p.printer_id AND j.status IN ('printing','paused'))
             OR EXISTS (SELECT 1 FROM print_jobs r WHERE r.printer_id=p.printer_id
                        AND r.status='running' AND r.scheduled_job_id IS NULL)
             OR d.printer_id IS NOT NULL) AS active
        FROM power_circuit_printers p JOIN power_circuits c ON c.id=p.circuit_id
        LEFT JOIN printer_dispatch_claims d ON d.printer_id=p.printer_id
            AND d.state IN ('preparing','adapter_entered','accepted','uncertain')
    """)):
        if row.id not in by_id:
            by_id[row.id] = LiveLoad(row.name, row.limit_watts)
        circuit = by_id[row.id]
        circuit.watts[row.printer_id] = row.print_watts
        by_printer[row.printer_id] = circuit
        if row.active:
            circuit.active.add(row.printer_id)
            circuit.total += row.print_watts
    return by_printer


def start_refusal(db, pid):
    circuit = live(db).get(pid)
    return circuit.refusal(pid) if circuit else None


def notice(db, pid, *, start=None, end=None, exclude_job=None):
    if start is None:
        blocked = start_refusal(db, pid)
    else:
        circuit = load(db, not_before.now_utc(), exclude_job=exclude_job).get(pid)
        blocked = circuit and circuit.refusal(pid, start, end)
    return {"circuit": blocked.name} if blocked else None


class PlanningLoad:
    """Use the optimistic calendar for search and a locked one for writes."""
    def __init__(self, db, now, plan):
        self.now, self.plan = now, plan
        self.circuits = load(db, now, plan)
        self.transaction = None
        self.locked = False

    def recheck(self, db, printer_ids=None):
        # Successful savepoints retain the outer transaction's lock. Its own
        # changes are applied by release() and book(). Never reuse across commits.
        if self.transaction is not None and self.transaction is db.get_transaction():
            return
        if not enabled():
            return
        if printer_ids is None:
            printer_ids = db.execute(text("SELECT printer_id FROM power_circuit_printers")).scalars()
        self.locked = lock(db, printer_ids)
        self.transaction = db.get_transaction()
        self.circuits.clear()
        if self.locked:
            self.circuits.update(load(db, self.now, self.plan))

    def joined_since_check(self, db, pid):
        # With no circuit at the first write we hold only row locks. After
        # locking the destination, defer a newly joined printer instead of
        # waiting for an advisory lock in the opposite order.
        return self.transaction is not None and not self.locked and db.scalar(text(
            "SELECT 1 FROM power_circuit_printers WHERE printer_id=:pid"), {"pid": pid})


def displace(db, scheduled, candidates, power, displaced):
    """Discard latest conflicting bookings first. Keep the real load until cleanup succeeds."""
    from modules.jobs.models import Job
    from modules.jobs.occupancy import lock_booking_printer

    def blocked(job, circuit):
        return circuit.refusal(job.printer_id, job.scheduled_start, job.scheduled_end)

    circuits = power.circuits
    if not any(j.printer_id in circuits and blocked(j, circuits[j.printer_id]) for j in candidates):
        return
    power.recheck(db, {j.printer_id for j in candidates})
    # A move may have changed the release order while we waited. Refresh the
    # scheduled jobs once, then verify each release under its own row lock.
    candidates = scheduled.populate_existing().all()
    projected = {}
    for circuit in circuits.values():
        if circuit.id not in projected:
            projected[circuit.id] = replace(circuit, _blocked={}, intervals=[
                span for span in circuit.intervals if span[3] not in displaced])

    def latest(job):
        return not_before.utc(job.scheduled_start), job.id

    for old in sorted(candidates, key=latest, reverse=True):
        pid = old.printer_id
        if old.id in displaced or pid not in circuits:
            continue
        circuit = projected[circuits[pid].id]
        if not blocked(old, circuit):
            continue
        if lock_booking_printer(db, pid, skip_locked=True) is None:
            continue
        job = scheduled.filter(Job.id == old.id, Job.printer_id == pid).with_for_update(
            skip_locked=True).populate_existing().first()
        if job and blocked(job, circuit):
            displaced.add(job.id)
            circuit.release(job.id)
