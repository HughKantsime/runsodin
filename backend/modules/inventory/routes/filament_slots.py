"""Printer filament slot assignment and attention endpoints."""

import logging
from datetime import datetime, timezone
from math import fsum, isfinite
from typing import Annotated
from modules.inventory.earlier_prints import earlier_prints, prepare_earlier_prints, charge_earlier_prints
from modules.inventory.services import flush_bambu_inventory
from modules.inventory.slot_assignments import assign_slot, lock_slot_graph

from core.spool_weight_changes import notify_after_spool_session_commit
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from core.base import FilamentType, slot_filament_value
from core.db import get_db
from core.rbac import require_role, require_action, check_org_access, check_org_write
from modules.inventory.catalogue_slots import reported_slot
from modules.inventory.stock import sealed_slot_matches, spool_color_hex
from modules.inventory.models import Spool
from core.display_json import display_tray_state
from modules.printers.services import external_filament, identified_h3c
from modules.printers.models import FilamentSlot, Printer
from core.interfaces.filament_ownership import ensure_local_filament_management

log = logging.getLogger("odin.api")
router = APIRouter(prefix="/printers", tags=["Filament Slots"])


def _assignable_slot(db, current_user, printer_id, slot_number, *, allow_shared=True):
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer or not (check_org_write(current_user, printer.org_id, operate=True) or (allow_shared and printer.shared)):
        raise HTTPException(status_code=404, detail="Printer not found")
    ensure_local_filament_management(printer_id)
    slot = db.query(FilamentSlot).filter(
        FilamentSlot.printer_id == printer_id,
        FilamentSlot.slot_number == slot_number,
    ).first()
    if not slot:
        raise HTTPException(status_code=404, detail="Slot not found")

    return printer, slot


@router.get("/{printer_id}/slots/{slot_number}/sealed-matches", tags=["Spools"])
def get_sealed_matches(
    printer_id: int, slot_number: int,
    current_user: dict = Depends(require_action("printers.slots", scope="write:printers")), db: Session = Depends(get_db)
):
    printer, slot = _assignable_slot(db, current_user, printer_id, slot_number)
    state = display_tray_state(slot.tray_observation)
    material, color = reported_slot(slot)
    color = state.get('reported_color_hex', color)
    if identified_h3c(printer):
        external = external_filament(slot_number, slot.filament_type, state)
        if external:
            material, color = external['filament_type'], external['color_hex']
    return sealed_slot_matches(db, current_user, material, color, printer, pending=state.get('pending'))


@router.post("/{printer_id}/slots/{slot_number}/assign", tags=["Spools"])
@notify_after_spool_session_commit
def assign_spool_to_slot(
    printer_id: int,
    slot_number: int,
    spool_id: int,
    current_user: dict = Depends(require_action("printers.slots", scope="write:printers")), db: Session = Depends(get_db),
    confirmed: bool = False,
    charge_earlier_state: Annotated[str | None, Query(pattern=r'^[0-9a-f]{32}$')] = None,
):
    """Assign a spool, optionally settling prints from this unbound observation."""
    printer, slot = _assignable_slot(db, current_user, printer_id, slot_number,
                                    allow_shared=charge_earlier_state is None)
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool:
        raise HTTPException(status_code=404, detail="Spool not found")

    flush_bambu_inventory({printer.id: printer.api_type}, db=db, spool=spool, current_user=current_user)
    if charge_earlier_state is not None:
        offered = prepare_earlier_prints(db, printer, slot, spool, charge_earlier_state, current_user)
    elif confirmed:
        lock_slot_graph(db, slot.id, spool_id)
        db.refresh(slot)
        if display_tray_state(slot.tray_observation).get('pending'):
            raise HTTPException(409, 'Confirm the observed tray identity with same or new')

    assign_slot(db, slot, spool_id, current_user)
    slot.spool_confirmed = confirmed
    filament = spool.filament
    if filament:
        slot.color = f"{filament.brand} {filament.name}"
        slot.color_hex = spool_color_hex(spool.color_hex, spool.color_name, filament.color_hex)
        material = (filament.material or "").strip().upper()
        mapped = FilamentType(slot_filament_value(material))
        # OTHER is also the fallback for unrecognized inventory labels.
        if mapped not in (FilamentType.EMPTY, FilamentType.UNKNOWN) and (
            mapped != FilamentType.OTHER or material == "OTHER"
        ):
            slot.filament_type = mapped
        slot.loaded_at = datetime.now(timezone.utc)
        slot.edited_at = slot.loaded_at.replace(tzinfo=None)
    response = dict(success=True, message="Spool assignment confirmed" if confirmed else "Spool assigned, awaiting confirmation")
    if charge_earlier_state is not None:
        from core.dependencies import log_audit
        result = charge_earlier_prints(db, printer, slot, offered)
        log_audit(db, 'filament.earlier_prints_charged', 'filament_slot', slot.id,
                  dict(printer_id=printer_id, slot_number=slot_number, observed_state=charge_earlier_state,
                       spool_id=spool_id, **result))
        response.update(result)
    db.commit()
    return response


@router.get('/{printer_id}/slots/{slot_number}/uncharged-prints', tags=['Spools'])
def uncharged_prints(printer_id: int, slot_number: int,
    current_user: dict = Depends(require_action('printers.slots', scope='write:printers')),
    db: Session = Depends(get_db)):
    printer, slot = _assignable_slot(db, current_user, printer_id, slot_number)
    observed = display_tray_state(slot.tray_observation).get('id')
    if not check_org_write(current_user, printer.org_id, operate=True):
        return dict(observed_state=observed, count=0, grams=None)
    offered = earlier_prints(db, printer, slot)
    estimates = [g for item in offered for g in item.grams]
    known = all(type(g) in (int, float) and isfinite(g) and g >= 0 for g in estimates)
    return dict(observed_state=observed, count=len(offered), grams=fsum(estimates) if known else None)


@router.post("/{printer_id}/slots/{slot_number}/confirm", tags=["Spools"])
def confirm_slot_assignment(
    printer_id: int,
    slot_number: int,
    current_user: dict = Depends(require_action("printers.slots", scope="write:printers")), db: Session = Depends(get_db)
):
    """Confirm the spool assignment for a slot."""
    _, slot = _assignable_slot(db, current_user, printer_id, slot_number)

    from core.tray_identity import decode
    if decode(slot.tray_observation).get('pending'):
        raise HTTPException(409, 'Confirm the observed tray identity with same or new')

    if not slot.assigned_spool_id:
        raise HTTPException(status_code=400, detail="No spool assigned to confirm")

    slot.spool_confirmed = True
    db.commit()

    return {"success": True, "message": "Spool assignment confirmed"}


@router.get("/{printer_id}/slots/needs-attention", tags=["Spools"])
def get_slots_needing_attention(printer_id: int, current_user: dict = Depends(require_role("viewer", scope="read:printers")), db: Session = Depends(get_db)):
    """Get slots that need spool confirmation or have mismatches."""
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer or not check_org_access(current_user, printer.org_id):
        raise HTTPException(status_code=404, detail="Printer not found")

    issues = []
    for slot in printer.filament_slots:
        slot_issues = []

        from core.tray_identity import decode
        if decode(slot.tray_observation).get('pending'):
            slot_issues.append('Spool may have changed?')

        # No spool assigned but slot has filament
        if not slot.assigned_spool_id and slot.color_hex:
            slot_issues.append("No spool assigned")

        # Spool assigned but not confirmed
        if slot.assigned_spool_id and not slot.spool_confirmed:
            slot_issues.append("Awaiting confirmation")

        # Spool assigned but type/color mismatch
        if slot.assigned_spool and slot.assigned_spool.filament:
            spool_fil = slot.assigned_spool.filament
            if slot.color_hex and spool_fil.color_hex:
                # Simple mismatch check
                if slot.color_hex.lower().replace("#", "") != spool_fil.color_hex.lower().replace("#", ""):
                    slot_issues.append(f"Color mismatch: slot={slot.color_hex}, spool={spool_fil.color_hex}")

        if slot_issues:
            issues.append({
                "slot_number": slot.slot_number,
                "issues": slot_issues,
                "current_type": slot.filament_type.value if slot.filament_type else None,
                "current_color": slot.color,
                "current_color_hex": slot.color_hex,
                "assigned_spool_id": slot.assigned_spool_id,
                "spool_confirmed": slot.spool_confirmed,
            })

    return {
        "printer_id": printer_id,
        "printer_name": printer.name,
        "slots_needing_attention": len(issues),
        "slots": issues,
    }


from typing import Literal
from pydantic import BaseModel, Field, model_validator


class ConfirmTrayIdentity(BaseModel):
    observed_state: str = Field(pattern=r'^[0-9a-f]{32}$')
    decision: Literal['same', 'new']
    spool_id: int | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def target(self):
        if (self.decision == 'new') != (self.spool_id is not None):
            raise ValueError('New spool requires spool_id; same spool uses the current binding')
        return self


@router.post('/{printer_id}/slots/{slot_number}/confirm-identity', tags=['Spools'])
@notify_after_spool_session_commit
def confirm_tray_identity(printer_id: int, slot_number: int, body: ConfirmTrayIdentity,
    current_user: dict = Depends(require_action('printers.slots', scope='write:printers')),
    db: Session = Depends(get_db)):
    """Confirm this observation, atomically bind inventory and reconcile held consumption."""
    import json
    from sqlalchemy import text
    from core.dependencies import log_audit
    from core.tray_identity import decode
    from modules.inventory.slot_assignments import lock_slot_graph
    printer = db.query(Printer).filter_by(id=printer_id).first()
    if not printer or not check_org_write(current_user, printer.org_id, operate=True):
        raise HTTPException(404, 'Printer not found')
    ensure_local_filament_management(printer_id)
    slot = db.query(FilamentSlot).filter_by(printer_id=printer_id, slot_number=slot_number).first()
    if slot is None:
        raise HTTPException(404, 'Slot not found')
    flush_bambu_inventory({printer.id: printer.api_type})
    lock_slot_graph(db, slot.id, body.spool_id)
    db.refresh(slot)
    db.refresh(printer)
    if not check_org_write(current_user, printer.org_id, operate=True):
        raise HTTPException(404, 'Printer not found')
    state = decode(slot.tray_observation)
    if state.get('id') != body.observed_state:
        raise HTTPException(409, 'Tray observation changed; refresh before confirming')
    prior = db.execute(text('SELECT decision,spool_id,previous_spool_id FROM tray_confirmations WHERE state_id=:state AND slot_id=:slot'),
                       dict(state=body.observed_state, slot=slot.id)).first()
    if prior:
        if prior[0] != body.decision or (body.spool_id is not None and prior[1] != body.spool_id):
            raise HTTPException(409, 'This observation already has a different confirmation')
        return dict(success=True, observed_state=body.observed_state, decision=prior[0], spool_id=prior[1], spool_change_pending=False, replayed=True)
    previous = slot.assigned_spool_id
    target = previous if body.decision == 'same' else body.spool_id
    if target is None:
        raise HTTPException(409, 'No bound spool; select a new spool')
    spool = db.query(Spool).filter_by(id=target).first()
    if not spool or not check_org_write(current_user, spool.org_id, operate=True) or (spool.org_id is not None and spool.org_id != printer.org_id):
        raise HTTPException(404, 'Spool not found')
    if spool.status.value != 'active':
        raise HTTPException(409, 'Select an active spool')
    if body.decision == 'new' and target == previous:
        raise HTTPException(409, 'Select a different spool or confirm Same spool')
    assign_slot(db, slot, target, current_user)
    slot.spool_confirmed = True
    # assign_slot owns the external-feed anchor for the link it just made.
    state.pop('external_feed', None)
    state.update({key: value for key, value in decode(slot.tray_observation).items() if key == 'external_feed'})
    hold_id = state.get('hold_id', body.observed_state)
    state['pending'] = False
    state['confirmation_id'] = hold_id
    slot.tray_observation = json.dumps(state)
    for state_id in sorted({body.observed_state, hold_id}):
        db.execute(text('INSERT INTO tray_confirmations(state_id,slot_id,decision,spool_id,previous_spool_id) VALUES(:state,:slot,:decision,:spool,:previous)'),
                   dict(state=state_id, slot=slot.id, decision=body.decision, spool=target, previous=previous))
    db.flush()
    from core.interfaces.attempt_accounting import attempt_accounting
    archives = db.execute(text('''SELECT a.id,a.print_job_id,a.job_id,a.status,a.consumption_json,p.spool_snapshot,p.filament_used_g
        FROM print_archives a JOIN print_jobs p ON p.id=a.print_job_id
        WHERE a.printer_id=:printer AND (a.ownership_state='known' OR (a.ownership_state='unresolved' AND a.org_id IS NULL
        AND a.education_submission_id IS NULL AND NOT EXISTS (SELECT 1 FROM groups WHERE is_org IS TRUE)))
        AND a.accounting_state='unresolved'
        AND a.accounting_reason='spool_change_pending' ORDER BY a.id'''), dict(printer=printer_id)).all()
    reconciled = []
    for archive in archives:
        entries = json.loads(archive[4] or '[]')
        if not any(item.get('identity_state') in (body.observed_state, hold_id) for item in entries):
            continue
        # A zero-deduction settlement may have finished after this candidate was selected.
        # Preserve spool -> archive lock order and never overwrite a final settlement.
        db.execute(text('UPDATE print_archives SET id=id WHERE id=:id'), {'id': archive[0]})
        current = db.execute(text('SELECT accounting_state,accounting_reason,ownership_state FROM print_archives WHERE id=:id'),
                             {'id': archive[0]}).first()
        if current is None or current[:2] != ('unresolved', 'spool_change_pending') or current[2] not in ('known', 'unresolved'):
            continue
        job_id, snapshot, measured = archive[2], archive[5], archive[6]
        history_link = current[2] == 'unresolved'
        if history_link:
            from modules.archives.services import printer_only_attempt_reason, printer_only_context
            from sqlalchemy.exc import OperationalError
            try:
                context = printer_only_context(db.connection(), archive[0], lock_print=True)
            except OperationalError as exc:
                sqlstate = getattr(exc.orig, 'sqlstate', None) or getattr(exc.orig, 'pgcode', None)
                if sqlstate == '55P03':
                    db.rollback()
                    raise HTTPException(409, 'The print is being updated. Try confirming the spool again.') from None
                raise
            if context is None:
                continue
            refusal = printer_only_attempt_reason(db.connection(), context)
            if refusal:
                db.execute(text('UPDATE print_archives SET accounting_reason=:reason WHERE id=:id'),
                           dict(reason=refusal, id=archive[0]))
                continue
            job_id, snapshot, measured = context['scheduled_job_id'], context['spool_snapshot'], context['filament_used_g']
        outcome, reason, _ = attempt_accounting().account_archive(db.connection(), archive_id=archive[0], print_job_id=archive[1],
            printer_id=printer_id, snapshot_json=snapshot, scheduled_job_id=job_id, measured_grams=measured,
            success=archive[3] == 'completed', history_link=history_link)
        db.execute(text('UPDATE print_archives SET accounting_state=:state,accounting_reason=:reason WHERE id=:id'),
                   dict(state=outcome, reason=reason, id=archive[0]))
        if outcome in ('accounted', 'reconciliation_required'):
            reconciled.append(archive[0])
    log_audit(db, 'tray_identity.confirmed', 'filament_slot', slot.id,
              dict(printer_id=printer_id, slot_number=slot_number, observed_state=body.observed_state,
                   observed=state['observed'], decision=body.decision, previous_spool_id=previous,
                   spool_id=target, reconciled_archive_ids=reconciled))
    db.commit()
    return dict(success=True, observed_state=body.observed_state, decision=body.decision,
                spool_id=target, spool_change_pending=False, replayed=False)
