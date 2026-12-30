"""First-assignment catch-up for prints from a still-unbound tray."""
import json
from typing import NamedTuple

from fastapi import HTTPException
from sqlalchemy import Row, text

from core.display_json import display_object, display_tray_state
from core.interfaces.attempt_accounting import attempt_accounting
from core.rbac import check_org_write
from modules.inventory.slot_assignments import lock_slot_graph


class EarlierPrint(NamedTuple):
    archive: Row
    grams: list
    spool_ids: set[int]


def earlier_prints(db, printer, slot):
    """Match the captured allocations, never a later assignment on another tray."""
    state = display_tray_state(slot.tray_observation)
    observed = state.get('id')
    if slot.assigned_spool_id is not None or not observed or state.get('pending'):
        return []
    states = (observed, state.get('hold_id') or observed)
    archives = db.execute(text("""SELECT a.id,a.print_job_id,a.job_id,a.status,a.consumption_json,p.spool_snapshot,p.filament_used_g
        FROM print_archives a JOIN print_jobs p ON p.id=a.print_job_id
        WHERE a.printer_id=:printer AND a.org_id IS NOT DISTINCT FROM :org
        AND a.ownership_state='known' AND a.job_id IS NOT NULL
        AND a.accounting_state='unresolved' AND a.accounting_reason='no_bound_spool'
        ORDER BY a.id"""), dict(printer=printer.id, org=printer.org_id))
    result = []
    for archive in archives:
        snapshot = display_object(archive.spool_snapshot) or {}
        plan = snapshot.get('material_plan')
        allocations = plan.get('allocations') if isinstance(plan, dict) else None
        if not isinstance(allocations, list):
            continue
        grams, spool_ids = [], set()
        for item in allocations:
            if not isinstance(item, dict):
                break
            spool_id = item.get('spool_id')
            if type(spool_id) is int and spool_id > 0:
                spool_ids.add(spool_id)
            elif (spool_id is None and item.get('slot_number') == slot.slot_number
                  and item.get('observation_state') in states):
                grams.append(item.get('estimated_grams'))
            else:
                break
        else:
            if not grams:
                continue
            try:
                held = json.loads(archive.consumption_json or '[]')
                if any(attempt_accounting().allocation_identity(db.connection(), printer.id, item, held)
                       for item in allocations):
                    continue
            except (ValueError, TypeError, AttributeError):
                continue
            result.append(EarlierPrint(archive, grams, spool_ids))
    return result


def prepare_earlier_prints(db, printer, slot, spool, observed, current_user):
    """Discover the whole lock set, then validate the choice under the move locks."""
    org_id = printer.org_id
    hold_id = display_tray_state(slot.tray_observation).get('hold_id')
    offered = earlier_prints(db, printer, slot)
    spool_ids = {spool.id}
    for item in offered:
        spool_ids.update(item.spool_ids)
    lock_slot_graph(db, slot.id, spool.id, extra_spool_ids=spool_ids)
    db.refresh(printer)
    db.refresh(slot)
    db.refresh(spool)
    if printer.org_id != org_id or not check_org_write(current_user, printer.org_id, operate=True):
        raise HTTPException(404, 'Printer not found')
    state = display_tray_state(slot.tray_observation)
    if (state.get('id') != observed or state.get('hold_id') != hold_id
            or slot.assigned_spool_id is not None or state.get('pending')):
        raise HTTPException(409, 'The tray changed. Nothing was assigned or charged.')
    if not check_org_write(current_user, spool.org_id, operate=True):
        raise HTTPException(404, 'Spool not found')
    if spool.status != 'active':
        raise HTTPException(409, 'Select an active spool')
    for spool_id in sorted(spool_ids):
        db.execute(text('UPDATE spools SET id=id WHERE id=:id'), {'id': spool_id})
    return offered


def charge_earlier_prints(db, printer, slot, offered):
    """Caller commits these deductions with the assignment and its audit."""
    db.flush()
    charged = []
    for item in offered:
        archive = item.archive
        db.execute(text('UPDATE print_archives SET id=id WHERE id=:id'), {'id': archive.id})
        current = db.execute(text("""SELECT accounting_state,accounting_reason,ownership_state,
            org_id,printer_id,job_id,print_job_id FROM print_archives WHERE id=:id"""),
            {'id': archive.id}).first()
        if current != ('unresolved', 'no_bound_spool', 'known', printer.org_id, printer.id,
                       archive.job_id, archive.print_job_id):
            continue
        outcome, reason, _ = attempt_accounting().account_archive(
            db.connection(), archive_id=archive.id, print_job_id=archive.print_job_id,
            printer_id=printer.id, snapshot_json=archive.spool_snapshot, scheduled_job_id=archive.job_id,
            measured_grams=archive.filament_used_g, success=archive.status == 'completed',
            late_spools={slot.slot_number: slot.assigned_spool_id})
        db.execute(text('UPDATE print_archives SET accounting_state=:state,accounting_reason=:reason WHERE id=:id'),
                   dict(state=outcome, reason=reason, id=archive.id))
        if outcome in ('accounted', 'reconciliation_required'):
            charged.append(archive.id)
    return dict(offered_archive_ids=[item.archive.id for item in offered], charged_archive_ids=charged)
