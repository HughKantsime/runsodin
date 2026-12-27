"""Read evidence for one visible archive; never infer a spool from today's slot."""
import json
import math
from collections import defaultdict
from fastapi import HTTPException
from sqlalchemy import bindparam, text
from core import filament_ledger as ledger
from core.interfaces.filament_ownership import ensure_local_filament_management
from core.rbac import check_org_access, require_org_write
from core.tenancy_mode import install_has_organizations
from core.print_attempts import sqlalchemy_runner, moment
from core.system_config_values import config_text
from .accounting_causes import describe


def decoded(value, fallback):
    try:
        result = json.loads(value) if isinstance(value, str) else value
        return result if isinstance(result, type(fallback)) else fallback
    except (TypeError, ValueError):
        return fallback


def physical_print(db, archive):
    row = db.execute(text('SELECT * FROM print_jobs WHERE id=:id'),
                      {'id': archive['print_job_id']}).mappings().first()
    if row and row['scheduled_job_id'] is not None and not ledger.job_link_is_live(
            sqlalchemy_runner(db), row['id'], row['scheduled_job_id']):
        return dict(row, scheduled_job_id=None)
    return row


def not_settleable(db, archive, physical, has_org=None):
    if archive.get('ownership_source') == 'project_import' or archive.get('accounting_reason') == 'project_import':
        return 'Imported history has no print to settle.'
    snapshot = decoded(physical['spool_snapshot'], {}) if physical else {}
    owner = snapshot.get('content_owner')
    if (archive.get('education_submission_id') is not None
            or isinstance(owner, dict) and owner.get('education_submission_id') is not None):
        return 'This print belongs to an Education submission. Its filament is not settled here.'
    if physical and malformed_snapshot(snapshot):
        return "This print's start records cannot be read. An administrator must review them before its filament can be settled."
    if not physical:
        return 'This archive has no physical print record. An administrator must review it before its filament can be settled.'
    if archive.get('ownership_state') == 'known' or not (install_has_organizations(db) if has_org is None else has_org):
        return None
    return "This print's job, file or organisation records disagree. An administrator must review it before its filament can be settled."


def malformed_snapshot(snapshot):
    if 'content_owner' in snapshot and not isinstance(snapshot['content_owner'], dict):
        return True
    if 'material_plan' in snapshot and not isinstance(snapshot['material_plan'], dict):
        return True
    for items in (snapshot.get('slots', []), snapshot.get('material_plan', {}).get('allocations', [])):
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            return True
    return False


HIDDEN_USAGE = "Part of this print's filament is on a spool you cannot see. Someone with access to it must settle this print."


def move_refusal(archive, unavailable):
    if (archive.get('accounting_state'), archive.get('accounting_reason')) not in (
            ('reconciliation_required', 'inventory_shortfall'), ('accounted', 'operator_accepted_shortfall')):
        return 'not_flagged', 'This print is not waiting for a spool balance review. Nothing was changed.'
    try:
        ensure_local_filament_management(archive['printer_id'])
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return 'shortfall_refused', exc.detail
    if unavailable:
        return 'not_settleable', unavailable
    return None


def move_entries(archive):
    """Only a readable, unambiguous per-spool breakdown can be split."""
    entries = {}
    for item in decoded(archive.get('consumption_json'), []):
        if not isinstance(item, dict):
            return {}
        spool = item.get('spool_id')
        grams = _quantity(item.get('grams_used'))
        missing = _quantity(item.get('inventory_shortfall_g', 0))
        if (type(spool) is not int or spool in entries or grams is None
                or missing is None or missing > grams):
            return {}
        entries[spool] = item
    return entries


def accounting_status(db, archive, physical=None, prior=None, has_org=None):
    physical = physical if physical is not None or has_org is not None else physical_print(db, archive)
    refusal = not_settleable(db, archive, physical, has_org)
    state = archive.get('accounting_state')
    shortfall = state == 'reconciliation_required' and archive.get('accounting_reason') == 'inventory_shortfall'
    if refusal:
        cause = dict(code='not_settleable', title=refusal, next_step='')
    else:
        # A shortfall already has deduction evidence. Keep its review instructions visible.
        cause = describe('attempt_usage_without_archive' if prior and not shortfall else archive.get('accounting_reason'), archive.get('ownership_source'))
    settleable = refusal is None and state == 'unresolved'
    if settleable:
        badge_text, badge = 'needs_settling', 'Needs its filament settled'
    elif state in ('unresolved', 'reconciliation_required') and refusal and ('records' in refusal or 'record.' in refusal):
        badge_text, badge = 'records_disagree', 'Records disagree'
    else:
        badge_text, badge = None, None
    return dict(settleable=settleable,
                shortfall_movable=move_refusal(archive, refusal) is None and any(
                    item.get('inventory_shortfall_g', 0) > 0 for item in move_entries(archive).values()),
                shortfall_closable=refusal is None and shortfall,
                not_settleable=refusal, accounting_cause=cause,
                accounting_badge=badge, accounting_badge_text=badge_text)


def archive_statuses(db, archives):
    """Use one batch of ledger evidence for list, comparison and summary causes."""
    return archive_batch(db, archives)[0]


def archive_batch(db, archives):
    archives = list(archives)
    ids = {a['print_job_id'] for a in archives if a.get('print_job_id')}
    prints = {p['id']: p for p in db.execute(text('SELECT * FROM print_jobs WHERE id IN :ids')
              .bindparams(bindparam('ids', expanding=True)), {'ids': list(ids)}).mappings()} if ids else {}
    evidence = ledger.print_evidence(sqlalchemy_runner(db), ids)
    has_org = install_has_organizations(db)
    return {a['id']: accounting_status(db, a, prints.get(a['print_job_id']),
            evidence.get(a['print_job_id'], ('none', []))[0] == 'final' or
            any(r['kind'] == 'unattributed' for r in evidence.get(a['print_job_id'], ('none', []))[1]), has_org)
            for a in archives}, prints, evidence


def readable_spool(db, spool_id, user, org_id=None, *, for_write=False):
    row = db.execute(text('SELECT * FROM spools WHERE id=:id'), {'id': spool_id}).mappings().first()
    if not row or not check_org_access(user, row['org_id']):
        return None
    if for_write:
        require_org_write(user, row['org_id'], "spool", operate=True)
    if for_write and row['org_id'] is not None and row['org_id'] != org_id:
        return None
    return row


def later_balances(db, archive, spool_ids, user):
    physical = physical_print(db, archive)
    spools = {i: readable_spool(db, i, user) for i in sorted(set(spool_ids))}
    return _later(archive, physical, spools, *balance_history(db, list(spools)))


def balance_history(db, ids):
    markers, adjustments = {}, defaultdict(list)
    if ids:
        keys = [f'filament_balance_{how}:{i}' for i in ids for how in ('weighed', 'edited')]
        markers = dict(db.execute(text('SELECT key,value FROM system_config WHERE key IN :keys')
                       .bindparams(bindparam('keys', expanding=True)), {'keys': keys}).all())
        for spool, used_at, notes in db.execute(text(
                "SELECT spool_id,used_at,notes FROM spool_usage WHERE spool_id IN :ids AND job_id IS NULL "
                "AND notes IN ('manual: weigh adjustment','Manual weigh adjustment','manual: balance edit')")
                .bindparams(bindparam('ids', expanding=True)), {'ids': ids}):
            adjustments[spool].append((used_at, notes))
    return markers, adjustments


def _later(archive, physical, spools, markers, adjustments):
    ended = moment(archive['completed_at'])
    started = moment(physical['started_at']) if physical else None
    result = []
    for spool_id, spool in spools.items():
        if spool is None:
            continue
        if ended is None or started is None:
            result.append(dict(spool_id=spool_id, at=None, how='unknown_print_time'))
            continue
        evidence = []
        created = moment(spool['created_at'])
        if created and created > ended:
            evidence.append((created, 'added'))
        invalid_time = False
        for how in ('weighed', 'edited'):
            key = f'filament_balance_{how}:{spool_id}'
            if key not in markers:
                continue
            at = moment(config_text(markers[key]))
            if at is None:
                result.append(dict(spool_id=spool_id, at=None, how='unknown_balance_time'))
                invalid_time = True
                break
            if at and at >= started and (created is None or at >= created):
                evidence.append((at, how))
        if invalid_time:
            continue
        measured = moment(spool['remaining_measured_at'])
        if measured and measured >= started:
            evidence.append((measured, 'measured'))
        for row in adjustments[spool_id]:
            at = moment(row[0])
            if at and at >= started:
                evidence.append((at, 'edited' if row[1] == 'manual: balance edit' else 'weighed'))
        if evidence:
            at, how = max(evidence)
            result.append(dict(spool_id=spool_id, at=at.isoformat(), how=how))
    return result


def _quantity(value):
    if type(value) in (float, int) and 0 <= value < math.inf:
        return value
    return None


def _details(snapshot, consumed, slot, grams, measured, captured, spool_id):
    """The tray reading is context only, never a substitute for a sliced share."""
    source = 'measured' if measured else 'sliced_estimate' if grams is not None else 'unknown'
    link = 'not_known' if spool_id is None else 'confirmed_later' if captured != spool_id else 'start_snapshot'
    details = dict(amount_source=source, spool_link=link)
    readings = decoded(snapshot.get('mqtt_slot_readings'), {})
    entry = decoded(readings.get(str(slot)), {}) if isinstance(readings, dict) else {}
    reading = _quantity(entry.get('grams')) if isinstance(entry, dict) else None
    if reading is None:
        reading = next((_quantity(r['measured_grams']) for r in consumed if isinstance(r, dict)
                        and r.get('slot_number') == slot and r.get('measured_grams') is not None), None)
    if reading is not None:
        details['ams_reading_g'] = reading
    return details


def _slots(archive, physical):
    snapshot = decoded(physical['spool_snapshot'], {})
    plan = snapshot.get('material_plan') or {}
    allocations = plan.get('allocations') or snapshot.get('slots') or [{}]
    consumed = [r for r in decoded(archive.get('consumption_json'), []) if isinstance(r, dict)]
    measured = _quantity(physical['filament_used_g']) if len(allocations) == 1 else None
    # Combine sources on one tray, but never merge unrelated unnumbered legacy slots.
    groups = defaultdict(list)
    for index, item in enumerate(allocations):
        slot = item.get('slot_number')
        groups[slot if type(slot) is int else ('legacy', index)].append(item)
    for key, sources in groups.items():
        slot = key if type(key) is int else None
        item = sources[0]
        # Several unnumbered legacy slots cannot be told apart in the consumption rows.
        numbered = type(key) is int or len(groups) == 1
        held = next((r for r in consumed if r.get('slot_number') == slot), {}) if numbered else {}
        identity = held.get('identity_state') or item.get('identity_state')
        spool = item.get('spool_id')
        captured = item.get('captured_spool_id', spool)
        if any(r.get('spool_id') != spool or r.get('spool_existed') is False for r in sources):
            spool = None
        estimates = [_quantity(r.get('estimated_grams')) for r in sources]
        estimate = sum(estimates) if None not in estimates else None
        if len(sources) == 1 and 'measured_grams' not in held and held.get('grams_used') is not None:
            estimate = _quantity(held['grams_used'])
        if len(allocations) == 1 and estimate is None:
            estimate = _quantity(plan.get('estimated_total'))
        grams = measured if measured is not None else estimate
        spool = spool if type(spool) is int else None
        yield dict(slot_number=slot, spool_id=spool, captured=captured,
                   identity=identity if isinstance(identity, str) else None, grams=grams,
                   **_details(snapshot, consumed if numbered else [], slot, grams, measured is not None, captured, spool))


def settlement_lines(db, archives, prints, user, usage_ids=()):
    """Resolve only frozen bindings or their recorded confirmations, in batches."""
    slots = {a['id']: list(_slots(a, prints.get(a['print_job_id']))) for a in archives}
    states = {r['identity'] for group in slots.values() for r in group if r['identity']}
    confirmed = {}
    if states:
        rows = db.execute(text('SELECT c.state_id,f.printer_id,f.slot_number,c.spool_id FROM tray_confirmations c '
                               'JOIN filament_slots f ON f.id=c.slot_id WHERE c.state_id IN :states')
                          .bindparams(bindparam('states', expanding=True)), {'states': list(states)})
        confirmed = {(state, printer, slot): spool for state, printer, slot, spool in rows}
    ids = set(usage_ids)
    for a in archives:
        for r in slots[a['id']]:
            if r['identity'] and r['captured'] == r['spool_id']:
                known = confirmed.get((r['identity'], a['printer_id'], r['slot_number']))
                if known is not None:
                    r['spool_id'] = known
                elif r['spool_id'] is not None:
                    # Same spool the settlement form suggests; say that its identity was in doubt.
                    r['spool_link'] = 'change_pending'
            if r['spool_id'] is not None:
                ids.add(r['spool_id'])
    spools = {r['id']: r for r in db.execute(text(
        'SELECT id,org_id,color_name,remaining_weight_g,created_at,remaining_measured_at FROM spools WHERE id IN :ids')
        .bindparams(bindparam('ids', expanding=True)), {'ids': list(ids)}).mappings()} if ids else {}
    hidden = {i for i, spool in spools.items() if not check_org_access(user, spool['org_id'])}
    for i in hidden:
        del spools[i]
    return slots, spools, hidden


def _spool_balances(lines, selected):
    totals = defaultdict(list)
    for line in lines:
        if line['spool_id'] is not None:
            totals[line['spool_id']].append(line['grams'])
    for identifier, amounts in totals.items():
        remaining = selected[identifier]['remaining_weight_g']
        try:
            before = float(remaining)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(before) or None in amounts:
            continue
        deduction = sum(amounts)
        yield dict(spool_id=identifier, balance_before=before, deduction_g=deduction,
                   balance_after=before - deduction)


def queue_rows(db, archives, user, statuses, prints, evidence):
    if not archives:
        return []
    ids = [a['print_job_id'] for a in archives]
    # Also cover legacy usage written directly against the print, as in prior_attempt_usage.
    direct = defaultdict(set)
    for pid, spool in db.execute(text('SELECT print_job_id,spool_id FROM spool_usage WHERE print_job_id IN :ids')
                                 .bindparams(bindparam('ids', expanding=True)), {'ids': ids}):
        direct[pid].add(spool)
    usage = {pid: direct[pid] | {r['spool_id'] for r in evidence.get(pid, ('none', []))[1] if r['live']}
             for pid in ids}
    slots, spools, private = settlement_lines(db, archives, prints, user, set().union(*usage.values()))
    history = balance_history(db, list(spools))
    rows = []
    for a in archives:
        pid = a['print_job_id']
        group = slots[a['id']]
        hidden = bool(usage[pid] & private) or any(r['spool_id'] in private for r in group)
        lines, selected = [], {}
        if not hidden:
            for line in group:
                captured = line.pop('captured')
                line.pop('identity')
                spool = spools.get(line['spool_id'])
                if spool:
                    selected[spool['id']] = spool
                    line['spool_label'] = f"Spool {spool['id']}" + (f" · {spool['color_name']}" if spool['color_name'] else '')
                    if captured != spool['id']:
                        line['spool_link'] = 'confirmed_later'
                else:
                    line.update(spool_id=None, spool_label=None, spool_link='not_known')
                lines.append(line)
        later = _later(a, prints[pid], selected, *history)
        rows.append(dict(archive_id=a['id'], job_id=a['job_id'], print_name=a['print_name'],
                         printer_id=a['printer_id'], printer_name=a['printer_name'], completed_at=a['completed_at'],
                         cause=statuses[a['id']]['accounting_cause'], later_balance=bool(later),
                         hidden_usage=hidden, lines=lines, balances=list(_spool_balances(lines, selected))))
    return rows


def preview(db, archive, user, entered_spool_ids=()):
    physical = physical_print(db, archive)
    refusal = not_settleable(db, archive, physical)
    job_id = physical['scheduled_job_id'] if physical else None
    run = sqlalchemy_runner(db)
    prior = ledger.prior_attempt_usage(run, job_id, archive['print_job_id']) if physical else None
    snapshot = decoded(physical['spool_snapshot'], {}) if physical else {}
    if malformed_snapshot(snapshot):
        snapshot = {}
    plan = snapshot.get('material_plan') or {}
    allocations = plan.get('allocations') or snapshot.get('slots') or []
    consumed = decoded(archive.get('consumption_json'), [])
    measured = physical['filament_used_g'] if physical else None
    suggested = []
    for item in allocations:
        spool = readable_spool(db, item.get('spool_id'), user)
        if spool is None:
            continue
        held = next((entry for entry in consumed if entry.get('slot_number') == item.get('slot_number')
                     and entry.get('grams_used') is not None), {})
        if 'measured_grams' in held:
            # AMS discrepancies list each physical slot once. The form groups
            # file sources by spool, so supply each source's own share.
            held = {}
        grams = measured if len(allocations) == 1 and measured is not None else held.get('grams_used', item.get('estimated_grams'))
        remaining = spool['remaining_weight_g']
        try:
            invalid = remaining is not None and not math.isfinite(float(remaining))
        except (TypeError, ValueError):
            invalid = True
        if invalid:
            refusal = f"Spool {spool['id']} has an invalid balance. Correct or weigh the spool, then try again."
            remaining = None
        suggested.append(dict(slot_number=item.get('slot_number'), spool_id=spool['id'],
                              spool_label=f"Spool {spool['id']}" + (f" · {spool['color_name']}" if spool['color_name'] else ''), grams=grams,
                              remaining_g=remaining, **_details(snapshot, consumed, item.get('slot_number'),
                                  grams, len(allocations) == 1 and measured is not None,
                                  item.get('captured_spool_id', spool['id']), spool['id'])))
    try:
        manual = ledger.manual_rows_for_print(run, job_id, archive['print_job_id']) if physical else []
        existing = ledger.existing_rows_for_print(run, job_id, archive['print_job_id']) if physical else []
    except ledger.InvalidSettlementEvidence as exc:
        refusal = str(exc)
        manual, existing = [], []
    if any(readable_spool(db, r['spool_id'], user) is None for r in manual + existing):
        refusal = HIDDEN_USAGE
        manual = []
    return dict(archive_id=archive['id'], job_id=job_id, accounting_state=archive['accounting_state'],
                accounting_reason=archive['accounting_reason'],
                cause=accounting_status(db, archive, physical, prior)['accounting_cause'],
                settleable=refusal is None and archive['accounting_state'] == 'unresolved',
                not_settleable=refusal or ("This print's filament is already settled. Nothing was changed." if archive['accounting_state'] != 'unresolved' else None),
                grams=dict(measured=measured, sliced_estimate=plan.get('estimated_total')),
                suggested=suggested, manual_usage=manual, prior_usage=prior,
                balance_set_after_print=later_balances(db, archive,
                    [r['spool_id'] for r in suggested] + list(entered_spool_ids), user))


def annotate_settled(db, payload, user):
    entries = payload.get('consumption', [])
    settled = max((item for item in entries if item.get('settled_at')),
                  key=lambda item: item['settled_at'], default=None)
    payload['accounting_settled'] = None
    if settled:
        actor = db.execute(text('SELECT username,group_id FROM users WHERE id=:id'),
                           {'id': settled.get('settled_by_user_id')}).first()
        name = actor[0] if actor and check_org_access(user, actor[1]) else None
        if settled.get('settled_auth_kind') == 'legacy_global_api_key':
            name = 'Global API key'
        payload['accounting_settled'] = dict(by=name, at=settled['settled_at'])
    for item in entries:
        item.pop('settled_by_user_id', None)
        item.pop('settled_by_token_id', None)
    payload.pop('consumption_json', None)
    return payload


def settlement_actors(db, user, usage_ids):
    """Names already visible in archive detail for these specific deductions."""
    from core.rbac import is_scoped_token, token_scope_granted
    from .access import archive_visibility

    if not usage_ids or (is_scoped_token(user) and not token_scope_granted(user.get('_token_scopes', []), 'read:jobs')):
        return {}
    visible, params = archive_visibility(user)
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- fixed archive audience predicate and bound IDs
    query = text("""SELECT u.id,u.spool_id,u.weight_used_g,u.notes,a.id AS archive_id,a.consumption_json
        FROM spool_usage u JOIN print_archives a ON a.print_job_id=u.print_job_id
        WHERE u.id IN :usage_ids AND (""" + visible + ")").bindparams(bindparam('usage_ids', expanding=True))
    result = {}
    for row in db.execute(query, dict(params, usage_ids=usage_ids)):
        if row.notes != f'auto:settlement: archive {row.archive_id}':
            continue
        entries = [item for item in decoded(row.consumption_json, []) if isinstance(item, dict)
                   and item.get('spool_id') == row.spool_id and item.get('deducted_now_g') == row.weight_used_g]
        payload = {'consumption': entries}
        annotate_settled(db, payload, user)
        if payload['accounting_settled']:
            result[row.id] = payload['accounting_settled']['by']
    return result
