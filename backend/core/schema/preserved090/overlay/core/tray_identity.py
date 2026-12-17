"""Observed Bambu tray identity. Callers own the inventory graph locks and commit."""
import json
import logging
import uuid
from datetime import datetime

from core.display_json import display_tray_state
from core.tray_grams import tray_grams, update_tray_reading


def decode(value):
    return json.loads(value) if value else {}


def tag(value):
    return value.strip().upper() if isinstance(value, str) and value.strip().strip('0') else None


def rfid_fields(tray):
    return dict(tag=tag(tray.get('tag_uid')), uuid=tag(tray.get('tray_uuid')))


def observation(tray):
    return dict(**rfid_fields(tray),
                type=tray.get('_reported_type', tray.get('tray_type')) or '', sub_brand=tray.get('tray_sub_brands') or '',
                preset=tray.get('tray_info_idx') or '', color=(tray.get('tray_color') or '')[:6].upper(),
                exists=tray.get('_exists'))


def same_rfid_roll(prior, observed):
    if prior.get('uuid') and observed.get('uuid'):
        return prior['uuid'] == observed['uuid']
    return bool(prior.get('tag') and prior['tag'] == observed.get('tag'))


def contradicts_rfid(prior, tray):
    """An omitted identifier is a delta. An explicitly different one is evidence of a swap."""
    return any(prior.get(key) and tray.get(field) is not None and tag(tray[field]) != prior[key]
               for key, field in (('tag', 'tag_uid'), ('uuid', 'tray_uuid')))


def matches_spool(identity, spool_ids):
    return (isinstance(identity, dict) and same_rfid_roll(identity, rfid_fields(spool_ids))
            and not contradicts_rfid(identity, spool_ids))


def reconcile_partial_reading(run, printer_id, number, tray):
    """Update only the display sample when the packet omits the material."""
    row = run("""SELECT s.id,s.tray_observation,s.assigned_spool_id,p.rfid_tag,p.tray_uuid
                 FROM filament_slots s LEFT JOIN spools p ON p.id=s.assigned_spool_id
                    AND p.location_printer_id=s.printer_id AND p.location_slot=s.slot_number
                 WHERE s.printer_id=:printer AND s.slot_number=:number""",
              dict(printer=printer_id, number=number)).fetchone()
    if not row or not row[1]:
        return False
    state = display_tray_state(row[1])
    prior = state.get('printer_reading')
    observed = state.get('observed')
    if not isinstance(observed, dict) or (prior is not None and not isinstance(prior, dict)):
        return False
    captured = (prior or {}).get('identity') or observed
    spool_ids = {'tag_uid': row[3], 'tray_uuid': row[4]}
    if any(contradicts_rfid(identity, tray) for identity in (captured, observed, rfid_fields(spool_ids))):
        state.pop('printer_reading', None)
    elif (observed.get('type') and 'exists' in observed and 'pending' in state
          and same_rfid_roll(observed, rfid_fields(tray))
          and matches_spool(observed, spool_ids)):
        update_tray_reading(state, state, dict(tray, tray_type=observed['type']), True,
                            reported_identity=rfid_fields(tray))
        if 'printer_reading' in state:
            state['printer_reading'].setdefault('spool_id', row[2])
    if state.get('printer_reading') != prior:
        changed = run('UPDATE filament_slots SET tray_observation=:state WHERE id=:id AND tray_observation=:previous '
                      'AND assigned_spool_id IS NOT DISTINCT FROM :assigned',
                      dict(state=json.dumps(state), id=row[0], previous=row[1], assigned=row[2]))
        if not changed.rowcount:
            logging.getLogger(__name__).debug('Dropped tray reading after concurrent observation update')
            return False
    return True


def advance(previous, tray, bound_tag=None, bound_uuid=None):
    observed = observation(tray)
    old = previous.get('observed')
    if old:
        old = {**old, 'tag': tag(old.get('tag')), 'uuid': tag(old.get('uuid'))}
    # On upgrade the assigned RFID record is evidence of the previous identity.
    prior = old or dict(tag=tag(bound_tag), uuid=tag(bound_uuid))
    old_identity = prior.get('uuid') or prior.get('tag')
    new_identity = observed['uuid'] or observed['tag']
    same_rfid = same_rfid_roll(prior, observed)
    strong = bool((old_identity or new_identity) and not same_rfid)
    if old and not old_identity and not new_identity:
        strong = bool((tray.get('_removed') and observed['exists'] is True) or (old.get('exists') is False and observed['exists'] is True)
                      or (observed['exists'] is not False and old.get('type') != observed['type'] and old.get('color') != observed['color']))
    # Empty trays depart immediately, including tag-less spools.
    if observed['exists'] is False or not observed['type']:
        strong = True
    changed = old != observed
    pending = previous.get('pending', False)
    if strong or same_rfid or new_identity:
        pending = False
    elif observed['exists'] is not False and old and changed and any(old.get(k) != observed[k] for k in ('type', 'sub_brand', 'preset', 'color')):
        pending = True
    state = dict(id=uuid.uuid4().hex if changed or strong else previous['id'], observed=observed, pending=pending)
    # external_feed is the operator's link-time anchor; inventory_moves decides whether it stays.
    for key in ('rack_filament', 'rack_filament_sources', 'external_feed'):
        if key in previous:
            state[key] = previous[key]
    if pending:
        state['hold_id'] = previous.get('hold_id', previous.get('id')) if previous.get('pending') else state['id']
    if not changed and previous.get('confirmation_id'):
        state['confirmation_id'] = previous['confirmation_id']
    remain = tray.get('remain')
    state['remaining'] = remain if new_identity and not pending and type(remain) in (int, float) and 0 <= remain <= 100 and observed['exists'] is not False else None
    reading = previous.get('printer_reading')
    captured = reading.get('identity', prior) if isinstance(reading, dict) else prior
    same_reading = not strong and (same_rfid or not changed) and not contradicts_rfid(captured, tray)
    update_tray_reading(state, previous, tray, same_reading)
    # Preserve reported preset temperatures without changing spool identity.
    prior_preset = previous.get('reported_preset', {})
    same_preset = all(tray.get(key) == prior_preset.get(key) for key in ('tray_info_idx', 'tray_type'))
    state['reported_preset'] = {key: tray.get(key, prior_preset.get(key) if same_preset else None) for key in
        ('tray_info_idx', 'tray_type', 'nozzle_temp_min', 'nozzle_temp_max')}
    return state, strong


def departure(previous, tray, bound_tag=None, bound_uuid=None):
    """Decide identity only; inventory_moves owns all departure side effects."""
    state, unbind = advance(previous, tray, bound_tag, bound_uuid)
    reason = None
    if unbind:
        if tray.get('_exists') is False or not tray.get('tray_type'):
            reason = 'empty'
        elif any((tag(bound_tag), tag(bound_uuid), state['observed']['tag'],
                  state['observed']['uuid'], previous.get('observed', {}).get('tag'),
                  previous.get('observed', {}).get('uuid'))):
            reason = 'rfid_changed'
        else:
            reason = 'tray_changed'
    return state, reason


def observe(run, slot_id, state, spool_id=None):
    """Persist the pre-departure decision after RFID destinations are applied."""
    anchor = state.get('external_feed')
    if not isinstance(anchor, dict) or spool_id is None or anchor.get('spool_id') != spool_id:
        state.pop('external_feed', None)  # Only the link it was written for keeps it.
    if 'printer_reading' in state:
        identified = state['observed']['tag'] or state['observed']['uuid']
        state['printer_reading'].setdefault('spool_id', spool_id if identified else None)
    run('UPDATE filament_slots SET tray_observation=:state WHERE id=:id', dict(state=json.dumps(state), id=slot_id))
    return state


def preset_label(state):
    observed = state.get('observed', {})
    name = observed.get('sub_brand') or observed.get('type')
    if not name:
        return None
    name = name.removeprefix('Bambu Lab ').removeprefix('Bambu ')
    return 'preset: Bambu ' + name


def bound_reading(observation, spool, printer_id, slot_number):
    """Both association directions and the captured spool must still agree."""
    state = display_tray_state(observation)
    reading = state.get('printer_reading')
    if (not isinstance(reading, dict) or not spool or state.get('pending') or
            reading.get('spool_id') != spool.id or
            (spool.location_printer_id, spool.location_slot) != (printer_id, slot_number)):
        return {}
    observed = state.get('observed')
    if not isinstance(observed, dict) or observed.get('exists') is False:
        return {}
    spool_ids = {'tray_uuid': spool.tray_uuid, 'tag_uid': spool.rfid_tag}
    captured = reading.get('identity') or observed
    if not all(matches_spool(identity, spool_ids) for identity in (captured, observed)):
        return {}
    grams, nominal = tray_grams({'remain_g': reading.get('grams'), 'tray_weight': reading.get('nominal_g')})
    if grams is None or not isinstance(reading.get('observed_at'), str):
        return {}
    try:
        if datetime.fromisoformat(reading['observed_at']).tzinfo is None:
            return {}
    except ValueError:
        return {}
    capacity = nominal if nominal is not None else spool.initial_weight_g
    difference = abs(grams - spool.remaining_weight_g) if spool.remaining_weight_g is not None else None
    disagrees = capacity is not None and difference is not None and difference > max(25, capacity * 0.05)
    return {'printer_reading': dict(grams=grams, nominal_g=nominal, disagrees=disagrees,
                                    observed_at=reading['observed_at'], printer_id=printer_id)}
