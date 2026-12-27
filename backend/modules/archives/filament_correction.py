"""Lower print deductions together, retaining the archive exactly for undo."""
import json
from decimal import Decimal, ROUND_HALF_EVEN

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, model_validator
from sqlalchemy import text

from core import filament_ledger as ledger
from core.audit import log_audit
from core.db_compat import as_utc_datetime
from core.interfaces.filament_ownership import ensure_local_filament_management
from core.print_attempts import sqlalchemy_runner
from core.rbac import check_org_access
from modules.jobs.services import check_filament_correction
from .filament_settlement import archive_row
from .settlement_data import decoded, not_settleable, physical_print, readable_spool

UNREADABLE = 'The recorded filament use could not be read.'
SHORTFALL = 'This spool ran out during the print, so ODIN does not know how much it really gave.'
GRAM_STEP = Decimal('0.000001')


class _RecordedShortfall(HTTPException):
    """The whole print is blocked, including the correction preview."""


class SpoolChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    spool_id: StrictInt = Field(gt=0, le=2147483647)
    grams_used: StrictFloat = Field(ge=0, allow_inf_nan=False)


class Correction(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    spools: list[SpoolChange] = Field(min_length=1)
    note: str = Field(min_length=1, max_length=1000)

    @model_validator(mode='after')
    def unique(self):
        if len({s.spool_id for s in self.spools}) != len(self.spools):
            raise ValueError('Choose each spool only once.')
        return self


def _check(db, archive, user, *, lock):
    ensure_local_filament_management(archive['printer_id'])
    if archive['accounting_state'] == 'unresolved':
        raise HTTPException(409, 'Nothing was taken from a spool for this print yet. Settle its filament first.')
    if archive['accounting_state'] == 'reconciliation_required':
        raise HTTPException(409, SHORTFALL)
    if archive['accounting_state'] != 'accounted':
        raise HTTPException(409, 'Only prints with recorded filament use can be corrected.')
    # A correction would return grams that were never taken from the spool.
    for item in decoded(archive['consumption_json'], []):
        shortfall = item.get('inventory_shortfall_g') if isinstance(item, dict) else None
        if _valid_amount(shortfall) and shortfall > 0:
            raise _RecordedShortfall(409, SHORTFALL)
    reason = not_settleable(db, archive, physical_print(db, archive))
    if reason:
        raise HTTPException(409, reason)
    row = check_filament_correction(db, archive['print_job_id'], user, lock=lock)
    if row['printer_id'] != archive['printer_id']:
        raise HTTPException(409, 'The printer on this record has changed.')
    if db.execute(text("""SELECT 1 FROM traceability_records
            WHERE job_id IN (:scheduled,:archived) AND delivered_at IS NOT NULL"""),
            dict(scheduled=row['scheduled_job_id'], archived=archive['job_id'])).first():
        raise HTTPException(409, 'The delivered record for this job is locked.')


def _records(db, archive):
    params = dict(pid=archive['print_job_id'], archive=archive['id'])
    usage = {r.spool_id: r for r in db.execute(text("""SELECT id,spool_id,notes,weight_used_g
        FROM spool_usage WHERE print_job_id=:pid ORDER BY spool_id"""), params)}
    entries = decoded(archive['consumption_json'], [])
    if any(not isinstance(item, dict) for item in entries):
        raise HTTPException(409, UNREADABLE)
    by_spool = {item['spool_id']: item for item in entries if item.get('spool_id') is not None}
    # Monitor-accounted attempts can have no archive breakdown. Preserve
    # the cost reader's fallback for *all* spools, including untouched ones.
    for spool, row in usage.items():
        if spool not in by_spool and ledger.row_kind(row.notes) in ('auto', 'ledger'):
            by_spool[spool] = dict(spool_id=spool, grams_used=row.weight_used_g)
            entries.append(by_spool[spool])
    # Keep a deleted line with its original correction so a multi-spool
    # undo cannot restore just part of the print. A new archive has no such line.
    standing = {}
    for saved in db.execute(text("""SELECT c.*,u.username,u.group_id FROM filament_corrections c
            JOIN print_jobs p ON p.id=c.print_job_id AND COALESCE(p.economic_birth_nonce,'')=c.print_birth_nonce
            LEFT JOIN users u ON u.id=c.corrected_by_user_id WHERE c.print_job_id=:pid
            AND c.archive_id=:archive AND c.undone_at IS NULL ORDER BY c.corrected_at"""), params):
        item = by_spool.get(saved.spool_id, {})
        if saved.usage_id is None and 'grams_recorded' not in item:
            continue
        if 'grams_recorded' not in item:
            raise HTTPException(409, UNREADABLE)
        standing[saved.spool_id] = saved
    return standing, usage, entries, by_spool


def _valid_amount(value):
    return type(value) in (int, float) and 0 <= value < float('inf')


def _amount(value):
    if not _valid_amount(value):
        raise HTTPException(409, UNREADABLE)
    return Decimal(str(value))


def _rounded(grams):
    return grams.quantize(GRAM_STEP, rounding=ROUND_HALF_EVEN)


def _minimum(item, row):
    total = _amount(item.get('grams_used'))
    if not row or ledger.row_kind(row.notes) != 'ledger':
        return _rounded(total)
    charge = _amount(row.weight_used_g)
    # Older settlements subtracted manual use with binary floats.
    floor = total - charge
    if floor <= -GRAM_STEP or (floor >= GRAM_STEP and
                                abs(_amount(item.get('deducted_now_g')) - charge) >= GRAM_STEP):
        raise HTTPException(409, UNREADABLE)
    return _rounded(max(Decimal(0), floor))


def _spool_reason(db, archive, user, spool_id, row):
    org = archive['org_id']
    if org is None:
        org = db.execute(text('SELECT org_id FROM printers WHERE id=:id'), dict(id=archive['printer_id'])).scalar()
    spool = readable_spool(db, spool_id, user, org, for_write=True)
    if spool is None:
        if db.execute(text('SELECT 1 FROM spools WHERE id=:id'), dict(id=spool_id)).first():
            raise HTTPException(404, 'Spool not found.')
        return ledger.UNAVAILABLE
    if spool['status'] == 'archived':
        return ledger.UNAVAILABLE
    if spool['spoolman_spool_id'] is not None:
        return ledger.SPOOLMAN
    if not row or ledger.row_kind(row.notes) != 'ledger':
        return 'There is no automatic deduction for this spool on this print.'
    return None


def preview(db, identifier, user):
    archive = archive_row(db, identifier, user)
    refusal = None
    try:
        _check(db, archive, user, lock=False)
    except HTTPException as exc:
        if exc.status_code != 409 or isinstance(exc, _RecordedShortfall):
            raise
        refusal = exc.detail
    standing, usage, _, lines = _records(db, archive)
    result = []
    for spool_id in sorted(lines):
        row, saved = usage.get(spool_id), standing.get(spool_id)
        blocked = _spool_reason(db, archive, user, spool_id, row)
        reason = refusal or (ledger.STANDING if standing else blocked)
        item = lines[spool_id]
        current = item.get('grams_used')
        try:
            minimum = _minimum(item, row)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            minimum = 0
            reason = blocked = UNREADABLE
            if not _valid_amount(current):
                current = None
        if not reason and not row.weight_used_g:
            reason = 'No filament was deducted from this spool.'
        correction = None
        recorded = current
        if saved:
            if saved.usage_id is None:
                blocked = ledger.UNAVAILABLE
            recorded = item['grams_recorded']
            name = saved.username if check_org_access(user, saved.group_id) else None
            correction = dict(by=name, at=as_utc_datetime(saved.corrected_at), grams_recorded=recorded,
                              grams_corrected=current, balance_changed=bool(saved.balance_changed),
                              undo_reason=refusal or blocked)
        result.append(dict(spool_id=spool_id, grams_recorded=recorded, minimum_g=float(minimum),
                           grams_used=current, can_correct=not reason, reason=reason, correction=correction))
    return dict(archive_id=identifier, spools=result, reason=refusal)


def change(db, identifier, user, body=None):
    archive = archive_row(db, identifier, user)
    _check(db, archive, user, lock=True)
    run = sqlalchemy_runner(db)
    standing, _, _, lines = _records(db, archive)
    if body:
        targets = {s.spool_id: s.grams_used for s in body.spools}
        if targets.keys() - lines.keys():
            raise HTTPException(422, 'Choose a spool that was used for this print.')
    else:
        targets = dict.fromkeys(standing)
    # Same order as settlement: parent, job, physical print, spools, archive.
    postgres = db.get_bind().dialect.name == 'postgresql'
    for spool_id in sorted(targets):
        db.execute(text('SELECT id FROM spools WHERE id=:id FOR UPDATE NOWAIT' if postgres
                        else 'UPDATE spools SET id=id WHERE id=:id'), dict(id=spool_id))
    db.execute(text('SELECT id FROM print_archives WHERE id=:id FOR UPDATE NOWAIT' if postgres
                    else 'UPDATE print_archives SET id=id WHERE id=:id'), dict(id=identifier))
    locked = archive_row(db, identifier, user)
    if locked['print_job_id'] != archive['print_job_id']:
        raise HTTPException(409, 'The print changed. Reload it and try again.')
    _check(db, locked, user, lock=False)
    standing, usage, entries, lines = _records(db, locked)
    if body and standing:
        raise HTTPException(409, ledger.STANDING)
    if not body and standing.keys() != targets.keys():
        raise HTTPException(409, 'The correction changed. Reload this print and try again.')
    if not body and not standing:
        raise HTTPException(409, 'There is no correction to undo.')
    actor = user.get('id')
    changes = []
    for spool_id in sorted(targets):
        row = usage.get(spool_id)
        if spool_id not in lines:
            raise HTTPException(422, 'Choose a spool that was used for this print.')
        reason = _spool_reason(db, locked, user, spool_id, row)
        if reason:
            raise HTTPException(409, reason)
        item = lines[spool_id]
        minimum = _minimum(item, row)
        if body:
            grams = targets[spool_id]
            total = _amount(grams)
            if total < minimum:
                floor = format(minimum.normalize(), 'f')
                raise HTTPException(422, f"{floor} g of this print's use was entered by hand on the spool and cannot be lowered here.")
            if total >= _amount(item['grams_used']):
                raise HTTPException(422, ledger.LOWER_ONLY)
            charge = float(_rounded(total - minimum))
            if charge >= row.weight_used_g:
                raise HTTPException(422, ledger.LOWER_ONLY)
            change = ledger.record_correction(run, row.id, charge, archive_id=identifier, note=body.note,
                user_id=actor, original_consumption=locked['consumption_json'], original_total=locked['filament_used_grams'])
            item.update(grams_recorded=item['grams_used'], grams_used=grams, quantity_provenance='operator_settled')
            if 'deducted_now_g' in item:
                item['deducted_now_g'] = charge
        else:
            change = ledger.undo_correction(run, standing[spool_id].id, user_id=actor)
        changes.append(dict(change, grams_recorded=item['grams_recorded'], grams_corrected=item['grams_used']))
    if body:
        total = float(sum(_amount(item['grams_used']) for item in entries if item.get('grams_used') is not None))
        consumption = json.dumps(entries, allow_nan=False)
        action, note = 'archive.filament_corrected', body.note
    else:
        original = next(iter(standing.values()))
        consumption, total = original.original_consumption, original.original_total
        action, note = 'archive.filament_correction_undone', original.note
    db.execute(text('UPDATE print_archives SET consumption_json=:items,filament_used_grams=:total WHERE id=:id'),
               dict(items=consumption, total=total, id=identifier))
    log_audit(db, action, 'print_archive', identifier, dict(archive_id=identifier, actor_user_id=actor,
              actor_token_id=user.get('_token_id'), note=note, spools=changes))
    return dict(archive_id=identifier, spools=changes)
