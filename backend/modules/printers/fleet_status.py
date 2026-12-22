"""Build fleet status from monitor-owned records."""
from datetime import datetime, timezone

from core.controlled_parts import any_controlled_data
from core.controlled_redaction import printer_status
from core.printer_display_facts import read_facts
from core.printer_live_values import enrich_live_values
from core.printer_presence import is_online
from core.printer_utils import is_idle_state
from modules.printers.integration_floor import iso, ordered_filament_slots, running_prints, to_utc
from modules.printers.layer_support import LAYER_SUPPORT
from modules.printers.support_levels import normalize
from modules.printers.printer_models import printer_rack
from modules.printers.schemas import FilamentSlotResponse


def printer_list_rows(query, tag):
    """Keep monitor evidence and state in one snapshot, including under READ COMMITTED."""
    from sqlalchemy import String, Text, and_, cast, func, or_
    from sqlalchemy.orm import defer
    from sqlalchemy.orm.attributes import set_committed_value
    from core.attended_hours import attendance_setting_keys
    from core.models import SystemConfig
    from core.printer_display_facts import ATTENTION_PREFIX, cache_key, plate_clear_key
    from core.printer_live_values import cache_key as live_key
    from core.printer_maintenance import maintenance_key
    from modules.jobs.services import JOB_ORDER_KEY, real_print_times
    from modules.printers.models import Printer
    from modules.printers.moonraker_controls import _key as control_key
    from modules.printers.support_levels import CONFIG_KEY

    # Join each setting once. Attach installation-wide keys to just one visible
    # row, before applying the same Python tag membership test as the list.
    first_id = query.with_entities(func.min(Printer.id)).correlate(None).scalar_subquery()
    suffix = cast(Printer.id, String)
    keys = [key('') + suffix for key in (live_key, cache_key, maintenance_key, plate_clear_key, control_key)]
    keys.append(ATTENTION_PREFIX + suffix)
    fixed = (CONFIG_KEY, JOB_ORDER_KEY, real_print_times.KEY, *attendance_setting_keys())
    match = or_(SystemConfig.key.in_(keys), and_(Printer.id == first_id, SystemConfig.key.in_(fixed)))
    rows = (query.options(defer(Printer._attention_evidence))
            .outerjoin(SystemConfig, match).add_columns(SystemConfig.key, cast(SystemConfig.value, Text))
            .order_by(Printer.display_order, Printer.id))
    printers, settings = {}, {}
    for printer, key, value in rows:
        if key is not None:
            settings[key] = value
        if not tag or (printer.tags and tag in printer.tags):
            printers[printer.id] = printer
    for printer in printers.values():
        set_committed_value(printer, '_attention_evidence', settings.get(f'{ATTENTION_PREFIX}{printer.id}'))
    return list(printers.values()), settings


def _protocol(printer):
    return normalize('bambu' if printer.api_type is None else printer.api_type)


def _online_values(printer, job):
    values = dict(gcode_state=printer.gcode_state, bed_temp=printer.bed_temp, bed_target=printer.bed_target_temp,
                  nozzle_temp=printer.nozzle_temp, nozzle_target=printer.nozzle_target_temp)
    if _protocol(printer) == 'anycubic_lan':
        return dict(values, fan_speed=printer.fan_speed)

    # An explicit null in a monitor snapshot clears that measurement.
    # Measurements from before this print started belong to its predecessor.
    snapshot_at = to_utc(printer.telemetry_at)
    started_at = to_utc(job.get('started_at'))
    if snapshot_at and (not job or (started_at and snapshot_at >= started_at)):
        values.update(progress=printer.mc_percent, layer=printer.layer_num,
                      total_layers=printer.total_layer_num, time_remaining=printer.mc_remaining_time)
    else:
        # Some monitors write placeholder layer counts into print history.
        has_layers = LAYER_SUPPORT.get(_protocol(printer)) != 'no'
        values.update(progress=job.get('progress_percent'), time_remaining=job.get('remaining_minutes'),
                      layer=job.get('current_layer') if has_layers else None,
                      total_layers=job.get('total_layers') if has_layers else None)
    return dict(values, job_name=job.get('job_name'), wifi_signal=None)


def stored_fleet_status(db, printers, actor):
    now = datetime.now(timezone.utc)
    online = [p for p in printers if is_online(p.gcode_state, p.last_seen, now)]
    tracked = [p for p in online if _protocol(p) != 'anycubic_lan']
    enrich_live_values(db, tracked, actor)
    jobs = running_prints(db, [p.id for p in tracked if not is_idle_state(p.gcode_state)])
    readings = {p.id: _online_values(p, jobs.get(p.id, {})) for p in online}

    racks = [p for p in tracked if _protocol(p) == 'bambu' and printer_rack(p)]
    facts = read_facts(db, racks, protocol='bambu')
    for p in racks:
        readings[p.id]['filament_slots'] = []
        readings[p.id]['feeding_slot'] = facts.get(p.id, {}).get('feeding_slot')

    for slot in ordered_filament_slots(db, [p.id for p in racks]):
        readings[slot.printer_id]['filament_slots'].append(FilamentSlotResponse.model_validate(slot).model_dump(mode='json'))

    controlled = bool(printers) and any_controlled_data(db)
    from core import license_lock
    policy = license_lock.snapshot(db)
    # A print can finish before the monitor's next policy refresh. Reconcile
    # once for the fleet if a cached attempt no longer matches the stored job.
    if policy.exempt_attempts and any(
        (record := license_lock.exempt_attempt(policy, p.id)) and record.get('kind') == 'observed'
        and record.get('print_job_id') != jobs.get(p.id, {}).get('id') for p in printers
    ):
        policy = license_lock.snapshot(db, fresh=True)
    rows = []
    for printer in printers:
        row = dict(printer_id=printer.id, printer_name=printer.name, last_seen=iso(printer.last_seen))
        row.update(readings.get(printer.id, {'error': 'This printer is not connected to ODIN.'}))
        if policy.enforcing:
            row['license_state'] = ('active' if printer.id in policy.printers else
                                    'finishing' if license_lock.printer_allowed(policy, printer.id, 'M') else 'locked')
        rows.append(printer_status(db, printer.id, actor, row) if controlled else row)
    return rows
