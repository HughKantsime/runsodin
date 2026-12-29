"""Why a queued job is not printing (JobResponse.waiting_reason). Computed on read, never stored.

One reason per job, the first that applies:

    awaiting_approval       status 'submitted'
    on_hold                 the job's hold flag
    scheduled_later         earliest start has not arrived (until: the start time)
    dispatch_refused        a missing print file still blocks this job, even if a later job is running
    needs_filament_mapping  the last dispatch was refused for a missing AMS mapping and none is saved yet
    printer_offline_long    pending; the pinned or assigned printer, or every otherwise eligible printer,
                            has been offline longer than the limit (hours)
    printer_offline         scheduled; the assigned printer is not reporting
    printer_busy            scheduled; the assigned printer is printing or paused
                            (until: the running print's estimated end; ahead: earlier scheduled jobs on this printer)
    printer_reserved        all candidates conflict with a reservation
    outside_available_hours a later opening can fit the job
    longer_than_available_hours  no candidate has a long enough window
    circuit_limit           the assigned or pinned printer would exceed its circuit limit now
    plate_clear             waiting for the printer plate to be cleared
    dispatch_refused        the last dispatch attempt was refused (detail: the refusal in plain words)
    quiet_hours             scheduled to start after the quiet hours that are in force now (until: their end)
    staggered_start         automatic dispatch deferred this job (until: next start time in the farm zone)
    no_printer_can_run_it   pending; no active printer passes the job's pin, target, tags, material and nozzle checks
                            (detail: the missing tag, material or nozzle size)

Printing and finished jobs have none. Reasons are computed only for the jobs the caller was already
given, in a fixed number of database reads plus a file check per distinct path. A printer the caller may not read is
never identified: its reason carries no printer_id, end time, queue count or detail. Printer names are
never included. The printers considered for no_printer_can_run_it are a superset of the scheduler's
(it also drops claimed, held and unlicensed printers), so "no printer" stays true.

`ahead` is the queue position for the caller's own waiting job in the response, only on a busy
printer the caller may read. It counts every earlier scheduled job on that printer, even another
organization's job on a shared printer, a classmate's job or a controlled part outside the caller's
audience. Only the number is shown, with no IDs, names, owners or times from those jobs.
"""
from datetime import datetime, timedelta, timezone
from functools import cache

from modules.jobs.not_before import blocks
from core.printer_display_facts import may_read
from core.rbac import check_org_access

QUEUED = ("pending", "scheduled")
MAPPING_REFUSAL = "AMS_MAPPING_REQUIRED"


def _status(job):
    return getattr(job.status, "value", job.status)


def _utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def quiet_hours_end(db, now):
    """When the quiet hours in force at ``now`` end, or None outside them (the scheduler's own window rule)."""
    from core.scheduler_settings import blackout_is_off, get_blackout, get_blackout_timezone
    from modules.jobs.scheduler import Scheduler, SchedulerConfig
    start, end = get_blackout(db)
    if blackout_is_off(start, end):
        return None
    zone_name = get_blackout_timezone(db)
    try:
        config = SchedulerConfig.from_time_strings(blackout_start=start, blackout_end=end, blackout_timezone=zone_name)
    except (TypeError, ValueError):
        return None
    if not Scheduler(config)._is_blackout_time(now):
        return None
    # The window's clock times are in its saved zone (UTC when it has none): find the end on
    # that zone's clock, then answer in the same naive-UTC form as ``now``.
    from datetime import timezone as _tz
    zone = _tz.utc
    if zone_name:
        try:
            from zoneinfo import ZoneInfo
            zone = ZoneInfo(zone_name)
        except Exception:
            zone = _tz.utc          # same fallback as the scheduler
    aware = now if now.tzinfo is not None else now.replace(tzinfo=_tz.utc)
    local = aware.astimezone(zone)
    until = local.replace(hour=config.blackout_end_hour, minute=config.blackout_end_minute, second=0, microsecond=0)
    if until <= local:
        until = until + timedelta(days=1)
    until = until.astimezone(_tz.utc)
    return until if now.tzinfo is not None else until.replace(tzinfo=None)


def _tag_text(tags, printers, pinned):
    quoted = lambda names: " and ".join(f'"{name}"' for name in names)
    word = "tag" if len(tags) == 1 else "tags"
    if pinned:
        missing = [t for t in tags if t not in (printers[0].tags or [])]
        return f"the pinned printer does not have the {'tag' if len(missing) == 1 else 'tags'} {quoted(missing)}"
    nowhere = [t for t in tags if not any(t in (p.tags or []) for p in printers)]
    if nowhere:
        return f"no printer has the {'tag' if len(nowhere) == 1 else 'tags'} {quoted(nowhere)}"
    return f"no printer has the {word} {quoted(tags)} together"


def _no_printer(job, printers, authorities, type_refusals, plan, visible, calendar_reason, file, now, offline_hours):
    """The reason no active printer can take this pending job, or None when one can (or it is unknown)."""
    from core.dispatch_identity import ownership_refusal
    from modules.printers.services import known_nozzle_misfit, matches_protocol_target
    from modules.jobs.scheduler_planning import _long_offline, nozzle_wait
    from modules.jobs.pinning import job_pin
    from modules.jobs.scheduler import _printer_identity, _same_printer_model
    owner = {"charged_to_org_id": job.charged_to_org_id}
    usable = [p for p in printers if authorities[p.id] is not None and not ownership_refusal(owner, authorities[p.id])]
    pin = job_pin(job)
    if pin is None and type_refusals.get(job.printer_id):
        # The scheduler also holds a pending job already assigned to a refused printer.
        pin = job.printer_id
    if pin is not None:
        usable = [p for p in usable if p.id == pin]
        if not usable:
            return None  # an unusable pin is already reported as pinned_printer_issue
        printer = usable[0]
        refusal = type_refusals[printer.id]
        if refusal:
            reason = {"code": "no_printer_can_run_it"}
            if visible(printer):
                reason["detail"] = refusal.partition(": ")[2]
            return reason
    else:
        usable = [p for p in usable if not type_refusals[p.id]]
    target_type, target = (job.target_type or "specific"), job.target_filter
    if target_type == "model" and target:
        usable = [p for p in usable if _printer_identity(p) and _same_printer_model(_printer_identity(p), target)]
    elif target_type == "protocol" and target:
        usable = [p for p in usable if matches_protocol_target(p.api_type, target)]
    if not usable:
        return {"code": "no_printer_can_run_it"}
    # The detail describes these printers: only for a caller who may read every one of them.
    describe = all(visible(p) for p in usable)
    tags = [t for t in (job.required_tags or []) if isinstance(t, str)]
    tagged = [p for p in usable if all(t in (p.tags or []) for t in tags)]
    if not tagged:
        return {"code": "no_printer_can_run_it", **({"detail": _tag_text(tags, usable, pin is not None)} if describe else {})}
    eligible = [p for p in tagged if not plan.excludes(job.id, p.id)]
    material = plan.reason(job.id, "pinned to this job" if pin is not None else None)
    if material is not None:
        return {"code": "no_printer_can_run_it", **({"detail": material} if describe else {})}
    if pin is None and file:
        candidates = eligible
        if file.printer_model:
            candidates = [p for p in eligible if (identity := _printer_identity(p))
                          and _same_printer_model(identity, file.printer_model)]
        checks = {p.id: known_nozzle_misfit(file.nozzle_diameter, p) for p in candidates}
        if wait := nozzle_wait(file.nozzle_diameter, checks, loaded_only=len(eligible) < len(tagged)):
            return {"code": "no_printer_can_run_it", **(wait if describe else {})}
        eligible = [p for p in eligible if checks.get(p.id) is None]
    if eligible and (hours := offline_hours()):
        eligible = [p for p in eligible if not _long_offline(p, now, hours)]
        if not eligible:
            return {"code": "printer_offline_long", "hours": hours}
    if pin is None and job.printer_id is None and job.quantity is not None:
        return calendar_reason(job, [p.id for p in eligible])
    return None


def may_lack_a_printer(job):
    """Pending and not held: the only jobs no_printer_can_run_it is computed for."""
    return _status(job) == "pending" and job.hold is not True


def add_waiting_reasons(db, jobs, actor, now=None, active_printers=None, print_plan=None):
    """Set job.waiting_reason on each already-visible job (None when it is not waiting on anything known).

    ``active_printers``: every active printer, when the caller has already read them.
    """
    now = now or datetime.now(timezone.utc)
    undecided = []
    for job in jobs:
        status = _status(job)
        job.waiting_reason = None
        job.print_file_missing = False
        if status == "submitted":
            job.waiting_reason = {"code": "awaiting_approval"}
        elif status in QUEUED and job.hold is True:
            job.waiting_reason = {"code": "on_hold"}
        elif status in QUEUED and blocks(job.not_before, now):
            job.waiting_reason = {"code": "scheduled_later", "until": job.not_before}
        elif status in QUEUED:
            undecided.append(job)
    if not undecided:
        return jobs

    def visible(printer):
        return may_read(actor, "printers") and (check_org_access(actor, printer.org_id) or bool(printer.shared))

    from modules.printers.services import latest_gate_refusals, missing_print_files, printer_wait_states
    refusals = latest_gate_refusals(db, [job.id for job in undecided], actor)
    assigned = {job.printer.id: job.printer for job in undecided
                if _status(job) == "scheduled" and job.printer_id is not None and job.printer is not None}
    states = printer_wait_states(db, list(assigned.values()), now, actor) if assigned else {}
    quiet, pending = [], []
    from core import printer_availability, printer_reservations as calendar
    from modules.jobs.pinning import job_pin
    destinations = {job.id: job.printer_id or job_pin(job) for job in undecided}
    printer_ids = set(destinations.values()) - {None}
    if any(destinations[job.id] is None and may_lack_a_printer(job) for job in undecided):
        if active_printers is None:
            from modules.printers.models import Printer
            active_printers = db.query(Printer).filter(Printer.is_active.is_(True)).all()
        printer_ids.update(p.id for p in active_printers)
    # Foundry also shows pending jobs pinned to a printer before the scheduler assigns them.
    readable = {p.id for p in active_printers or [] if visible(p)}
    readable.update(p.id for p in assigned.values() if visible(p))
    missing = missing_print_files(db, [job.id for job in undecided
                                      if job.model_id is not None and destinations[job.id] in readable])
    reservations = calendar.windows(db, printer_ids, now)
    members = calendar.memberships(db, undecided) if reservations else {}
    schedules = printer_availability.load(db, printer_ids, now, now)
    from modules.jobs import power_circuits
    circuits = power_circuits.live(db) if any(destinations.values()) else {}
    if (schedules or circuits) and active_printers is None and any(may_lack_a_printer(job) for job in undecided):
        from modules.printers.models import Printer
        active_printers = db.query(Printer).filter(Printer.is_active.is_(True)).all()
        readable.update(p.id for p in active_printers if visible(p))
    from core.scheduler_settings import BLACKOUT_KEY, SKIP_OFFLINE_KEY, get_skip_offline_hours
    pending_destinations = {destinations[j.id] for j in undecided if may_lack_a_printer(j)} - {None}
    settings = None
    if reservations or schedules:
        from zoneinfo import ZoneInfo
        from core.farm_time import FARM_TIMEZONE_KEY, farm_zone_source
        from core.request_settings import read_settings
        from modules.jobs import real_print_times
        print_plan = print_plan or real_print_times.load(db, printer_ids)
        # Share the calendar's settings read, even when the offline limit is off.
        if pending_destinations:
            settings = read_settings(db, (FARM_TIMEZONE_KEY, BLACKOUT_KEY, SKIP_OFFLINE_KEY))
        zone = ZoneInfo(farm_zone_source(db, settings=settings)[0])

    @cache
    def offline_hours():
        return get_skip_offline_hours(db, settings=settings)

    @cache
    def offline_destinations():
        from modules.jobs.scheduler_planning import _long_offline
        from modules.printers.models import Printer
        if not (hours := offline_hours()):
            return set()
        printers = {p.id: p for p in active_printers or []}
        printers.update(assigned)
        if missing_ids := pending_destinations - printers.keys():
            rows = db.query(Printer.id, Printer.last_seen, Printer.plug_type, Printer.plug_auto_on).filter(
                Printer.id.in_(missing_ids))
            printers.update((p.id, p) for p in rows)
        return {pid for pid in pending_destinations if pid in printers and _long_offline(printers[pid], now, hours)}

    def reserved_reason(job, candidates):
        if not reservations:
            return None
        conflicts = []
        for printer_id in candidates:
            rows = reservations.get(printer_id)
            conflict = calendar.job_conflict(rows, job, members, now, print_plan.hours(printer_id, job.known_duration)) if rows else None
            if not conflict:
                return None  # A candidate can start without crossing a reservation.
            conflicts.append(conflict)
        if not conflicts:
            return None
        reason = {"code": "printer_reserved"}
        if may_read(actor, "printers") and all(r.printer_shared or check_org_access(actor, r.printer_org_id) for r in conflicts):
            earliest = min(conflicts, key=lambda r: r.ends_at)
            reason.update(until=earliest.ends_at, detail=f"Printer reserved until {calendar.end_clock(earliest, zone, now)}")
        return reason

    def calendar_reason(job, candidates):
        reserved = reserved_reason(job, candidates)
        if reserved or not candidates or not schedules:
            return reserved
        denied = []
        for pid in candidates:
            if pid not in schedules:
                return None
            hours = print_plan.hours(pid, job.known_duration)
            conflict = printer_availability.refusal(schedules[pid], now, printer_availability.expected_end(now, hours))
            if not conflict:
                return None
            denied.append(conflict)
        describe = all(pid in readable for pid in candidates)
        if all(r.code == "longer_than_available_hours" for r in denied):
            reason = {"code": "longer_than_available_hours"}
            if describe:
                reason["detail"] = "Longer than the printer's available hours"
            return reason
        reason = {"code": "outside_available_hours"}
        opening = min((r.until for r in denied if r.until), default=None)
        if describe and opening:
            reason.update(until=opening, detail=f"Printer available from {calendar.local_clock(opening, zone, now)}")
        return reason

    from modules.jobs.list_query import scheduled_jobs_ahead
    from modules.printers.services import plate_waiting_jobs
    busy = {pid for pid, state in states.items() if state[0] == "busy" and pid in readable}
    ahead = scheduled_jobs_ahead(db, busy, [job.id for job in undecided if job.printer_id in busy])
    plate_wait = plate_waiting_jobs(db, assigned.values(), actor)
    for job in undecided:
        refused = refusals.get(job.id)
        job.print_file_missing = job.id in missing
        if job.print_file_missing and getattr(job, "next_on_printer", None) == "waiting":
            from core.print_payload_snapshot import PrintFileProblem
            job.waiting_reason = {"code": "dispatch_refused", "detail": PrintFileProblem.MISSING.value}
            continue
        if refused and refused[0] == "PRINT_FILE_MISSING" and refused[1] is not None:
            if job.print_file_missing:
                job.waiting_reason = {"code": "dispatch_refused", "detail": refused[1]}
                continue  # A running fallback must not hide the problem with this job.
            refused = None  # The file was restored.
        scheduled = _status(job) == "scheduled"
        state = states.get(job.printer_id) if scheduled else None
        if refused and refused[0] == MAPPING_REFUSAL and job.ams_mapping is None:
            job.waiting_reason = {"code": "needs_filament_mapping"}
        elif state:
            reason = {"code": "printer_offline" if state[0] == "offline" else "printer_busy"}
            if visible(assigned[job.printer_id]):
                reason["printer_id"] = job.printer_id
                if state[1] is not None:
                    reason["until"] = state[1]
                if ahead.get(job.id):
                    reason["ahead"] = ahead[job.id]
            job.waiting_reason = reason
        elif not scheduled and destinations[job.id] is not None and destinations[job.id] in offline_destinations():
            job.waiting_reason = {"code": "printer_offline_long", "hours": offline_hours()}
        elif reason := calendar_reason(job, (destinations[job.id],)):
            job.waiting_reason = reason
        elif (circuit := circuits.get(destinations[job.id])) and circuit.refusal(destinations[job.id]):
            job.waiting_reason = {"code": "circuit_limit"}
            if destinations[job.id] in readable:
                job.waiting_reason.update(circuit_name=circuit.name)
        elif job.id in plate_wait:
            printer = assigned[job.printer_id]
            name = (printer.nickname or printer.name) if visible(printer) else "the printer"
            job.waiting_reason = {"code": "plate_clear", "detail": f"Waiting for the plate to be cleared on {name}."}
        elif refused and refused[0] != MAPPING_REFUSAL:
            job.waiting_reason = {"code": "dispatch_refused"}
            if refused[1] is not None:
                job.waiting_reason["detail"] = refused[1]
        elif scheduled:
            quiet.append(job)
        else:
            pending.append(job)

    if any(job.scheduled_start is not None for job in quiet):
        until = quiet_hours_end(db, now)
        for job in quiet:
            if until is not None and job.scheduled_start is not None and _utc(job.scheduled_start) >= until:
                job.waiting_reason = {"code": "quiet_hours", "until": until}

    from core.scheduler_settings import auto_dispatch_enabled
    if quiet and auto_dispatch_enabled():
        from core.auto_start_gap import marker_key, retry_at, staggered_jobs
        from core.farm_time import farm_zone
        candidates = [job for job in quiet if job.waiting_reason is None and job.printer_id in assigned
                      and visible(assigned[job.printer_id])]
        due = retry_at(db) if candidates else None
        if due:
            markers = staggered_jobs(db, {job.printer_id for job in candidates})
            if markers:
                label = due.astimezone(farm_zone(db)).strftime("%H:%M")
                for job in candidates:
                    if markers.get(marker_key(job.printer_id)) == job.id:
                        job.waiting_reason = {"code": "staggered_start", "until": due,
                                              "detail": f"Waiting for a staggered start (about {label})"}

    if pending:
        from core.print_file_binding import target_printers
        from sqlalchemy.orm import object_session
        from modules.jobs.pinning import BLOCKING, cached_job_issue
        from modules.jobs.scheduler import _printer_authority
        from modules.jobs.scheduler_materials import MaterialPlan
        from modules.jobs.scheduler_planning import file_requirements
        from modules.printers.models import Printer
        from modules.printers.services import dispatch_refusal, dispatch_type_refusal

        printers = active_printers
        if printers is None:
            printers = db.query(Printer).filter(Printer.is_active.is_(True)).all()
        authorities = {p.id: _printer_authority(p.org_id, p.shared, p.is_active) for p in printers}
        type_refusals = {p.id: dispatch_type_refusal(p.api_type) or dispatch_refusal(db, p.id, p.api_type)
                         for p in printers}
        plan = MaterialPlan.load(db, [p.id for p in printers], job_ids=[job.id for job in pending])
        files = file_requirements(db, [j.id for j in pending if j.model_id is not None and job_pin(j) is None])
        bound = target_printers(db, [f.file_id for f in files.values() if f.nozzle_diameter is not None])
        for job in pending:
            if cached_job_issue(object_session(job), job) in BLOCKING:
                continue
            file = files.get(job.id)
            if file and (file.submission_id is not None or file.nozzle_diameter is None or file.file_id in bound
                         or file.file_org not in (None, job.charged_to_org_id)
                         or file.model_org not in (None, job.charged_to_org_id)):
                file = None
            job.waiting_reason = _no_printer(job, printers, authorities, type_refusals, plan, visible, calendar_reason,
                                             file, now, offline_hours)
    return jobs
