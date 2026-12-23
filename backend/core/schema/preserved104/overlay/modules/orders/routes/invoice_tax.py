"""Optional tax included in the printed total on all order invoices."""
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from core.audit import log_audit
from core.db import get_db
from core.models import SystemConfig
from core.private_routes import PrivateRoute
from core.rbac import require_action, require_role
from core.system_config_values import read_config_mapping


class InvoiceTaxRoute(PrivateRoute):
    invalid_detail = 'Enter only a tax name and a numeric rate, or remove the tax.'


router = APIRouter(prefix='/orders', tags=['orders'], route_class=InvoiceTaxRoute)
KEY = 'invoice_tax'
OFF = {'label': '', 'rate_percent': None}


class InvoiceTaxUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    label: str
    rate_percent: float | None


def _require_platform_admin(user: dict, action: str) -> None:
    if user.get('role') != 'admin' or user.get('group_id') is not None:
        raise HTTPException(403, f'Only the platform administrator can {action} the invoice tax.')


@router.get('/invoice-tax')
def get_invoice_tax(current_user: dict = Depends(require_role('admin', scope='read')),
                    db: Session = Depends(get_db)):
    _require_platform_admin(current_user, 'view')
    return read_config_mapping(db, KEY) or OFF


@router.put('/invoice-tax')
def put_invoice_tax(data: InvoiceTaxUpdate,
                    current_user: dict = Depends(require_action('settings.edit', scope='admin')),
                    db: Session = Depends(get_db)):
    _require_platform_admin(current_user, 'change')
    label = data.label.strip()
    rate = data.rate_percent
    if data.label == '' and rate is None:
        db.query(SystemConfig).filter_by(key=KEY).delete()
        setting = OFF
    else:
        if not data.label.isprintable() or not 1 <= len(label) <= 20:
            raise HTTPException(422, 'Enter a tax name of 1 to 20 printable characters on one line.')
        if rate is None or not 0 < rate <= 50 or Decimal(str(rate)).as_tuple().exponent < -3:
            raise HTTPException(422, 'Enter a rate above 0 and up to 50 with at most 3 decimal places.')
        from modules.orders.invoice_generator import validate_tax_label, InvoiceUnsupportedText
        try:
            validate_tax_label(label)
        except InvoiceUnsupportedText:
            raise HTTPException(422, 'The invoice fonts cannot display this tax name. Try another name.')
        setting = {'label': label, 'rate_percent': rate}
        db.merge(SystemConfig(key=KEY, value=setting))
    log_audit(db, 'finance.invoice_tax_updated', 'system_config', details=setting)
    db.commit()
    return setting
