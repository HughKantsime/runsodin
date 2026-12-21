"""Experimental printer types: the superadmin opt-in route and the control guard.

``experimental_controls_guard`` is attached to the whole controls router in routes.py,
so a control route added there later is refused for an unopted Experimental printer by default.
"""
from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core.db import get_db
from core.dependencies import get_current_user
from core.rbac import check_org_access, require_superadmin
from modules.printers import support_levels
from modules.printers.models import Printer
from modules.printers.printer_models import PRINT_SAFETY_METHODS

router = APIRouter(tags=['Printers'])

# A nested control such as AMS drying can also end in /stop.
_PRINT_SAFETY_ROUTES = {
    f'{prefix}/printers/{{printer_id}}/{action}': method
    for prefix in ('', '/api', '/api/v1')
    for action, method in PRINT_SAFETY_METHODS.items()
}
_SAFE_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})


class ExperimentalActions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool = False
    send_jobs: StrictBool = False


def _printer_for_opt_in(db, printer_id, enabling):
    printer = db.get(Printer, printer_id)
    if printer is None:
        raise HTTPException(404, 'Printer not found')
    # Disable can clear obsolete settings on other types. Retired Bambu entries stay untouched.
    if not support_levels.opt_in_applies(printer.api_type) and (
        enabling or support_levels.normalize(printer.api_type) == 'bambu'
    ):
        raise HTTPException(409, detail={
            'code': 'not_experimental',
            'message': 'This printer has no Experimental actions.'})
    return printer


@router.put('/printers/{printer_id}/experimental-actions')
def set_experimental_actions(
    body: ExperimentalActions,
    printer_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_superadmin('write:printers')),
):
    """Turn job sending and controls on or off for one Experimental printer (platform superadmin)."""
    from core.audit import log_audit
    try:
        changes = body.model_dump(exclude_unset=True)
        if not changes:
            raise HTTPException(422, 'Choose an Experimental feature to change.')
        enabling = any(changes.values())
        _printer_for_opt_in(db, printer_id, enabling)
        # Same printer row dispatch admission locks: an opt-in change cannot interleave with an admission.
        db.execute(text('UPDATE printers SET is_active=is_active WHERE id=:id'), {'id': printer_id})
        db.expire_all()
        printer = _printer_for_opt_in(db, printer_id, enabling)
        level = support_levels.support_level(printer.api_type)
        if 'send_jobs' in changes and support_levels.normalize(printer.api_type) != 'elegoo_cc2':
            raise HTTPException(422, 'This printer has no separate job sending setting.')
        result = support_levels.set_experimental_enabled(
            db, printer, changes.get('enabled'), current_user.get('id'), send_jobs=changes.get('send_jobs'))
        if result['changed']:
            log_audit(db, 'printer.experimental_actions_enabled' if result['enabling'] else 'printer.experimental_actions_disabled',
                      'printer', printer_id,
                      {'api_type': support_levels.normalize(printer.api_type), 'support_level': level,
                       'actor_token_id': current_user.get('_token_id'), **changes})
        db.commit()
        return {'printer_id': printer_id, 'support_level': level,
                'experimental_actions_enabled': result['enabled'] and support_levels.opt_in_applies(printer.api_type),
                **({'experimental_send_jobs': result['send_jobs']} if 'send_jobs' in result else {})}
    except Exception:
        db.rollback()
        raise


def experimental_controls_guard(
    request: Request,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Refuse any non-read request on the controls router for an unopted Experimental printer.

    A caller without access to the printer is left to the handler's own 404/403.
    """
    if request.method in _SAFE_METHODS:
        return
    route = request.scope.get('route')
    path = getattr(route, 'path', '') or ''
    action = path.rsplit('/', 1)[-1]
    if action == 'plate-cleared':
        return
    try:
        printer_id = int(request.path_params.get('printer_id'))
    except (TypeError, ValueError):
        return
    printer = db.get(Printer, printer_id)
    if printer is None or not check_org_access(current_user, printer.org_id):
        return
    if action == 'clear-errors' and support_levels.normalize(printer.api_type) != 'bambu':
        return  # Only the local error record changes.
    print_method = _PRINT_SAFETY_ROUTES.get(path) if request.method == 'POST' else None
    support_levels.require_control_capable_model(printer, print_method)
    if print_method and support_levels.normalize(printer.api_type) != "elegoo_cc2" and not support_levels.is_monitor_only(printer.api_type):
        return
    refusal = support_levels.control_refusal(db, printer.id, printer.api_type, action)
    if refusal is None:
        return
    from core.audit import log_audit
    log_audit(db, 'printer.experimental_control_refused', 'printer', printer.id,
              {'action': action, 'api_type': support_levels.normalize(printer.api_type),
               'actor_token_id': current_user.get('_token_id')})
    if support_levels.normalize(printer.api_type) == 'elegoo_cc2':
        from modules.printers.elegoo_cc2_store import put
        put(db, f'cc2_refusal:{printer.id}', {'message': refusal.partition(': ')[2]})
    db.commit()
    code, _, message = refusal.partition(': ')
    raise HTTPException(409, detail={'code': code, 'message': message})


# A recycled printer id must never inherit another printer's opt-in.
@event.listens_for(Printer, 'after_delete')
def _forget_experimental_opt_in(mapper, connection, target):
    support_levels.forget_printer(connection, target.id)
    for prefix in ('cc2_command', 'cc2_live', 'cc2_refusal'):
        connection.execute(text("DELETE FROM system_config WHERE key=:key"), {"key": f"{prefix}:{target.id}"})
    connection.execute(text("DELETE FROM system_config WHERE key=:key"), {"key": f"pending_control:{target.id}"})
