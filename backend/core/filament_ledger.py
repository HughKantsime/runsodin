"""The only writer of filament consumption and durable physical-print evidence.

Print claims survive job, spool and archive deletion. Job-only completions keep
an attempt marker until a physical print is linked and carries usage candidates.
The caller owns the transaction; no ledger function commits.
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Mapping, Optional
from uuid import uuid4

from core.audit_writer import system_details
from core.spool_weight_changes import spool_weight_savepoint, weight_changed
from core.spool_weight_history import ams_balance_at_start
from core.spool_seals import break_spool_seal
from core.system_config_values import config_text
from core.spoolman_settings import queue_spoolman_usage
from core.print_attempts import (PREFIX, attempt_seq, attempt_starts, bound_print_attempt, moment,
                                 filament_marker_for)

log = logging.getLogger("odin.filament_ledger")

AUTO_PREFIX = "auto:"
MANUAL_PREFIX = "manual:"
NOTES_MAX = 255  # spool_usage.notes is VARCHAR(255)
MANUAL_NOTES_MAX = NOTES_MAX - len(MANUAL_PREFIX) - 1  # what an operator may write after "manual: "
SOURCES = frozenset({"operator_complete", "moonraker", "archive", "settlement"})
# Notes written by the automatic deducers before the ledger existed.
LEGACY_AUTO_NOTES = ("Auto-deducted on job #", "Moonraker observed extrusion", "Moonraker sliced estimate",
                     "Physical attempt ")

# prior-usage reasons
MARKER = "marker"                  # this print's (or, job-scoped, this attempt's) claim exists
PRINT_USAGE = "print_usage"        # a marker-less usage row exists for this physical print
JOB_USAGE = "job_usage"            # print-scoped: the attempt was deducted job-level (operator)
LEGACY_JOB_USAGE = "legacy_job_usage"  # a marker-less automatic job row in this attempt


@dataclass
class LedgerResult:
    state: str                      # 'deducted' | 'already_deducted' | 'nothing_deducted'
    reason: Optional[str] = None    # for already_deducted: MARKER / PRINT_USAGE / LEGACY_JOB_USAGE
    deductions: list = field(default_factory=list)

    @property
    def deducted(self) -> bool:
        return self.state == "deducted"

    @property
    def unattributed(self) -> bool:
        """A print-scoped deduction refused because its attempt holds usage that cannot
        be attributed to this print (job-level or marker-less rows): reconcile it."""
        return self.state == "already_deducted" and self.reason in (PRINT_USAGE, JOB_USAGE, LEGACY_JOB_USAGE)


def _now():
    # Naive UTC, microsecond precision (portable for SQLite text and PostgreSQL timestamp).
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _utc(value):
    return moment(value)


LEGACY_MANUAL_NOTES = ("Manual weigh adjustment",)


def row_kind(notes) -> str:
    """'ledger' (written here; always covered by a claim marker), 'auto' (a legacy
    automatic deduction), 'manual', or 'unknown' (a legacy row whose writer cannot be told)."""
    text_value = notes or ""
    if text_value.startswith(AUTO_PREFIX):
        return "ledger"
    if text_value.startswith(LEGACY_AUTO_NOTES):
        return "auto"
    if text_value.startswith(MANUAL_PREFIX) or text_value.startswith(LEGACY_MANUAL_NOTES):
        return "manual"
    return "unknown"


def _audit_resets(run, job_id):
    return [moment for moment in (_utc(row[0]) for row in run(
        "SELECT timestamp FROM audit_logs WHERE action = 'job.reset' AND entity_type = 'job' AND entity_id = :jid",
        {"jid": int(job_id)}).fetchall()) if moment is not None]


@dataclass(frozen=True)
class AttemptView:
    """One attempt of a job: its marker seq and its time window [start, end).

    ``floor`` additionally bounds job-level rows of the *current* attempt by the
    job's actual_start (for resets that left no trace).
    """
    seq: int
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    floor: Optional[datetime] = None

    def holds(self, moment) -> bool:
        if moment is None:
            return self.start is None and self.floor is None
        lower = max([b for b in (self.start, self.floor) if b is not None], default=None)
        return (lower is None or moment >= lower) and (self.end is None or moment < self.end)

    def same_attempt(self, other) -> bool:
        # A counted attempt is its seq. Only attempt 0 can hold several windows
        # (resets from before the counter existed), told apart by their start.
        return self.seq == other.seq and (self.seq > 0 or self.start == other.start)


def current_attempt(run, job_id) -> AttemptView:
    seq = attempt_seq(run, job_id)
    starts = attempt_starts(run, job_id)
    bounds = sorted(set(starts.values()) | set(_audit_resets(run, job_id)))
    if seq > 0 and seq in starts:
        start = starts[seq]
    else:
        if seq > 0:
            log.warning("Job %s attempt %s has no reset anchor; using its latest audited reset", job_id, seq)
        start = bounds[-1] if bounds else None
    row = run("SELECT actual_start FROM jobs WHERE id = :jid", {"jid": int(job_id)}).fetchone()
    return AttemptView(seq, start, None, _utc(row[0]) if row else None)


def _window_around(bounds, started, ceiling=None):
    before = [b for b in bounds if b <= started]
    after = [b for b in bounds if b > started and (ceiling is None or b < ceiling)]
    return before[-1] if before else None, after[0] if after else ceiling


def print_attempt(run, job_id, print_job_id) -> AttemptView:
    """The attempt a physical print belongs to -- never simply the job's current one.

    A bound print (core.print_attempts.bind_print_attempt, at create/link time)
    belongs to its bound attempt and spans that attempt's own window:
    [reset that began it, next reset). Attempt 0 ends at the first counted reset;
    within it, resets from before the counter (audit only) are told apart by the
    print's started_at. An unbound (older) print belongs to the attempt whose
    reset window holds its started_at. A missing anchor falls back explicitly to
    the started_at window, with a warning.
    """
    row = run("SELECT started_at FROM print_jobs WHERE id = :p", {"p": int(print_job_id)}).fetchone()
    started = _utc(row[0]) if row else None
    bound = bound_print_attempt(run, print_job_id, job_id)
    starts = attempt_starts(run, job_id)
    audits = sorted(set(_audit_resets(run, job_id)))
    if bound is not None:
        later = sorted(moment_ for seq, moment_ in starts.items() if seq > bound)
        end = later[0] if later else None
        if bound > 0 and bound in starts:
            return AttemptView(bound, starts[bound], end)
        if bound == 0:
            if started is None:
                return AttemptView(0, None, end)
            start, sub_end = _window_around(audits, started, end)
            return AttemptView(0, start, sub_end)
        log.warning("Print %s is bound to attempt %s of job %s, whose anchor is missing; "
                    "using its started_at window", print_job_id, bound, job_id)
    if started is None:
        if bound is None:
            return current_attempt(run, job_id)
        return AttemptView(bound, None, None)
    start, end = _window_around(sorted(set(starts.values()) | set(audits)), started)
    seq = bound if bound is not None else sum(1 for moment_ in starts.values() if moment_ <= started)
    return AttemptView(seq, start, end)


def attempt_anchor(run, job_id):
    """Earliest time a usage row of the current attempt can carry (None: no bound)."""
    view = current_attempt(run, job_id)
    known = [moment for moment in (view.start, view.floor) if moment is not None]
    return max(known) if known else None


def _attempt_rows(run, job_id, view, kinds):
    """print_job_id of every usage row of ``kinds`` that belongs to attempt ``view``.

    A row naming a physical print belongs to that print's own attempt (a late
    archive written after a reset still belongs to the earlier attempt); a
    job-level row belongs to the attempt whose window holds its used_at.
    """
    prints = {}
    rows = run("SELECT print_job_id, used_at, notes FROM spool_usage WHERE job_id = :jid", {"jid": int(job_id)}).fetchall()
    for print_job, used_at, notes in rows:
        if row_kind(notes) not in kinds:
            continue
        if print_job is not None:
            if print_job not in prints:
                prints[print_job] = print_attempt(run, job_id, print_job)
            if prints[print_job].same_attempt(view):
                yield print_job
        elif view.holds(_utc(used_at)):
            yield None


def print_key(run, print_job_id):
    row = run("SELECT id,COALESCE(economic_birth_nonce,'') FROM print_jobs WHERE id=:id",
              {'id': print_job_id}).fetchone()
    return tuple(row) if row else None


def print_evidence(run, print_job_ids):
    """One indexed batch, matched to each physical print's immutable birth."""
    ids = sorted(set(p for p in print_job_ids if p is not None))
    result = {pid: ('none', []) for pid in ids}
    if not ids:
        return result
    params = {f'p{i}': pid for i, pid in enumerate(ids)}
    rows = run("SELECT e.print_job_id,e.kind,e.usage_id,e.spool_id,COALESCE(u.weight_used_g,c.grams_corrected,e.grams),e.used_at,e.reason,e.source,u.notes,u.id IS NOT NULL "
               "FROM print_filament_evidence e JOIN print_jobs p ON p.id=e.print_job_id "
               "AND COALESCE(p.economic_birth_nonce,'')=e.print_birth_nonce "
               "LEFT JOIN spool_usage u ON u.id=e.usage_id AND u.spool_id=e.spool_id AND u.used_at=e.used_at "
               "AND (u.print_job_id IS NULL OR u.print_job_id=e.print_job_id) "
               "LEFT JOIN filament_corrections c ON c.print_job_id=e.print_job_id AND c.print_birth_nonce=e.print_birth_nonce "
               "AND c.recorded_usage_id=e.usage_id AND c.spool_id=e.spool_id AND c.undone_at IS NULL "
               "WHERE NOT (e.kind IN ('manual','unattributed') AND EXISTS ("
               "SELECT 1 FROM print_filament_evidence claimed WHERE claimed.kind='usage' "
               "AND claimed.usage_id=e.usage_id AND claimed.spool_id=e.spool_id AND claimed.used_at=e.used_at "
               "AND (claimed.print_job_id<>e.print_job_id OR claimed.print_birth_nonce<>e.print_birth_nonce))) "
               "AND e.print_job_id IN ("
               + ','.join(':'+k for k in params) + ') ORDER BY e.id', params).fetchall()
    for pid, kind, uid, spool, grams, at, reason, source, notes, live in rows:
        state, evidence = result[pid]
        evidence.append(dict(kind=kind, usage_id=uid, spool_id=spool, grams=grams,
                             used_at=at, reason=reason, source=source, notes=notes or '', live=bool(live)))
        result[pid] = ('final' if kind in ('usage', 'closed') or state == 'final' else 'ask', evidence)
    return result


def job_link_is_live(run, print_job_id, job_id):
    """Distinguish explicit/legacy live links from a deleted job's reused id."""
    row = run('SELECT p.started_at,p.ended_at,j.created_at,j.actual_start FROM print_jobs p '
              'JOIN jobs j ON j.id=p.scheduled_job_id WHERE p.id=:pid AND j.id=:job',
              {'pid': print_job_id, 'job': job_id}).fetchone()
    if row is None:
        return False
    if bound_print_attempt(run, print_job_id, job_id) is not None:
        return True
    started, ended, created, actual = map(moment, row)
    return bool((started is not None and created is not None and started >= created)
                or (actual is not None and (ended or started) is not None and actual <= (ended or started)))


def _current_prints(run, job_id):
    current = current_attempt(run, job_id)
    rows = run('SELECT p.id,p.started_at FROM print_jobs p JOIN jobs j ON j.id=p.scheduled_job_id '
               'WHERE j.id=:job ORDER BY p.id', {'job': job_id}).fetchall()
    return [pid for pid, started in rows if job_link_is_live(run, pid, job_id) and print_attempt(run, job_id, pid).same_attempt(current)
            and (bound_print_attempt(run, pid, job_id) is not None or current.holds(moment(started)))]


def prior_attempt_usage(run, job_id, print_job_id=None) -> Optional[str]:
    if print_job_id is not None:
        state, rows = print_evidence(run, [print_job_id])[print_job_id]
        if state == 'final':
            return MARKER
        if any(r['kind'] == 'unattributed' for r in rows):
            return JOB_USAGE
        # A usage row that names this print without evidence: written by an older
        # version (a rollback after the upgrade) or by anything that bypassed this
        # ledger. The row itself is the direct record; never deduct on top of it.
        if run('SELECT 1 FROM spool_usage WHERE print_job_id=:pid LIMIT 1', {'pid': print_job_id}).fetchone():
            return PRINT_USAGE
        return None  # Manual use never names a print and never prevents automatic deduction.
    if job_id is None:
        return None
    view = current_attempt(run, job_id)
    if run('SELECT 1 FROM system_config WHERE key=:key', {'key': filament_marker_for(job_id, view.seq)}).fetchone():
        return MARKER
    if any(state == 'final' or any(r['kind'] == 'unattributed' for r in rows)
           for state, rows in print_evidence(run, _current_prints(run, job_id)).values()):
        return PRINT_USAGE
    if any(True for _ in _attempt_rows(run, job_id, view, ('auto',))):
        return LEGACY_JOB_USAGE
    return None


def _append_evidence(run, key, *, kind, source, claim=None, row=None, reason=None):
    row = row or {}
    inserted = run('INSERT INTO print_filament_evidence '
               '(print_job_id,print_birth_nonce,kind,claim,source,usage_id,spool_id,grams,used_at,reason) '
               'VALUES(:pid,:nonce,:kind,:claim,:source,:uid,:spool,:grams,:at,:reason) ON CONFLICT DO NOTHING',
               dict(pid=key[0], nonce=key[1], kind=kind, claim=claim, source=source,
                    uid=row.get('usage_id'), spool=row.get('spool_id'), grams=row.get('grams'),
                    at=row.get('used_at'), reason=reason)).rowcount == 1
    if inserted and kind == 'usage' and source in ('settlement_counted', 'settlement_accepted', 'backfill'):
        # A confirmed physical print can establish or correct the printer for
        # a previously job-only charge. Match the full identity in case its ID was reused.
        run("UPDATE spool_usage SET charged_printer_id = (SELECT printer_id FROM print_jobs WHERE id=:pid) "
            "WHERE id=:uid AND spool_id=:spool AND used_at=:at "
            "AND charged_printer_id IS DISTINCT FROM (SELECT printer_id FROM print_jobs WHERE id=:pid)",
            dict(pid=key[0], uid=row['usage_id'], spool=row['spool_id'], at=row['used_at']))
    return inserted


def _claimed_elsewhere(run, key, row):
    return run("SELECT 1 FROM print_filament_evidence WHERE kind='usage' AND usage_id=:uid "
               'AND spool_id=:spool AND used_at=:at AND (print_job_id<>:pid OR print_birth_nonce<>:nonce) LIMIT 1',
               dict(uid=row['usage_id'], spool=row['spool_id'], at=row['used_at'], pid=key[0], nonce=key[1])).fetchone()


def note_candidates(run, print_job_id, usage_ids, *, kind, source, reason=None):
    if kind not in ('manual', 'unattributed'):
        raise ValueError('A candidate must be manual or unattributed')
    key = print_key(run, print_job_id)
    if key is None:
        return
    rows = _usage_rows(run, usage_ids)
    _lock_spools(run, [r['spool_id'] for r in rows])
    existing = print_evidence(run, [print_job_id])[print_job_id][1]
    identities = {(r['usage_id'], r['spool_id'], str(r['used_at']), r['kind']) for r in existing}
    for row in rows or ([{}] if not usage_ids else []):
        if row and (_claimed_elsewhere(run, key, row) or
                    (row['usage_id'], row['spool_id'], str(row['used_at']), kind) in identities):
            continue
        if not row and any(r['kind'] == kind and r['reason'] == reason and r['usage_id'] is None for r in existing):
            continue
        _append_evidence(run, key, kind=kind, source=source, row=row, reason=reason)


def carry_job_candidates(run, print_job_id, job_id, *, source='link'):
    if not job_link_is_live(run, print_job_id, job_id):
        return
    view = print_attempt(run, job_id, print_job_id)
    rows = run('SELECT id,used_at,notes FROM spool_usage WHERE job_id=:job AND print_job_id IS NULL',
               {'job': job_id}).fetchall()
    for kind in ('manual', 'unattributed'):
        ids = [uid for uid, at, notes in rows if view.holds(moment(at))
               and (row_kind(notes) == 'manual') == (kind == 'manual')]
        if ids:
            note_candidates(run, print_job_id, ids, kind=kind, source=source)


def _claim(run, key, value) -> bool:
    result = run("INSERT INTO system_config (key, value) VALUES (:k, :v) ON CONFLICT (key) DO NOTHING",
                 {"k": key, "v": json.dumps(value)})
    return getattr(result, "rowcount", 0) == 1


def _clean(grams_by_spool: Mapping) -> list:
    items = []
    for spool_id, grams in (grams_by_spool or {}).items():
        try:
            value = float(grams)
        except (TypeError, ValueError):
            continue
        if spool_id is not None and math.isfinite(value) and value > 0:
            items.append((int(spool_id), value))
    return sorted(items)


def _lock_spools(run, spool_ids) -> set:
    """Row-lock spools in id order (portable: SQLite writer lock / PostgreSQL row lock).

    Lock order on every ledger path: spool rows in ascending id first, then the
    claim keys. Archive accounting locks the same spools in the same order before
    calling the ledger, so archive and operator completion never wait on each
    other in opposite orders.
    """
    return {spool_id for spool_id in sorted(set(spool_ids))
            if getattr(run("UPDATE spools SET id = id WHERE id = :id", {"id": spool_id}), "rowcount", 0) == 1}


def _measured_print_start(started_at, measured_at):
    """Keep microseconds here, even when the print started on a whole second."""
    from core.db_compat import as_utc_datetime
    try:
        start = as_utc_datetime(started_at)
        return start if as_utc_datetime(measured_at) >= start else None
    except (TypeError, ValueError, OverflowError):
        return None


def _deduct(run, spool_id, grams, *, job_id, print_job_id, source, notes, allow_unknown_balance=False,
            print_start=None, used_at=None, keep_balance=False):
    """Record usage on a locked spool, retaining an unknown or newer balance when requested."""
    row = run("""SELECT remaining_weight_g, spoolman_spool_id, remaining_measured_g,
        remaining_measured_printer_id, remaining_measured_at FROM spools WHERE id = :id""",
        {"id": spool_id}).fetchone()
    before = row[0] if row else None
    try:
        invalid_balance = before is not None and not math.isfinite(float(before))
    except (ValueError, TypeError):
        invalid_balance = True
    if row is None or (before is None and not allow_unknown_balance) or invalid_balance:
        return None
    before = float(before) if before is not None else None
    remaining, shortfall = before, 0
    if before is not None and not keep_balance:
        # An unchanged AMS balance may already reflect part or all of this print.
        basis = before
        measured_g, measured_printer, measured_at = row[2:]
        if print_start is not None and before == measured_g and print_start[0] == measured_printer:
            start = _measured_print_start(print_start[1], measured_at)
            if start is not None:
                initial = ams_balance_at_start(run, spool_id, measured_printer, start)
                if initial is not None and initial > before:
                    basis = initial
        net = Decimal(str(basis)) - Decimal(str(grams))
        remaining, shortfall = max(0.0, min(before, float(net))), float(max(0, -net))
        run("UPDATE spools SET remaining_weight_g = :g WHERE id = :id", {"g": remaining, "id": spool_id})
    at = _now() if used_at is None else used_at
    # Freeze attribution at charge time. A later job reassignment must not move its grams.
    uid = run("INSERT INTO spool_usage (spool_id, job_id, print_job_id, weight_used_g, used_at, notes, charged_printer_id) "
        "VALUES (:spool, :job, :pj, :g, :at, :notes, CASE WHEN CAST(:pj AS INTEGER) IS NOT NULL "
        "THEN (SELECT printer_id FROM print_jobs WHERE id=:pj) ELSE "
        "(SELECT printer_id FROM jobs WHERE id=:job) END) RETURNING id",
        {"spool": spool_id, "job": job_id, "pj": print_job_id, "g": grams, "at": at, "notes": notes}).fetchone()[0]
    # Archives and operator completions have their own delivery paths. A monitor
    # deduction wins the print claim, so the later archive won't enqueue it.
    if source in ("manual", "moonraker"):
        queue_spoolman_usage(run, spool_id, row[1], grams, uid, at, manual=source == "manual", print_job_id=print_job_id)
    break_spool_seal(run, spool_id)
    if not keep_balance:
        weight_changed(spool_id, before, remaining)
    return {"_usage_id": uid, "_used_at": at, "spool_id": spool_id, "grams": grams, "remaining_g": remaining,
            "shortfall_g": shortfall, "spoolman_spool_id": row[1]}


def job_accounting_skip_reason(run, job_id) -> Optional[str]:
    """Resolve current-attempt physical ownership without changing spool attribution.

    A reset excludes earlier physical prints. Completion without a physical print
    retains the assigned-printer workflow. A reassignment is not evidence that the
    new printer's loaded spools supplied an existing physical print.
    """
    from core.config import settings
    from core.interfaces.filament_ownership import uses_external_filament_accounting
    if not settings.external_filament_accounting_printers:
        return None
    job = run("SELECT printer_id FROM jobs WHERE id = :id", {"id": int(job_id)}).fetchone()
    if not job:
        return "missing_job"
    current = current_attempt(run, job_id)
    prints = []
    for pid, printer, started in run(
            "SELECT p.id,p.printer_id,p.started_at FROM print_jobs p JOIN jobs j ON j.id=p.scheduled_job_id "
            "WHERE j.id=:id",
            {"id": int(job_id)}).fetchall():
        # An unreadable legacy start cannot rule out an external physical owner.
        # Keep that refusal conservative without treating the link as usage evidence.
        if not job_link_is_live(run, pid, job_id) and moment(started) is not None:
            continue
        if not print_attempt(run, job_id, pid).same_attempt(current):
            continue
        # Explicit bindings survive clock skew. Legacy unbound prints must also
        # fall within actual_start's floor when a pre-counter reset left no audit.
        started_at = moment(started)
        if bound_print_attempt(run, pid, job_id) is None and started_at is not None and not current.holds(started_at):
            continue
        prints.append((pid, printer))
    if len(prints) > 1:
        if uses_external_filament_accounting(job[0]) or any(uses_external_filament_accounting(printer) for _, printer in prints):
            return "ambiguous_physical_print"
        return None
    printer = prints[0][1] if prints else job[0]
    if uses_external_filament_accounting(printer):
        return "external_accounting"
    if prints and printer != job[0] and uses_external_filament_accounting(job[0]):
        return "printer_reassigned"
    return None


@dataclass(frozen=True)
class _JobAccountingDecision:
    job_id: int
    run: object
    skip_reason: Optional[str]


def job_accounting_decision(run, job_id) -> _JobAccountingDecision:
    """Evaluate once for a job-only deduction in the caller's current transaction.

    Reuse requires the exact same runner and job. Do not retain across commits.
    """
    return _JobAccountingDecision(int(job_id), run, job_accounting_skip_reason(run, job_id))


def record_job_filament(run, job_id, *, source: str, grams_by_spool: Mapping, print_job_id=None,
                        notes: str = "", allow_unknown_balance=False, _job_accounting=None) -> LedgerResult:
    """Deduct once per physical print (``print_job_id``) or per job attempt, claiming atomically."""
    if source not in SOURCES:
        raise ValueError(f"Unknown filament ledger source {source!r}")
    job_id = int(job_id) if job_id is not None else None
    print_job_id = int(print_job_id) if print_job_id is not None else None
    if job_id is None and print_job_id is None:
        raise ValueError("A filament deduction names a job or a physical print")
    from core.interfaces.filament_ownership import uses_external_filament_accounting
    from core.config import settings
    if _job_accounting is not None and (
            not isinstance(_job_accounting, _JobAccountingDecision)
            or _job_accounting.job_id != job_id or _job_accounting.run is not run
            or print_job_id is not None):
        raise ValueError("Accounting decision must name this job and transaction runner")
    # Physical history remains authoritative if the scheduled job is reassigned.
    if print_job_id is not None:
        if settings.external_filament_accounting_printers:
            printer = run("SELECT printer_id FROM print_jobs WHERE id = :id", {"id": print_job_id}).fetchone()
            if not printer:
                return LedgerResult("nothing_deducted", "missing_physical_print")
            if uses_external_filament_accounting(printer[0]):
                return LedgerResult("nothing_deducted", "external_accounting")
    else:
        decision = _job_accounting or job_accounting_decision(run, job_id)
        if decision.skip_reason:
            return LedgerResult("nothing_deducted", decision.skip_reason)
    if print_job_id is None:
        prior = prior_attempt_usage(run, job_id)
        if prior:
            return LedgerResult('already_deducted', prior)
        prints = _current_prints(run, job_id)
        if prints:
            print_job_id = max(prints)
    if print_job_id is not None:
        return record_print_usage(run, print_job_id, source=source, grams_by_spool=grams_by_spool,
                                  allow_unknown_balance=allow_unknown_balance, notes=notes)
    items = _clean(grams_by_spool)
    locked = _lock_spools(run, [spool for spool, _ in items])
    key = filament_marker_for(job_id, current_attempt(run, job_id).seq)
    if not items:
        return LedgerResult('nothing_deducted')
    if not _claim(run, key, {'source': source, 'print_job_id': None}):
        return LedgerResult('already_deducted', MARKER)
    deductions = []
    for spool, grams in items:
        if spool not in locked:
            continue
        row = _deduct(run, spool, grams, job_id=job_id, print_job_id=None, source=source,
                      notes=f'auto:{source}: {notes}'[:NOTES_MAX], allow_unknown_balance=allow_unknown_balance)
        if row:
            row.pop('_usage_id'); row.pop('_used_at')
            deductions.append(row)
    if not deductions:
        run('DELETE FROM system_config WHERE key=:key', {'key': key})
    return LedgerResult('deducted' if deductions else 'nothing_deducted', None, deductions)


def _usage_rows(run, ids):
    ids = sorted(set(ids))
    if not ids:
        return []
    if len(ids) > 500:
        return [row for offset in range(0, len(ids), 500) for row in _usage_rows(run, ids[offset:offset + 500])]
    params = {f'u{i}': uid for i, uid in enumerate(ids)}
    return [dict(zip(('usage_id', 'spool_id', 'grams', 'used_at', 'notes'), r)) for r in run(
        'SELECT id,spool_id,weight_used_g,used_at,notes FROM spool_usage WHERE id IN ('
        + ','.join(':'+k for k in params) + ') ORDER BY id', params).fetchall()]


def manual_rows_for_print(run, job_id, print_job_id):
    key = print_key(run, print_job_id)
    rows = print_evidence(run, [print_job_id]).get(print_job_id, ('none', []))[1]
    counted = {(r['usage_id'], r['spool_id'], str(r['used_at'])) for r in rows if r['kind'] == 'usage'}
    candidates = _distinct_usage([r for r in rows if r['kind'] == 'manual'
            and (r['usage_id'], r['spool_id'], str(r['used_at'])) not in counted
            and not _claimed_elsewhere(run, key, r)])
    return [r for r in candidates if r['live']]


def existing_rows_for_print(run, job_id, print_job_id):
    key = print_key(run, print_job_id)
    state, rows = print_evidence(run, [print_job_id]).get(print_job_id, ('none', []))
    kinds = ('usage',) if state == 'final' else ('unattributed',)
    result = {}
    for row in rows:
        if row['kind'] in kinds and row['usage_id'] is not None and not _claimed_elsewhere(run, key, row):
            result[(row['usage_id'], row['spool_id'], str(row['used_at']))] = row
    return [r for r in _distinct_usage(list(result.values())) if r['live']]


def _distinct_usage(rows):
    selected = {}
    for row in rows:
        previous = selected.get(row["usage_id"])
        if previous and (previous["spool_id"], str(previous["used_at"])) != (row["spool_id"], str(row["used_at"])):
            raise InvalidSettlementEvidence(DUPLICATE_USAGE)
        selected[row["usage_id"]] = row
    return list(selected.values())


DUPLICATE_USAGE = 'This print has different filament records with the same number. An administrator must review them before its filament can be settled.'
MISSING_USAGE = 'A selected filament record is no longer available. Reload the print and review its filament use.'
CLAIMED_USAGE = 'This filament use already belongs to another print. Reload the print and review its filament use.'
MISSING_SPOOL = 'A selected spool is no longer available. Reload the print and choose a spool.'
BACKFILL_CLAIMED = 'Filament use belongs to another print'
INVALID_BALANCE = "Spool {spool_id} has an invalid balance. Correct or weigh the spool, then try again."


class InvalidSettlementEvidence(ValueError):
    pass


class InvalidSettlementBalance(ValueError):
    def __init__(self, message, *, spool_id=None):
        super().__init__(message)
        self.spool_id = spool_id


def close_print(run, print_job_id, *, source, reason, counted_usage_ids=(), accepted_usage_ids=()):
    key = print_key(run, print_job_id)
    if key is None:
        raise ValueError('A settlement requires a physical print')
    rows = print_evidence(run, [print_job_id])[print_job_id][1]
    selected = set(counted_usage_ids) | set(accepted_usage_ids)
    candidates = {r['usage_id']: r for r in _distinct_usage([
        r for r in rows if r['usage_id'] in selected and not _claimed_elsewhere(run, key, r)])}
    if selected != set(candidates):
        raise InvalidSettlementEvidence(MISSING_USAGE)
    _lock_spools(run, [r['spool_id'] for r in candidates.values()])
    if any(_claimed_elsewhere(run, key, r) for r in candidates.values()):
        raise InvalidSettlementEvidence(CLAIMED_USAGE)
    if not _append_evidence(run, key, kind='closed', claim=1, source=source, reason=reason):
        return LedgerResult('already_deducted', MARKER)
    for uid, row in candidates.items():
        _append_evidence(run, key, kind='usage', source='settlement_counted' if uid in counted_usage_ids else 'settlement_accepted', row=row)
    return LedgerResult('nothing_deducted')


@spool_weight_savepoint()
def record_print_usage(run, print_job_id, *, source, grams_by_spool, allow_unknown_balance=False, notes=''):
    """Claim and deduct atomically, including when rival writers name different spools."""
    if source not in SOURCES:
        raise ValueError('Unknown filament ledger source')
    from core.interfaces.filament_ownership import uses_external_filament_accounting
    physical = run('SELECT scheduled_job_id,printer_id,started_at FROM print_jobs WHERE id=:id',
                   {'id': print_job_id}).fetchone()
    if physical is None:
        return LedgerResult('nothing_deducted', 'missing_physical_print')
    if uses_external_filament_accounting(physical[1]):
        return LedgerResult('nothing_deducted', 'external_accounting')
    prior = prior_attempt_usage(run, None, print_job_id)
    if prior:
        return LedgerResult('already_deducted', prior)
    key = print_key(run, print_job_id)
    items = _clean(grams_by_spool)
    locked = _lock_spools(run, [spool for spool, _ in items])
    prior = prior_attempt_usage(run, None, print_job_id)
    if prior:
        return LedgerResult('already_deducted', prior)
    # A deleted job link is retained for history, but cannot be used as a usage FK.
    job_id = physical[0] if job_link_is_live(run, print_job_id, physical[0]) else None
    run('SAVEPOINT filament_deduction', {})
    try:
        # Claim before deducting, as a settlement does: a rival writer for this print
        # waits on the claim (PostgreSQL) and is refused, instead of deducting from a
        # different spool and being rolled back. Nothing deducted keeps no claim.
        if not _append_evidence(run, key, kind='closed', claim=1, source=source, reason='deducted'):
            return LedgerResult('already_deducted', MARKER)
        deductions = []
        for spool, grams in items:
            if spool not in locked:
                continue
            entry = _deduct(run, spool, grams, job_id=job_id, print_job_id=print_job_id, source=source,
                            notes=f'auto:{source}: {notes}'[:NOTES_MAX], allow_unknown_balance=allow_unknown_balance,
                            print_start=(physical[1], physical[2]))
            if entry is None:
                continue
            row = dict(usage_id=entry.pop('_usage_id'), used_at=entry.pop('_used_at'), spool_id=spool, grams=grams)
            _append_evidence(run, key, kind='usage', source=source, row=row)
            deductions.append(entry)
        if not deductions:
            run('ROLLBACK TO SAVEPOINT filament_deduction', {})
            return LedgerResult('nothing_deducted')
        return LedgerResult('deducted', None, deductions)
    except Exception:
        run('ROLLBACK TO SAVEPOINT filament_deduction', {})
        raise
    finally:
        run('RELEASE SAVEPOINT filament_deduction', {})


def record_settlement(run, job_id, print_job_id, *, grams_by_spool, counted_usage_ids,
                      accept_existing=False, archive_id=None, reason=None):
    items = _clean(grams_by_spool)
    if len(items) != len(grams_by_spool):
        raise ValueError('Settlement deductions must be positive finite quantities')
    prior = prior_attempt_usage(run, job_id, print_job_id)
    if prior and not accept_existing:
        return LedgerResult('already_deducted', prior)
    if accept_existing:
        if not prior or items:
            raise ValueError('Accept existing requires a prior deduction and no new deduction')
        state, rows = print_evidence(run, [print_job_id])[print_job_id]
        if state == 'final':
            key = print_key(run, print_job_id)
            selected = {r['usage_id']: r for r in _distinct_usage([
                r for r in rows if r['kind'] == 'manual' and r['usage_id'] in counted_usage_ids
                and not _claimed_elsewhere(run, key, r)])}
            if set(selected) != set(counted_usage_ids):
                raise InvalidSettlementEvidence(MISSING_USAGE)
            _lock_spools(run, [r['spool_id'] for r in selected.values()])
            for row in selected.values():
                if _claimed_elsewhere(run, key, row):
                    raise InvalidSettlementEvidence(CLAIMED_USAGE)
                if not any(r['kind'] == 'usage' and r['usage_id'] == row['usage_id'] and r['spool_id'] == row['spool_id'] and str(r['used_at']) == str(row['used_at']) for r in rows):
                    _append_evidence(run, key, kind='usage', source='settlement_counted', row=row)
            return LedgerResult('nothing_deducted')
    if _lock_spools(run, [spool for spool, _ in items]) != {spool for spool, _ in items}:
        raise InvalidSettlementBalance(MISSING_SPOOL)
    selected = list(counted_usage_ids)
    accepted = [r['usage_id'] for r in existing_rows_for_print(run, job_id, print_job_id)] if accept_existing else []
    # Close first, then add usage under that claim. Caller rolls the transaction
    # back on any refused balance, outbox or audit write.
    outcome = close_print(run, print_job_id, source='settlement', reason=reason or 'operator_settled',
                          counted_usage_ids=selected, accepted_usage_ids=accepted)
    if outcome.state == 'already_deducted':
        return outcome
    key = print_key(run, print_job_id)
    job_id = job_id if job_link_is_live(run, print_job_id, job_id) else None
    deductions = []
    for spool, grams in items:
        entry = _deduct(run, spool, grams, job_id=job_id, print_job_id=print_job_id, source='settlement',
                        notes=f'auto:settlement: archive {archive_id}', allow_unknown_balance=True)
        if entry is None:
            raise InvalidSettlementBalance(INVALID_BALANCE.format(spool_id=spool), spool_id=spool)
        row = dict(usage_id=entry.pop('_usage_id'), used_at=entry.pop('_used_at'), spool_id=spool, grams=grams)
        _append_evidence(run, key, kind='usage', source='settlement', row=row)
        deductions.append(entry)
    return LedgerResult('deducted' if deductions else 'nothing_deducted', None, deductions)


def record_manual_usage(run, spool_id, grams, *, job_id=None, notes=None):
    items = _clean({spool_id: grams})
    if not items:
        return None
    if notes is not None and len(notes) > MANUAL_NOTES_MAX:
        raise ValueError(f'Manual usage notes are limited to {MANUAL_NOTES_MAX} characters')
    if not _lock_spools(run, [items[0][0]]):
        return None
    entry = _deduct(run, items[0][0], items[0][1], job_id=job_id, print_job_id=None, source='manual',
                    notes=f'manual: {notes}' if notes else 'manual:')
    if entry:
        entry['usage_id'] = entry.pop('_usage_id')
        entry.pop('_used_at')
        if job_id is not None:
            for pid in _current_prints(run, job_id):
                note_candidates(run, pid, [entry['usage_id']], kind='manual', source='manual_use')
    return entry


def record_weighed_spool(run, spool_id, net_weight_g) -> Optional[dict]:
    """A scale reading: set the net weight; a decrease is recorded as a manual adjustment."""
    return _record_balance(run, spool_id, net_weight_g, 'manual: weigh adjustment')


def record_balance_edit(run, spool_id, net_weight_g) -> Optional[dict]:
    """An absolute balance edit, never a physical print's consumption claim."""
    return _record_balance(run, spool_id, net_weight_g, 'manual: balance edit')


def _record_balance(run, spool_id, net_weight_g, notes):
    value = float(net_weight_g)
    if not math.isfinite(value):
        raise ValueError("Weight must be finite")
    value = max(0.0, value)
    if getattr(run("UPDATE spools SET id = id WHERE id = :id", {"id": int(spool_id)}), "rowcount", 0) != 1:
        return None
    row = run("SELECT remaining_weight_g, spoolman_spool_id FROM spools WHERE id = :id", {"id": int(spool_id)}).fetchone()
    before = float(row[0]) if row and row[0] is not None else None
    run("UPDATE spools SET remaining_weight_g = :w WHERE id = :id", {"w": value, "id": int(spool_id)})
    result = {"spool_id": int(spool_id), "old_weight_g": before, "remaining_g": value}
    if before is not None and value != before:
        at = _now()
        uid = None
        if value < before:
            uid = run("INSERT INTO spool_usage (spool_id, job_id, print_job_id, weight_used_g, used_at, notes) "
                      "VALUES (:spool, NULL, NULL, :g, :at, :notes) RETURNING id",
                      {"spool": int(spool_id), "g": before - value, "at": at, "notes": notes}).fetchone()[0]
            result['usage_id'] = uid
            break_spool_seal(run, spool_id)
        queue_spoolman_usage(run, int(spool_id), row[1], before - value, uid, at, manual=True)
    weight_changed(spool_id, before, value)
    record_balance_set(run, spool_id, edited=notes == 'manual: balance edit')
    return result


def record_balance_set(run, spool_id, *, edited=False):
    """Retain an absolute balance correction, including increases and NULL -> known."""
    run("INSERT INTO system_config(key,value) VALUES(:key,:at) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        {"key": f"filament_balance_{'edited' if edited else 'weighed'}:{int(spool_id)}",
         "at": json.dumps(_now().isoformat())})


def create_rfid_spool(run, *, filament_id, qr_code, tag, tray_uuid, color_hex, color_name, org_id):
    """Open an RFID balance as unknown until a measuring printer reports it."""
    return run("""INSERT INTO spools(filament_id,qr_code,rfid_tag,tray_uuid,color_hex,color_name,
        initial_weight_g,remaining_weight_g,spool_weight_g,low_stock_threshold_g,org_id,status)
        VALUES(:filament,:qr,:tag,:uuid,:hex,:color,1000,NULL,250,50,:org,'active') RETURNING id""",
        dict(filament=filament_id, qr=qr_code, tag=tag, uuid=tray_uuid,
             hex=color_hex, color=color_name, org=org_id)).fetchone()[0]


def _ams_band(nominal, step_g):
    """Without a usable roll weight, a reading cannot displace an operator balance."""
    try:
        nominal = float(nominal)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(nominal) or nominal <= 0:
        return None
    try:
        step = float(step_g)
    except (TypeError, ValueError, OverflowError):
        return nominal / 10
    return step if math.isfinite(step) and step >= 0 else nominal / 10


def record_ams_measurement(run, spool_id, weight, printer_id, *, step_g=None) -> bool:
    """Record the reading and return whether the inventory balance changed.

    The caller has validated the measuring printer and locked the spool graph.
    Compare against the current balance, including any usage since a weigh.
    Use one reported increment (1 g for whole grams), or 10% if unknown.
    """
    value = float(weight)
    if not math.isfinite(value) or value < 0:
        raise ValueError("Measured remaining must be finite and nonnegative")
    keys = dict(weighed=f'filament_balance_weighed:{int(spool_id)}',
                edited=f'filament_balance_edited:{int(spool_id)}')
    row = run("""SELECT s.remaining_weight_g,s.initial_weight_g,s.created_at,w.value,e.value
        FROM spools s LEFT JOIN system_config w ON w.key=:weighed
        LEFT JOIN system_config e ON e.key=:edited WHERE s.id=:id""", dict(keys, id=spool_id)).fetchone()
    if not row:
        return False
    before, nominal, created_at, weighed, edited = row
    # As in settlement, ignore markers left over from an earlier spool with this id.
    created = moment(created_at)
    timestamps = (moment(config_text(raw)) for raw in (weighed, edited) if raw is not None)
    marked = any(at and (not created or at >= created) for at in timestamps)
    band = _ams_band(nominal, step_g) if marked else None
    # Scaling a whole percentage can land a few floating-point digits past the boundary.
    keep = marked and before is not None and (band is None or abs(value - before) <= band + 1e-9)
    at = _now()
    params = dict(weight=value, at=at, printer=printer_id, id=spool_id)
    if keep:
        run("""UPDATE spools SET remaining_measured_g=:weight,remaining_measured_at=:at,
            remaining_measured_printer_id=:printer,updated_at=CURRENT_TIMESTAMP WHERE id=:id""", params)
    else:
        run("""UPDATE spools SET remaining_weight_g=:weight,remaining_measured_g=:weight,
            remaining_measured_at=:at,remaining_measured_printer_id=:printer,updated_at=CURRENT_TIMESTAMP WHERE id=:id""",
            params)
    from core.spool_weight_history import record_ams_reading
    record_ams_reading(run, spool_id, printer_id, value, at)
    if keep:
        return False
    if marked:
        run("DELETE FROM system_config WHERE key IN (:weighed,:edited)", keys)
        if before is not None:
            details = dict(before_g=before, after_g=value, printer_id=printer_id,
                           reason=f"The AMS reading differed by more than {band:g} g "
                                  "and replaced the weight set by the operator.")
            # Spool history is separate from deduplicated readings. A correction uses no filament.
            run("""INSERT INTO spool_usage(spool_id,weight_used_g,used_at,notes)
                VALUES(:id,0,:at,:reason)""", dict(id=spool_id, at=at, reason=details['reason']))
            run("""INSERT INTO audit_logs(action,entity_type,entity_id,details)
                VALUES('spool.ams_override','spool',:id,:details)""",
                dict(id=spool_id, details=json.dumps(system_details(details))))
    weight_changed(spool_id, before, value)
    return before != value


def transfer_rfid_balance(run, source_id, target_id):
    """Carry a measured opened roll's balance onto its locked sealed record.

    The merge caller verifies that the source has no usage/history references.
    An unmeasured source must leave the target's existing balance untouched.
    """
    row = run("""SELECT s.remaining_weight_g,s.remaining_measured_g,s.remaining_measured_at,
        s.remaining_measured_printer_id,s.initial_weight_g,t.initial_weight_g,t.remaining_weight_g
        FROM spools s JOIN spools t ON t.id=:target WHERE s.id=:source""",
        {"source": source_id, "target": target_id}).fetchone()
    if row is None or row[2] is None:
        return

    weight, measured, measured_at, printer, source_capacity, target_capacity, before = row

    def target_grams(grams):
        if grams is None or target_capacity is None:
            return grams
        if source_capacity is not None and source_capacity > 0 and source_capacity != target_capacity:
            grams = (grams / source_capacity) * target_capacity
        return min(grams, target_capacity)

    run("""UPDATE spools SET remaining_weight_g=:weight,remaining_measured_g=:measured,
        remaining_measured_at=:at,remaining_measured_printer_id=:printer,updated_at=CURRENT_TIMESTAMP WHERE id=:id""",
        dict(weight=target_grams(weight), measured=target_grams(measured), at=measured_at, printer=printer, id=target_id))
    _mark_rfid_replacement(run, target_id)
    weight_changed(target_id, before, target_grams(weight))


def restore_sealed_rfid_balance(run, spool_id, shelf):
    """Restore the full shelf balance and its measurement basis when undoing a binding."""
    balances = run("SELECT remaining_weight_g, initial_weight_g FROM spools WHERE id=:id",
                   {"id": spool_id}).fetchone()
    run("""UPDATE spools SET remaining_weight_g=initial_weight_g,remaining_measured_at=:measured_at,
        remaining_measured_g=:measured_g,remaining_measured_printer_id=:measured_printer_id WHERE id=:id""",
        dict(id=spool_id, measured_at=shelf['measured_at'], measured_g=shelf['measured_g'],
             measured_printer_id=shelf['measured_printer_id']))
    if balances:
        _mark_rfid_replacement(run, spool_id)
        weight_changed(spool_id, balances[0], balances[1])


def flag_reconciliation(run, job_id, print_job_id, *, reason, source):
    note_candidates(run, print_job_id, [], kind='unattributed', source=source, reason=reason)


def retain_print_evidence(run, print_job_id, *, usage_ids=(), reason=None):
    """Startup-only adoption of direct legacy evidence, without changing stock."""
    key = print_key(run, print_job_id)
    if key is None:
        raise ValueError('Physical print is missing')
    rows = _usage_rows(run, usage_ids)
    _lock_spools(run, [r['spool_id'] for r in rows])
    if not rows:
        _append_evidence(run, key, kind='closed', source='backfill', claim=1, reason=reason)
        return
    for index, row in enumerate(rows):
        if _claimed_elsewhere(run, key, row):
            raise InvalidSettlementEvidence(BACKFILL_CLAIMED)
        if not _append_evidence(run, key, kind='usage', source='backfill', row=row, claim=1 if index == 0 else None):
            return


DEDUCTION_ONLY = 'Only a deduction recorded for this print can be corrected.'
UNDO_STOCK = 'There is not enough filament left on this spool to undo the correction.'
NO_CORRECTION = 'There is no correction to undo.'
DEDUCTION_CHANGED = 'The deduction changed since it was corrected.'


class CorrectionConflict(ValueError):
    """The deduction or stock can no longer be safely changed."""


STANDING = 'A correction already stands for this print. Undo it first.'
LOWER_ONLY = "ODIN can only lower a recorded amount here. To record extra use, choose 'Use' on the spool."
UNAVAILABLE = 'This spool was archived, merged or deleted.'
SPOOLMAN = 'Stock for this spool is kept in Spoolman.'
BALANCE_UNCHANGED = 'The correction left the balance unchanged.'
BALANCE_UNKNOWN = 'The spool balance is unknown.'
NEWER_BALANCE = 'A newer balance was kept.'
BALANCE_UPDATED = 'The spool balance was updated.'


def _mark_rfid_replacement(run, spool_id):
    # RFID carries the source reading's timestamp, not the time of transfer.
    run("INSERT INTO system_config(key,value) VALUES(:key,:at) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        dict(key=f'filament_balance_rfid:{spool_id}', at=json.dumps(_now().isoformat())))


def _replaced(run, spool_id, since, measured_at, created_at, rfid_tag, updated_at):
    from core.db_compat import as_utc_datetime
    markers = dict(run("SELECT key,value FROM system_config WHERE key IN (:weighed,:edited,:rfid)",
                       {kind: f'filament_balance_{kind}:{spool_id}' for kind in ('weighed', 'edited', 'rfid')}).fetchall())
    # An AMS reading within the operator's tolerance leaves both the balance
    # and the operator marker intact. A replacement removes those markers.
    try:
        start = as_utc_datetime(since)
        created = as_utc_datetime(created_at) if created_at else None
        protected = False
        for key, value in markers.items():
            at = as_utc_datetime(config_text(value))
            if created and at < created:
                continue
            if at >= start:
                return True
            if not key.startswith('filament_balance_rfid:'):
                protected = True
        if not protected and measured_at and as_utc_datetime(measured_at) >= start:
            return True
        # Before migration 112, RFID transfers kept the source reading's time
        # and left no transfer marker. Only those older charges need this check.
        if rfid_tag and f'filament_balance_rfid:{spool_id}' not in markers and updated_at:
            applied = run('SELECT applied_at FROM odin_schema_migrations WHERE migration_id=:migration',
                          dict(migration='python:112-filament-corrections')).fetchone()
            if applied and start < as_utc_datetime(applied[0]) and as_utc_datetime(updated_at) > start:
                return True
        # Older downward weigh-ins predate the absolute balance markers.
        adjustments = run("""SELECT used_at FROM spool_usage WHERE spool_id=:id AND job_id IS NULL
            AND notes IN ('manual: weigh adjustment','Manual weigh adjustment','manual: balance edit')""",
            dict(id=spool_id)).fetchall()
        return any(as_utc_datetime(row[0]) >= start for row in adjustments)
    except (ValueError, TypeError):
        return True  # An unreadable time cannot prove the old balance still applies.


def _locked_deduction(run, usage_id):
    key = dict(id=usage_id)
    source = run('SELECT spool_id FROM spool_usage WHERE id=:id', key).fetchone()
    if not source or not _lock_spools(run, [source[0]]):
        raise CorrectionConflict(UNAVAILABLE)
    row = run("""SELECT u.spool_id,u.print_job_id,u.weight_used_g,u.used_at,u.notes,
        s.remaining_weight_g,s.remaining_measured_at,s.created_at,s.status,s.spoolman_spool_id,
        s.rfid_tag,s.updated_at,COALESCE(p.economic_birth_nonce,'')
        FROM spool_usage u JOIN spools s ON s.id=u.spool_id LEFT JOIN print_jobs p ON p.id=u.print_job_id
        WHERE u.id=:id AND (u.print_job_id IS NULL OR p.id IS NOT NULL)""", key).fetchone()
    if not row or row[0] != source[0] or row[8] == 'archived':
        raise CorrectionConflict(UNAVAILABLE)
    if row[9] is not None:
        raise CorrectionConflict(SPOOLMAN)
    if row_kind(row[4]) != 'ledger' or row[1] is None or not math.isfinite(row[2]):
        raise CorrectionConflict(DEDUCTION_ONLY)
    return row


def _change_deduction(run, usage_id, row, grams, since, adjust=True):
    spool, _, before, _, _, balance, measured, created, _, _, tag, updated, _ = row
    difference = Decimal(str(before)) - Decimal(str(grams))
    if not adjust:
        reason = BALANCE_UNCHANGED
    elif balance is None or not math.isfinite(balance):
        reason = BALANCE_UNKNOWN
    elif _replaced(run, spool, since, measured, created, tag, updated):
        reason = NEWER_BALANCE
    else:
        remaining = Decimal(str(balance)) + difference
        if remaining < 0:
            raise CorrectionConflict(UNDO_STOCK)
        run('UPDATE spools SET remaining_weight_g=:balance WHERE id=:id', dict(balance=float(remaining), id=spool))
        reason = None
    # The charge keeps its original time and printer for the maintenance triggers.
    run('UPDATE spool_usage SET weight_used_g=:grams WHERE id=:id', dict(grams=grams, id=usage_id))
    return dict(spool_id=spool, before=before, after=grams, balance_changed=reason is None,
                returned_g=float(difference) if reason is None else 0, reason=reason or BALANCE_UPDATED)


def record_correction(run, usage_id, grams_used, *, archive_id, note, user_id,
                      original_consumption=None, original_total=None):
    row = _locked_deduction(run, usage_id)
    if run('SELECT 1 FROM filament_corrections WHERE usage_id=:id AND undone_at IS NULL',
           dict(id=usage_id)).fetchone():
        raise CorrectionConflict(STANDING)
    if (type(grams_used) not in (int, float) or not math.isfinite(grams_used)
            or not 0 <= Decimal(str(grams_used)) < Decimal(str(row[2]))):
        raise ValueError(LOWER_ONLY)
    result = _change_deduction(run, usage_id, row, grams_used, row[3])
    run("""INSERT INTO filament_corrections (id,archive_id,print_job_id,print_birth_nonce,usage_id,recorded_usage_id,spool_id,grams_recorded,
        grams_corrected,balance_changed,note,corrected_by_user_id,corrected_at,original_consumption,original_total)
        VALUES (:id,:archive,:pid,:nonce,:usage,:usage,:spool,:before,:after,:changed,:note,:actor,:at,:original,:total)""",
        dict(id=uuid4().hex, archive=archive_id, pid=row[1], nonce=row[-1], usage=usage_id, spool=row[0], before=row[2],
             after=grams_used, changed=result['balance_changed'], note=note, actor=user_id, at=_now(),
             original=original_consumption, total=original_total))
    return dict(result, grams_recorded=row[2], grams_corrected=grams_used)


def undo_correction(run, correction_id, *, user_id):
    key = dict(id=correction_id)
    record = run('SELECT usage_id FROM filament_corrections WHERE id=:id AND undone_at IS NULL', key).fetchone()
    if not record:
        raise CorrectionConflict(NO_CORRECTION)
    row = _locked_deduction(run, record[0])
    saved = run("""SELECT grams_recorded,grams_corrected,corrected_at,balance_changed,spool_id,print_job_id
        FROM filament_corrections WHERE id=:id AND usage_id=:usage AND print_birth_nonce=:nonce
        AND undone_at IS NULL""", dict(key, usage=record[0], nonce=row[-1])).fetchone()
    if not saved or (saved[4], saved[5], saved[1]) != tuple(row[:3]):
        raise CorrectionConflict(DEDUCTION_CHANGED)
    result = _change_deduction(run, record[0], row, saved[0], saved[2], saved[3])
    run('UPDATE filament_corrections SET undone_at=:at,undone_by_user_id=:actor WHERE id=:id',
        dict(key, at=_now(), actor=user_id))
    return dict(result, grams_recorded=saved[0], grams_corrected=saved[1])


@spool_weight_savepoint()
def move_print_shortfall(run, print_job_id, from_spool_id, to_spool_id, grams):
    """Split a claimed print's charge. The missing grams never left the first spool."""
    from core.db_compat import as_utc_datetime

    if (from_spool_id == to_spool_id or type(grams) not in (float, int) or not 0 < grams < math.inf
            or len(_lock_spools(run, [from_spool_id, to_spool_id])) != 2):
        raise CorrectionConflict(UNAVAILABLE)
    run('SAVEPOINT move_shortfall', {})
    try:
        physical = run('SELECT scheduled_job_id,printer_id,started_at,ended_at FROM print_jobs WHERE id=:id',
                       dict(id=print_job_id)).fetchone()
        rows = run('SELECT id,weight_used_g,used_at,notes FROM spool_usage WHERE print_job_id=:pid AND spool_id=:spool',
                   dict(pid=print_job_id, spool=from_spool_id)).fetchall()
        charges = [(uid, weight, at) for uid, weight, at, notes in rows if row_kind(notes) == 'ledger']
        if not physical or len(charges) != 1:
            raise CorrectionConflict(UNAVAILABLE)
        uid, weight, charged_at = charges[0]
        if charged_at is None or type(weight) not in (float, int) or not grams <= weight < math.inf:
            raise CorrectionConflict(UNAVAILABLE)
        if run('SELECT 1 FROM filament_corrections WHERE usage_id=:id AND undone_at IS NULL',
               dict(id=uid)).fetchone():
            raise CorrectionConflict(STANDING)
        target = run("""SELECT remaining_weight_g,remaining_measured_at,created_at,rfid_tag,updated_at
            FROM spools WHERE id=:id""", dict(id=to_spool_id)).fetchone()
        if not target or target[0] is None:
            return None
        # A balance taken between the print and a late settlement already reflects the print.
        try:
            used_at = as_utc_datetime(physical[3]).replace(tzinfo=None)
        except (TypeError, ValueError, OverflowError):
            used_at = charged_at
        keep = _replaced(run, to_spool_id, used_at, *target[1:])
        lowered = float(Decimal(str(weight)) - Decimal(str(grams)))
        run('UPDATE spool_usage SET weight_used_g=:grams WHERE id=:id', dict(grams=lowered, id=uid))
        job_id = physical[0] if job_link_is_live(run, print_job_id, physical[0]) else None
        entry = _deduct(run, to_spool_id, grams, job_id=job_id, print_job_id=print_job_id, source='archive',
                        notes=f'auto:archive: shortfall moved from spool {from_spool_id}',
                        allow_unknown_balance=False, print_start=(physical[1], physical[2]),
                        used_at=used_at, keep_balance=keep)
        if entry is None:
            run('ROLLBACK TO SAVEPOINT move_shortfall', {})
            return None
        row = dict(usage_id=entry['_usage_id'], used_at=entry['_used_at'], spool_id=to_spool_id, grams=grams)
        if not _append_evidence(run, print_key(run, print_job_id), kind='usage', source='archive', row=row):
            raise CorrectionConflict(UNAVAILABLE)
        return lowered, entry, not keep
    except Exception:
        run('ROLLBACK TO SAVEPOINT move_shortfall', {})
        raise
    finally:
        run('RELEASE SAVEPOINT move_shortfall', {})
