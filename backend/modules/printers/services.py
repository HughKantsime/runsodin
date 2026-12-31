"""Sanctioned cross-module printer services without credential exposure."""

from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.orm import Session

from modules.printers.telemetry.bambu.ams_evidence_transactions import AMSMaterialUnavailable
from modules.printers.kobra_s1 import is_ace_slot  # Public printer service used by core AMS mapping.
from modules.printers.firmware import recent_firmware_changes
from modules.printers.moonraker_webcam import moonraker_for_printer
from modules.printers.bambu_slots import stored_unreported_slots, unreported_slots
from modules.printers.printer_models import (
    BAMBU_AMS_MEASURING_IDS, bambu_slot_counts, identified_h3c, is_h3c_printer, is_rack_printer,
    rack_layout, rack_model_identity, rack_printer_refusal,
)
from modules.printers.rack_filament import external_filament, external_readings, with_external_readings
from modules.printers.h3c_mapping import rack_preview, material_refusal as rack_material_refusal
from modules.printers.nozzle_capability import known_nozzle_misfit, rack_tool_refusal
from modules.printers.education_compatibility import evaluate_education_compatibility
from modules.printers.support_levels import (
    CC2_DISPATCH_REFUSAL, enrich_response_opt_ins,
    dispatch_refusal, matches_protocol_target, normalize as normalize_api_type, printer_type_for_write,
)
from modules.printers.dispatch_readiness import display_state
from modules.printers.dispatch_loading import next_on_printers
from modules.printers.idle_start import defer_bookings
from modules.printers.dispatch_support import (
    automatic_dispatch_unsupported_reason,
    dispatch_unsupported_reason,
    dispatch_type_refusal,
    is_kobra_s1,
    KOBRA_DISPATCH_DETAIL,
)


def stored_or_file_materials(filaments_json, stored_path):
    from modules.printers.kobra_s1 import stored_or_file_materials as materials
    return materials(filaments_json, stored_path)


def s1_start_problem(db, job):
    """Why this S1 job can't start as it stands, in words for the queue, or None."""
    from core.print_file_binding import job_file_id
    from modules.printers.kobra_s1 import S1Refusal, mapping_vector, read_filaments
    from modules.printers.slot_feed_policy import flagged_mapping_reason
    file_id = job_file_id(db, job.model_id, job.print_file_id)
    stored_path = db.execute(text('SELECT stored_path FROM print_files WHERE id=:id'), {'id': file_id}).scalar() if file_id else None
    if not stored_path:
        return 'The job has no stored print file.'
    try:
        mapping = mapping_vector(job.ams_mapping, read_filaments(stored_path))
    except S1Refusal as refusal:
        return refusal.detail
    except OSError:
        return 'Payload cannot be read'
    flagged = flagged_mapping_reason(db, job.printer_id, mapping)
    return flagged.split(': ', 1)[-1] if flagged else None


def s1_start_facts(db, token, *, job_id=None):
    """Publish evidence recorded for one Kobra S1 attempt, or None."""
    from modules.printers.start_next import load
    from core.controlled_parts import policies
    if job_id is None or policies(db, 'job', job_id):
        return None
    return load(db, 's1_start:' + token)


def evaluate_submission_compatibility(
    db: Session, *, org_id: int, print_file_id: int, printer_id: int
) -> dict | None:
    """Evaluate stored file evidence against current non-secret printer facts."""
    row = db.execute(
        text(
            "SELECT pf.compatibility_facts_json,p.api_type,p.bed_x_mm,p.bed_y_mm,"
            "p.nozzle_diameter,p.machine_type,p.model,p.name,p.is_active,p.shared "
            "FROM print_files pf JOIN printers p ON p.id=:printer_id "
            "WHERE pf.id=:file_id AND pf.org_id=:org_id AND p.org_id=:org_id"
        ),
        {"printer_id": printer_id, "file_id": print_file_id, "org_id": org_id},
    ).fetchone()
    if not row or not bool(row.is_active) or bool(row.shared):
        return None
    slots = db.execute(
        text(
            "SELECT filament_type FROM filament_slots WHERE printer_id=:printer_id "
            "AND filament_type IS NOT NULL AND filament_type NOT IN ('empty','Unknown','OTHER')"
        ),
        {"printer_id": printer_id},
    ).fetchall()
    try:
        file_facts = json.loads(row.compatibility_facts_json or "")
    except (TypeError, ValueError, json.JSONDecodeError):
        file_facts = {}
    printer_facts = {
        "api_type": row.api_type,
        "bed_x_mm": row.bed_x_mm,
        "bed_y_mm": row.bed_y_mm,
        "nozzle_diameter": row.nozzle_diameter,
        "machine_type": row.machine_type,
        "model": row.model,
        "name": row.name,
        "active_materials": [slot.filament_type for slot in slots],
    }
    return evaluate_education_compatibility(file_facts, printer_facts)


class _OwnedAMSRead:
    """Opaque service-owned operation; never serialize transport credentials."""
    def __init__(self,started,runtime,configuration):
        self._started=started
        self._runtime=runtime
        self._configuration=configuration
    def __repr__(self):return '_OwnedAMSRead(<private operation>)'


def begin_ams_read(db,*,printer_id,expected_org_id):
    from core.runtime_identity import read_runtime_identity
    from modules.printers.telemetry.bambu.ams_configuration import load_ams_configuration
    from modules.printers.telemetry.bambu.ams_evidence_transactions import _begin_read
    if type(expected_org_id) is not int or expected_org_id<=0:raise ValueError('AMS owner unavailable')
    runtime=read_runtime_identity()
    started=_begin_read(db,printer_id=printer_id,runtime=runtime)
    configuration=load_ams_configuration(db,printer_id)
    if (configuration.owner_org_id!=expected_org_id
            or configuration.owner_org_id!=started.owner_org_id
            or configuration.configuration_key!=started.configuration_key):
        raise ValueError('AMS owner unavailable')
    return _OwnedAMSRead(started,runtime,configuration)


def acquire_ams_report(operation,*,selected_slots):
    from modules.printers.telemetry.bambu.trusted_ams_acquisition import read_current_selected_ams
    if type(operation) is not _OwnedAMSRead:raise ValueError('AMS operation unavailable')
    configuration=operation._configuration
    return read_current_selected_ams(configuration.transport,configuration_key=configuration.configuration_key,
        owner_org_id=configuration.owner_org_id,selected_slots=selected_slots,timeout=10.0,
        operation_id=operation._started.generation_id,education=True)


def persist_ams_report(db,*,operation,result,selected_slots):
    from modules.printers.telemetry.bambu.ams_evidence_transactions import _freeze_read_result,_persist_report
    if type(operation) is not _OwnedAMSRead:raise ValueError('AMS operation unavailable')
    pending=_freeze_read_result(db,started=operation._started,result=result,runtime=operation._runtime,
                                selected_slots=selected_slots)
    sequence=_persist_report(db,pending=pending,runtime=operation._runtime)
    return {'generation_id':operation._started.generation_id,'packet_sequence':sequence,
        'received_at':pending.received_at.isoformat(),
        'trays':[{'slot_number':fact.slot_number,'material':fact.material,
                  'material_state':fact.material_state,'mechanically_ready':None} for fact in pending.facts]}


def retire_ams_read(db,*,operation):
    from modules.printers.telemetry.bambu.ams_evidence_transactions import _fail_owned_read
    if type(operation) is not _OwnedAMSRead:raise ValueError('AMS operation unavailable')
    return _fail_owned_read(db,started=operation._started,runtime=operation._runtime)


def inspect_ams_payload(path,*,expected_sha256,expected_bytes,plate_index,multi_source=False,already_staged=False,
                        include_extruder=False):
    """Verify an owned immutable snapshot outside approval authority locks.

    Caller first authorizes the exact committed file graph; this service does
    not authorize a pathname. No bytes or filesystem paths are returned.
    When ``already_staged=True`` the caller already owns a private staged copy
    (from ``stage_payload``); verify its hash and size in place instead of
    copying the file a second time.
    Dispatch requests the single source's extruder. Education approval uses
    the original, exact payload evidence fields.
    """
    import hmac
    import os
    from core.ams_source_inspection import inspect_single_source_ams, inspect_ams_sources
    from core.print_file_limits import MAX_COMPRESSED_BYTES
    from core.print_payload_snapshot import PayloadChanged,_copy_hash,open_regular_payload,_signature,validate_payload_identity
    from modules.printers.dispatch_payload_snapshot import stage_payload
    if type(expected_bytes) is not int or expected_bytes <= 0:
        raise ValueError('AMS payload size unavailable')
    if expected_bytes > MAX_COMPRESSED_BYTES:
        raise ValueError(f'AMS payload is too large ({expected_bytes} bytes; limit {MAX_COMPRESSED_BYTES} bytes)')
    if already_staged:
        validate_payload_identity(path, expected_sha256)
        with open_regular_payload(path) as (source, info):
            if info.st_size != expected_bytes:
                raise ValueError('AMS payload changed')
            digest = _copy_hash(source, info)
            if not hmac.compare_digest(digest, expected_sha256):
                raise PayloadChanged('Print payload changed before inspection; no command was sent')
            source.seek(0)
            verified=(inspect_ams_sources(source,plate_index) if multi_source
                      else inspect_single_source_ams(source,plate_index))
            if _signature(os.fstat(source.fileno())) != _signature(info):
                raise PayloadChanged('Print payload changed during inspection; no command was sent')
    else:
        with stage_payload(path,expected_sha256) as snapshot:
            with open(snapshot.path,'rb') as source:
                if os.fstat(source.fileno()).st_size != expected_bytes:
                    raise ValueError('AMS payload changed')
                # stage_payload already verified the hash while copying bounded chunks.
                verified=(inspect_ams_sources(source,plate_index) if multi_source
                          else inspect_single_source_ams(source,plate_index))
    if multi_source:
        from dataclasses import asdict
        facts = {'payload_sha256':expected_sha256,'storage_bytes':expected_bytes,'plate_index':verified.plate_index,
                 'sources':tuple(asdict(source) for source in verified.sources)}
        if len(verified.sources) == 1:
            facts.update(source_index=verified.sources[0].source_index, material=verified.sources[0].material)
        return facts
    return {'payload_sha256':expected_sha256,'storage_bytes':expected_bytes,'plate_index':verified.plate_index,
            'source_index':verified.source_index,'material':verified.material,
            **({'extruder': verified.extruder} if include_extruder else {})}


def validate_current_ams_selection(db,*,printer_id,expected_org_id,generation_id,mapping,verified_payload):
    """Approval-only evidence consumption; never command admission or IO."""
    from core.print_file_limits import SINGLE_SOURCE_APPROVAL_BYTES
    import re
    from core.runtime_identity import read_runtime_identity,revalidate_runtime_identity
    from core.material_identity import canonical_reported_material
    from core.ams_evidence_schema import generations,packets,trays
    from modules.printers.telemetry.bambu.ams_configuration import load_ams_configuration
    from modules.printers.telemetry.bambu.ams_evidence_transactions import _lock_printer,_current,_instant
    from modules.printers.telemetry.bambu.ams_database_clock import sample_database_clock
    try:
        if (type(expected_org_id) is not int or expected_org_id<=0
                or type(generation_id) is not str or not re.fullmatch('[0-9a-f]{32}',generation_id)):raise ValueError()
        if (type(verified_payload) is not dict or set(verified_payload)!={'payload_sha256','storage_bytes','plate_index','source_index','material'}
                or type(verified_payload['payload_sha256']) is not str or not re.fullmatch('[0-9a-f]{64}',verified_payload['payload_sha256'])
                or type(verified_payload['storage_bytes']) is not int or not 0<verified_payload['storage_bytes']<=SINGLE_SOURCE_APPROVAL_BYTES
                or type(verified_payload['material']) is not str or canonical_reported_material(verified_payload['material'])!=verified_payload['material']):raise ValueError()
        if (type(mapping) is not list or len(mapping)!=1 or type(mapping[0]) is not dict
                or set(mapping[0])!={'source_slot','target_slot'}
                or type(mapping[0]['source_slot']) is not int or mapping[0]['source_slot']!=0
                or type(mapping[0]['target_slot']) is not int or not 1<=mapping[0]['target_slot']<=16
                or type(verified_payload.get('source_index')) is not int or verified_payload.get('source_index')!=0
                or type(verified_payload.get('plate_index')) is not int or verified_payload.get('plate_index')!=0):raise ValueError()
        runtime=read_runtime_identity()
        _lock_printer(db,printer_id)
        configured=load_ams_configuration(db,printer_id)
        pointer=_current(db,printer_id)
        if (configured.owner_org_id!=expected_org_id or pointer is None
                or pointer['generation_id']!=generation_id or pointer['runtime_incarnation']!=runtime.incarnation):raise ValueError()
        generation=db.execute(generations.select().where(generations.c.generation_id==generation_id).with_for_update(nowait=True)).mappings().one()
        if (generation['state']!='ready' or generation['printer_id']!=printer_id
                or generation['owner_org_id']!=expected_org_id or generation['runtime_incarnation']!=runtime.incarnation
                or generation['configuration_key']!=configured.configuration_key):raise ValueError()
        packet=db.execute(packets.select().where(packets.c.generation_id==generation_id)
            .order_by(packets.c.packet_sequence.desc()).limit(1)).mappings().one()
        now=sample_database_clock(db).database_now
        received=_instant(packet['received_at'])
        if (packet['receipt_provenance']!='db-clock-estimate-v1'
                or received<_instant(generation['started_at']) or received>_instant(generation['completed_at'])
                or not 0<=(now-received).total_seconds()<120):raise ValueError()
        target=mapping[0]['target_slot']
        fact=db.execute(trays.select().where(trays.c.packet_sequence==packet['packet_sequence'],
                                             trays.c.slot_number==target)).mappings().one()
        if (fact['material_state']!='reported' or fact['material']!=verified_payload.get('material')
                or fact['mechanically_ready'] is not None or fact['slot_number']!=fact['unit_id']*4+fact['tray_id']+1):raise ValueError()
        revalidate_runtime_identity(runtime)
        return [target-1]
    except Exception:
        raise ValueError('AMS selection is unavailable or changed; refresh required') from None


def resume_moonraker_detection(db, printer, print_job_id, actor, detection_id):
    from modules.printers.moonraker_controls import send_control
    return send_control(db, printer, "resume", actor, expected_print_job_id=print_job_id,
                        detection_id=detection_id, via="vision_dismissal")


def request_observed_task_resume(printer, print_job_id: int) -> str:
    """Caller must hold the detection/printer/observation authority fence.

    Bambu adds monitor-side current observation and paused telemetry admission.
    Acceptance never proves the printer has actually resumed.
    """
    from core import license_lock
    if license_lock.enabled():
        license_lock.require_send(printer.id, 'C')
    if rack_printer_refusal(printer):
        return 'refused'
    if (printer.api_type or '').lower() == 'bambu':
        from modules.printers.monitor_commands import request_command
        return request_command(printer.id, 'resume', print_job_id=print_job_id)
    if printer.api_type not in ('prusalink', 'octoprint', 'elegoo'):
        return 'refused'  # Never inherit the legacy helper's default Bambu fallback.
    from modules.printers.route_utils import _send_printer_command
    return 'accepted' if _send_printer_command(printer, 'resume_print') else 'unknown'


def configured_identity(printer_id, connection):
    from modules.printers.dispatch import _get_printer_info
    from core.auth import SECRET_KEY
    from core.dispatch_identity import build_identity
    return build_identity(_get_printer_info(printer_id,connection=connection),SECRET_KEY.encode())


def recovery_configuration(connection, evidence):
    from core.auth import SECRET_KEY
    from core.dispatch_recovery_identity import compare
    from modules.printers.dispatch import _get_printer_info
    claim = evidence['claim']
    creds = _get_printer_info(claim['printer_id'], connection=connection)
    return compare(connection, claim, evidence['receipts'], creds, SECRET_KEY.encode())


def configured_recipe_key(printer_id, connection):
    """Read-only stable recipe identity; does not lock or backfill receipts."""
    from modules.printers.dispatch import _get_printer_info
    from core.auth import SECRET_KEY
    from core.dispatch_identity import stable_configuration_key
    return stable_configuration_key(_get_printer_info(printer_id, connection=connection), SECRET_KEY.encode())


def bambu_tray_counts(report, model=None):
    from modules.printers.telemetry.bambu.ams_identity import ams_connection_counts, ams_trays_by_slot
    root = report.get('ams')
    units = root.get('ams') if isinstance(root, dict) else None
    layout = rack_layout(model)
    return ams_connection_counts(units, (n for n, _ in ams_trays_by_slot(units, layout=layout)), layout=layout)


def validate_bambu_slot_count(count, model=None, machine_type=None):
    counts = bambu_slot_counts(model, machine_type)
    if type(count) is not int or count not in counts:
        from fastapi import HTTPException
        if counts == (7,):
            raise HTTPException(422, 'The P3C has seven rack positions.')
        if counts == (9,):
            raise HTTPException(422, 'The H3C has nine rack positions.')
        raise HTTPException(400, 'Choose 1 for an external spool or 4 slots per AMS, up to 16. '
                                 'The printer reports AMS HT trays separately.')


def prepare_printer_create(values):
    if not isinstance(values, dict) or not isinstance(values.get('api_type'), str):
        return values
    values = {**values, 'api_type': printer_type_for_write(values['api_type'])}
    if values['api_type'] == 'bambu':
        from modules.printers.printer_models import is_p3c
        if is_p3c(values):
            values['model'] = 'P3C'
        layout = rack_layout(values.get('model'), values.get('machine_type'))
        if layout:
            values.setdefault('slot_count', len(layout.positions))
        validate_bambu_slot_count(values.get('slot_count', 4), values.get('model'), values.get('machine_type'))
    return values


def prepare_rack_slot_count(printer, update_data):
    fields = ('api_type', 'model', 'machine_type', 'slot_count')
    result = {key: update_data.get(key, getattr(printer, key)) for key in fields}
    rack = is_rack_printer(result)
    model_changed = any((result[k] or '') != (getattr(printer, k) or '') for k in ('model', 'machine_type'))
    if result['api_type'] == 'bambu' and (model_changed or result['api_type'] != printer.api_type
                                         or result['slot_count'] != printer.slot_count):
        validate_bambu_slot_count(result['slot_count'], result['model'], result['machine_type'])
    return rack


RETIRED_PRINTER_ID_KEY = 'printers.retired_id_high_water'


def create_printer_record(db, **fields):
    """Capacity check and insertion in the caller's transaction, for API/setup."""
    from core.license_capacity import lock_capacity
    from license_manager import check_printer_limit
    from modules.printers.models import Printer
    lock_capacity(db, "printers")
    check_printer_limit(db.query(Printer).count())
    fields = prepare_printer_create(fields)
    if fields.get("api_type") == "raise3d" and (not fields.get("api_host") or not fields.get("api_key")):
        from fastapi import HTTPException
        raise HTTPException(400, "Enter the Raise3D printer address and access password.")
    if fields.get('api_type') == 'bambu':
        from modules.printers.printer_models import BAMBU_BEDS, bambu_model_name
        dims = BAMBU_BEDS.get(bambu_model_name(fields.get('model')))
        if dims and fields.get('bed_x_mm') is None and fields.get('bed_y_mm') is None:
            fields['bed_x_mm'], fields['bed_y_mm'] = dims
    if db.get_bind().dialect.name == 'sqlite':
        # lock_capacity already holds the writer lock until the caller commits.
        fields['id'] = db.scalar(text(
            "SELECT 1 + MAX(COALESCE((SELECT MAX(id) FROM printers), 0), "
            "COALESCE((SELECT MAX(printer_id) FROM print_jobs), 0), "
            "COALESCE((SELECT CAST(value AS INTEGER) FROM system_config WHERE key=:key), 0))"),
            {'key': RETIRED_PRINTER_ID_KEY})
    printer = Printer(**fields)
    db.add(printer)
    db.flush()
    return printer


def printer_write_targets(printers, requested_count, current_user):
    """Reject missing or foreign targets. Report visible printers the caller cannot change."""
    from fastapi import HTTPException
    from core.rbac import check_org_access, check_org_write, unscoped_write_detail

    if len(printers) != requested_count:
        raise HTTPException(404, "Printer not found")
    writable = []
    skipped = []
    for printer in printers:
        if check_org_write(current_user, printer.org_id):
            writable.append(printer)
        elif check_org_access(current_user, printer.org_id):
            skipped.append({"printer_id": printer.id, "detail": unscoped_write_detail("printer")})
        else:
            raise HTTPException(404, "Printer not found")
    return writable, skipped


def apply_printer_updates(printer, update_data):
    """Apply prepared values and return the names of fields changed for the audit."""
    from core import crypto
    changed_fields = []
    for field, value in update_data.items():
        old_value = getattr(printer, field)
        if field in ('api_key', 'camera_url') and old_value != value:
            # Re-encrypting an unchanged credential produces different ciphertext.
            changed = crypto.decrypt(old_value) != crypto.decrypt(value)
        else:
            changed = old_value != value
        if changed:
            changed_fields.append(field)
        setattr(printer, field, value)
    if 'model' in changed_fields and rack_model_identity(printer.model, printer.machine_type) is False:
        rows = printer.installed_nozzles
        if isinstance(rows, list) and any(isinstance(row, dict) and row.get('side') == 'rack' for row in rows):
            printer.installed_nozzles = [row for row in rows if not isinstance(row, dict) or row.get('side') != 'rack']
    return changed_fields


def experimental_refusal(db, printer_id, api_type):
    """Service-layer entry for other modules (the scheduler): see support_levels.experimental_refusal."""
    from modules.printers.support_levels import experimental_refusal as _refusal
    return _refusal(db, printer_id, api_type)


def alert_printer_presence(db, ids, org, scoped):
    from modules.printers.models import Printer
    query = db.query(Printer.id, Printer.gcode_state, Printer.last_seen).filter(
        Printer.is_active.is_(True), Printer.id.in_(ids))
    if scoped:
        query = query.filter(Printer.shared.is_(True) | Printer.org_id.is_(None) | (Printer.org_id == org))
    return query.all()


def printer_wait_states(db, printers, now, actor, *, printing_only=False):
    """Why work assigned to these printers is not starting, in one read however many printers.

    {printer id: ('offline' | 'busy', the running print's estimated end or None)}; an idle
    printer is absent. Online and printing follow the Home Assistant status rules.
    Estimates from a linked job are withheld unless the caller may see that job.
    """
    from modules.printers.routes_integrations import PAUSED_STATES, PRINTING_STATES, is_online
    states, printing = {}, []
    for printer in printers:
        state = (printer.gcode_state or "").strip().upper()
        if not is_online(printer.gcode_state, printer.last_seen, now):
            states[printer.id] = ("offline", None)
        elif state in PRINTING_STATES or state in PAUSED_STATES:
            states[printer.id] = ("busy", None)
            if state in PRINTING_STATES:  # a paused print's remaining time says nothing about its end
                printing.append(printer.id)
    for pid, end in running_print_ends(db, printing, now, actor, printing_only=printing_only).items():
        states[pid] = ("busy", end)
    return states


def running_print_ends(db, printer_ids, now, actor, *, printing_only=False):
    """Latest live ETA per printer, including prints started without a scheduled job."""
    from datetime import timedelta
    from sqlalchemy import bindparam
    from core.rbac import get_org_scope
    from modules.printers.integration_floor import visible_clauses
    if not printer_ids:
        return {}
    clauses, params = visible_clauses(actor, get_org_scope(actor), controlled=True)
    if printing_only:
        clauses.append("jobs.status='printing' AND jobs.printer_id=p.printer_id")
    # Keep the latest print even when hidden: an older visible print is not an ETA fallback.
    sql = ("SELECT p.printer_id, CASE WHEN p.scheduled_job_id IS NULL OR EXISTS "
           "(SELECT 1 FROM jobs WHERE jobs.id = p.scheduled_job_id AND " + " AND ".join(clauses) + ") THEN p.remaining_minutes END "
           "FROM print_jobs p WHERE p.status = 'running' AND p.printer_id IN :ids "
           "ORDER BY p.started_at DESC, p.id DESC")
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- source-owned visibility predicates; every value is bound
    rows = db.execute(text(sql).bindparams(bindparam("ids", expanding=True)), {**params, "ids": printer_ids}).all()
    ends, seen = {}, set()
    for printer_id, remaining in rows:
        if printer_id in seen:
            continue
        seen.add(printer_id)
        try:
            minutes = float(remaining)
        except (TypeError, ValueError):
            continue
        if 0 <= minutes <= 60 * 24 * 30:
            ends[printer_id] = now + timedelta(minutes=minutes)
    return ends


def missing_print_files(db, job_ids):
    """Check the dispatcher's selected file for already-visible jobs, once per path."""
    from sqlalchemy import bindparam
    from core.dispatch_payload_selection import SELECTED_PRINT_FILE_JOIN_SQL
    from core.print_payload_snapshot import PrintFileProblem, print_file_problem
    if not job_ids:
        return set()
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant selection fragment and bound job ids
    rows = db.execute(text(
        "SELECT j.id, pf.stored_path FROM jobs j JOIN models m ON m.id=j.model_id "
        "LEFT JOIN education_submissions s ON s.job_id=j.id "
        f"JOIN print_files pf ON {SELECTED_PRINT_FILE_JOIN_SQL} WHERE j.id IN :ids "
        "AND (m.org_id IS NULL OR m.org_id=j.charged_to_org_id) "
        "AND (pf.org_id IS NULL OR pf.org_id=j.charged_to_org_id)"
    ).bindparams(bindparam("ids", expanding=True)), {"ids": job_ids}).all()
    missing = {path for path in {row.stored_path for row in rows}
               if print_file_problem(path) is PrintFileProblem.MISSING}
    return {row.id for row in rows if row.stored_path in missing}


def latest_gate_refusals(db, job_ids, actor):
    """Latest refusal per job; detail requires access to the attempted printer (one read).

    Unlike the print-floor helper, retain the last attempt even after reassignment.
    A missing/deleted printer gives no authority to describe that attempt.
    """
    from sqlalchemy import bindparam
    from core.printer_display_facts import may_read
    from core.rbac import check_org_access
    from modules.printers.integration_floor import refusal_words
    if not job_ids:
        return {}
    rows = db.execute(text(
        "SELECT t.job_id, t.kind, t.code, p.id, p.org_id, p.shared FROM job_timeline_events t "
        "LEFT JOIN printers p ON p.id = t.printer_id "
        "WHERE t.job_id IN :ids AND t.kind IN ('gate_refused','dispatch_uploading','dispatch_starting','dispatch_dispatched','dispatch_failed') "
        "AND t.occurred_at = (SELECT MAX(u.occurred_at) FROM job_timeline_events u "
        "WHERE u.job_id = t.job_id AND u.kind IN ('gate_refused','dispatch_uploading','dispatch_starting','dispatch_dispatched','dispatch_failed')) "
        "ORDER BY t.id"
    ).bindparams(bindparam("ids", expanding=True)), {"ids": list(job_ids)})
    found = {}
    cleared, hidden = set(), set()
    # UUIDs only stabilize wording among tied refusals; they do not order attempts.
    # A tied dispatch clears the refusal, and every tied printer must be visible.
    for job_id, kind, code, printer_id, org_id, shared in rows:
        if kind == "gate_refused":
            visible = printer_id is not None and may_read(actor, "printers") and (check_org_access(actor, org_id) or shared)
            if not visible:
                hidden.add(job_id)
            found[job_id] = (str(code or "").upper(), refusal_words(code) if visible else None)
        else:
            cleared.add(job_id)
    return {job_id: (code, None if job_id in hidden else detail)
            for job_id, (code, detail) in found.items() if job_id not in cleared}


def paused_prints(db, now):
    from modules.printers.integration_floor import paused_prints as load
    return load(db, now)


def running_job_ends(db, printing_jobs, now=None) -> dict[int, object]:
    """Live estimated end times for already-visible PRINTING jobs using print_jobs.remaining_minutes.

    ``printing_jobs`` is an iterable of ``(job_id, printer_id)`` tuples.
    Returns ``{job_id: aware_utc_datetime}`` for jobs with a valid live remaining_minutes.
    """
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import bindparam

    job_ids = [jid for jid, _ in printing_jobs if jid is not None]
    if not job_ids:
        return {}
    ref = now or datetime.now(timezone.utc)
    ref = ref.replace(tzinfo=timezone.utc) if ref.tzinfo is None else ref.astimezone(timezone.utc)
    rows = db.execute(text(
        "SELECT scheduled_job_id, remaining_minutes FROM print_jobs "
        "WHERE status='running' AND remaining_minutes IS NOT NULL AND scheduled_job_id IN :ids "
        "ORDER BY started_at DESC, id DESC"
    ).bindparams(bindparam("ids", expanding=True)), {"ids": job_ids})
    result = {}
    for jid, remaining in rows:
        try:
            minutes = float(remaining)
        except (TypeError, ValueError):
            continue
        if jid not in result and 0 <= minutes <= 60 * 24 * 30:
            result[jid] = ref + timedelta(minutes=minutes)
    return result


def printer_bed_clear_minutes(db, printer_id):
    from modules.printers.models import Printer
    return db.query(Printer.bed_clear_minutes).filter_by(id=printer_id).scalar()


def plate_waiting_jobs(db, printers, actor, *, sending=None):
    from modules.printers.plate_clear import plate_clear_states
    opted_in = [p for p in printers if p.wait_for_plate_clear and p.is_active]
    states = plate_clear_states(db, opted_in, actor, sending=sending) if opted_in else {}
    return {state["releases_job"]["id"] for state in states.values() if state["releases_job"]}


def uncleared_printers(db, printers, *, print_plan=None):
    from modules.printers.plate_clear import plate_clear_states
    states = plate_clear_states(db, printers, {"role": "admin", "group_id": None}, include_candidate=False, print_plan=print_plan)
    return [pid for pid, state in states.items() if state["needed"]]

def automatic_moonraker_pause(engine, printer_id, live_check, detection_id=None):
    from sqlalchemy.orm import Session
    from core.db import concrete_engine
    from modules.printers.models import Printer
    from modules.printers.moonraker_controls import send_control
    with Session(concrete_engine(engine)) as db:
        printer = db.get(Printer, printer_id)
        if printer is None or printer.api_type != "moonraker":
            return "skipped"
        receipt = send_control(db, printer, "pause", {}, live_check=live_check, detection_id=detection_id)
        if receipt.get("reason") == "pending_pause" and detection_id is not None:
            from modules.notifications.services import note_skipped_pause
            note_skipped_pause(db, printer_id, detection_id)
            db.commit()
        return receipt["outcome"]


def cc2_diagnostics(db, actor):
    from core.rbac import check_org_access
    from core.license_monitor import connection_fingerprint
    from modules.printers.elegoo_cc2_store import get
    from modules.printers.models import Printer

    items = []
    for printer in db.query(Printer).filter_by(api_type='elegoo_cc2'):
        if not check_org_access(actor, printer.org_id):
            continue
        live = get(db, f'cc2_live:{printer.id}')
        if live.get('fingerprint') != connection_fingerprint(printer.api_host, printer.api_key):
            live = {}
        items.append({'printer_id': printer.id, 'state': live.get('state') or 'Unknown',
                      'firmware': live.get('firmware'), 'status': live.get('status', {}),
                      'last_refusal': get(db, f'cc2_refusal:{printer.id}').get('message')})
    return items


def slicer_needs_mapping(db, printer, source_count):
    """No physical tray selection travels with a slicer upload."""
    from sqlalchemy import text
    from modules.printers.dispatch_options import _requires_ams_mapping
    from modules.printers.dispatch_support import is_kobra_s1
    if printer is None:
        return source_count > 1
    if is_kobra_s1(printer):
        return True
    if printer.api_type != "bambu":
        return False
    slots = db.execute(text("SELECT slot_number FROM filament_slots WHERE printer_id=:id"),
                       {"id": printer.id}).all()
    return source_count > 1 or _requires_ams_mapping({
        "api_type": printer.api_type, "model": printer.model, "machine_type": printer.machine_type,
        "slot_count": printer.slot_count, "filament_slots": slots,
    })


def first_layer_support(db, actor):
    from modules.printers.layer_support import visible_support
    return visible_support(db, actor)


def start_plug_energy():
    # Imported on use: the listener pulls in notifications and sign-in code, which printer
    # adapters (they import this module) must not need at import time.
    from modules.printers.mqtt_energy import start_listener
    return start_listener()


def refresh_plug_energy():
    from modules.printers.mqtt_energy import settings_changed
    return settings_changed()


def camera_address_refusal(validation_error):
    from modules.printers.camera_urls import DifferentCameraHost

    return "different_host" if isinstance(validation_error, DifferentCameraHost) else "invalid"


def raise3d_connection(host, api_key):
    from modules.printers.adapters.raise3d import test_connection
    return test_connection(host, api_key)


def raise3d_diagnostics(host, api_key):
    from modules.printers.adapters.raise3d import Raise3DPrinter
    return Raise3DPrinter(host, api_key=api_key).get_diagnostics()


def camera_pickup_refusal(protocol, enabled, has_explicit_source, validation_error=None):
    """Classify the printer state and the result of the existing URL policy check."""
    if not enabled:
        return "camera_off"
    if has_explicit_source:
        return "already_set"
    if protocol not in {"moonraker", "prusalink", "octoprint", "elegoo", "anycubic_lan", "ultimaker", "elegoo_cc2"}:
        return "not_supported"
    if validation_error is not None:
        return camera_address_refusal(validation_error)
    return None


def discovered_camera_for_storage(url, configured_host, *, answering_ip=None, list_authority=None):
    from modules.printers.camera_urls import DifferentCameraHost, encode_validated_camera_url, validated_discovery_url
    from modules.printers.moonraker_webcam import moonraker_endpoint
    if list_authority is not None:
        if moonraker_endpoint(configured_host) != moonraker_endpoint(list_authority):
            raise DifferentCameraHost
        configured_host = list_authority
    cleaned = validated_discovery_url(url, configured_host, answering_ip=answering_ip)
    return encode_validated_camera_url(cleaned, encrypt_all=True)


def sync_discovered_cameras():
    from modules.printers.route_utils import sync_go2rtc_config_raw
    sync_go2rtc_config_raw()


def request_inventory_flush(printer_id):
    from modules.printers import monitor_commands
    return monitor_commands.request_inventory_flush(printer_id)
