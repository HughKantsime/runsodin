"""Durable, organization-scoped opened-roll checklist and sealed-stock correction."""
import json
import uuid
from contextlib import contextmanager
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from core.audit import log_audit
from core.base import SpoolStatus
from core.db import get_db
from core.models import AuditLog
from core.rbac import require_role, require_action, check_org_access, require_org_write, check_org_write, get_org_scope, should_filter_org, _get_org_filter
from core.material_identity import canonical_reported_material
from core.print_attempts import sqlalchemy_runner
from core.filament_ledger import create_rfid_spool, transfer_rfid_balance
from modules.inventory.models import Spool, SpoolUsage
from modules.inventory import rfid_identity as rfid
from modules.inventory.slot_assignments import lock_slot_graph, _involved_graph
from modules.inventory.stock import break_seal
from modules.printers.models import Printer, FilamentSlot
from core.interfaces.filament_ownership import ensure_local_filament_management

router = APIRouter(prefix='/spools', tags=['Spools'])


def eligible_candidates(db, spool, details):
    ids = details.get('possible_duplicate_spool_ids', []) if details.get('possible_duplicate') else []
    filament = spool.filament
    if not ids or not filament or (filament.brand or '').casefold() != 'bambu lab':
        return []
    return [row[0] for row in rfid.candidate_rows(db, spool.org_id)
            if row[0] in ids and row[0] != spool.id and row[2] == filament.name
            and (not spool.color_name or not details.get('possible_sealed_spool_ids')
                 or spool.color_name.strip().casefold() == (row[1] or '').strip().casefold())
            and (row[4] or '').casefold() == 'bambu lab'
            and canonical_reported_material(row[3]) == canonical_reported_material(filament.material)]


def eligible_opened(db, spool, details):
    ids = details.get('possible_opened_spool_ids', [])
    filament = spool.filament
    if not ids or not filament or (filament.brand or '').casefold() != 'bambu lab':
        return []
    current = rfid.opened_matches(sqlalchemy_runner(db), spool.org_id, filament.name,
        canonical_reported_material(filament.material), spool.color_name, spool.color_hex)
    return [sid for sid in current if sid in ids and sid != spool.id]


@router.get('/rfid-onboarding')
def rfid_onboarding(org_id: int | None = None,
                    current_user=Depends(require_role('viewer', scope='read:spools')),
                    db: Session = Depends(get_db)):
    org = _get_org_filter(current_user, org_id) if org_id is not None else get_org_scope(current_user)
    used = db.query(SpoolUsage.id).filter(SpoolUsage.spool_id == Spool.id).correlate(Spool).exists()
    query = db.query(AuditLog, Spool, used).join(Spool, Spool.id == AuditLog.entity_id).filter(
        AuditLog.entity_type == 'spool', (Spool.rfid_tag.is_not(None) | Spool.tray_uuid.is_not(None)), Spool.status != SpoolStatus.ARCHIVED,
        AuditLog.action.in_(['inventory.rfid_bound', 'inventory.rfid_created', 'inventory.rfid_identified', 'inventory.rfid_merged']))
    if should_filter_org(current_user, org):
        query = query.filter(Spool.org_id == org)
    result = {}
    for event, spool, has_usage in query.order_by(AuditLog.id.desc()).all():
        if spool.id in result:
            continue
        details = event.details or {}
        bound = event.action == 'inventory.rfid_bound' and details.get('sealed_before') is not None
        result[spool.id] = dict(spool_id=spool.id, tray_uuid=spool.tray_uuid,
            org_write_allowed=check_org_write(current_user, spool.org_id),
            color_name=spool.color_name, filament_name=spool.filament.name,
            outcome=event.action.removeprefix('inventory.rfid_'),
            printer_id=details.get('printer_id'), slot=details.get('slot'), found_at=event.timestamp,
            possible_duplicate=bool(details.get('possible_duplicate')), checked=True,
            possible_duplicate_spool_ids=eligible_candidates(db, spool, details),
            possible_opened_spool_ids=eligible_opened(db, spool, details),
            bound_event_id=event.id if bound and not has_usage else None)
    return list(reversed(result.values()))


class MergeRoll(BaseModel):
    sealed_spool_id: int = Field(gt=0)


class UndoBinding(BaseModel):
    bound_event_id: int = Field(gt=0)


def reference_reason(db, spool, *, sealed_record=False, allow_departure=False):
    """The first usage, ledger or other history reference, or None.

    A sealed merge target keeps its own purchase link: for it, its creation and
    its purchase evidence (and the audit of recording either) are not history.
    """
    # Explicit scalar references, including raw tables outside ORM metadata.
    references = db.execute(text('''
        SELECT 'job usage or deductions' AS reason FROM spool_usage WHERE spool_id=:id
        UNION ALL SELECT 'drying history' FROM drying_logs WHERE spool_id=:id
        UNION ALL SELECT 'alerts' FROM alerts WHERE spool_id=:id
        UNION ALL SELECT 'queued notifications' FROM quiet_hours_deferred_deliveries WHERE spool_id=:id
        UNION ALL SELECT 'pending consumption delivery' FROM filament_delivery_outbox WHERE spool_id=:id
        UNION ALL SELECT 'inventory repairs' FROM inventory_repairs WHERE spool_id=:id
            AND (:departure=0 OR action!='telemetry.relocate')
        UNION ALL SELECT 'costing history' FROM filament_cost_events
            WHERE spool_uid=(SELECT economic_uid FROM spools WHERE id=:id)
        UNION ALL SELECT 'purchase evidence' FROM spool_purchase_evidence
            WHERE :purchase=1 AND spool_uid=(SELECT economic_uid FROM spools WHERE id=:id)
        LIMIT 1'''), {'id': spool.id, 'purchase': int(not sealed_record), 'departure': int(allow_departure)}).first()
    if references:
        return references[0]
    reason = captured_print_reason(db, spool)
    if reason:
        return reason
    if spool.spoolman_spool_id is not None:
        return 'Spoolman link'
    creation = (['create', 'spool.purchase_evidence_updated', 'inventory.spool_sealed', 'inventory.spool_unsealed'] if sealed_record
                else ['inventory.rfid_created', 'inventory.rfid_identified'])
    if allow_departure:
        creation.append('telemetry.relocate')  # Taking the roll back out is part of onboarding.
    event = db.query(AuditLog.id).filter(AuditLog.entity_type == 'spool', AuditLog.entity_id == spool.id,
        ~AuditLog.action.in_(creation)).first()
    return 'other inventory history' if event else None


def captured_print_reason(db, spool):
    # A captured running/finished print is a reference even before deduction.
    uid = db.execute(text('SELECT economic_uid FROM spools WHERE id=:id'), {'id': spool.id}).scalar_one()
    def mentions(value):
        if isinstance(value, dict):
            if str(value.get('spool_id', '')) == str(spool.id) or (uid and value.get('spool_uid') == uid):
                return True
            return any(mentions(child) for child in value.values())
        return isinstance(value, list) and any(mentions(child) for child in value)
    for row in db.execute(text('SELECT spool_snapshot FROM print_jobs WHERE spool_snapshot IS NOT NULL')).yield_per(100):
        try:
            snapshot = json.loads(row[0]) if isinstance(row[0], str) else row[0]
        except (TypeError, ValueError):
            return 'an unreadable print snapshot; resolve it before merging'
        if mentions(snapshot):
            return 'a captured print reference'
    return None


def later_sealed_refusal(db, source, target):
    """Why an opened RFID roll may not merge into a sealed record received after it.

    Its creation could not list a record that did not exist yet. The record must
    still be unassigned sealed shelf stock of the same Bambu line, material and
    colour, with no usage, ledger or other history of its own.
    """
    if target.id <= source.id:
        return 'Sealed candidate is no longer eligible for this line and material'
    roll, sealed = source.filament, target.filament
    if (not roll or not sealed or (roll.brand or '').casefold() != 'bambu lab'
            or (sealed.brand or '').casefold() != 'bambu lab' or roll.name != sealed.name):
        return 'Sealed record is a different product line'
    if canonical_reported_material(roll.material) != canonical_reported_material(sealed.material):
        return 'Sealed record is a different material'
    # The catalogue colour name decides; the reported hex only when the roll has no name.
    # A roll's 000000 may be a stored 00000000 no-colour placeholder, so it is unknown.
    from modules.printers.telemetry.bambu.ams_identity import hex_color
    names = [(s.color_name or '').strip().casefold() for s in (source, target)]
    roll_hex = hex_color(source.color_hex)
    hexes = [None if roll_hex == '000000' else roll_hex, hex_color(target.color_hex)]
    compared = names if all(names) else hexes if not names[0] and all(hexes) else None
    if compared is None:
        return 'Cannot merge: the roll colour cannot be confirmed against the sealed record'
    if compared[0] != compared[1]:
        return 'Sealed record is a different colour'
    if target.remaining_measured_at is not None or target.remaining_weight_g != target.initial_weight_g:
        return 'Cannot merge: sealed record has a balance history'
    reason = reference_reason(db, target, sealed_record=True)
    if reason:
        return 'Cannot merge: sealed record has ' + reason
    if target.id not in {row[0] for row in rfid.candidate_rows(db, source.org_id)}:
        return 'Sealed record is not unassigned sealed shelf stock'
    return None


@router.post('/rfid-onboarding/{spool_id}/merge', dependencies=[Depends(require_role('operator', scope='write:spools'))])
def merge_rfid_roll(spool_id: int, body: MergeRoll,
                    current_user=Depends(require_action('spools.edit', scope='write:spools')),
                    db: Session = Depends(get_db)):
    with correction_transaction(db):
        return _merge(db, current_user, spool_id, body.sealed_spool_id)


@contextmanager
def correction_transaction(db):
    try:
        yield
        db.commit()
    except OperationalError as exc:
        db.rollback()
        if getattr(exc.orig, 'sqlstate', None) == '55P03' or getattr(exc.orig, 'sqlite_errorcode', None) in (5, 6, 517):
            raise HTTPException(409, 'Spool assignments are busy; retry') from None
        raise
    except Exception:
        db.rollback()
        raise


def locked_spools(db, user, *ids):
    lock_slot_graph(db)  # SQLite writer boundary before reading; PostgreSQL graph below.
    spools = [db.get(Spool, sid) for sid in ids]
    if not all(s and check_org_access(user, s.org_id) for s in spools):
        raise HTTPException(404, 'Spool not found')
    for spool in spools:
        require_org_write(user, spool.org_id, "spool")
    before = [_involved_graph(db, spool_id=sid) for sid in ids]
    printer_ids = sorted({p for graph in before for p in graph[0]})
    slot_ids = sorted({s[0] for graph in before for s in graph[1]})
    # Same global lock order as AMS: printers, slots, spools, each in id order.
    for model, row_ids in ((Printer, printer_ids), (FilamentSlot, slot_ids), (Spool, sorted(ids))):
        db.query(model).filter(model.id.in_(row_ids)).order_by(model.id).populate_existing().with_for_update(nowait=True).all()
    if before != [_involved_graph(db, spool_id=sid) for sid in ids]:
        raise HTTPException(409, 'Spool assignments changed; retry')
    for spool in spools:
        require_org_write(user, spool.org_id, "spool")
    if len({s.org_id for s in spools}) != 1:
        raise HTTPException(409, 'Spools must belong to the same organization')
    for printer in db.query(Printer).filter(Printer.id.in_(printer_ids)).all():
        if printer.org_id != spools[0].org_id or not check_org_access(user, printer.org_id):
            raise HTTPException(409, 'Printer organization differs')
        ensure_local_filament_management(printer.id)
    return spools


def _merge(db, user, source_id, target_id):
    source, target = locked_spools(db, user, source_id, target_id)
    event = db.query(AuditLog).filter_by(entity_type='spool', entity_id=source_id,
        action='inventory.rfid_created').order_by(AuditLog.id).first()
    if source.status == SpoolStatus.ARCHIVED or not (source.tray_uuid or source.rfid_tag) or not event:
        raise HTTPException(409, 'Source is no longer an auto-created RFID spool')
    details = event.details or {}
    opened = target_id in eligible_opened(db, source, details)
    later = not opened and target_id not in eligible_candidates(db, source, details)
    if later:
        refusal = later_sealed_refusal(db, source, target)
        if refusal:
            raise HTTPException(409, refusal)
    reason = reference_reason(db, source, allow_departure=bool(
        details.get('possible_sealed_spool_ids') or details.get('possible_opened_spool_ids')))
    if reason:
        raise HTTPException(409, 'Cannot merge: source has ' + reason)
    slots = assigned_slots(db, source)
    if opened:
        for previous in assigned_slots(db, target):
            previous.assigned_spool_id = None
            previous.spool_confirmed = False
    fields = ('tray_uuid', 'rfid_tag', 'color_hex', 'location_printer_id', 'location_slot',
              'storage_location')
    db.flush()
    transfer_rfid_balance(sqlalchemy_runner(db), source_id, target_id)
    db.expire(target, ['remaining_weight_g', 'remaining_measured_at',
                       'remaining_measured_g', 'remaining_measured_printer_id'])
    values = {key: getattr(source, key) for key in fields}
    source.tray_uuid = source.rfid_tag = None
    source.location_printer_id = source.location_slot = source.storage_location = None
    source.remaining_measured_at = source.remaining_measured_g = source.remaining_measured_printer_id = None
    source.status = SpoolStatus.ARCHIVED
    db.flush()  # Release unique RFID identity before moving it to the sealed record.
    for key, value in values.items():
        setattr(target, key, value)
    for slot in slots:
        slot.assigned_spool_id = target_id
    break_seal(db, target_id)
    log_audit(db, 'inventory.rfid_merged', 'spool', target_id,
              dict(spool_id=target_id, source_spool_id=source_id, tray_uuid=target.tray_uuid,
                   printer_id=target.location_printer_id, slot=target.location_slot,
                   basis='opened_record' if opened else 'later_sealed_record' if later else 'possible_duplicate'))
    return dict(spool_id=target_id, archived_spool_id=source_id)


def assigned_slots(db, source):
    slots = db.query(FilamentSlot).filter_by(assigned_spool_id=source.id).all()
    if len(slots) > 1 or (slots and (source.location_printer_id, source.location_slot) != (slots[0].printer_id, slots[0].slot_number)):
        raise HTTPException(409, 'Source spool assignment is inconsistent')
    if not slots and (source.location_printer_id is not None or source.location_slot is not None):
        raise HTTPException(409, 'Source spool assignment is inconsistent')
    return slots


@router.post('/rfid-onboarding/{spool_id}/undo-binding', dependencies=[Depends(require_role('operator', scope='write:spools'))])
def undo_binding(spool_id: int, body: UndoBinding,
                 current_user=Depends(require_action('spools.edit', scope='write:spools')),
                 db: Session = Depends(get_db)):
    from .stock import _set_spool_seal
    with correction_transaction(db):
        (source,) = locked_spools(db, current_user, spool_id)
        identity_actions = ('inventory.rfid_bound', 'inventory.rfid_binding_undone',
                            'inventory.rfid_created', 'inventory.rfid_merged')
        event = db.query(AuditLog).filter_by(entity_type='spool', entity_id=spool_id).filter(
            AuditLog.action.in_(identity_actions)).order_by(AuditLog.id.desc()).first()
        if not event or event.action != 'inventory.rfid_bound' or event.id != body.bound_event_id:
            raise HTTPException(409, 'The tag assignment has changed. Refresh the spool.')
        details = event.details or {}
        shelf = details.get('sealed_before')
        if (shelf is None or source.status == SpoolStatus.ARCHIVED or not (source.rfid_tag or source.tray_uuid)
                or details.get('bound_tag') != source.rfid_tag
                or (details.get('tray_uuid') and details['tray_uuid'] != source.tray_uuid)):
            raise HTTPException(409, 'This tag is no longer bound to that sealed spool.')
        if db.query(SpoolUsage.id).filter_by(spool_id=spool_id).first():
            raise HTTPException(409, 'This spool already has recorded usage.')
        reason = captured_print_reason(db, source)
        if reason:
            raise HTTPException(409, 'Cannot move this tag: ' + reason)
        slots = assigned_slots(db, source)
        tag, tray = source.rfid_tag, source.tray_uuid
        printer, slot, storage = source.location_printer_id, source.location_slot, source.storage_location
        source.rfid_tag = source.tray_uuid = source.location_printer_id = source.location_slot = None
        db.flush()
        run = sqlalchemy_runner(db)
        new_id = create_rfid_spool(run, filament_id=source.filament_id, org_id=source.org_id,
            qr_code='SPL-' + uuid.uuid4().hex[:8].upper(), tag=tag, tray_uuid=tray,
            color_name=details['reported_color_name'], color_hex=details['reported_color_hex'])
        transfer_rfid_balance(run, source.id, new_id)
        opened = db.get(Spool, new_id)
        opened.initial_weight_g = source.initial_weight_g
        opened.location_printer_id, opened.location_slot, opened.storage_location = printer, slot, storage
        opened.status = source.status
        for assigned in slots:
            assigned.assigned_spool_id = new_id
        source.status = SpoolStatus.ACTIVE
        source.remaining_weight_g = source.initial_weight_g
        source.remaining_measured_at = datetime.fromisoformat(shelf['measured_at']) if shelf['measured_at'] else None
        source.remaining_measured_g = shelf['measured_g']
        source.remaining_measured_printer_id = shelf['measured_printer_id']
        source.color_hex, source.storage_location = shelf['color_hex'], shelf['storage_location']
        db.flush()
        _set_spool_seal(db, current_user, spool_id, True, commit=False)
        db.flush()
        matches = rfid.opened_matches(run, opened.org_id, opened.filament.name,
            canonical_reported_material(opened.filament.material), opened.color_name, opened.color_hex)
        result = dict(spool_id=new_id, restored_spool_id=spool_id, tray_uuid=tray, printer_id=printer, slot=slot)
        if matches:
            result['possible_opened_spool_ids'] = matches
            opened.notes = rfid.match_note(result)
        log_audit(db, 'inventory.rfid_created', 'spool', new_id, result)
        log_audit(db, 'inventory.rfid_binding_undone', 'spool', spool_id, dict(opened_spool_id=new_id))
        return result
