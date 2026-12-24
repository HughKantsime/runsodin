"""Printer CRUD routes — create, read, update, delete, filament slots, test-connection, bulk-update."""
from core.base import FilamentType, slot_filament_value
from core.printer_maintenance import enrich_maintenance
from modules.inventory.services import assign_slot, enrich_catalogue_slots, reported_slot
from core.printer_live_values import enrich_live_values
from core.printer_display_facts import enrich_printer_facts, printer_status_query, visible_printer_list_query

from datetime import datetime, timezone
from typing import List, Optional
import json
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel as PydanticBaseModel
from sqlalchemy import and_, func, or_, text
from sqlalchemy.orm import Session, defer
from sqlalchemy.exc import OperationalError

from core.display_names import name_printers, human_name
from core.db import get_db
from core.dependencies import get_current_user, log_audit
from core.rbac import (
    AGENT_READ_SCOPE, AGENT_WRITE_SCOPE, check_org_access, check_org_write, get_org_scope, require_org_write,
    require_action, require_any_scope, require_role, should_filter_org,
)
import core.crypto as crypto
from modules.printers.anycubic_crud import validate_credentials, prepare_update_credentials
from modules.printers.bambu_chamber_camera import drop_unchanged_marker
from modules.printers.connection_reasons import (
    AUTH, NOT_THIS_TYPE, UNKNOWN, failed, reason_for_exception, reason_for_http_status,
)
from modules.printers.moonraker_controls import enrich_controls
from modules.printers.firmware import enrich_detail
from modules.printers.services import bambu_tray_counts, raise3d_connection, apply_printer_updates, prepare_rack_slot_count, printer_write_targets
from modules.printers.models import Printer, FilamentSlot
from modules.printers.slot_feed_policy import POLICY_FIELDS, policy_change, refuse_delete_while_flagged, slots_removable_by_count
from modules.printers.schemas import (
    PrinterCreate, PrinterUpdate, PrinterResponse, PrinterDetailResponse, FilamentSlotUpdate, FilamentSlotResponse,
)
from modules.printers.support_levels import enrich_response_opt_ins, matches_protocol_target, printer_type_for_write
from modules.printers.ledger_display import enrich_printers, ensure_local_filaments
from modules.printers.camera_urls import camera_url_for_storage, masked_camera_url
from modules.printers.route_utils import TestConnectionRequest, _check_ssrf_blocklist, check_saved_probe

log = logging.getLogger("odin.api")
router = APIRouter()

@router.get("/printers", response_model=List[PrinterResponse], tags=["Printers"])
def list_printers(
    active_only: bool = False,
    tag: Optional[str] = None,
    org_id: Optional[int] = None,
    # Stacked auth (Phase 2 canonical read shape) — viewer floor for JWT,
    # admin/agent:write/agent:read or the legacy resource-specific read scope.
    current_user: dict = Depends(require_role("viewer")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE, AGENT_READ_SCOPE, "read:printers")),
    db: Session = Depends(get_db),
):
    """List all printers, optionally filtered by tag and org."""
    query = visible_printer_list_query(db, current_user, org_id)
    if active_only or current_user.get("_auth_kind") == "display":
        query = query.filter(Printer.is_active.is_(True))
    printers = query.order_by(Printer.display_order, Printer.id).all()
    if tag:
        printers = [p for p in printers if p.tags and tag in p.tags]
    from modules.printers.fleet_status import printer_list_settings
    settings = printer_list_settings(db, printers)
    enrich_live_values(db, printers, current_user, settings)
    enrich_controls(db, printers, settings)
    enrich_response_opt_ins(db, printers, settings)
    rows = enrich_catalogue_slots(db, name_printers(db, printers, current_user), current_user)
    enrich_maintenance(db, rows, settings)
    return enrich_printers(enrich_printer_facts(db, rows, current_user, settings=settings))

@router.get("/printers/tags", tags=["Printers"])
def list_all_tags(db: Session = Depends(get_db), current_user: dict = Depends(require_role("viewer", scope="read:printers"))):
    """Get all unique tags across all printers."""
    query = db.query(Printer).filter(Printer.tags.isnot(None))
    org = get_org_scope(current_user)
    if should_filter_org(current_user, org):
        query = query.filter((Printer.org_id == org) | Printer.org_id.is_(None) | Printer.shared.is_(True))
    printers = query.all()
    tags = set()
    for p in printers:
        if p.tags:
            tags.update(p.tags)
    return sorted(tags)


@router.post("/printers", response_model=PrinterResponse, status_code=status.HTTP_201_CREATED, tags=["Printers"])
def create_printer(
    printer: PrinterCreate,
    current_user: dict = Depends(require_action("printers.add", scope="write:printers")), db: Session = Depends(get_db)
):
    """Create a new printer."""
    if printer.api_host:
        _check_ssrf_blocklist(printer.api_host)
        from core.webhook_utils import normalize_device_host
        printer.api_host = normalize_device_host(printer.api_host)
    camera_url = camera_url_for_storage(printer.camera_url, printer.api_type) if printer.camera_url else None

    existing = db.query(Printer).filter(Printer.name == printer.name).first()
    if existing:
        raise HTTPException(status_code=400, detail=f"Printer '{printer.name}' already exists")

    validate_credentials(printer.api_type, printer.api_key)

    encrypted_api_key = None
    if hasattr(printer, 'api_key') and printer.api_key:
        encrypted_api_key = crypto.encrypt(printer.api_key)

    from modules.printers.services import create_printer_record
    db_printer = create_printer_record(db,
        name=printer.name,
        nickname=printer.nickname if (printer.nickname or '').strip() else None,
        model=printer.model, machine_type=printer.machine_type if printer.api_type == 'bambu' else None,
        slot_count=printer.slot_count,
        is_active=printer.is_active,
        bed_clear_minutes=printer.bed_clear_minutes,
        wait_for_plate_clear=printer.wait_for_plate_clear,
        api_type=printer.api_type,
        api_host=printer.api_host,
        api_key=encrypted_api_key,
        tags=printer.tags, timelapse_enabled=printer.timelapse_enabled,
        shared=getattr(printer, 'shared', False),
        org_id=current_user.get("group_id") if current_user else None,
        bed_x_mm=printer.bed_x_mm, bed_y_mm=printer.bed_y_mm,
        # Without a URL the model default applies (Bambu printers have a built-in camera).
        **({"camera_url": camera_url, "camera_enabled": True} if camera_url else {}),
    )

    for i in range(1, printer.slot_count + 1):
        slot_data = None
        if printer.initial_slots:
            slot_data = next((s for s in printer.initial_slots if s.slot_number == i), None)

        slot = FilamentSlot(
            printer_id=db_printer.id,
            slot_number=i,
            filament_type=FilamentType(slot_filament_value(slot_data.filament_type if slot_data else None)),
            color=slot_data.color if slot_data else None,
            color_hex=slot_data.color_hex if slot_data else None,
        )
        db.add(slot)

    db.flush()
    db.refresh(db_printer)
    log_audit(db, "printer.created", "printer", db_printer.id,
              {"name": db_printer.name, "api_type": db_printer.api_type})
    db.commit()
    db.refresh(db_printer)

    if camera_url:
        try:
            from modules.printers.route_utils import sync_go2rtc_config
            sync_go2rtc_config(db)
        except Exception as e:
            log.debug(f"Failed to sync go2rtc config: {e}")
    enrich_response_opt_ins(db, [db_printer])
    db_printer.org_write_allowed = check_org_write(current_user, db_printer.org_id)
    return db_printer


class ReorderPrintersRequest(PydanticBaseModel):
    printer_ids: List[int] = []


@router.post("/printers/reorder", tags=["Printers"])
def reorder_printers(
    data: ReorderPrintersRequest,
    current_user: dict = Depends(require_action("printers.reorder", scope="write:printers")), db: Session = Depends(get_db)
):
    """Update printer display order."""
    printer_ids = data.printer_ids
    if len(set(printer_ids)) != len(printer_ids):
        raise HTTPException(status_code=400, detail="Printer IDs must be unique")
    printers = db.query(Printer).filter(Printer.id.in_(printer_ids)).all()
    _, skipped = printer_write_targets(printers, len(printer_ids), current_user)
    if skipped:
        raise HTTPException(403, skipped[0]["detail"])
    for idx, printer_id in enumerate(printer_ids):
        db.execute(
            text("UPDATE printers SET display_order = :order WHERE id = :id"),
            {"order": idx, "id": printer_id}
        )
    db.commit()
    return {"success": True, "order": printer_ids}


# Static route registered before /printers/{printer_id} to prevent FastAPI
# from treating "live-status" as a printer_id integer.
@router.get("/printers/live-status", tags=["Printers"])
def get_all_printers_live_status_early(
    current_user: dict = Depends(require_role("viewer", scope="read:printers")),
    db: Session = Depends(get_db),
):
    """Return the latest values ODIN's monitors hold for each printer."""
    from modules.printers.fleet_status import stored_fleet_status
    # Match monitor discovery. Only Bambu accepts legacy NULL types/active flags
    # and requires a nonempty stored key. The fleet reader needs no credentials.
    bambu = and_(func.lower(func.coalesce(Printer.api_type, 'bambu')) == 'bambu',
                 Printer.is_active.is_not(False), Printer.api_key != '')
    other = and_(Printer.api_type.in_(('moonraker', 'prusalink', 'elegoo', 'elegoo_cc2',
                                       'octoprint', 'ultimaker', 'raise3d', 'anycubic_lan')), Printer.is_active.is_(True))
    monitored = and_(Printer.api_host.is_not(None), or_(bambu, other))
    query = visible_printer_list_query(db, current_user).filter(monitored).options(defer(Printer.api_key))
    return stored_fleet_status(db, query.all(), current_user)


@router.get("/printers/{printer_id}", response_model=PrinterDetailResponse, tags=["Printers"])
def get_printer(
    printer_id: int,
    current_user: dict = Depends(require_role("viewer")),
    _agent_scope: dict = Depends(
        require_any_scope("admin", AGENT_WRITE_SCOPE, AGENT_READ_SCOPE, "read:printers")
    ),
    db: Session = Depends(get_db),
):
    printer = printer_status_query(db).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    if not check_org_access(current_user, printer.org_id) and not printer.shared:
        raise HTTPException(status_code=404, detail="Printer not found")
    enrich_live_values(db, [printer], current_user)
    enrich_controls(db, [printer])
    enrich_response_opt_ins(db, [printer])
    from modules.jobs.services import real_print_times
    history = real_print_times.factors(db, [printer_id])
    plan = real_print_times.load(db, [printer_id], history=history)
    rows = enrich_maintenance(db, enrich_catalogue_slots(db, name_printers(db, [printer], current_user), current_user))
    detail = enrich_printers(enrich_printer_facts(db, rows, current_user, print_plan=plan))[0]
    return enrich_detail(db, PrinterDetailResponse.with_times(detail, history.get(printer_id), plan.times is not None))


@router.patch("/printers/{printer_id}", response_model=PrinterResponse, tags=["Printers"])
def update_printer(
    printer_id: int,
    updates: PrinterUpdate,
    current_user: dict = Depends(require_action("printers.edit", scope="write:printers")), db: Session = Depends(get_db)
):
    """Update a printer."""
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    require_org_write(current_user, printer.org_id, "printer")

    update_data = updates.model_dump(exclude_unset=True)
    if 'api_type' in update_data:
        update_data['api_type'] = printer_type_for_write(update_data['api_type'], current=printer.api_type)
    if update_data.get('api_type', printer.api_type) != 'bambu':
        update_data.pop('machine_type', None)
    rack = prepare_rack_slot_count(printer, update_data)
    if 'slot_count' in update_data and update_data['slot_count'] != printer.slot_count:
        ensure_local_filaments(printer_id)

    prepare_update_credentials(update_data, printer.api_type, printer.api_host)

    if 'api_host' in update_data and update_data['api_host']:
        _check_ssrf_blocklist(update_data['api_host'])
        from core.webhook_utils import normalize_device_host
        update_data['api_host'] = normalize_device_host(update_data['api_host'])
    drop_unchanged_marker(update_data, printer)
    if 'camera_url' in update_data:
        from modules.printers.route_utils import resolve_masked_camera_url
        # GET returns the effective URL masked (stored, or generated from the
        # printer's credentials), so masked values resolve against that.
        from modules.printers.route_utils import effective_camera_url, camera_url_is_masked
        effective = effective_camera_url(printer)
        incoming = update_data['camera_url']
        resolved = resolve_masked_camera_url(incoming, effective)
        if not printer.camera_url and camera_url_is_masked(incoming) and resolved is not None:
            # The generated camera (Bambu access code) is derived at read time; a masked
            # edit would freeze the access code into camera_url.
            raise HTTPException(status_code=400, detail="This camera comes from the printer's access code; "
                                "enter a full camera URL to override it")
        if incoming and resolved is None:
            # The masked URL from GET sent back unchanged: keep the stored value.
            del update_data['camera_url']
        elif resolved:
            update_data['camera_url'] = camera_url_for_storage(resolved, update_data.get('api_type', printer.api_type))
            update_data['camera_enabled'] = True
        elif printer.camera_url:
            update_data['camera_enabled'] = False
        else:
            del update_data['camera_url']

    if (update_data.get('api_type') == 'bambu' and not matches_protocol_target(printer.api_type, 'bambu')
            and 'camera_url' not in update_data and printer.camera_url
            and (masked_camera_url(printer.camera_url) or '').lower().startswith(('http://', 'https://'))):
        raise HTTPException(400, "Clear the HTTP camera address or enter an rtsp:// or rtsps:// address for this Bambu printer.")

    if 'api_key' in update_data and update_data['api_key']:
        update_data['api_key'] = crypto.encrypt(update_data['api_key'])

    if 'slot_count' in update_data and update_data['slot_count'] != printer.slot_count:
        new_count = update_data['slot_count']
        # slot_count covers the four-tray slots 1-16 only. AMS HT slots (17+)
        # come from AMS sync and are never created or deleted by slot_count.
        from modules.printers.telemetry.bambu.ams_identity import AMS_HT_FIRST_SLOT
        current_slots = {s.slot_number: s for s in printer.filament_slots if s.slot_number < AMS_HT_FIRST_SLOT}
        current_count = len(current_slots)

        bambu = 'bambu' in (printer.api_type, update_data.get('api_type'))
        if new_count < current_count or (bambu and new_count < (printer.slot_count or 0)):
            for slot in slots_removable_by_count(db, printer.id, new_count, AMS_HT_FIRST_SLOT,
                                                 new_api_type=update_data.get('api_type')):
                db.delete(slot)
        if rack or new_count > current_count:
            for i in range(1 if rack or bambu else current_count + 1, new_count + 1):
                if i not in current_slots:
                    slot = FilamentSlot(
                        printer_id=printer.id,
                        slot_number=i,
                        filament_type=FilamentType(slot_filament_value(FilamentType.EMPTY)),
                    )
                    db.add(slot)

    from modules.organizations.services import printer_edit_warnings
    training_warnings = printer_edit_warnings(db, printer, update_data)
    changed_fields = apply_printer_updates(printer, update_data)

    log_audit(db, "printer.updated", "printer", printer_id,
              {"fields": changed_fields, "fields_mean": "changed"})
    db.commit()
    printer = printer_status_query(db).populate_existing().filter(Printer.id == printer_id).one()

    printer.training_warnings = training_warnings
    if 'camera_url' in update_data:
        try:
            from modules.printers.route_utils import sync_go2rtc_config
            sync_go2rtc_config(db)
        except Exception as e:
            log.debug(f"Failed to sync go2rtc config: {e}")

    enrich_controls(db, [printer])
    enrich_response_opt_ins(db, [printer])
    printer.org_write_allowed = check_org_write(current_user, printer.org_id)
    return printer


@router.delete("/printers/{printer_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["Printers"])
def delete_printer(printer_id: int, current_user: dict = Depends(require_action("printers.delete", scope="write:printers")), db: Session = Depends(get_db)):
    """Delete a printer."""
    from modules.printers.printer_deletion import delete_printer as delete
    return delete(db, printer_id, current_user)


# Filament Slots

@router.get("/printers/{printer_id}/slots", response_model=List[FilamentSlotResponse], tags=["Filament"])
def list_filament_slots(printer_id: int, current_user: dict = Depends(require_role("viewer", scope="read:printers")), db: Session = Depends(get_db)):
    """List filament slots for a printer."""
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer or (not check_org_access(current_user, printer.org_id) and not printer.shared):
        raise HTTPException(status_code=404, detail="Printer not found")
    enriched = enrich_printers(enrich_catalogue_slots(db, [printer], current_user))[0]
    return enriched.filament_slots if hasattr(enriched, "filament_slots") else printer.filament_slots


@router.patch("/printers/{printer_id}/slots/{slot_number}", response_model=FilamentSlotResponse, tags=["Filament"])
def update_filament_slot(
    printer_id: int, slot_number: int, updates: FilamentSlotUpdate,
    current_user: dict = Depends(require_action("printers.slots", scope="write:printers")), db: Session = Depends(get_db)
):
    """Update a filament slot (e.g., load new filament)."""
    printer = db.query(Printer).filter(Printer.id == printer_id).first()
    if not printer:
        raise HTTPException(status_code=404, detail="Printer not found")
    # Loading filament is operating the printer, not configuring it.
    require_org_write(current_user, printer.org_id, "printer", operate=True)
    slot = db.query(FilamentSlot).filter_by(printer_id=printer_id, slot_number=slot_number).first()
    if not slot:
        raise HTTPException(status_code=404, detail="Filament slot not found")
    values = updates.model_dump(exclude_unset=True)
    slot_fields = set(values) - POLICY_FIELDS
    policy = policy_change(db, slot, values, current_user)
    if policy:
        log_audit(db, 'filament_slot.feed_policy', 'filament_slot', slot.id, policy)
    if slot_fields:
        ensure_local_filaments(printer_id)
    if 'assigned_spool_id' in values:
        assign_slot(db, slot, values.pop('assigned_spool_id'), current_user)
    before = slot.filament_type, slot.color, slot.color_hex
    # Until the first poll after upgrade, only the saved ACE report knows the exact type.
    label = slot.reported_type
    if "filament_type" in values and label is None and printer.ace_status:
        label = reported_slot(slot)[0]
    for field, value in values.items():
        setattr(slot, field, FilamentType(slot_filament_value(value)) if field == "filament_type" else value)
    if slot_fields and slot.filament_type == FilamentType.EMPTY:
        slot.color = slot.color_hex = slot.spoolman_spool_id = slot.edited_at = None
        assign_slot(db, slot, None, current_user)
        slot.spool_confirmed = False
    # Selecting plain PLA can narrow a PLA-SILK report even though both store as PLA.
    elif before != (slot.filament_type, slot.color, slot.color_hex) or (
            "filament_type" in values and slot.edited_at is None and label and str(label).upper().replace("-", "_") != slot.filament_type):
        slot.edited_at = datetime.now(timezone.utc).replace(tzinfo=None)
    slot.loaded_at = datetime.now(timezone.utc) if slot_fields else slot.loaded_at
    db.commit()
    db.refresh(slot)
    return slot


# Overlay (public, no auth)

from modules.printers.routes_overlay import router as overlay_router, get_overlay_data
from core.controlled_overlay import protect_overlay
protect_overlay(overlay_router)
router.include_router(overlay_router)


# Bulk Update

@router.post("/printers/bulk-update", tags=["Printers"])
async def bulk_update_printers(body: dict, current_user: dict = Depends(require_role("admin", scope="write:printers")), db: Session = Depends(get_db)):
    """Atomically process unique authorized printers; affected counts targets."""
    ids = body.get("printer_ids")
    action = body.get("action")
    if (not isinstance(ids, list) or not ids or len(ids) > 1000
            or any(type(pid) is not int or pid <= 0 or pid > 2147483647 for pid in ids)):
        raise HTTPException(400, "A list of 1 to 1000 positive printer IDs is required")
    if action not in ("enable", "disable", "add_tag"):
        raise HTTPException(400, "Invalid bulk action")
    tag = body.get("tag")
    if action == "add_tag":
        if not isinstance(tag, str) or not tag.strip() or len(tag.strip()) > 128:
            raise HTTPException(400, "A tag of 1 to 128 characters is required")
        tag = tag.strip()
    ids = sorted(set(ids))
    try:
        # SQLite has no row locks. Acquire its writer boundary before reading
        # ownership, then refresh any identity-map entries. No device I/O occurs.
        if db.bind.dialect.name == "sqlite":
            db.execute(text("UPDATE printers SET name=name WHERE id=:id"), {"id": ids[0]})
        printers = (db.query(Printer).filter(Printer.id.in_(ids)).order_by(Printer.id)
                    .with_for_update(nowait=True).populate_existing().all())
        writable, skipped = printer_write_targets(printers, len(ids), current_user)
        # Validate every stored value before modifying any target.
        copied_tags = {}
        if action == "add_tag":
            for printer in writable:
                tags = printer.tags
                if tags is None:
                    tags = []
                if not isinstance(tags, list) or any(not isinstance(value, str) for value in tags):
                    raise HTTPException(409, "Printer tags require repair before bulk updates")
                copied_tags[printer.id] = list(tags)
        for printer in writable:
            if action == "add_tag":
                tags = copied_tags[printer.id]
                if tag not in tags:
                    printer.tags = tags + [tag]
            else:
                printer.is_active = action == "enable"
        db.commit()
        result = {"status": "ok", "affected": len(writable)}
        if skipped:
            result["skipped"] = skipped
        return result
    except OperationalError as exc:
        db.rollback()
        if getattr(exc.orig, "sqlstate", None) == "55P03" or getattr(exc.orig, "sqlite_errorcode", None) in (5, 6, 517):
            raise HTTPException(409, "Printer updates are busy; retry") from None
        raise HTTPException(503, "Printer update could not be completed") from None
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        # Includes corrupt stored JSON and commit failures; never echo stored data.
        raise HTTPException(503, "Printer update could not be completed") from None


@router.post("/printers/test-connection", tags=["Printers"])
def test_printer_connection(request: TestConnectionRequest, current_user: dict = Depends(require_action("printers.edit", scope="write:printers")), db: Session = Depends(get_db)):
    """Test connection to a printer without saving.

    A failure is {success: False, error, reason}: `reason` is one of
    connection_reasons.REASONS, derived from what the test observed and
    "unknown" when the protocol cannot tell. No message carries the address,
    serial or credential.
    """
    try:
        resolved = _check_ssrf_blocklist(request.api_host)
    except HTTPException as exc:
        # ITAR mode's refusal stays an HTTP 400 that says why, as released in 2.2.1.
        from core.webhook_utils import ITAR_DEVICE_REFUSAL
        if exc.detail == ITAR_DEVICE_REFUSAL:
            raise
        # blocked_address when policy refused it, unreachable when the name did not resolve.
        return failed(reason_for_exception(exc.__cause__), "ODIN cannot use this printer address.")
    check_saved_probe(db, request.api_host, resolved, request.api_type)
    api_type = request.api_type.lower()

    if api_type == "bambu":
        if not request.serial or not request.access_code:
            raise HTTPException(status_code=400, detail="Serial and access_code required for Bambu printers")

        from modules.printers.telemetry.feature_flag import is_v2_enabled
        if is_v2_enabled():
            from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
            from modules.printers.telemetry.bambu.broker_policy import resolve_bambu_broker_config
            from modules.printers.telemetry.bambu.session import read_status_once

            endpoint = resolve_bambu_broker_config(request.api_host, printer_id="crud-test")
            config = BambuAdapterConfig(
                printer_id="crud-test", probe_model=True,
                serial=request.serial,
                host=endpoint.host,
                port=endpoint.port,
                use_tls=endpoint.use_tls,
                access_code=request.access_code,
            )
            try:
                result = read_status_once(config, timeout=8.0)
            except Exception as e:
                log.warning("Bambu V2 test-connection failed: %s", e)
                return failed(reason_for_exception(e), "Connection failed. Check IP, serial, and access code.")
            if not result.success:
                return failed(result.reason or UNKNOWN, result.error or "Failed to connect.")
            view = result.view
            section = result.section
            try:
                from modules.printers.printer_models import normalize_model_name
                detected_model = normalize_model_name("bambu", view.printer_type, serial=request.serial)
            except Exception:
                detected_model = None
            return {
                "success": True, "state": view.state,
                "bed_temp": view.bed_temp, "nozzle_temp": view.nozzle_temp,
                **bambu_tray_counts(section.model_dump(exclude_unset=True) if section else {}, detected_model), "model": detected_model,
            }

        # Legacy path
        try:
            from modules.printers.adapters.bambu import BambuPrinter
            bambu = BambuPrinter(ip=request.api_host, serial=request.serial, access_code=request.access_code)
            if not bambu.connect():
                return failed(getattr(bambu, "connect_failure", None) or UNKNOWN,
                              "Failed to connect. Check IP, serial, and access code.")
            try:
                time.sleep(2)
                bambu_status = bambu.get_status()
            finally:
                bambu.disconnect()  # never leave the test session holding a printer MQTT slot
            try:
                from modules.printers.printer_models import normalize_model_name
                detected_model = normalize_model_name("bambu", bambu_status.printer_type, serial=request.serial)
            except Exception:
                detected_model = None
            return {
                "success": True, "state": bambu_status.state.value,
                "bed_temp": bambu_status.bed_temp, "nozzle_temp": bambu_status.nozzle_temp,
                **bambu_status.ams_counts, "model": detected_model,
            }
        except ImportError:
            raise HTTPException(status_code=500, detail="bambu_adapter not installed")
        except Exception as e:
            log.warning("Bambu test-connection failed: %s", e)
            return failed(reason_for_exception(e), "Connection failed. Check IP, serial, and access code.")

    elif api_type == "moonraker":
        import httpx as httpx_client
        from modules.printers.route_utils import pinned_device_get
        answered = False
        try:
            r = pinned_device_get(httpx_client, f"http://{request.api_host}/printer/info", timeout=5)  # nosemgrep: python.django.security.injection.tainted-url-host.tainted-url-host -- verified safe — admin-gated by require_role and SSRF-checked by _check_ssrf_blocklist (or setup-locked)
            answered = True
            if r.status_code == 200:
                info = r.json().get("result", {})
                detected_model = None
                try:
                    cfg_r = pinned_device_get(httpx_client, f"http://{request.api_host}/server/config", timeout=3)  # nosemgrep: python.django.security.injection.tainted-url-host.tainted-url-host -- verified safe — admin-gated by require_role and SSRF-checked by _check_ssrf_blocklist (or setup-locked)
                    if cfg_r.status_code == 200:
                        kinematics = (
                            cfg_r.json().get("result", {}).get("config", {}).get("printer", {}).get("kinematics", "") or ""
                        )
                        if kinematics.lower() == "corexy":
                            detected_model = "Voron"
                except Exception as e:
                    log.debug(f"Failed to detect Moonraker kinematics: {e}")
                if detected_model is None:
                    try:
                        hostname = (info.get("hostname") or "").lower()
                        if "voron" in hostname:
                            detected_model = "Voron"
                        elif "trident" in hostname:
                            detected_model = "Voron Trident"
                        elif "switchwire" in hostname:
                            detected_model = "Voron Switchwire"
                        elif "v0" in hostname:
                            detected_model = "Voron V0"
                    except Exception as e:
                        log.debug(f"Failed to detect model from hostname: {e}")
                return {"success": True, "state": info.get("state", "unknown"), "bed_temp": 0, "nozzle_temp": 0, "ams_slots": 0, "model": detected_model}
            return failed(reason_for_http_status(r.status_code), f"Moonraker returned HTTP {r.status_code}")
        except Exception as e:
            log.warning("Moonraker test-connection failed: %s", e)
            # After an answer, the only thing left to fail is a 200 body that is not Moonraker's JSON.
            return failed(NOT_THIS_TYPE if answered else reason_for_exception(e),
                          "Connection failed. Check printer IP and Moonraker configuration.")

    elif api_type == "prusalink":
        from modules.printers.route_utils import prusalink_test_get
        try:
            r = prusalink_test_get(request.api_host, request.api_key)
            if r.status_code == 200:
                # Official PrusaLink Version schema defines `printer` as a
                # software-version string, not a hardware-model identifier.
                return {"success": True, "state": "connected", "bed_temp": 0, "nozzle_temp": 0, "ams_slots": 0, "model": None}
            return failed(reason_for_http_status(r.status_code), f"PrusaLink returned HTTP {r.status_code}")
        except Exception as e:
            log.warning("PrusaLink test-connection failed")
            return failed(reason_for_exception(e), "Connection failed. Check printer IP and PrusaLink configuration.")

    elif api_type == "octoprint":
        from modules.printers.route_utils import octoprint_test_get
        if not request.api_key:
            return failed(UNKNOWN, "OctoPrint needs an application key.")  # nothing was sent
        try:
            r = octoprint_test_get(request.api_host, request.api_key)
            if r.status_code == 200:
                # GET /api/version identifies the server, not the printer: never guess a model.
                return {"success": True, "state": "connected", "bed_temp": 0, "nozzle_temp": 0, "ams_slots": 0, "model": None}
            if r.status_code in (401, 403):
                return failed(AUTH, "OctoPrint rejected the application key.")
            return failed(reason_for_http_status(r.status_code), f"OctoPrint returned HTTP {r.status_code}")
        except Exception as e:
            log.warning("OctoPrint test-connection failed")
            return failed(reason_for_exception(e), "Connection failed. Check printer IP and OctoPrint configuration.")

    elif api_type == "elegoo_cc2":
        from modules.printers.adapters.elegoo_cc2 import test_connection
        return test_connection(request.api_host, request.serial, request.access_code)
    elif api_type == "raise3d":
        return raise3d_connection(request.api_host, request.api_key)
    elif api_type == "ultimaker":
        from modules.printers.adapters.ultimaker import UltimakerPrinter
        try:
            info, answer = UltimakerPrinter(request.api_host).probe_system()
        except Exception:
            log.warning("Ultimaker test-connection failed")
            info, answer = None, None
        if info is None:
            # The adapter reports read failure, timeout, refusal and a blocked destination as "no answer",
            # so only an answer that is not an Ultimaker's (404, or 200 without its fields) is known.
            return failed(NOT_THIS_TYPE if answer in (200, 404) else UNKNOWN,
                          "Connection failed. Check the printer address; the printer must answer http://<address>/api/v1/system.")
        detail = ", ".join(part for part in (info["variant"], f"firmware {info['firmware']}" if info["firmware"] else "") if part)
        return {"success": True, "state": "connected", "bed_temp": 0, "nozzle_temp": 0, "ams_slots": 0, "model": None,
                "variant": info["variant"], "firmware": info["firmware"], "detail": detail}
    elif api_type == "anycubic_lan":
        from modules.printers.route_utils import test_anycubic_lan_connection
        return test_anycubic_lan_connection(request.api_host)

    elif api_type == "elegoo":
        import httpx as httpx_client
        from modules.printers.route_utils import pinned_device_get
        import socket
        import json as _json
        reachable = False
        reason = UNKNOWN
        try:
            pinned_device_get(httpx_client, f"http://{request.api_host}:3030", timeout=5)  # nosemgrep: python.django.security.injection.tainted-url-host.tainted-url-host -- verified safe — admin-gated by require_role and SSRF-checked by _check_ssrf_blocklist (or setup-locked)
            reachable = True
        except Exception as e:
            log.debug(f"Failed to reach Elegoo printer: {e}")
            reason = reason_for_exception(e)
        if not reachable:
            return failed(reason, "Cannot reach Elegoo printer on port 3030")
        detected_model = None
        try:
            from modules.printers.printer_models import normalize_model_name
            # Unicast SDCP probe to the policy-validated IP literal.
            from core.webhook_utils import device_connect_ip
            probe_ip = device_connect_ip(request.api_host, 3000)
            sock = socket.socket(socket.AF_INET6 if ":" in probe_ip else socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(3.0)
            try:
                sock.sendto(b"M99999", (probe_ip, 3000))
                data, _ = sock.recvfrom(4096)
                info = _json.loads(data.decode("utf-8"))
                if "Data" in info:
                    attrs = info["Data"].get("Attributes", info["Data"])
                else:
                    attrs = info
                machine_name = attrs.get("MachineName", "") or attrs.get("Name", "") or ""
                detected_model = normalize_model_name("elegoo", machine_name)
            except Exception:
                detected_model = None
            finally:
                sock.close()
        except Exception:
            detected_model = None
        return {"success": True, "state": "connected", "bed_temp": 0, "nozzle_temp": 0, "ams_slots": 0, "model": detected_model}

    else:
        return failed(UNKNOWN, f"Unknown printer type: {request.api_type}")
