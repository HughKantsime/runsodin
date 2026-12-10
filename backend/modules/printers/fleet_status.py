"""Build fleet status from monitor-owned records."""
from datetime import datetime, timezone

from core.controlled_redaction import printer_status
from core.printer_display_facts import read_facts
from core.printer_live_values import enrich_live_values
from core.printer_presence import is_online
from core.printer_utils import is_idle_state
from modules.printers.integration_floor import iso, running_prints
from modules.printers.layer_support import LAYER_SUPPORT
from modules.printers.support_levels import normalize
from modules.printers.printer_models import rack_model_identity
from modules.printers.schemas import FilamentSlotResponse


def _online_values(printer, job):
    values = dict(gcode_state=printer.gcode_state, bed_temp=printer.bed_temp, bed_target=printer.bed_target_temp,
                  nozzle_temp=printer.nozzle_temp, nozzle_target=printer.nozzle_target_temp)
    if printer.api_type == 'anycubic_lan':
        return dict(values, fan_speed=printer.fan_speed)

    # An explicit null in a monitor snapshot clears that measurement.
    # Without a snapshot, the running print can still supply progress.
    if printer.telemetry_at:
        values.update(progress=printer.mc_percent, layer=printer.layer_num,
                      total_layers=printer.total_layer_num, time_remaining=printer.mc_remaining_time)
    else:
        # Some monitors write placeholder layer counts into print history.
        has_layers = LAYER_SUPPORT.get(normalize(printer.api_type)) != 'no'
        values.update(progress=job.get('progress_percent'), time_remaining=job.get('remaining_minutes'),
                      layer=job.get('current_layer') if has_layers else None,
                      total_layers=job.get('total_layers') if has_layers else None)
    return dict(values, job_name=job.get('job_name'), wifi_signal=None)


def stored_fleet_status(db, printers, actor):
    now = datetime.now(timezone.utc)
    online = [p for p in printers if is_online(p.gcode_state, p.last_seen, now)]
    tracked = [p for p in online if p.api_type != 'anycubic_lan']
    enrich_live_values(db, tracked, actor)
    jobs = running_prints(db, [p.id for p in tracked if not is_idle_state(p.gcode_state)])
    readings = {p.id: _online_values(p, jobs.get(p.id, {})) for p in online}

    racks = [p for p in tracked if p.api_type == 'bambu' and rack_model_identity(p.model, p.machine_type)]
    facts = read_facts(db, racks)
    for p in racks:
        readings[p.id]['filament_slots'] = [FilamentSlotResponse.model_validate(slot).model_dump(mode='json')
                                            for slot in p.filament_slots]
        readings[p.id]['feeding_slot'] = facts.get(p.id, {}).get('feeding_slot')

    rows = []
    for printer in printers:
        row = dict(printer_id=printer.id, printer_name=printer.name, last_seen=iso(printer.last_seen))
        row.update(readings.get(printer.id, {'error': 'This printer is not connected to ODIN.'}))
        rows.append(printer_status(db, printer.id, actor, row))
    return rows
