"""The next attended visit, computed from the caller's visible queue and stored readings."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from core.attended_hours import current_or_next_window, get_attended_hours, printer_ready_at
from core.controlled_parts import any_read_restrictions
from core.db import get_db
from core.display_names import display_names
from core.farm_time import farm_zone_source
from core.interfaces.completion import next_suggestion
from core.printer_display_facts import may_read, visible_printer_list_query
from core.printer_maintenance import enrich_maintenance
from core.rbac import check_org_access, get_org_scope, require_role
from license_manager import feature_gate
from modules.inventory.services import visit_packing_list
from modules.jobs.services import load_job_order, row_duration
from modules.printers.dispatch_readiness import display_state
from modules.printers.integration_floor import visible_clauses
from modules.printers.plate_clear import plate_clear_states, select_plate_clear
from modules.printers.services import printer_wait_states

router = APIRouter()


def _job_facts(db, actor, suggestions):
    """Recheck suggested jobs before naming them."""
    ids = {s['job_id'] for s in suggestions.values() if s['job_id'] is not None}
    clauses, params = visible_clauses(actor, get_org_scope(actor), any_read_restrictions(db), 'j')
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- source-owned visibility predicates, bound ids
    rows = db.execute(text(
        "SELECT j.id, j.duration_hours, j.quantity, m.build_time_hours "
        "FROM jobs j LEFT JOIN models m ON m.id=j.model_id "
        "WHERE j.status='pending' AND j.id IN :ids "
        "AND " + ' AND '.join(clauses)
    ).bindparams(bindparam('ids', expanding=True)), {**params, 'ids': list(ids)})
    durations = {row.id: row_duration(row) for row in rows}
    # The printer suggestion includes the job number. As on the plate control,
    # a printer-only token must not also disclose job names.
    names = (display_names(db, 'job', list(durations), actor, visibility_checked=True)
             if may_read(actor, 'jobs') else {jid: f'Job {jid}' for jid in durations})
    return durations, names


def _state(printer, wait, reported, busy, finish, start, end):
    if printer.maintenance['state'] == 'hold':
        return 'on_hold'
    # An error reported before the connection was lost is not a current reading.
    if not printer.is_active or wait == 'offline':
        return 'offline'
    if reported == 'needs_attention':
        return 'on_hold'
    if not busy:
        return 'ready_now'
    if finish is None or (end and finish >= end):
        return 'still_printing'
    return 'finishes_before_visit' if finish < start else 'finishes_during_visit'


def _order(row):
    state = row['state']
    if row['clear_plate']['needed']:
        group = 0
    elif state == 'finishes_before_visit':
        group = 1
    elif state == 'finishes_during_visit':
        group = 2
    elif state == 'ready_now' and row['next_job']:
        group = 3
    else:
        group = 4
    name = row['printer']['name']
    return group, row['finishes_at'] if group in (1, 2) else None, name.casefold(), name


def build_visit(db, actor, now):
    config = get_attended_hours(db, now=now)
    zone = farm_zone_source(db)[0]
    window = current_or_next_window(now, config, zone)
    result = dict(visit=None, following_visit_start=None, generated_at=now, printers=[], bring=[], unknown=[])
    if not window:
        result['reason'] = ('No visits in the next 14 days.' if config['enabled'] else 'Attended hours are off.')
        return result
    start, end, active = window
    following = current_or_next_window(end, config, zone) if end else None
    result['visit'] = dict(start=start, end=end, active=active)
    result['following_visit_start'] = following[0] if following else None

    printers = enrich_maintenance(db, visible_printer_list_query(db, actor).all())
    ids = [p.id for p in printers]
    order = load_job_order(db, now, hours=config, zone=zone, printer_ids=ids)
    selection = select_plate_clear(db, ids, order=order, now=now)
    plates = plate_clear_states(db, printers, actor, selection=selection, order=order, now=now)
    suggestions = {p.id: next_suggestion(db, p, actor=actor, at=now, order=order,
                   visible=lambda job: check_org_access(actor, job.charged_to_org_id)) for p in printers}
    waits = printer_wait_states(db, [p for p in printers if p.is_active], now, actor, printing_only=True)
    durations, names = _job_facts(db, actor, suggestions)
    for printer in printers:
        pid = printer.id
        plate, suggestion = plates[pid], suggestions[pid]
        reported = display_state(printer.gcode_state, printer.state_needs_attention, printer.api_type)
        busy = pid in selection[2] or reported in ('printing', 'paused', 'busy')
        wait, finish = waits.get(pid, (None, None))
        state = _state(printer, wait, reported, busy, finish, start, end)
        identity = dict(id=pid, name=printer.name)
        row = dict(printer=identity, state=state, clear_plate=plate, finishes_at=finish,
                   next_job=None, filament='verify_needed', load=[])
        result['printers'].append(row)
        jid = suggestion['job_id']
        if jid not in names:
            reason = suggestion['reason'] if jid is None else 'The queue changed. Refresh the list.'
            row['reason'] = ('This printer cannot start jobs from ODIN.' if reason.startswith('printer_dispatch_unsupported:')
                             else reason)
            continue

        ready = max(start, now)
        # Clearing the plate can release a different job, including one hidden from this caller.
        other_waiting = plate['has_waiting_job'] and (plate['releases_job'] or {}).get('id') != jid
        if state in ('offline', 'on_hold', 'still_printing') or other_waiting:
            ready = None
        elif busy or plate['needed']:
            ready = printer_ready_at(finish or now, config, zone, printer.bed_clear_minutes)
        duration = durations[jid]
        hours = order.print_plan.hours(pid, duration)
        projected = ready + timedelta(hours=hours) if ready and duration and (not end or ready < end) else None
        row['next_job'] = dict(id=jid, name=names[jid], reason=suggestion['reason'], duration_hours=duration,
                               ends_at=projected, ends_before_following_visit=projected < following[0]
                               if projected and following else None)
        if other_waiting:
            # The released job prints first, so this job's filament is not for this plate.
            row['next_job']['reason'] = 'Starts after the job waiting for the plate.'
            continue
        # An earlier finished attempt can still have fresh slot readings during a new print.
        # Those readings cannot say what will be loaded after the current print ends.
        if busy or suggestion['filament'] == 'verify_needed':
            required = suggestion['inputs']['material']['required']
            result['unknown'].append(dict(printer=identity, reason='Check filament at the printer',
                                          required=required['filaments'] or [dict(material=required['material'], color=None)]))
        else:
            row.update(filament=suggestion['filament'], load=suggestion['load'])

    result['printers'].sort(key=_order)
    loads = [(row['printer']['name'], load) for row in result['printers'] for load in row['load']]
    result['bring'] = visit_packing_list(db, actor, loads)
    return result


@router.get('/visits/next', tags=['Printers'], dependencies=[Depends(feature_gate('visit_list'))])
def next_visit(db: Session = Depends(get_db),
               current_user: dict = Depends(require_role('viewer', scope='read:printers'))):
    return build_visit(db, current_user, datetime.now(timezone.utc))
