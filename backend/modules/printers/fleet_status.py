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


def printer_list_settings(db, printers):
    """Read only the settings for the filtered fleet and its job selection."""
    from core.attended_hours import attendance_setting_keys
    from core.printer_display_facts import cache_key, plate_clear_key
    from core.printer_live_values import cache_key as live_key
    from core.printer_maintenance import maintenance_key
    from core.request_settings import read_settings
    from core.scheduler_settings import AUTO_DISPATCH_KEY, SKIP_OFFLINE_KEY
    from modules.jobs.services import JOB_ORDER_KEY, real_print_times
    from modules.printers.moonraker_controls import control_keys
    from modules.printers.support_levels import CONFIG_KEY

    if not printers:
        return {}
    keys = [AUTO_DISPATCH_KEY, CONFIG_KEY, SKIP_OFFLINE_KEY, JOB_ORDER_KEY, real_print_times.KEY, *attendance_setting_keys()]
    for p in printers:
        keys.extend((live_key(p.id), cache_key(p.id), maintenance_key(p.id), plate_clear_key(p.id)))
    keys.extend(control_keys(printers))
    return read_settings(db, keys)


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

    moonraker = [p for p in tracked if p.api_type == 'moonraker']
    facts = read_facts(db, moonraker)
    for p in moonraker:
        readings[p.id]['feeding_slot'] = facts.get(p.id, {}).get('feeding_slot')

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
