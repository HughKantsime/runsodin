"""Close a spool balance review without posting another deduction."""
import json
from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from core.audit import log_audit
from core.interfaces.filament_ownership import ensure_local_filament_management
from core.order_production import prepare_print_job_write
from .filament_settlement import archive_row, refuse
from .settlement_data import HIDDEN_USAGE, decoded, not_settleable, physical_print, readable_spool


class ShortfallAcceptance(BaseModel):
    model_config = ConfigDict(extra='forbid')
    note: str = Field(default='', max_length=200)


def accept_shortfall(db, identifier, body, user):
    archive = archive_row(db, identifier, user)
    if archive['print_job_id']:
        prepare_print_job_write(db, archive['print_job_id'])
    postgres = db.get_bind().dialect.name == 'postgresql'
    db.execute(text('SELECT id FROM print_archives WHERE id=:id FOR UPDATE NOWAIT' if postgres
                    else 'UPDATE print_archives SET id=id WHERE id=:id'), {'id': identifier})
    archive = archive_row(db, identifier, user)
    if archive['accounting_state'] != 'reconciliation_required' or archive['accounting_reason'] != 'inventory_shortfall':
        refuse('not_flagged', 'This print is not waiting for a spool balance review. Nothing was changed.')
    ensure_local_filament_management(archive['printer_id'])
    unavailable = not_settleable(db, archive, physical_print(db, archive))
    if unavailable:
        refuse('not_settleable', unavailable)

    entries = decoded(archive['consumption_json'], [])
    if not entries or any(not isinstance(item, dict) for item in entries):
        refuse('unreadable_usage', 'The recorded filament use could not be read.')
    deductions = []
    for item in entries:
        spool = item.get('spool_id')
        if spool is None:
            continue
        if type(spool) is not int or readable_spool(db, spool, user) is None:
            refuse('unreadable_usage', HIDDEN_USAGE)
        deductions.append(dict(spool_id=spool, grams=item.get('grams_used'),
                               shortfall_g=item.get('inventory_shortfall_g', 0)))

    actor = dict(settled_by_user_id=user.get('id'), settled_by_token_id=user.get('_token_id'),
                 settled_at=datetime.now(timezone.utc).isoformat(), settled_auth_kind=user.get('_auth_kind', 'jwt'))
    for item in entries:
        item.update(actor)
    reason = 'operator_accepted_shortfall'
    db.execute(text("""UPDATE print_archives SET accounting_state='accounted', accounting_reason=:reason,
                       consumption_json=:consumption WHERE id=:id"""),
               dict(reason=reason, consumption=json.dumps(entries, allow_nan=False), id=identifier))
    log_audit(db, 'archive.filament_shortfall_accepted', 'print_archive', identifier,
              dict(note=body.note, previous_reason=archive['accounting_reason'], deductions=deductions,
                   actor_token_id=actor['settled_by_token_id'], actor_auth_kind=actor['settled_auth_kind']))
    return dict(archive_id=identifier, accounting_state='accounted', accounting_reason=reason)
