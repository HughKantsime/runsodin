"""Resolve a spool balance review by accepting or splitting the recorded use."""
import json
from datetime import datetime, timezone
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import text

from core import filament_ledger as ledger
from core.audit import log_audit
from core.db_compat import as_utc_datetime
from core.interfaces.filament_ownership import ensure_local_filament_management
from core.order_production import prepare_print_job_write
from core.print_attempts import sqlalchemy_runner
from core.rbac import check_org_access
from .filament_settlement import archive_row, refuse
from .settlement_data import HIDDEN_USAGE, decoded, move_entries, move_refusal, not_settleable, physical_print, readable_spool

SUGGESTION_READING_LIMIT = 5000


class ShortfallAcceptance(BaseModel):
    model_config = ConfigDict(extra='forbid')
    note: str = Field(default='', max_length=200)


class ShortfallMove(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    from_spool_id: StrictInt = Field(gt=0, le=2147483647)
    to_spool_id: StrictInt = Field(gt=0, le=2147483647)
    note: str = Field(default='', max_length=200)


def _actor(user):
    return dict(settled_by_user_id=user.get('id'), settled_by_token_id=user.get('_token_id'),
                settled_at=datetime.now(timezone.utc).isoformat(), settled_auth_kind=user.get('_auth_kind', 'jwt'))


def _locked_archive(db, identifier, user, spool_ids=()):
    archive = archive_row(db, identifier, user)
    if archive['print_job_id']:
        prepare_print_job_write(db, archive['print_job_id'])
    postgres = db.get_bind().dialect.name == 'postgresql'
    # Follow settlement's print -> spools -> archive order before checking ownership and balances.
    for spool_id in sorted(set(spool_ids)):
        db.execute(text('SELECT id FROM spools WHERE id=:id FOR UPDATE NOWAIT' if postgres
                        else 'UPDATE spools SET id=id WHERE id=:id'), {'id': spool_id})
    db.execute(text('SELECT id FROM print_archives WHERE id=:id FOR UPDATE NOWAIT' if postgres
                    else 'UPDATE print_archives SET id=id WHERE id=:id'), {'id': identifier})
    locked = archive_row(db, identifier, user)
    if locked['print_job_id'] != archive['print_job_id']:
        refuse('linkage_changed', 'The print changed. Reload it and try again.')
    return locked


def accept_shortfall(db, identifier, body, user):
    archive = _locked_archive(db, identifier, user)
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

    actor = _actor(user)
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


def _spool_org(db, archive):
    if archive['org_id'] is not None:
        return archive['org_id']
    return db.execute(text('SELECT org_id FROM printers WHERE id=:id'), dict(id=archive['printer_id'])).scalar()


def move_shortfall(db, identifier, body, user):
    source, target = body.from_spool_id, body.to_spool_id
    archive = _locked_archive(db, identifier, user, (source, target))
    refusal = move_refusal(archive, not_settleable(db, archive, physical_print(db, archive)))
    if refusal:
        refuse(*refusal)
    entries = move_entries(archive)
    item = entries.get(source)
    if not item or not item.get('inventory_shortfall_g'):
        refuse('no_shortfall', 'This spool has no shortfall recorded for this print.')
    org = _spool_org(db, archive)
    first = readable_spool(db, source, user, org, for_write=True)
    other = readable_spool(db, target, user, org, for_write=True)
    if source == target or first is None or other is None or other['status'] == 'archived':
        refuse('spool_unavailable', 'Choose another spool.')
    if first['spoolman_spool_id'] is not None or other['spoolman_spool_id'] is not None:
        refuse('spoolman', ledger.SPOOLMAN)
    if target in entries or db.execute(text(
            'SELECT 1 FROM spool_usage WHERE print_job_id=:pid AND spool_id=:spool'),
            dict(pid=archive['print_job_id'], spool=target)).first():
        refuse('spool_in_print', 'This spool already has filament recorded for this print.')

    grams = item['inventory_shortfall_g']
    try:
        result = ledger.move_print_shortfall(sqlalchemy_runner(db), archive['print_job_id'], source, target, grams)
    except ledger.CorrectionConflict as exc:
        if str(exc) == ledger.STANDING:
            refuse('corrected', 'Undo the correction on this print first.')
        refuse('no_deduction', 'The deduction recorded for this spool could not be found.')
    if result is None:
        refuse('unknown_balance', 'Weigh this spool first, then try again.')
    lowered, deduction, balance_changed = result
    actor = _actor(user)
    # A settlement can include manual use in addition to the automatic charge.
    if 'deducted_now_g' in item:
        item['deducted_now_g'] = lowered
    item.update(grams_used=float(Decimal(str(item['grams_used'])) - Decimal(str(grams))),
                inventory_shortfall_g=0, shortfall_moved_g=grams, shortfall_moved_to=target, **actor)
    entries[target] = dict(spool_id=target, grams_used=grams, quantity_provenance='operator_moved_shortfall',
                           inventory_shortfall_g=deduction['shortfall_g'], remaining_unknown=False,
                           shortfall_moved_from=source, **actor)
    if not balance_changed:
        entries[target]['balance_kept'] = True
    state, reason = 'accounted', 'operator_moved_shortfall'
    if any(row.get('inventory_shortfall_g', 0) > 0 for row in entries.values()):
        state, reason = 'reconciliation_required', 'inventory_shortfall'
    consumption = json.dumps([entries[key] for key in sorted(entries)], allow_nan=False)
    db.execute(text("""UPDATE print_archives SET accounting_state=:state,accounting_reason=:reason,
                       consumption_json=:consumption WHERE id=:id"""),
               dict(state=state, reason=reason, consumption=consumption, id=identifier))
    log_audit(db, 'archive.filament_shortfall_moved', 'print_archive', identifier,
              {'from': source, 'to': target, 'grams': grams, 'note': body.note, 'state': state,
               'balance_changed': balance_changed})
    return dict(archive_id=identifier, accounting_state=state, accounting_reason=reason, balance_changed=balance_changed)


def _suggestions(db, physical, used, org, user):
    try:
        start, end = as_utc_datetime(physical['started_at']), as_utc_datetime(physical['ended_at'])
    except (TypeError, ValueError, OverflowError):
        return []
    readings = db.execute(text("""SELECT r.spool_id,r.recorded_at,r.grams,s.org_id
        FROM (SELECT id,spool_id,recorded_at,grams FROM spool_weight_readings
              WHERE kind='ams' AND printer_id=:printer ORDER BY id DESC LIMIT :reading_limit) r
        JOIN spools s ON s.id=r.spool_id
        WHERE s.spoolman_spool_id IS NULL AND (s.status IS NULL OR s.status<>'archived')
        ORDER BY r.id"""), dict(printer=physical['printer_id'], reading_limit=SUGGESTION_READING_LIMIT))
    windows = {}
    for spool, recorded, grams, owner in readings:
        if spool in used or owner not in (None, org) or not check_org_access(user, owner):
            continue
        try:
            at = as_utc_datetime(recorded)
        except (TypeError, ValueError, OverflowError):
            continue
        if not start <= at <= end or type(grams) not in (int, float) or not 0 <= grams < float('inf'):
            continue
        first, peak, last = windows.get(spool, ((at, grams), grams, (at, grams)))
        windows[spool] = ((at, grams) if at < first[0] else first, max(peak, grams),
                          (at, grams) if at >= last[0] else last)
    result = [dict(spool_id=spool, first_g=first[1], last_g=last[1],
                   fell_g=float(Decimal(str(peak)) - Decimal(str(last[1]))))
              for spool, (first, peak, last) in windows.items() if peak > last[1]]
    return sorted(result, key=lambda row: (-row['fell_g'], row['spool_id']))[:10]


def shortfall_options(db, identifier, user):
    archive = archive_row(db, identifier, user)
    physical = physical_print(db, archive)
    refusal = move_refusal(archive, not_settleable(db, archive, physical))
    used = move_entries(archive)
    entries = [dict(spool_id=spool, grams_used=item['grams_used'], shortfall_g=item['inventory_shortfall_g'])
               for spool, item in used.items() if item.get('inventory_shortfall_g', 0) > 0]
    suggested = _suggestions(db, physical, used, _spool_org(db, archive), user) if entries and not refusal else []
    return dict(archive_id=identifier, entries=entries, suggested=suggested,
                movable=refusal is None, reason=refusal[1] if refusal else None)
