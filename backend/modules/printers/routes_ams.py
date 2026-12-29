"""AMS routes — AMS sync (multi-protocol: Bambu, Moonraker MMU)."""
from core.license_lock import require_hardware
from core.base import slot_filament_value

from modules.inventory.services import flush_bambu_inventory, assign_slot, lock_slot_graph
from core.interfaces.rfid_identity import rfid_identity

from datetime import datetime, timezone
from typing import List, Optional
import logging
from types import SimpleNamespace
import time

import httpx
from core.spool_weight_changes import notify_after_spool_session_commit
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel as PydanticBaseModel
from sqlalchemy.orm import Session
from sqlalchemy import text, or_
from sqlalchemy.exc import OperationalError, IntegrityError

from core.spoolman_settings import get_spoolman_url
from core.db import get_db
from core.dependencies import log_audit
from core.models import AuditLog
from core.rbac import require_role, check_org_write, require_action
from core.config import settings
import core.crypto as crypto
from modules.printers.models import Printer, FilamentSlot
from modules.inventory.models import Spool, FilamentLibrary
from modules.printers.schemas import FilamentSlotResponse
from modules.printers.ledger_display import ensure_local_filaments
from core.base import FilamentType

# Bambu Lab Integration
try:
    from modules.printers.bambu_integration import (
        test_bambu_connection, sync_ams_filaments, slot_to_dict,
        map_bambu_filament_type, BAMBU_FILAMENT_TYPE_MAP, MQTT_AVAILABLE,
    )
    BAMBU_AVAILABLE = MQTT_AVAILABLE
except ImportError:
    BAMBU_AVAILABLE = False

log = logging.getLogger("odin.api")
router = APIRouter()


class BambuConnectionTest(PydanticBaseModel):
    ip_address: str
    serial_number: str
    access_code: str


class AMSSlotResponse(PydanticBaseModel):
    ams_id: int
    tray_id: int
    slot_number: int
    filament_type_raw: str
    filament_type: str
    color_hex: Optional[str]
    remaining_percent: Optional[int]
    brand: Optional[str]
    is_empty: bool
    match_source: Optional[str] = None
    color_name: Optional[str] = None
    matched_filament_id: Optional[str] = None
    matched_filament_name: Optional[str] = None


class BambuSyncResult(PydanticBaseModel):
    success: bool
    printer_name: Optional[str] = None
    slots: List[AMSSlotResponse] = []
    message: str
    slots_updated: int = 0
    unmatched_slots: List[int] = []


class ManualSlotAssignment(PydanticBaseModel):
    filament_library_id: Optional[int] = None
    filament_type: Optional[str] = None
    color: Optional[str] = None
    color_hex: Optional[str] = None
    brand: Optional[str] = None


# ====================================================================
# AMS Sync
# ====================================================================

def _ams_mutation_graph(db, printer_id, tags, uuids=(), trays=()):
    rfid = rfid_identity()
    slots = db.query(FilamentSlot).filter(FilamentSlot.printer_id == printer_id).populate_existing().all()
    matches = db.query(Spool).filter(or_(Spool.rfid_tag.in_(tags), Spool.tray_uuid.in_(uuids))).populate_existing().all() if tags or uuids else []
    org = db.query(Printer.org_id).filter(Printer.id == printer_id).scalar()
    candidates = rfid.candidate_rows(db, org) if trays else []
    spool_ids = {slot.assigned_spool_id for slot in slots if slot.assigned_spool_id is not None}
    spool_ids.update(spool.id for spool in matches)
    spool_ids.update(row[0] for row in candidates)
    displaced = db.query(Spool).filter(Spool.location_printer_id == printer_id).populate_existing().all()
    spool_ids.update(spool.id for spool in displaced)
    previous = db.query(FilamentSlot).filter(FilamentSlot.assigned_spool_id.in_(spool_ids)).populate_existing().all()
    slots = list({slot.id: slot for slot in slots + previous}.values())
    spools = db.query(Spool).filter(Spool.id.in_(spool_ids)).populate_existing().all() if spool_ids else []
    if {spool.id for spool in spools} != spool_ids:
        raise HTTPException(409, "Spool association unavailable for this organization")
    for spool_id in spool_ids:
        linked = [slot for slot in slots if slot.assigned_spool_id == spool_id]
        if len(linked) > 1:
            raise HTTPException(409, f"AMS association ambiguous: spool_id={spool_id} filament_slot_ids={sorted(s.id for s in linked)}; use Resolve inventory conflicts")
    return (
        {slot.id: (slot.assigned_spool_id, slot.printer_id, slot.slot_number) for slot in slots},
        {spool.id: (spool.location_printer_id, spool.location_slot) for spool in spools},
        {**{spool.rfid_tag: spool.id for spool in matches if spool.rfid_tag},
         **{"uuid:" + spool.tray_uuid: spool.id for spool in matches if spool.tray_uuid}},
        candidates,
    )


def _lock_ams_mutation(db, printer_id, current_user, tags, acquired_connection, uuids=(), trays=()):
    """Lock and recheck the complete known mutation graph after acquisition.

    PostgreSQL locks sorted printer, slot, then spool rows with NOWAIT. SQLite
    takes a writer boundary before fresh reads. Linkage changes abort the
    complete mutation phase before writes; locks never span network acquisition.
    """
    rfid = rfid_identity()
    try:
        lock_slot_graph(db)
        if db.bind.dialect.name == "sqlite":
            db.execute(text("UPDATE printers SET name=name WHERE id=:id"), {"id": printer_id})
        db.expire_all()
        before = _ams_mutation_graph(db, printer_id, tags, uuids, trays)
        printer_ids = {printer_id} | {value[1] for value in before[0].values()} | {value[0] for value in before[1].values() if value[0] is not None}
        printers = db.query(Printer).filter(Printer.id.in_(printer_ids)).order_by(Printer.id).with_for_update(nowait=True).populate_existing().all()
        db.query(FilamentSlot).filter(FilamentSlot.id.in_(before[0])).order_by(FilamentSlot.id).with_for_update(nowait=True).populate_existing().all()
        spools = db.query(Spool).filter(Spool.id.in_(before[1])).order_by(Spool.id).with_for_update(nowait=True).populate_existing().all()
        db.expire_all()
        if _ams_mutation_graph(db, printer_id, tags, uuids, trays) != before:
            raise HTTPException(409, "AMS associations changed; retry synchronization")
        printers = {row.id: row for row in printers}
        printer = printers.get(printer_id)
        if not printer or not check_org_write(current_user, printer.org_id, operate=True):
            raise HTTPException(404, "Printer not found")
        if (printer.api_type, printer.api_host, printer.api_key) != acquired_connection:
            raise HTTPException(409, "Printer configuration changed; retry synchronization")
        if set(printers) != printer_ids:
            raise HTTPException(409, "Spool association unavailable for this organization")
        if (tags or uuids) and any(p.org_id is not None and p.org_id != printer.org_id for p in printers.values()):
            raise HTTPException(409, "Spool association unavailable for this organization")
        for spool in spools:
            if (spool.org_id is not None and spool.org_id != printer.org_id) or not check_org_write(current_user, spool.org_id, operate=True):
                raise HTTPException(409, "Spool association unavailable for this organization")
            if spool.location_printer_id is not None and not check_org_write(current_user, printers[spool.location_printer_id].org_id, operate=True):
                raise HTTPException(409, "Spool association unavailable for this organization")
        from modules.inventory.services import repair_stale_locations
        repair_stale_locations(db, spools, current_user['id'])
        by_id = {spool.id: spool for spool in spools}
        return printer, rfid.LockedMatches({key: by_id[value] for key, value in before[2].items()}, before[3])
    except OperationalError as exc:
        db.rollback()
        if getattr(exc.orig, "sqlstate", None) == "55P03" or getattr(exc.orig, "sqlite_errorcode", None) in (5, 6, 517):
            raise HTTPException(409, "AMS synchronization is busy; retry") from None
        raise
    except HTTPException:
        db.rollback()
        raise


def _slot_color_hex(db, ams_slot, tray, ftype, previous, destination):
    """The slot colour for a loaded tray resolved to ``destination`` (or None).

    ``previous`` is the slot's (type, colour, spool, observation) before this sync.
    """
    from modules.printers.telemetry.bambu.ams_identity import slot_color, tray_swapped
    previous_type, previous_hex, previous_spool, observation = previous
    swapped = tray_swapped(tray, observation, destination, previous_spool)
    spool_color = db.get(Spool, destination).color_hex if swapped and destination is not None else None
    return slot_color(ams_slot.reported_color_hex, ftype, previous_type, previous_hex,
                      swapped=swapped, spool_color=spool_color)


@router.post("/printers/{printer_id}/sync-ams", tags=["Printers"])
@notify_after_spool_session_commit
def sync_ams_state(printer_id: int, current_user: dict = Depends(require_action("printers.edit", scope="write:printers")), db: Session = Depends(get_db)):
    """Sync AMS filament state from printer."""
    rfid = rfid_identity()
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer or not check_org_write(current_user, printer.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Printer not found")
    require_hardware(db, printer_id)
    from modules.printers.printer_models import RACK_LAYOUTS, is_p3c, is_rack_printer, printer_rack, rack_model_identity
    stored_layout = layout = printer_rack(printer)
    ensure_local_filaments(printer_id)

    involved_printers = {printer.id: printer.api_type}

    def authorize_spool(spool):
        if not spool:
            return
        if not check_org_write(current_user, spool.org_id, operate=True):
            raise HTTPException(status_code=409, detail="Spool association unavailable for this organization")
        if spool.location_printer_id is not None:
            previous = db.query(Printer).filter(Printer.id == spool.location_printer_id).first()
            if previous is None or not check_org_write(current_user, previous.org_id, operate=True):
                raise HTTPException(status_code=409, detail="Spool association unavailable for this organization")
            involved_printers[previous.id] = previous.api_type

    # Validate legacy/poisoned associations before any acquisition or write.
    for existing_slot in db.query(FilamentSlot).filter(FilamentSlot.printer_id == printer_id).all():
        authorize_spool(existing_slot.assigned_spool)

    if not printer.api_type:
        raise HTTPException(status_code=400, detail="Printer api_type not configured")
    if not printer.api_host:
        raise HTTPException(status_code=400, detail="Printer api_host (IP) not configured")

    acquired_connection = (printer.api_type, printer.api_host, printer.api_key)

    # ---- Stock Anycubic ACE read-only acquisition ----
    if printer.api_type.lower() == "anycubic_lan":
        from modules.printers.adapters.anycubic_lan import AnycubicLANPrinter
        from modules.printers.parsing.anycubic_lan import filament_slots
        client = AnycubicLANPrinter(printer.api_host)
        try:
            if not client.connect() or not client.poll():
                raise HTTPException(502, "Anycubic LAN connection failed")
            deadline = time.monotonic() + 5
            slots = []
            while time.monotonic() < deadline:
                slots = filament_slots(client.get_status().boxes)
                if slots:
                    break
                time.sleep(0.1)
            if not slots:
                raise HTTPException(502, "No ACE slot report received")
        finally:
            client.disconnect()
        printer, _ = _lock_ams_mutation(db, printer_id, current_user, [], acquired_connection)
        from core.interfaces.inventory_moves import inventory_moves
        inventory_moves().observe_slots(db, printer_id,
            [(s['slot_number'], s['material'] == 'EMPTY', None) for s in slots], set(), current_user)
        updated = []
        for observed in slots:
            slot_num = observed['slot_number']
            slot = db.query(FilamentSlot).filter_by(printer_id=printer_id, slot_number=slot_num).first()
            if slot is None:
                slot = FilamentSlot(printer_id=printer_id, slot_number=slot_num)
                db.add(slot)
            slot.filament_type = FilamentType(slot_filament_value(observed['material']))
            slot.color = observed['material'] if observed['material'] != 'EMPTY' else None
            if observed['color_hex'] is not None or observed['material'] == 'EMPTY':
                slot.color_hex = observed['color_hex'] if observed['material'] != 'EMPTY' else None
            updated.append({"slot": slot_num, "type": observed['material'], "color": observed['color_hex'],
                            "empty": observed['material'] == 'EMPTY', "loaded": observed['loaded'],
                            "active": observed['active'], "remaining_percent": observed['remaining'],
                            "ams_id": observed['box_id'], "tray_id": observed['slot_index'],
                            "box_model": observed['box_model']})
        printer.slot_count = max(s['slot_number'] for s in slots)
        log_audit(db, "sync", "printer", printer_id, {"slots_synced": len(updated), "source": "anycubic_lan"})
        db.commit()
        return {"success": True, "printer_id": printer_id, "printer_name": printer.name,
                "slots_synced": len(updated), "slots": updated, "mismatches": []}

    # ---- Moonraker / Klipper MMU sync ----
    if printer.api_type.lower() == "moonraker":
        from modules.printers.adapters.moonraker import MoonrakerPrinter
        api_host = (printer.api_host or "").strip()
        host, port = api_host, 80
        if ":" in api_host:
            h, prt = api_host.rsplit(":", 1)
            host = h.strip() or host
            try:
                port = int(prt)
            except Exception:
                port = 80
        api_key = ""
        if printer.api_key:
            try:
                api_key = crypto.decrypt(printer.api_key)
            except Exception:
                api_key = printer.api_key
        mk = MoonrakerPrinter(host=host, port=port, api_key=api_key, model=printer.model, machine_type=printer.machine_type)
        if not mk.connect():
            raise HTTPException(status_code=503, detail="Failed to connect to Moonraker")
        try:
            mk_status = mk.get_status()
        finally:
            mk.disconnect()
        if not mk_status.filament_slots:
            return {"success": True, "printer_id": printer_id, "printer_name": printer.name,
                    "slots_synced": 0, "slots": [], "mismatches": [],
                    "message": "No MMU/ACE detected on this printer"}
        if getattr(mk_status, 'ace_status', None) is not None:
            printer, _ = _lock_ams_mutation(db, printer_id, current_user, [], acquired_connection)
            from modules.printers.monitors.ams_inventory import sync_ace_inventory
            sync_ace_inventory(db.connection(), printer_id, mk_status.ace_status, overwrite=True)
            log_audit(db, "sync", "printer", printer_id, {"slots_synced": len(mk_status.ace_status['slots']), "source": "moonraker_ace"})
            db.commit()
            return {'success': True, 'printer_id': printer_id, 'printer_name': printer.name,
                    'slots_synced': len(mk_status.ace_status['slots']),
                    'slots': mk_status.ace_status['slots'], 'mismatches': []}
        printer, _ = _lock_ams_mutation(db, printer_id, current_user, [], acquired_connection)
        from core.interfaces.inventory_moves import inventory_moves
        inventory_moves().observe_slots(db, printer_id,
            [(s.gate + 1, not s.loaded, None) for s in mk_status.filament_slots], set(), current_user)
        updated_slots = []
        for mmu_slot in mk_status.filament_slots:
            slot_num = mmu_slot.gate + 1
            db_slot = db.query(FilamentSlot).filter(
                FilamentSlot.printer_id == printer_id,
                FilamentSlot.slot_number == slot_num,
            ).first()
            if not db_slot:
                db_slot = FilamentSlot(printer_id=printer_id, slot_number=slot_num)
                db.add(db_slot)
            material_key = (mmu_slot.material or "").upper()
            ftype = FilamentType(slot_filament_value(material_key))
            color_hex = mmu_slot.color_hex[:6] if mmu_slot.color_hex else None
            color_name = mmu_slot.name or mmu_slot.material or None
            if mmu_slot.loaded:
                db_slot.filament_type = FilamentType(slot_filament_value(ftype))
                db_slot.color = color_name
                db_slot.color_hex = color_hex
                db_slot.loaded_at = datetime.now(timezone.utc)
                updated_slots.append({
                    "slot": slot_num, "type": ftype.value, "color": color_name,
                    "color_hex": color_hex, "matched": "mmu_gate"})
            else:
                db_slot.filament_type = FilamentType(slot_filament_value(FilamentType.EMPTY))
                db_slot.color = None
                db_slot.color_hex = None
                updated_slots.append({"slot": slot_num, "type": "EMPTY", "color": None, "empty": True})
        max_slot = len(mk_status.filament_slots)
        db.query(FilamentSlot).filter(
            FilamentSlot.printer_id == printer_id,
            FilamentSlot.slot_number > max_slot,
            FilamentSlot.do_not_feed.is_not(True),  # Feed restrictions outlive gate-count changes.
        ).delete(synchronize_session=False)
        log_audit(db, "sync", "printer", printer_id, {"slots_synced": len(updated_slots), "source": "moonraker_mmu"})
        db.commit()
        return {"success": True, "printer_id": printer_id, "printer_name": printer.name,
                "slots_synced": len(updated_slots), "slots": updated_slots, "mismatches": []}

    if not printer.api_key:
        raise HTTPException(status_code=400, detail="Printer api_key not configured")

    # ---- Bambu AMS sync ----
    if printer.api_type.lower() != "bambu":
        raise HTTPException(status_code=400, detail=f"Sync not supported for {printer.api_type}")

    decrypted_key = crypto.decrypt(printer.api_key)
    if "|" not in decrypted_key:
        raise HTTPException(status_code=400, detail="Invalid api_key format. Expected 'serial|access_code'")

    serial, access_code = decrypted_key.split("|", 1)

    from modules.printers.telemetry.feature_flag import is_v2_enabled

    from core.monitor_observations import fresh_report
    from core.print_attempts import sqlalchemy_runner
    from core.tray_grams import receipt_time
    from modules.printers.bambu_slots import full_ams_slots, latest_complete, named_units, record_reported_units, repair_phantom_slots
    packet = {}
    repair_numbers = None
    received_at = None
    # The one-shot V2 reader only subscribes. The legacy connector requests status on connect.
    if is_rack_printer(printer) or is_v2_enabled():
        from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
        from modules.printers.telemetry.bambu.broker_policy import resolve_bambu_broker_config
        from modules.printers.telemetry.bambu.session import read_status_once
        from modules.printers.telemetry.bambu.status_view import ams_slots_from_section

        endpoint = resolve_bambu_broker_config(
            printer.api_host, printer_id=f"ams-sync-{printer_id}",
        )
        config = BambuAdapterConfig(
            printer_id=f"ams-sync-{printer_id}", serial=serial, access_code=access_code,
            host=endpoint.host, port=endpoint.port, use_tls=endpoint.use_tls,
        )
        try:
            result = read_status_once(config, timeout=20.0)
        except Exception as e:
            log.error(f"Printer connection error (Bambu V2 sync): {e}")
            raise HTTPException(status_code=503, detail="Printer connection error. Check printer IP and credentials.")

        if not result.success:
            raise HTTPException(status_code=503, detail=result.error or "Failed to connect to printer")

        try:
            if (result.section and getattr(result, 'mqtt_retained', None) is False
                    and is_p3c(printer, getattr(result.section, 'printer_type', None), serial=serial)):
                layout = RACK_LAYOUTS['P3C']
            slots = ams_slots_from_section(result.section, layout=layout, received_at=getattr(result, 'received_at', None)) if result.section else []
        except ValueError:
            raise HTTPException(409, "The printer reported conflicting tray positions. Try syncing again.")
        if not layout and result.section and getattr(result, 'mqtt_retained', None) is False:
            packet = result.section.model_dump(exclude_unset=True)
            repair_numbers = full_ams_slots(packet)
            received_at = result.received_at
        bambu_status = SimpleNamespace(ams_slots=slots)
    else:
        try:
            from modules.printers.adapters.bambu import BambuPrinter

            bambu = BambuPrinter(ip=printer.api_host, serial=serial, access_code=access_code)
            if not bambu.connect():
                raise HTTPException(status_code=503, detail="Failed to connect to printer")
            # Poll for AMS data — printers take 5-10s to send first MQTT report
            bambu_status = None
            try:
                for _ in range(20):
                    time.sleep(1)
                    bambu_status = bambu.get_status()
                    if bambu_status.ams_slots:
                        break
            finally:
                # An exception mid-poll must not leave an MQTT session holding a printer slot.
                bambu.disconnect()
            if is_p3c(printer, getattr(bambu_status, 'printer_type', None), serial=serial):
                layout = RACK_LAYOUTS['P3C']
            elif getattr(bambu_status, 'mqtt_retained', None) is False:
                packet = (bambu_status.raw_data or {}).get('print', {})
                received_at = bambu_status.mqtt_received_at

        except ImportError:
            raise HTTPException(status_code=500, detail="bambu_adapter not installed")
        except Exception as e:
            log.error(f"Printer connection error (Bambu sync): {e}")
            raise HTTPException(status_code=503, detail="Printer connection error. Check printer IP and credentials.")
        if layout and (bambu_status.mqtt_retained is not False or not bambu_status.ams_model_fresh):
            raise HTTPException(409, "The printer model changed. Refresh its details and try syncing again.")

    units = named_units(packet)
    complete = bool(full_ams_slots(packet))
    if complete and received_at is not None and fresh_report(False, time.time() - received_at):
        latest_complete(printer_id, receipt_time(received_at))

    def write_units():
        if units and received_at is not None and fresh_report(False, time.time() - received_at):
            record_reported_units(sqlalchemy_runner(db), printer_id, units, complete,
                                  received_at, postgres=db.get_bind().dialect.name == 'postgresql')

    if not bambu_status or not bambu_status.ams_slots:
        # A unit-only delta can restore a position without any tray mutations.
        if units:
            lock_slot_graph(db)
            printer = db.get(Printer, printer_id, with_for_update=True, populate_existing=True)
            if printer is None:
                raise HTTPException(404, "Printer not found")
            if (not check_org_write(current_user, printer.org_id, operate=True)
                    or (printer.api_type, printer.api_host, printer.api_key) != acquired_connection):
                raise HTTPException(409, "Printer settings changed. Try syncing again.")
            write_units()
            db.commit()
        return {"success": True, "printer_id": printer_id, "printer_name": printer.name,
                "slots_synced": 0, "slots": [], "mismatches": [],
                "message": "No AMS data received. Printer may not have an AMS or timed out."}

    if not layout and rack_model_identity(getattr(bambu_status, 'printer_type', None)):
        raise HTTPException(409, "The printer model changed. Refresh its details and try syncing again.")
    # Normalize placeholders before authorization, graph matching or creation.
    trays = [rfid.slot_tray(slot) for slot in bambu_status.ams_slots]
    tags = [t['tag_uid'] for t in trays if t['tag_uid'] and t['tray_type']]
    uuids = [t['tray_uuid'] for t in trays if t['tray_uuid'] and t['tray_type']]
    if len(tags) != len(set(tags)) or len(uuids) != len(set(uuids)):
        raise HTTPException(409, "AMS identities are ambiguous; retry synchronization")
    for tray in trays:
        if tray['tray_uuid']:
            authorize_spool(db.query(Spool).filter(Spool.tray_uuid == tray['tray_uuid']).first())
        if tray['tag_uid']:
            authorize_spool(db.query(Spool).filter(Spool.rfid_tag == tray['tag_uid']).first())

    flush_bambu_inventory(involved_printers)
    try:
        printer, locked_rfid = _lock_ams_mutation(
            db, printer_id, current_user, tags, acquired_connection, uuids, trays)
    except HTTPException:
        if complete:
            log.debug("Dropped AMS unit report for printer %s during manual sync", printer_id)
        raise
    if stored_layout != printer_rack(printer):
        raise HTTPException(409, "The printer model changed. Refresh its details and try syncing again.")
    if layout != stored_layout:
        from core.printer_identity_audit import observe_printer_identity
        observe_printer_identity(db.connection(), printer_id, 'machine_type', 'P3C')
        db.refresh(printer)
    h3c = layout == RACK_LAYOUTS['H3C']
    sealed_rows = locked_rfid.candidates
    known = [rfid.match_id(locked_rfid, tray) for tray in trays if tray['tray_type']]
    known_ids = [spool.id for spool in known if spool is not None]
    if len(known_ids) != len(set(known_ids)):
        raise HTTPException(409, "AMS identities are ambiguous; retry synchronization")
    from core.interfaces.inventory_moves import inventory_moves
    from core.tray_identity import advance, observe, preset_label
    from modules.printers.telemetry.bambu.ams_identity import stored_observation
    # Each slot's spool and observation before departures below clear or replace them.
    previous_slots = {slot.slot_number: (slot.assigned_spool_id, stored_observation(slot.tray_observation))
                      for slot in db.query(FilamentSlot).filter(FilamentSlot.printer_id == printer_id).all()}
    states = inventory_moves().observe_slots(db, printer_id,
        [(s.slot_number, s.empty, t['tag_uid']) for s, t in zip(bambu_status.ams_slots, trays)],
        set(known_ids), current_user,
        trays={s.slot_number: t for s, t in zip(bambu_status.ams_slots, trays)}, h3c=h3c)
    updated_slots = []
    used_candidates = set()
    for ams_slot, tray in zip(bambu_status.ams_slots, trays):
        db_slot = db.query(FilamentSlot).filter(
            FilamentSlot.printer_id == printer_id,
            FilamentSlot.slot_number == ams_slot.slot_number,
        ).first()
        if not db_slot:
            db_slot = FilamentSlot(
                printer_id=printer_id,
                slot_number=ams_slot.slot_number,
            )
            db.add(db_slot)
            db.flush()

        state = states.setdefault(ams_slot.slot_number, advance({}, tray)[0])
        # The normalised reported colour: None for an absent or placeholder colour.
        color_hex = ams_slot.reported_color_hex
        state['reported_color_hex'] = color_hex
        ftype = FilamentType(slot_filament_value(ams_slot.filament_type))
        previous = (db_slot.filament_type, db_slot.color_hex, *previous_slots.get(ams_slot.slot_number, (None, {})))

        if not ams_slot.empty:
            rfid_match = rfid.match_id(locked_rfid, tray)
            candidates, review = [], {}
            bound = False
            if rfid_match is None and (tray['tag_uid'] or tray['tray_uuid']):
                candidates, review = rfid.decide_unknown(sqlalchemy_runner(db), printer.org_id, sealed_rows,
                    tray | {'tray_color': color_hex}, used_candidates, printer.model, printer.machine_type, ams_slot.remaining_percent)
                if candidates:
                    rfid_match = db.get(Spool, candidates[0])
                    used_candidates.add(rfid_match.id)
                    rfid_match.rfid_tag = tray['tag_uid']
                    rfid_match.tray_uuid = tray['tray_uuid']
                    if color_hex is not None:
                        rfid_match.color_hex = color_hex
                    bound = True
                    details = rfid.audit_details(rfid_match.id, tray, printer_id, ams_slot.slot_number, candidates) | review
                    event = log_audit(db, 'inventory.rfid_bound', 'spool', rfid_match.id, details)
                    db.flush()
                    rfid.save_binding(sqlalchemy_runner(db), details, event.id, event.timestamp)
            if rfid_match and not rfid_match.tray_uuid and tray['tray_uuid']:
                rfid_match.tray_uuid = tray['tray_uuid']

            if rfid_match:
                if not bound and not db.query(AuditLog.id).filter(AuditLog.entity_type == 'spool',
                        AuditLog.entity_id == rfid_match.id,
                        AuditLog.action.in_(['inventory.rfid_bound', 'inventory.rfid_created', 'inventory.rfid_identified', 'inventory.rfid_merged'])).first():
                    log_audit(db, 'inventory.rfid_identified', 'spool', rfid_match.id,
                              rfid.audit_details(rfid_match.id, tray, printer_id, ams_slot.slot_number))
                color_name = f"{rfid_match.filament.brand} {rfid_match.filament.name}".strip() if rfid_match.filament else "Unknown"
                slot_color_hex = _slot_color_hex(db, ams_slot, tray, ftype, previous, rfid_match.id)
                db_slot.filament_type = FilamentType(slot_filament_value(ftype))
                db_slot.color = color_name
                db_slot.color_hex = slot_color_hex
                assign_slot(db, db_slot, rfid_match.id, current_user)
                db_slot.spool_confirmed = True
                db_slot.loaded_at = datetime.now(timezone.utc)
                rfid_match.location_printer_id = printer_id
                rfid_match.location_slot = ams_slot.slot_number
                rfid_match.storage_location = None
                rfid.accept_measurement(db, rfid_match, printer, ams_slot.remaining_percent, ams_slot.slot_number)
                updated_slots.append({
                    "slot": ams_slot.slot_number, "type": ftype.value, "color": color_name,
                    "color_hex": slot_color_hex, "spool_id": rfid_match.id,
                    "rfid": tray["tag_uid"], "tray_uuid": rfid_match.tray_uuid,
                    "matched": "rfid_bound" if bound else "rfid",
                    "remaining_percent": state["remaining"],
                })
                continue

            if (tray['tag_uid'] or tray['tray_uuid']) and not rfid_match:
                import uuid
                from core.material_identity import canonical_reported_material
                material = canonical_reported_material(ams_slot.filament_type) or ftype.value
                sub_brand = ams_slot.sub_brand or ams_slot.filament_type
                library_entry = db.query(FilamentLibrary).filter(
                    FilamentLibrary.brand == "Bambu Lab",
                    FilamentLibrary.name == sub_brand,
                    FilamentLibrary.material == material,
                ).first()
                if not library_entry:
                    sub_brand = ams_slot.sub_brand or ams_slot.filament_type
                    existing = db.query(FilamentLibrary).filter(
                        FilamentLibrary.brand == "Bambu Lab",
                        FilamentLibrary.name == sub_brand,
                        FilamentLibrary.material == material,
                    ).first()
                    if existing:
                        library_entry = existing
                    else:
                        sub_brand = ams_slot.sub_brand or ams_slot.filament_type
                        new_lib = FilamentLibrary(
                            brand="Bambu Lab", name=sub_brand,
                            material=material, color_hex=color_hex,
                        )
                        db.add(new_lib)
                        db.flush()
                        library_entry = new_lib

                try:
                    new_id = rfid.create_session_spool(db,
                        filament_id=library_entry.id, qr_code=f"SPL-{uuid.uuid4().hex[:8].upper()}",
                        tag=tray["tag_uid"], tray_uuid=tray["tray_uuid"],
                        color_name=rfid.color_name(tray), color_hex=color_hex, org_id=printer.org_id)
                except IntegrityError as exc:
                    db.rollback()
                    if getattr(exc.orig, "sqlstate", None) == "23505" or getattr(exc.orig, "sqlite_errorcode", None) == 2067:
                        raise HTTPException(409, "Spool association changed; retry synchronization") from None
                    raise
                new_spool = db.get(Spool, new_id)
                rfid.accept_measurement(db, new_spool, printer, ams_slot.remaining_percent, ams_slot.slot_number)
                log_audit(db, "inventory.rfid_created", "spool", new_spool.id,
                          rfid.audit_details(new_spool.id, tray, printer_id, ams_slot.slot_number) | review)
                color_name = f"{library_entry.brand} {library_entry.name}".strip()
                slot_color_hex = _slot_color_hex(db, ams_slot, tray, ftype, previous, new_spool.id)
                db_slot.filament_type = FilamentType(slot_filament_value(ftype))
                db_slot.color = color_name
                db_slot.color_hex = slot_color_hex
                assign_slot(db, db_slot, new_spool.id, current_user)
                db_slot.spool_confirmed = True
                db_slot.loaded_at = datetime.now(timezone.utc)
                updated_slots.append({
                    "slot": ams_slot.slot_number, "type": ftype.value, "color": color_name,
                    "color_hex": slot_color_hex, "spool_id": new_spool.id,
                    "rfid": tray["tag_uid"], "tray_uuid": new_spool.tray_uuid, "matched": "rfid_auto_created",
                    "possible_duplicate_spool_ids": review.get("possible_duplicate_spool_ids", []),
                })
                continue

            from core.tray_identity import decode, preset_label
            spool = db_slot.assigned_spool
            color_name = f"{spool.filament.brand} {spool.filament.name}".strip() if spool and spool.filament else preset_label(state)
            slot_color_hex = _slot_color_hex(db, ams_slot, tray, ftype, previous, None)
            db_slot.filament_type = FilamentType(slot_filament_value(ftype))
            db_slot.color = color_name
            db_slot.color_hex = slot_color_hex
            db_slot.loaded_at = datetime.now(timezone.utc)
            updated_slots.append({
                "slot": ams_slot.slot_number, "type": ftype.value, "color": color_name,
                "color_hex": slot_color_hex, "matched": "spool" if spool else "preset",
                "remaining_percent": None,
            })
        else:
            db_slot.color = None
            db_slot.color_hex = None
            updated_slots.append({
                "slot": ams_slot.slot_number, "type": db_slot.filament_type.value,
                "color": None, "empty": True,
            })

    # Decisions were made against the original graph; save them after destinations.
    db.flush()
    for number, state in states.items():
        db_slot = db.query(FilamentSlot).filter_by(printer_id=printer_id, slot_number=number).one()
        if layout:
            state['ams_unit'] = layout.unit
        observe(sqlalchemy_runner(db), db_slot.id, state, db_slot.assigned_spool_id)
        db.refresh(db_slot)

    mismatches = []
    for db_slot in db.query(FilamentSlot).filter(FilamentSlot.printer_id == printer_id).all():
        if db_slot.assigned_spool_id and db_slot.assigned_spool:
            spool = db_slot.assigned_spool
            if spool.filament:
                spool_hex = (spool.filament.color_hex or "").lower().replace("#", "")
                slot_hex = (db_slot.color_hex or "").lower().replace("#", "")
                mismatch = False
                mismatch_reason = []
                if spool_hex and slot_hex and spool_hex != slot_hex:
                    try:
                        r1, g1, b1 = int(spool_hex[0:2], 16), int(spool_hex[2:4], 16), int(spool_hex[4:6], 16)
                        r2, g2, b2 = int(slot_hex[0:2], 16), int(slot_hex[2:4], 16), int(slot_hex[4:6], 16)
                        distance = ((r1-r2)**2 + (g1-g2)**2 + (b1-b2)**2) ** 0.5
                        if distance > 60:
                            mismatch = True
                            mismatch_reason.append(f"Color: spool={spool_hex}, slot={slot_hex}")
                    except Exception as e:
                        log.debug(f"Failed to compute color distance: {e}")
                from core.tray_identity import decode
                if mismatch and not spool.rfid_tag and not decode(db_slot.tray_observation).get('confirmation_id'):
                    db_slot.spool_confirmed = False
                    mismatches.append({
                        "slot_number": db_slot.slot_number,
                        "assigned_spool_id": spool.id,
                        "reasons": mismatch_reason,
                    })

    log_audit(db, "sync", "printer", printer_id, {"slots_synced": len(updated_slots), "mismatches": len(mismatches)})
    if repair_numbers and received_at is not None and fresh_report(False, time.time() - received_at):
        db.flush()
        repair_phantom_slots(sqlalchemy_runner(db), printer_id, repair_numbers)
    # A newer complete receipt can arrive while this sync updates the trays.
    write_units()
    db.commit()
    return {
        "success": True, "printer_id": printer_id, "printer_name": printer.name,
        "slots_synced": len(updated_slots), "slots": updated_slots, "mismatches": mismatches,
    }
