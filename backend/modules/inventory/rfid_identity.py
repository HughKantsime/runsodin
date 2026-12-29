"""Shared RFID identity and sealed-stock policy; callers own locks/transactions."""
import json
import logging
import math
import uuid
from datetime import datetime

from sqlalchemy import String, cast, func
from sqlalchemy.exc import IntegrityError

from core.audit_writer import system_details
from core.filament_color import hex_color
from core.models import AuditLog, SystemConfig
from core.log_redaction import redact_structure
from core.filament_ledger import create_rfid_spool, record_ams_measurement
from core.print_attempts import qmark_runner, sqlalchemy_runner
from core.material_identity import canonical_reported_material
from modules.inventory.models import Spool, SpoolUsage
from modules.inventory.stock import SEAL_FACTS, seal_refusal, spool_color_hex
from modules.printers.telemetry.bambu.ams_identity import is_rfid_tag, reported_color

logger = logging.getLogger(__name__)

# Observed SKU/name pairs from captured tags, not a hex-distance guess:
# https://github.com/queengooborg/Bambu-Lab-RFID-Library (2026-10-27).
# Ambiguous observed codes (e.g. A01-A2) deliberately have no catalog entry.
BAMBU_COLORS = {
    'A00-W01': 'Jade White', 'A00-W1': 'Jade White',
    'A00-K00': 'Black', 'A00-K0': 'Black',
    'A00-D00': 'Gray', 'A00-D0': 'Gray',
    'A00-D01': 'Silver', 'A00-D1': 'Silver',
    'A00-R00': 'Red', 'A00-R0': 'Red',
    'A00-Y04': 'Gold', 'A00-Y4': 'Gold',
    'A00-D02': 'Light Gray', 'A00-D2': 'Light Gray',
    'A00-P01': 'Pink', 'A00-P1': 'Pink',
    'A00-A00': 'Orange',  # A00-A0 and A00-A1 are ambiguous in the source.
    'A00-B08': 'Cyan', 'A00-B8': 'Cyan',
    'G02-R0': 'Red', 'G02-D0': 'Gray', 'G02-D1': 'Dark Gray',
    'G02-G2': 'Forest Green', 'A19-P00': 'Milky Pink',
    'G01-C0': 'Clear', 'A05-M1': 'South Beach',
    # PLA Matte Baby Blue is not listed; do not borrow another line's code.
    'A00-B09': 'Blue', 'A00-B9': 'Blue',
    'A01-D0': 'Nardo Gray', 'A01-D03': 'Ash Gray', 'A01-D3': 'Ash Gray',
    'A01-W02': 'Ivory White', 'A01-W2': 'Ivory White', 'A01-W3': 'Bone White',
    'A01-K01': 'Charcoal', 'A01-K1': 'Charcoal',
    'A01-B0': 'Sky Blue', 'A01-B3': 'Marine Blue', 'A01-B4': 'Ice Blue', 'A01-B6': 'Dark Blue',
    'A01-G0': 'Apple Green', 'A01-G1': 'Grass Green', 'A01-G7': 'Dark Green',
    'A01-N0': 'Dark Chocolate', 'A01-N1': 'Latte Brown', 'A01-N2': 'Dark Brown', 'A01-N3': 'Caramel',
    'A01-P03': 'Sakura Pink', 'A01-P3': 'Sakura Pink', 'A01-P4': 'Lilac Purple',
    'A01-R1': 'Scarlet Red', 'A01-R2': 'Terracotta', 'A01-R3': 'Plum', 'A01-R4': 'Dark Red',
    'A01-Y2': 'Lemon Yellow', 'A01-Y3': 'Desert Tan',
}


def identity(value):
    return value.strip() if is_rfid_tag(value) else None


def color_name(tray):
    return BAMBU_COLORS.get((tray.get('tray_id_name') or '').strip().upper())


def slot_tray(slot):
    return {'tag_uid': identity(slot.rfid_tag), 'tray_uuid': identity(getattr(slot, 'tray_uuid', None)),
            'tray_id_name': getattr(slot, 'tray_id_name', ''), 'tray_type': '' if slot.empty else slot.filament_type,
            'tray_sub_brands': slot.sub_brand, 'tray_color': slot.color_hex, 'remain': slot.remaining_percent,
            '_grams_at': getattr(slot, 'grams_observed_at', None),
            'remain_g': getattr(slot, 'remain_g', None), 'tray_weight': getattr(slot, 'tray_weight', None),
            '_exists': getattr(slot, 'exists', None), '_reported_type': slot.filament_type,
            'tray_info_idx': getattr(slot, 'preset', '')}


def match_id(matches, tray):
    return matches.get('uuid:' + (identity(tray.get('tray_uuid')) or '')) or matches.get(identity(tray.get('tag_uid')))


def _candidate_rows(run, org):
    rows = run(f"""SELECT s.id, f.name, f.material, f.brand, s.color_hex, f.color_hex, {SEAL_FACTS}
        FROM spools s JOIN filament_library f ON f.id=s.filament_id
        JOIN system_config c ON c.key='inventory.sealed.' || CAST(s.id AS VARCHAR)
        WHERE (s.org_id=:org OR (s.org_id IS NULL AND CAST(:org AS INTEGER) IS NULL))
        AND CAST(c.value AS VARCHAR)='true'
        ORDER BY s.id""", {'org': org}).fetchall()
    candidates = []
    for spool_id, line, material, brand, spool_hex, library_hex, *facts, color_name in rows:
        if seal_refusal(*facts, color_name, allow_missing_color=True) is None:
            color = spool_color_hex(spool_hex, color_name, library_hex)
            candidates.append((spool_id, color_name, line, material, brand, hex_color(color)))
    return candidates


def candidate_rows(db, org):
    """Snapshot includes color/library facts; recheck it after graph locks."""
    return _candidate_rows(sqlalchemy_runner(db), org)


def raw_candidate_rows(conn, org):
    return _candidate_rows(qmark_runner(conn), org)


def choose_candidates(rows, tray, used=()):
    material = canonical_reported_material(tray.get('tray_type'))
    if not material:
        return [], [], None
    line = tray.get('tray_sub_brands') or tray.get('tray_type')
    rows = [r for r in rows if r[0] not in used and (r[4] or '').casefold() == 'bambu lab'
            and r[2] == line and canonical_reported_material(r[3]) == material]
    name = color_name(tray)
    if name:
        matches = [r[0] for r in rows if (r[1] or '').strip().casefold() == name.casefold()]
        return matches, [], "color_name" if matches else None
    reported = reported_color(tray)
    if reported:
        exact = [r[0] for r in rows if r[5] == reported.lower()]
        if exact:
            uncolored = [r[0] for r in rows if not (r[1] or '').strip() and not r[5]]
            return exact, uncolored, "color_hex"
    colors = {(r[1] or '').strip().casefold() for r in rows}
    if len(colors) == 1 and '' not in colors:
        return [r[0] for r in rows], [], "color_name"
    return [], [r[0] for r in rows], None


# Reinserted rolls typically vary by 5 points. Allow a 10-point margin for a full roll.
SEALED_MIN_REMAINING_PERCENT = 90


def opened_matches(run, org, line, material, name, color_hex):
    rows = run("""SELECT s.id, f.material, s.color_name, s.color_hex, f.color_hex FROM spools s
        JOIN filament_library f ON f.id=s.filament_id
        WHERE (s.org_id=:org OR (s.org_id IS NULL AND CAST(:org AS INTEGER) IS NULL))
          AND LOWER(f.brand)='bambu lab' AND f.name=:line AND s.status IN ('active','empty')
          AND s.rfid_tag IS NULL AND s.tray_uuid IS NULL
          AND NOT EXISTS (SELECT 1 FROM system_config c
              WHERE c.key='inventory.sealed.' || CAST(s.id AS VARCHAR) AND CAST(c.value AS VARCHAR)='true')
        ORDER BY s.id""", {'org': org, 'line': line}).fetchall()
    colors = ((sid, mat, cname, spool_color_hex(chex, cname, library_hex))
              for sid, mat, cname, chex, library_hex in rows)
    return [sid for sid, mat, cname, chex in colors
            if canonical_reported_material(mat) == material
            and ((name.strip().casefold() == cname.strip().casefold()) if name and cname
                 else bool(color_hex and chex and color_hex.upper() == chex.lstrip('#').upper()))]


def decide_unknown(run, org, rows, tray, used, model, machine_type, percent):
    candidates, possible, matched_by = choose_candidates(rows, tray, used)
    can_be_full = type(percent) is int and SEALED_MIN_REMAINING_PERCENT <= percent <= 100
    if candidates and can_be_full and measures_remaining(model, machine_type):
        # Save the shelf facts before either caller replaces them. A mistaken
        # first binding can then return this exact record to inventory.
        shelf = run("""SELECT storage_location,color_hex,remaining_measured_at,
            remaining_measured_g,remaining_measured_printer_id FROM spools WHERE id=:id""",
            {'id': candidates[0]}).fetchone()
        return candidates, dict(matched_by=matched_by, sealed_before=dict(storage_location=shelf[0], color_hex=shelf[1],
            measured_at=str(shelf[2]) if shelf[2] is not None else None,
            measured_g=shelf[3], measured_printer_id=shelf[4]),
            bound_tag=identity(tray.get('tag_uid')), reported_color_name=color_name(tray),
            reported_color_hex=reported_color(tray))
    sealed = candidates or possible
    opened = opened_matches(run, org, tray.get('tray_sub_brands') or tray.get('tray_type'),
                            canonical_reported_material(tray.get('tray_type')), color_name(tray), reported_color(tray))
    details = {}
    if sealed:
        # Older checklist clients use this list for their sealed-record action.
        details.update(possible_duplicate=True, possible_duplicate_spool_ids=sealed,
                       possible_sealed_spool_ids=sealed)
    if opened:
        details['possible_opened_spool_ids'] = opened
    return [], details


def audit_details(spool_id, tray, printer_id, slot, candidates=()):
    return dict(spool_id=spool_id, tray_uuid=identity(tray.get('tray_uuid')), printer_id=printer_id,
                  slot=slot, candidates=len(candidates))


BINDING_PREFIX = 'inventory.rfid_binding.'
IDENTITY_ACTIONS = ('inventory.rfid_bound', 'inventory.rfid_created', 'inventory.rfid_identified',
                    'inventory.rfid_merged', 'inventory.rfid_binding_undone')


def current_binding(spool, saved, event):
    # A fresh sighting after audit pruning can emit an 'identified' event for the same tag.
    if saved and (not event or event.action == 'inventory.rfid_identified' or event.id <= saved['bound_event_id']):
        binding = saved
    elif event and event.action == 'inventory.rfid_bound' and (event.details or {}).get('sealed_before') is not None:
        # Bindings made before durable snapshots still have their original audit evidence.
        binding = dict(event.details, bound_event_id=event.id, found_at=event.timestamp.isoformat())
    else:
        return None
    if (spool.rfid_tag == binding['bound_tag'] and (spool.rfid_tag or spool.tray_uuid)
            and (not binding['tray_uuid'] or spool.tray_uuid == binding['tray_uuid'])):
        return binding
    return None


def review_records(db):
    used = recorded_usage(db, Spool.id).correlate(Spool).exists()
    latest = db.query(AuditLog.entity_id, func.max(AuditLog.id).label('id')).filter(
        AuditLog.entity_type == 'spool', AuditLog.action.in_(IDENTITY_ACTIONS)).group_by(AuditLog.entity_id).subquery()
    return db.query(Spool, AuditLog, SystemConfig.value, used).select_from(Spool).outerjoin(
        latest, latest.c.entity_id == Spool.id).outerjoin(AuditLog, AuditLog.id == latest.c.id).outerjoin(
        SystemConfig, SystemConfig.key == BINDING_PREFIX + cast(Spool.id, String)).filter(
        (AuditLog.id.is_not(None) | SystemConfig.key.is_not(None)),
        (Spool.rfid_tag.is_not(None) | Spool.tray_uuid.is_not(None)))


def preserve_legacy_bindings(db):
    # An upgrade may still have pending corrections stored only in their expiring audit rows.
    pending = review_records(db).filter(SystemConfig.key.is_(None), AuditLog.action == 'inventory.rfid_bound')
    for spool, event, _, has_usage in pending.yield_per(128):
        if not has_usage and current_binding(spool, None, event):
            save_binding(sqlalchemy_runner(db), event.details, event.id, event.timestamp, legacy=True)


def save_binding(run, details, event_id, found_at, *, legacy=False):
    # A pending correction is inventory state. Audit retention may prune its event.
    timestamp = datetime.fromisoformat(str(found_at)).isoformat()
    run("""INSERT INTO system_config(key,value) VALUES(:key,:value)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE :replace_existing""",
        {'key': BINDING_PREFIX + str(details['spool_id']), 'replace_existing': not legacy,
         'value': json.dumps(dict(details, bound_event_id=event_id, found_at=timestamp))})


def raw_audit(conn, action, details):
    # Raw monitor audits share the business transaction, like inventory repairs.
    row = conn.execute('INSERT INTO audit_logs(action,entity_type,entity_id,details) VALUES(?,?,?,?) RETURNING id,timestamp',
                       (action, 'spool', details['spool_id'], json.dumps(system_details(redact_structure(details))))).fetchone()
    if action == 'inventory.rfid_bound':
        save_binding(qmark_runner(conn), details, *row)


def _create_tag_spool(executor, run, integrity_error, *, filament_id, qr_code, tag, tray_uuid, color_hex, color_name, org_id):
    from core.economic_source_creation import SourceCreationError, _create_spool

    # The roll is physically in the printer, so the printer's owner owns the roll.
    # Like _create_attempt deriving ownership from the job, this needs no user.
    values = dict(filament_id=filament_id, qr_code=qr_code, rfid_tag=tag, color_hex=color_hex,
                  color_name=color_name, initial_weight_g=1000, remaining_weight_g=None,
                  spool_weight_g=250, low_stock_threshold_g=50, status='active', org_id=org_id)
    while True:
        try:
            created = _create_spool(executor, values, owner_org_id=org_id, global_authority=org_id is None)
            break
        except integrity_error:
            # The factory rolled back its savepoint. Only retry a taken QR code.
            if run('SELECT id FROM spools WHERE qr_code=:qr', {'qr': values['qr_code']}).fetchone() is None:
                raise
            values['qr_code'] = 'SPL-' + uuid.uuid4().hex[:8].upper()
        except SourceCreationError as exc:
            spool_id = create_rfid_spool(run, filament_id=filament_id, qr_code=values['qr_code'],
                tag=tag, tray_uuid=tray_uuid, color_hex=color_hex, color_name=color_name, org_id=org_id)
            logger.warning('Spool %s was added without a cost identity; its purchase cannot be recorded: %s',
                           spool_id, exc)
            return spool_id
    run('UPDATE spools SET tray_uuid=:tray WHERE id=:id', {'tray': tray_uuid, 'id': created.id})
    return created.id


def create_raw_spool(conn, org, tray):
    material = canonical_reported_material(tray.get('tray_type'))
    line = tray.get('tray_sub_brands') or tray.get('tray_type')
    library = conn.execute("SELECT id FROM filament_library WHERE brand='Bambu Lab' AND name=? AND material=? ORDER BY id LIMIT 1", (line, material)).fetchone()
    if library is None:
        library = conn.execute("INSERT INTO filament_library(brand,name,material,color_hex) VALUES('Bambu Lab',?,?,?) RETURNING id", (line, material, reported_color(tray))).fetchone()
        from core.inventory_events import raw_change
        raw_change("filament", library[0], None, "created", ["brand", "name", "material", "color_hex"])
    return _create_tag_spool(conn, qmark_runner(conn), conn.IntegrityError, filament_id=library[0],
        qr_code='SPL-' + uuid.uuid4().hex[:8].upper(), tag=identity(tray.get('tag_uid')),
        tray_uuid=identity(tray.get('tray_uuid')), color_hex=reported_color(tray),
        color_name=color_name(tray), org_id=org)


class LockedMatches(dict):
    def __init__(self, matches, candidates):
        super().__init__(matches)
        self.candidates = candidates


def recorded_usage(db, spool_id):
    """Zero-gram AMS corrections do not count as use when undoing a tag assignment."""
    return db.query(SpoolUsage.id).filter(SpoolUsage.spool_id == spool_id, SpoolUsage.weight_used_g != 0)


def measures_remaining(model, machine_type=None):
    """A nonempty machine_type is authoritative; never infer from remain%."""
    from modules.printers.services import BAMBU_AMS_MEASURING_IDS

    value = machine_type or model or ''
    normalized = ''.join(c for c in value.upper() if c.isalnum())
    for prefix in ('BAMBULAB', 'BAMBU'):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix):]
            break
    return normalized in BAMBU_AMS_MEASURING_IDS


def measured_weight(model, machine_type, percent, initial):
    if not measures_remaining(model, machine_type):
        return None
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (percent, initial)):
        return None
    try:
        if math.isfinite(percent) and 0 <= percent <= 100 and math.isfinite(initial) and initial > 0:
            weight = initial * (percent / 100)
            return weight if math.isfinite(weight) else None
    except OverflowError:
        pass
    return None


def ams_step_percent(slot_number):
    """AMS, AMS 2 Pro, AMS Lite and AMS HT all use the same integer remain field.

    The slot mapping distinguishes HT, but no coarser step is known for any unit.
    """
    return 1


def ams_measurement(model, machine_type, percent, initial, slot_number):
    weight = measured_weight(model, machine_type, percent, initial)
    if weight is None:
        return None, None
    return weight, initial * (ams_step_percent(slot_number) / 100)


def create_session_spool(db, **values):
    from modules.inventory.change_events import stage
    spool_id = _create_tag_spool(db, sqlalchemy_runner(db), IntegrityError, **values)
    fields = ["rfid_tag" if key == "tag" else key for key in values]
    stage(db, "spool", spool_id, values["org_id"], "created", fields)
    return spool_id


def accept_measurement(db, spool, printer, percent, slot_number):
    weight, step = ams_measurement(printer.model, printer.machine_type, percent, spool.initial_weight_g, slot_number)
    if weight is not None:
        db.flush()
        changed = record_ams_measurement(sqlalchemy_runner(db), spool.id, weight, printer.id, step_g=step)
        from modules.inventory.change_events import stage
        fields = ['remaining_measured_g', 'remaining_measured_at', 'remaining_measured_printer_id']
        if changed:
            fields.append('remaining_weight_g')
        stage(db, "spool", spool.id, spool.org_id, "updated", fields)
        db.expire(spool, fields)
