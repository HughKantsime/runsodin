"""Tenant-specific reorder policy and explicit receiving seals in the config store.

Keys are bounded hashes; values retain the human-readable material/color pair.
Rolls are open unless explicitly marked as sealed. Loading breaks a seal.
"""
import hashlib
from sqlalchemy import String, cast, text
from sqlalchemy.orm import joinedload

from core.models import SystemConfig
from modules.inventory.models import Spool

SEALED_COLOR_REQUIRED = 'Color name is required for sealed shelf stock'

# Both the live RFID snapshot and the seal action read these facts in one statement.
SEAL_FACTS = """s.status, s.rfid_tag, s.tray_uuid, s.location_printer_id, s.location_slot,
    EXISTS (SELECT 1 FROM filament_slots fs WHERE fs.assigned_spool_id=s.id),
    s.id IN (SELECT spool_id FROM spool_usage WHERE weight_used_g > 0),
    s.initial_weight_g, s.remaining_weight_g, s.color_name"""


def seal_refusal(status, tag, tray, printer, slot, assigned, used, initial, remaining, color):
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
    if not (color or '').strip():
        return SEALED_COLOR_REQUIRED
    if used:
        return 'This spool has recorded filament use.'
    if remaining is None or remaining != initial:
        return 'The remaining weight must match the starting weight.'
    return None


def spool_seal_refusal(db, spool_id):
    facts = db.execute(text(f'SELECT {SEAL_FACTS} FROM spools s WHERE s.id=:id'),
                       {'id': spool_id}).one()
    return seal_refusal(*facts)


def spools_with_seals(db):
    return db.query(Spool, SystemConfig.value).options(joinedload(Spool.filament)).outerjoin(
        SystemConfig, SystemConfig.key == 'inventory.sealed.' + cast(Spool.id, String))


def stock_identity(material, color):
    return (str(material or 'UNKNOWN').strip().upper(),
            str(color or 'UNKNOWN').strip().lstrip('#').upper())


def policy_prefix(org):
    return f'inventory.reorder.{org if org is not None else "global"}.'


def policy_key(org, material, color):
    digest = hashlib.sha256(f'{material}\0{color}'.encode()).hexdigest()[:32]
    return policy_prefix(org) + digest


def seal_key(spool_id):
    return f'inventory.sealed.{spool_id}'


def break_seal(db, spool_id):
    db.query(SystemConfig).filter_by(key=seal_key(spool_id)).delete(synchronize_session=False)
