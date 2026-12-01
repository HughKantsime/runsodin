"""Administrator statements about unknown Square additions."""
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints, field_validator
from sqlalchemy import select

from core.audit import log_audit
from core.education_mode import education_mode_enabled
from core.models import AuditLog
from modules.orders import square_store as store
from modules.orders.square_client import ITAR_REFUSAL
from modules.orders.stock_baseline import admin, utc

SETTLED = ('settled_applied', 'settled_not_applied')
ACTION = 'production.stock_addition_settled'


class Settlement(BaseModel):
    model_config = ConfigDict(extra='forbid')
    outcome: Literal['applied', 'not_applied']
    note: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=500, pattern=r'^[^\x00]*$')]
    attested: StrictBool

    @field_validator('attested')
    @classmethod
    def require_attestation(cls, value):
        if not value:
            raise ValueError('Confirm that you checked Square history.')
        return value


def settle(db, user, addition_id, statement):
    from modules.orders import stock_recovery as recovery

    admin(user)
    if education_mode_enabled(db):
        raise HTTPException(403, 'Square stock settlement is unavailable in Education mode.')
    row = recovery.operation(db, store.tenant(user), addition_id)
    if row['state'] != 'unknown':
        raise HTTPException(409, 'Only an addition with an unknown outcome can be settled.')
    reserved = db.execute(select(AuditLog.timestamp).where(
        AuditLog.action == 'production.stock_send_reserved',
        AuditLog.details['addition_id'].as_string() == addition_id
    ).order_by(AuditLog.id.desc()).limit(1)).scalar_one_or_none()
    if reserved is not None:
        elapsed = (datetime.now(timezone.utc) - utc(reserved)).total_seconds()
        if elapsed < 900:
            minutes = max(0, int(elapsed // 60))
            remaining = 15 - minutes
            age = '1 minute' if minutes == 1 else f'{minutes} minutes'
            wait = '1 more minute' if remaining == 1 else f'{remaining} more minutes'
            raise HTTPException(409, f'This send was reserved {age} ago. Wait until 15 minutes have passed, '
                                    f'then check Square again. Allow {wait}.')
    try:
        answer = recovery.reconcile_unknown(db, user, row, statement=statement, reserved=reserved)
    except recovery.AdditionChanged:
        db.rollback()
        raise
    except HTTPException as exc:
        db.rollback()
        if exc.status_code == 403:
            raise
        if exc.detail == ITAR_REFUSAL:
            raise HTTPException(409, 'ODIN does not contact Square in ITAR mode; settlement is not available.') from None
        raise HTTPException(409, f'{exc.detail} Reconnect the Square account or fix the mapping, then check again.') from None
    if answer['state'] == 'confirmed':
        raise HTTPException(409, 'Square now confirms this addition. Nothing to settle.')
    return answer


def record(db, user, row, statement, reserved):
    now = datetime.now(timezone.utc)
    actor = user.get('username') or f"Administrator {user['id']}"
    attribution = {'settled_by': actor, 'settled_at': now.isoformat()}
    log_audit(db, ACTION, 'production_stock_addition', None, {
        'owner': store.tenant(user), 'addition_id': row['id'], 'receipt_id': row['receipt_id'],
        'outcome': statement.outcome, 'note': statement.note, 'attested_by': user['id'],
        'last_check': 'manual_review',
        'seconds_since_reservation': int((now - utc(reserved)).total_seconds()) if reserved else None,
        **attribution,
    })
    return attribution


def add_attribution(db, owner, additions):
    settled = {row['id']: row for row in additions if row['state'] in SETTLED}
    if settled:
        for details in db.execute(select(AuditLog.details).where(
                AuditLog.action == ACTION, AuditLog.details['owner'].as_integer() == owner,
                AuditLog.details['addition_id'].as_string().in_(settled))).scalars():
            settled[details['addition_id']].update(settled_by=details['settled_by'], settled_at=details['settled_at'])
