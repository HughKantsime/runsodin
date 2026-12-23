"""Tenant-specific reorder policy and explicit receiving seals in the config store.

Keys are bounded hashes; values retain the human-readable material/color pair.
Rolls are open unless explicitly marked as sealed. Loading breaks a seal.
"""
import hashlib
from sqlalchemy import and_, String, case, cast, literal_column, text
from sqlalchemy.orm import joinedload

from core.filament_color import hex_color, same_color
from core.material_identity import canonical_reported_material
from core.rbac import check_org_write, get_org_scope, should_filter_org
from core.base import SpoolStatus
from core.print_payload import canonical_loaded_material, canonical_material
from core.models import SystemConfig
from core.print_attempts import sqlalchemy_runner
from core.spool_seals import break_spool_seal, seal_key
from core.spool_weight_changes import is_low_stock, spool_threshold
from modules.inventory.models import Spool
from modules.printers.models import FilamentSlot

SEALED_COLOR_REQUIRED = 'Color name is required for sealed shelf stock'

# Both the live RFID snapshot and the seal action read these facts in one statement.
_ASSIGNED = 'EXISTS (SELECT 1 FROM filament_slots fs WHERE fs.assigned_spool_id={spool}.id)'
_USED = 'EXISTS (SELECT 1 FROM spool_usage WHERE spool_id={spool}.id AND weight_used_g > 0)'
SEAL_FACTS = f"""s.status, s.rfid_tag, s.tray_uuid, s.location_printer_id, s.location_slot,
    {_ASSIGNED.format(spool='s')}, {_USED.format(spool='s')},
    s.initial_weight_g, s.remaining_weight_g, s.color_name"""


def seal_refusal(status, tag, tray, printer, slot, assigned, used, initial, remaining, color,
                 *, allow_missing_color=False):
    if status != 'active':
        return 'Only active spools can be marked as sealed.'
    if tag is not None:
        return 'This spool already has an RFID tag.'
    if tray is not None:
        return 'This spool already has a tray identity.'
    if printer is not None or slot is not None:
        return 'This spool has a printer location.'
    if assigned:
        return 'This spool is assigned to a filament slot.'
    # Released spool edits can clear the name on a flagged roll. RFID onboarding
    # can still offer that roll for manual review when the tray colour is unknown.
    if not (color or '').strip() and not (allow_missing_color and color is None):
        return SEALED_COLOR_REQUIRED
    if used:
        return 'This spool has recorded filament use.'
    if remaining is None or remaining != initial:
        return 'The remaining weight must match the starting weight.'
    return None


def spool_seal_refusal(db, spool_id):
    facts = db.execute(text(f'SELECT {SEAL_FACTS} FROM spools s WHERE s.id=:id'),  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe: SEAL_FACTS is a module constant (fixed column list); the spool id is bound as :id
                       {'id': spool_id}).one()
    return seal_refusal(*facts)


def low_stock_rows(spools, custom_fields_for=None):
    result = []
    for s in spools:
        if is_low_stock(s.remaining_weight_g, s.low_stock_threshold_g):
            result.append({
                "id": s.id,
                "filament_brand": s.filament.brand if s.filament else None,
                "filament_name": s.filament.name if s.filament else None,
                "filament_material": s.filament.material if s.filament else None,
                "remaining_weight_g": s.remaining_weight_g or 0,
                "low_stock_threshold_g": spool_threshold(s.low_stock_threshold_g),
                "location_printer_id": s.location_printer_id,
                "custom_fields": custom_fields_for(s) if custom_fields_for else {},
            })
    return result


def spools_with_seals(db):
    # Look up slot and usage history only for spools carrying a flag.
    flagged = SystemConfig.key.is_not(None)
    assigned = case((flagged, literal_column(_ASSIGNED.format(spool='spools'))), else_=False)
    used = case((flagged, literal_column(_USED.format(spool='spools'))), else_=False)
    return db.query(Spool, SystemConfig.value, assigned, used, FilamentSlot.tray_observation).options(joinedload(Spool.filament)).outerjoin(
        SystemConfig, SystemConfig.key == 'inventory.sealed.' + cast(Spool.id, String)).outerjoin(
        FilamentSlot, and_(FilamentSlot.assigned_spool_id == Spool.id,
                           FilamentSlot.printer_id == Spool.location_printer_id,
                           FilamentSlot.slot_number == Spool.location_slot))


def read_spool_seal(spool, flag, assigned, used):
    return flag is True and seal_refusal(
        spool.status, spool.rfid_tag, spool.tray_uuid, spool.location_printer_id, spool.location_slot,
        assigned, used, spool.initial_weight_g, spool.remaining_weight_g, spool.color_name) is None


def sealed_slot_matches(db, actor, material, color, printer, *, pending):
    material = canonical_reported_material(material)
    if not material:
        return []
    color = hex_color(color)
    query = spools_with_seals(db).filter(SystemConfig.key.is_not(None))
    org = get_org_scope(actor)
    if should_filter_org(actor, org):
        query = query.filter((Spool.org_id == org) | Spool.org_id.is_(None))
    if pending:
        # The observation-token confirmation also checks the spool against the printer's org.
        if not check_org_write(actor, printer.org_id, operate=True):
            return []
        query = query.filter((Spool.org_id == printer.org_id) | Spool.org_id.is_(None))
    matches = []
    for spool, flag, assigned, used, _ in query.order_by(Spool.id):
        if not read_spool_seal(spool, flag, assigned, used):
            continue
        filament = spool.filament
        if not filament or canonical_reported_material(filament.material) != material:
            continue
        rgb = hex_color(spool_color_hex(spool.color_hex, spool.color_name, filament.color_hex))
        if color and rgb != color:
            continue
        matches.append(dict(id=spool.id, filament_brand=filament.brand, filament_name=filament.name,
                            filament_material=filament.material, filament_color_hex=rgb,
                            color_name=spool.color_name, storage_location=spool.storage_location))
    return matches


def spool_color_hex(hex_value, color_name, library_hex):
    return hex_value or (library_hex if not color_name else None)


def stock_identity(material, color):
    return (str(material or 'UNKNOWN').strip().upper(),
            str(color or 'UNKNOWN').strip().lstrip('#').upper())


def spool_stock_key(material, name, rgb, library_rgb):
    return stock_identity(material, name or rgb or library_rgb or 'unknown color')


def visible_stock(query, actor, org):
    if should_filter_org(actor, org):
        return query.filter((Spool.org_id == org) | Spool.org_id.is_(None))
    return query


def policy_prefix(org):
    return f'inventory.reorder.{org if org is not None else "global"}.'


def policy_key(org, material, color):
    digest = hashlib.sha256(f'{material}\0{color}'.encode()).hexdigest()[:32]
    return policy_prefix(org) + digest


def break_seal(db, spool_id):
    break_spool_seal(sqlalchemy_runner(db), spool_id)


def stock_rollup(db, current_user, org, *, aliases=None):
    query = db.query(Spool).options(joinedload(Spool.filament)).filter(Spool.status == SpoolStatus.ACTIVE)
    query = visible_stock(query, current_user, org)
    policies = {stock_identity(r.value['material'], r.value['color']): r.value['threshold_g']
                for r in db.query(SystemConfig).filter(SystemConfig.key.startswith(policy_prefix(org))).all()}
    seals = {r.key for r in db.query(SystemConfig).filter(SystemConfig.key.startswith('inventory.sealed.')).all() if r.value is True}
    groups = {}
    def group(key):
        return groups.setdefault(key, dict(material=key[0], color=key[1], color_name=key[1], sealed_rolls=0, sealed_g=0, open_g=0, total_g=0, threshold_g=policies.get(key, 1000)))
    for key in policies:
        group(key)  # Keep configured groups visible even at zero stock.
    for spool in query.order_by(Spool.id):
        filament = spool.filament
        key = spool_stock_key(filament.material if filament else None, spool.color_name, spool.color_hex,
                             filament.color_hex if filament else None)
        if aliases is not None:
            rgb = spool_color_hex(spool.color_hex, spool.color_name, filament.color_hex if filament else None)
            aliases.setdefault(key, set()).add(hex_color(rgb))
        row = group(key)
        if spool.color_name:
            row['color_name'] = spool.color_name
        grams = max(0, spool.remaining_weight_g or 0)
        sealed = seal_key(spool.id) in seals and spool.location_printer_id is None and grams == spool.initial_weight_g
        row['sealed_rolls'] += int(sealed)
        row['sealed_g' if sealed else 'open_g'] += grams
        row['total_g'] += grams
    return [{**row, 'reorder': row['total_g'] < row['threshold_g'], 'shortfall_g': max(0, row['threshold_g'] - row['total_g'])}
            for _, row in sorted(groups.items())]


def source_stock_key(material, color, aliases):
    """Match against spool-backed keys before falling back to the source identity."""
    material = canonical_material(material)
    if not material or not isinstance(color, str) or color.strip().lower() in {
        '', 'unknown', 'unknown color', 'none', 'other',
    }:
        return None
    color = color.strip()
    rgb = hex_color(color)
    if color.startswith('#') and rgb is None:
        return None
    key = stock_identity(material, rgb or color)
    if key in aliases:
        return key
    matches = []
    for candidate, colors in aliases.items():
        if canonical_loaded_material(candidate[0]) != material:
            continue
        if any(same_color(color, {'color': candidate[1], 'color_hex': value})
               for value in colors | {candidate[1]}):
            matches.append(candidate)
    if len(matches) > 1:
        return None
    return matches[0] if matches else key
