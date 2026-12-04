"""Storage receiving and tenant-owned material/color reorder totals."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session
from core.db import get_db
from core.dependencies import log_audit
from core.errors import ErrorCode, OdinError
from core.models import SystemConfig
from core.rbac import require_action, require_role, require_org_write, get_org_scope, _get_org_filter
from modules.inventory.models import Spool, FilamentLibrary
from modules.inventory.stock import stock_rollup, stock_identity, policy_key, seal_key, spool_seal_refusal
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
    return stock_rollup(db, current_user, org)


@router.get('/demand')
def filament_demand(org_id: int | None = None,
                    current_user=Depends(require_role('viewer', scope='read:spools')),
                    db: Session = Depends(get_db)):
    from license_manager import get_license
    from core.rbac import is_scoped_token, token_scope_granted, _is_platform_superadmin
    from core.rbac_policy import page_roles
    from core.controlled_cache import invalidate
    from modules.inventory.demand import demand_plan

    # Queueing owed work changes two parts of this report in one commit. Read all
    # parts in one snapshot so a concurrent queue action cannot hide or double a plate.
    from sqlalchemy import text
    if db.get_bind().dialect.name == 'postgresql':
        db.rollback()  # end the request's authentication read transaction
        db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
    elif not db.connection().connection.driver_connection.in_transaction:
        db.execute(text('BEGIN'))
    invalidate(db)  # Recheck any controlled-data visibility cached before this read snapshot.
    org = _get_org_filter(current_user, org_id)
    includes_orders = (get_license(persist_clock=False).has_feature('orders')
                       and (not is_scoped_token(current_user)
                            or token_scope_granted(current_user.get('_token_scopes') or [], 'read'))
                       and (_is_platform_superadmin(current_user) or current_user['role'] in page_roles(db, 'orders')))
    return demand_plan(db, current_user, org, includes_orders)
