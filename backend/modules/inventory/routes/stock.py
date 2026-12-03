"""Storage receiving and tenant-owned material/color reorder totals."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session
from core.db import get_db
from core.base import SpoolStatus
from core.dependencies import log_audit
from core.errors import ErrorCode, OdinError
from core.models import SystemConfig
from core.rbac import require_action, require_role, require_org_write, get_org_scope, should_filter_org, _get_org_filter
from modules.inventory.models import Spool, FilamentLibrary
from modules.inventory.stock import stock_identity, policy_prefix, policy_key, seal_key, spool_seal_refusal
from modules.inventory.slot_assignments import lock_slot_graph
from ._helpers import SpoolCreate
from .spools import _create_spool_record

router = APIRouter(prefix='/spools', tags=['Spools'])


from modules.inventory.receiving import ReceiveRolls, lock_receiving, validate_references, receive_row


@router.post('/receive')
def receive_rolls(body: ReceiveRolls,
                  current_user=Depends(require_action('spools.edit', scope='write:spools')),
                  db: Session = Depends(get_db)):
    try:
        lock_receiving(db)
        validate_references(db, [body])
        result, audit_details = receive_row(db, current_user, body, _create_spool_record)
        log_audit(db, 'inventory.receive', 'spools', details=audit_details)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def _set_spool_seal(db, user, spool_id, sealed, *, commit=True):
    # SQLite needs the writer lock before reading. PostgreSQL slot assignments
    # and RFID binding both lock the spool before changing its location or seal.
    lock_slot_graph(db)
    spool = db.query(Spool).filter_by(id=spool_id).with_for_update().one_or_none()
    if spool is None:
        raise HTTPException(404, 'Spool not found')
    require_org_write(user, spool.org_id, 'spool')
    if sealed:
        reason = spool_seal_refusal(db, spool_id)
        if reason:
            raise HTTPException(409, reason)

    key = seal_key(spool_id)
    flag = db.get(SystemConfig, key)
    if (flag is not None and flag.value is True) != sealed:
        if flag is None:
            db.add(SystemConfig(key=key, value=True))
        elif sealed:
            flag.value = True
        else:
            db.delete(flag)
        from modules.inventory.change_events import stage
        stage(db, "spool", spool_id, spool.org_id, "updated", ["sealed"])
        action = 'inventory.spool_sealed' if sealed else 'inventory.spool_unsealed'
        log_audit(db, action, 'spool', spool_id)
    if commit:
        db.commit()
    return {'sealed': sealed}


@router.post('/{spool_id}/seal')
def seal_spool(spool_id: int, current_user=Depends(require_action('spools.edit', scope='write:spools')),
               db: Session = Depends(get_db)):
    return _set_spool_seal(db, current_user, spool_id, True)


@router.delete('/{spool_id}/seal')
def unseal_spool(spool_id: int, current_user=Depends(require_action('spools.edit', scope='write:spools')),
                 db: Session = Depends(get_db)):
    return _set_spool_seal(db, current_user, spool_id, False)


class ReorderPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid')
    material: str = Field(min_length=1, max_length=100)
    color: str = Field(min_length=1, max_length=100)
    threshold_g: int = Field(ge=0, le=10000000, strict=True)

    @field_validator('material', 'color')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('Material and color are required')
        return value


@router.put('/reorder-policy')
def set_reorder_policy(body: ReorderPolicy,
                       current_user=Depends(require_action('spools.edit', scope='write:spools')),
                       db: Session = Depends(get_db)):
    material, color = stock_identity(body.material, body.color)
    # Writes always target the caller's org; an all-org view never creates a
    # policy that could overwrite another tenant's setting.
    org = get_org_scope(current_user)
    key = policy_key(org, material, color)
    value = dict(material=material, color=color, threshold_g=body.threshold_g)
    from sqlalchemy import text
    import json
    db.execute(text('INSERT INTO system_config(key,value) VALUES(:key,:value) '
                    'ON CONFLICT(key) DO UPDATE SET value=excluded.value'),
               {'key': key, 'value': json.dumps(value)})
    log_audit(db, 'inventory.reorder_policy', 'spools', details={**value, 'org_id': org})
    db.commit()
    return value


@router.get('/reorder')
def reorder_rollup(org_id: int | None = None,
                   current_user=Depends(require_role('viewer', scope='read:spools')),
                   db: Session = Depends(get_db)):
    org = _get_org_filter(current_user, org_id) if org_id is not None else get_org_scope(current_user)
    query = db.query(Spool).filter(Spool.status == SpoolStatus.ACTIVE)
    if should_filter_org(current_user, org):
        query = query.filter((Spool.org_id == org) | Spool.org_id.is_(None))
    policies = {stock_identity(r.value['material'], r.value['color']): r.value['threshold_g']
                for r in db.query(SystemConfig).filter(SystemConfig.key.startswith(policy_prefix(org))).all()}
    seals = {r.key for r in db.query(SystemConfig).filter(SystemConfig.key.startswith('inventory.sealed.')).all() if r.value is True}
    groups = {}
    def group(key):
        return groups.setdefault(key, dict(material=key[0], color=key[1], color_name=key[1], sealed_rolls=0, sealed_g=0, open_g=0, total_g=0, threshold_g=policies.get(key, 1000)))
    for key in policies:
        group(key)  # Keep configured groups visible even at zero stock.
    for spool in query.all():
        filament = spool.filament
        key = stock_identity(filament.material if filament else None, spool.color_name or spool.color_hex or (filament.color_hex if filament else None) or 'unknown color')
        row = group(key)
        if spool.color_name:
            row['color_name'] = spool.color_name
        grams = max(0, spool.remaining_weight_g or 0)
        sealed = seal_key(spool.id) in seals and spool.location_printer_id is None and grams == spool.initial_weight_g
        row['sealed_rolls'] += int(sealed)
        row['sealed_g' if sealed else 'open_g'] += grams
        row['total_g'] += grams
    return [{**row, 'reorder': row['total_g'] < row['threshold_g'], 'shortfall_g': max(0, row['threshold_g'] - row['total_g'])}
            for _, row in sorted(groups.items())]
