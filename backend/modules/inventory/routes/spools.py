"""Spool CRUD and action endpoints (load/unload/use/weigh/drying)."""

from modules.inventory.slot_assignments import assign_slot, lock_slot_graph, unload_spool_graph
from core.tray_identity import bound_reading
from core.spool_purchase_evidence import read_purchase, write_purchase, require_financial_owner
from core.rbac import should_filter_org, require_action

from typing import Optional
import logging

from core.spool_weight_changes import clear_spool_crossings, notify_after_spool_session_commit
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.db import get_db
from core.enum_filters import enum_filter
from core.dependencies import get_current_user, log_audit
from core.errors import ErrorCode, OdinError
from core.middleware.dry_run import dry_run_preview, is_dry_run
from core.rbac import (
    AGENT_READ_SCOPE,
    AGENT_WRITE_SCOPE,
    _get_org_filter,
    check_org_access,
    check_org_write,
    require_org_write,
    get_org_scope,
    require_any_scope,
    require_role,
)
from core.responses import build_next_actions, next_action
from core.base import SpoolStatus
from modules.inventory.custom_fields import (
    assign_custom_fields, definitions_for_org, filter_spools_by_custom_fields,
    load_spool_definitions_index, parse_custom_query_filters, validate_and_merge_custom_fields,
)
from modules.inventory.filament_record import resolve_spool_use, resolve_spool_weights, spool_length_fields
from modules.inventory.stock import low_stock_rows, read_spool_seal, spool_color_hex, spools_with_seals
from modules.inventory.models import Spool, SpoolTag
from modules.inventory.spool_tags import normalize_tag_uid, tags_by_spool_ids, tags_for_spool
from modules.inventory.spool_insert import _insert_spool_record  # noqa: F401
from modules.inventory.services import (  # noqa: F401
    OTHER_ORG_SPOOL, spoolman_link_conflicts, visible_spoolman_link_conflicts,
)
from modules.printers.models import FilamentSlot, Printer
from core.interfaces.filament_ownership import ensure_local_filament_management
from ._helpers import (
    spool_slot_error, SpoolCreate, SpoolUpdate,
    SpoolLoadRequest, SpoolUseRequest, SpoolWeighRequest,
)

log = logging.getLogger("odin.api")
router = APIRouter(prefix="/spools", tags=["Spools"])


@router.get("/low-stock", tags=["Spools"])
def low_stock_spools(
    current_user: dict = Depends(require_role("viewer", scope="read:spools")),
    db: Session = Depends(get_db),
):
    """List spools below their low-stock threshold."""
    query = db.query(Spool).filter(Spool.status == SpoolStatus.ACTIVE)
    effective_org = get_org_scope(current_user)
    if should_filter_org(current_user, effective_org):
        query = query.filter((Spool.org_id == effective_org) | (Spool.org_id == None))
    defs_index = load_spool_definitions_index(db, current_user)
    return low_stock_rows(query.all(), custom_fields_for=defs_index.project)


@router.get("", tags=["Spools"])
def list_spools(
    status: Optional[str] = None,
    filament_id: Optional[int] = None,
    printer_id: Optional[int] = None,
    org_id: Optional[int] = None,
    tag: Optional[str] = None,
    request: Request = None,
    # Stacked auth (Phase 2 canonical read shape).
    current_user: dict = Depends(require_role("viewer")),
    _agent_scope: dict = Depends(
        require_any_scope("admin", AGENT_WRITE_SCOPE, AGENT_READ_SCOPE, "read:spools")
    ),
    db: Session = Depends(get_db),
):
    """List all spools with optional filters."""
    raw_custom_filters = parse_custom_query_filters(request)
    query = spools_with_seals(db)

    if status:
        query = query.filter(Spool.status == enum_filter(status, SpoolStatus, "status"))
    if filament_id:
        query = query.filter(Spool.filament_id == filament_id)
    if printer_id:
        query = query.filter(Spool.location_printer_id == printer_id)
    if tag is not None and tag.strip() != "":
        try:
            normalized_tag = normalize_tag_uid(tag)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        query = query.join(SpoolTag, SpoolTag.spool_id == Spool.id).filter(SpoolTag.uid == normalized_tag)

    effective_org = _get_org_filter(current_user, org_id) if org_id is not None else get_org_scope(current_user)
    if should_filter_org(current_user, effective_org):
        query = query.filter((Spool.org_id == effective_org) | (Spool.org_id == None))

    defs_index = load_spool_definitions_index(db, current_user, requested_org_id=org_id)
    spools = filter_spools_by_custom_fields(query.all(), raw_custom_filters, defs_index)
    tags_map = tags_by_spool_ids(db, [s.id for s, *_ in spools])

    result = []
    for s, flag, assigned, used, observation in spools:
        spool_dict = {
            "sealed": read_spool_seal(s, flag, assigned, used),
            "org_write_allowed": check_org_write(current_user, s.org_id),
            "id": s.id,
            "filament_id": s.filament_id,
            "catalogue_code": s.filament.catalogue_code if s.filament else None,
            "color_name": s.color_name,
            "color_hex": s.color_hex,
            "qr_code": s.qr_code,
            "initial_weight_g": s.initial_weight_g,
            "remaining_weight_g": s.remaining_weight_g,
            "spool_weight_g": s.spool_weight_g,
            "percent_remaining": s.percent_remaining,
            "price": s.price,
            "purchase_date": s.purchase_date,
            "vendor": s.vendor,
            "lot_number": s.lot_number,
            "status": s.status.value if s.status else None,
            "location_printer_id": s.location_printer_id,
            "location_slot": s.location_slot,
            "storage_location": s.storage_location,
            "notes": s.notes,
            "created_at": s.created_at,
            "filament_brand": s.filament.brand if s.filament else None,
            "filament_name": s.filament.name if s.filament else None,
            "filament_material": s.filament.material if s.filament else None,
            "filament_color_hex": spool_color_hex(s.color_hex, s.color_name, s.filament.color_hex if s.filament else None),
            "pa_profile": s.pa_profile,
            "low_stock_threshold_g": s.low_stock_threshold_g,
            "spoolman_spool_id": s.spoolman_spool_id,
            "is_low_stock": (s.remaining_weight_g or 0) < (s.low_stock_threshold_g if s.low_stock_threshold_g is not None else 50),
            **spool_length_fields(s),
            "custom_fields": defs_index.project(s),
            "tags": tags_map.get(s.id, []),
        }
        # Always present: the web picks each spool's applicable definitions by its organisation.
        spool_dict["org_id"] = s.org_id
        spool_dict.update(bound_reading(observation, s, s.location_printer_id, s.location_slot))
        result.append(spool_dict)

    return result


SPOOLMAN_LINK_LOCK_CLASS = 1330071887  # pg_advisory_xact_lock(class, spoolman_spool_id) namespace


def _serialize_spoolman_link(db: Session, spoolman_spool_id) -> None:
    """Serialise check-then-write for one Spoolman spool id until this transaction ends.

    PostgreSQL: a transaction-scoped advisory lock keyed by the (int32) Spoolman id.
    SQLite: BEGIN IMMEDIATE takes the single writer lock before the check (a transaction
    that already wrote holds it). There is deliberately no unique index: 1.9.x data may
    hold duplicates, which are reported to admins and never rewritten.
    """
    if spoolman_spool_id is None:
        return
    connection = db.connection()
    dialect = connection.dialect.name
    if dialect == "postgresql":
        # Key zero is the import gate. Ordinary links share it before locking their ID.
        if spoolman_spool_id != 0:
            connection.execute(text("SELECT pg_advisory_xact_lock_shared(:lock_class, 0)"),
                               {"lock_class": SPOOLMAN_LINK_LOCK_CLASS})
        connection.execute(text("SELECT pg_advisory_xact_lock(:lock_class, :key)"),
                           {"lock_class": SPOOLMAN_LINK_LOCK_CLASS, "key": int(spoolman_spool_id)})
    elif dialect == "sqlite":
        raw = connection.connection.driver_connection
        if not raw.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
    else:
        raise HTTPException(status_code=500, detail="Unsupported database for Spoolman link serialisation")


def _refuse_taken_spoolman_link(db: Session, spoolman_spool_id, own_id=None, current_user=None) -> None:
    """A Spoolman spool links to at most one ODIN spool install-wide (one Spoolman per install).
    Call after _serialize_spoolman_link in the same transaction; 409 names the holder."""
    if spoolman_spool_id is None:
        return
    query = db.query(Spool.id, Spool.qr_code, Spool.org_id).filter(Spool.spoolman_spool_id == spoolman_spool_id)
    if own_id is not None:
        query = query.filter(Spool.id != own_id)
    holder = query.order_by(Spool.id).first()
    if holder is None:
        return
    if current_user is not None and check_org_access(current_user, holder.org_id):
        where = f"spool #{holder.id} ({holder.qr_code})"
    else:
        where = OTHER_ORG_SPOOL
    raise HTTPException(status_code=409, detail=f"Spoolman spool {spoolman_spool_id} is already linked to {where}")


@router.get("/spoolman-link-conflicts", tags=["Spools"])
def get_spoolman_link_conflicts(current_user: dict = Depends(require_role("admin", scope="read:spools")), db: Session = Depends(get_db)):
    """Admin warning: Spoolman spools linked to more than one ODIN spool (usage would be pushed twice)."""
    return visible_spoolman_link_conflicts(db, current_user)


@router.post("", tags=["Spools"])
def create_spool(spool: SpoolCreate, current_user: dict = Depends(require_action("spools.edit", scope="write:spools")), db: Session = Depends(get_db)):
    """Create a new spool."""
    return _create_spool_record(spool, current_user, db)


def _create_spool_record(spool, current_user, db, *, commit=True):
    from modules.inventory.models import FilamentLibrary
    # Verify filament exists
    filament = db.query(FilamentLibrary).filter(FilamentLibrary.id == spool.filament_id).first()
    if not filament:
        raise HTTPException(status_code=404, detail="Filament not found")

    _serialize_spoolman_link(db, spool.spoolman_spool_id)
    _refuse_taken_spoolman_link(db, spool.spoolman_spool_id, current_user=current_user)

    initial_weight_g, spool_weight_g = resolve_spool_weights(spool, filament)
    target_org_id = current_user.get("group_id") if current_user else None
    merged_cf = (validate_and_merge_custom_fields(None, spool.custom_fields, definitions_for_org(db, "spool", target_org_id))
                 if getattr(spool, "custom_fields", None) is not None else None)

    values = dict(
        filament_id=spool.filament_id,
        color_name=spool.color_name,
        color_hex=spool.color_hex,
        initial_weight_g=initial_weight_g,
        remaining_weight_g=initial_weight_g,
        spool_weight_g=spool_weight_g,
        price=spool.price,
        purchase_date=spool.purchase_date,
        vendor=spool.vendor,
        lot_number=spool.lot_number,
        storage_location=spool.storage_location,
        notes=spool.notes,
        pa_profile=spool.pa_profile,
        low_stock_threshold_g=spool.low_stock_threshold_g,
        spoolman_spool_id=spool.spoolman_spool_id,
        status=SpoolStatus.ACTIVE,
        org_id=target_org_id,
    )
    created = _insert_spool_record(db, current_user, values)
    if spool.purchase_evidence is not None:
        write_purchase(db, created.id, current_user, spool.purchase_evidence, 0)
    db_spool = db.get(Spool, created.id)
    if db_spool is None:
        raise RuntimeError("Fresh spool could not be loaded")
    if spool.spoolman_spool_id is not None:
        # Not an economic birth field; linked after the factory INSERT in the same transaction.
        db_spool.spoolman_spool_id = spool.spoolman_spool_id
    if merged_cf is not None:
        assign_custom_fields(db_spool, merged_cf)

    log_audit(db, "create", "spool", db_spool.id, {"filament_id": spool.filament_id,
        "color_name": spool.color_name,
        "color_hex": spool.color_hex, "qr_code": db_spool.qr_code})
    if commit:
        db.commit()
    return {
        "id": db_spool.id,
        "qr_code": db_spool.qr_code,
        "message": "Spool created",
    }


@router.get("/{spool_id}/purchase-evidence", tags=["Spools"])
def get_spool_purchase_evidence(spool_id: int, current_user: dict = Depends(require_role("viewer", scope="read:spools")), db: Session = Depends(get_db)):
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool or not check_org_access(current_user, spool.org_id):
        raise HTTPException(status_code=404, detail="Spool not found")
    return read_purchase(db, spool_id, current_user)


@router.get("/{spool_id}", tags=["Spools"])
def get_spool(spool_id: int, current_user: dict = Depends(require_role("viewer", scope="read:spools")), db: Session = Depends(get_db)):
    """Get a single spool with details."""
    row = spools_with_seals(db).filter(Spool.id == spool_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Spool not found")
    spool, flag, assigned, used, observation = row
    if not check_org_access(current_user, spool.org_id):
        raise HTTPException(status_code=404, detail="Spool not found")
    defs_index = load_spool_definitions_index(db, current_user)

    return {
        **bound_reading(observation, spool, spool.location_printer_id, spool.location_slot),
        "sealed": read_spool_seal(spool, flag, assigned, used),
        "org_write_allowed": check_org_write(current_user, spool.org_id),
        "id": spool.id,
        "filament_id": spool.filament_id,
        "catalogue_code": spool.filament.catalogue_code if spool.filament else None,
        "color_name": spool.color_name,
        "color_hex": spool.color_hex,
        "qr_code": spool.qr_code,
        "initial_weight_g": spool.initial_weight_g,
        "remaining_weight_g": spool.remaining_weight_g,
        "spool_weight_g": spool.spool_weight_g,
        "percent_remaining": spool.percent_remaining,
        "price": spool.price,
        "purchase_date": spool.purchase_date,
        "vendor": spool.vendor,
        "lot_number": spool.lot_number,
        "status": spool.status.value if spool.status else None,
        "location_printer_id": spool.location_printer_id,
        "location_slot": spool.location_slot,
        "storage_location": spool.storage_location,
        "notes": spool.notes,
        "pa_profile": spool.pa_profile,
        "low_stock_threshold_g": spool.low_stock_threshold_g,
        "spoolman_spool_id": spool.spoolman_spool_id,
        "is_low_stock": (spool.remaining_weight_g or 0) < (spool.low_stock_threshold_g if spool.low_stock_threshold_g is not None else 50),
        **spool_length_fields(spool),
        "custom_fields": defs_index.project(spool),
        "tags": tags_for_spool(db, spool.id),
        "created_at": spool.created_at,
        "updated_at": spool.updated_at,
        "filament_brand": spool.filament.brand if spool.filament else None,
        "filament_name": spool.filament.name if spool.filament else None,
        "filament_material": spool.filament.material if spool.filament else None,
        "filament_color_hex": spool_color_hex(spool.color_hex, spool.color_name, spool.filament.color_hex if spool.filament else None),
        "usage_history": [
            {
                "id": u.id,
                "weight_used_g": u.weight_used_g,
                "used_at": u.used_at,
                "job_id": u.job_id,
                "notes": u.notes,
            }
            for u in spool.usage_history
        ],
    }


@router.patch("/{spool_id}", tags=["Spools"])
@notify_after_spool_session_commit
def update_spool(spool_id: int, updates: SpoolUpdate, current_user: dict = Depends(require_action("spools.edit", scope="write:spools")), db: Session = Depends(get_db)):
    """Update spool details."""
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool:
        raise HTTPException(status_code=404, detail="Spool not found")
    require_org_write(current_user, spool.org_id, "spool")

    update_data = updates.model_dump(exclude_unset=True)
    remaining = update_data.pop("remaining_weight_g", None)
    if "remaining_weight_g" in updates.model_fields_set:
        updates.validate_balance_edit(spool)
    # Lock order on every spool write path: the Spoolman-link lock first, then the
    # purchase/financial locks (write_purchase, require_financial_owner).
    if "spoolman_spool_id" in update_data:
        if update_data["spoolman_spool_id"] == spool.spoolman_spool_id:
            # Unchanged link (even an existing duplicate): not a link write.
            del update_data["spoolman_spool_id"]
        else:
            _serialize_spoolman_link(db, update_data["spoolman_spool_id"])
            _refuse_taken_spoolman_link(db, update_data["spoolman_spool_id"], spool.id, current_user)
    purchase_operation = "purchase_evidence" in update_data
    purchase = update_data.pop("purchase_evidence", None)
    expected = update_data.pop("expected_purchase_revision", None)
    if "price" in update_data and update_data["price"] != spool.price:
        require_financial_owner(db, spool_id, current_user, legacy_allowed=True)
    if purchase_operation:
        legacy_fields = {"price": update_data.pop("price")} if "price" in update_data else None
        write_purchase(db, spool_id, current_user, purchase, expected, legacy_fields=legacy_fields)
        log_audit(db, "spool.purchase_evidence_updated", "spool", spool_id,
                  {"state": "cleared" if purchase is None else "recorded"})


    filament_id = update_data.pop('filament_id', None)
    if filament_id is not None and filament_id != spool.filament_id:
        from modules.inventory.catalogue_slots import select_spool_filament
        select_spool_filament(db, spool, filament_id, current_user)
        log_audit(db, 'spool.catalogue_selected', 'spool', spool.id, {'filament_id': spool.filament_id})

    if "spool_weight_g" in update_data:
        if update_data["spool_weight_g"] == spool.spool_weight_g:
            del update_data["spool_weight_g"]
        else:
            # remaining_weight_g is stored as net filament weight, so a corrected core
            # weight changes only how a later weigh converts gross to net.
            log_audit(db, "spool.core_weight_updated", "spool", spool_id,
                      {"before_g": spool.spool_weight_g, "after_g": update_data["spool_weight_g"],
                       "remaining_weight_g": spool.remaining_weight_g})

    if "status" in update_data:
        update_data["status"] = SpoolStatus(update_data["status"])

    if update_data.pop("custom_fields", None) is not None:
        merged_cf = validate_and_merge_custom_fields(
            spool.custom_fields, updates.custom_fields, definitions_for_org(db, "spool", spool.org_id))
        assign_custom_fields(spool, merged_cf)

    if "remaining_weight_g" in updates.model_fields_set:
        from core.filament_ledger import record_balance_edit
        from core.print_attempts import sqlalchemy_runner
        # Compare and validate under the same row lock used by the ledger.
        db.flush()
        db.execute(text('UPDATE spools SET id=id WHERE id=:id'), {'id': spool_id})
        db.refresh(spool)
        updates.validate_balance_edit(spool)
        if remaining != spool.remaining_weight_g:
            balance = record_balance_edit(sqlalchemy_runner(db), spool_id, remaining)
            db.refresh(spool)
            if remaining <= 10:
                update_data['status'] = SpoolStatus.EMPTY
            log_audit(db, 'spool.balance_edited', 'spool', spool_id,
                      {'before_g': balance['old_weight_g'], 'after_g': balance['remaining_g']})

    for field, value in update_data.items():
        setattr(spool, field, value)

    if spool.status == SpoolStatus.ARCHIVED:
        db.flush()
        clear_spool_crossings(db, spool_id)
    db.commit()
    db.refresh(spool)

    return {"success": True, "id": spool.id}


@router.delete("/{spool_id}", tags=["Spools"])
def delete_spool(spool_id: int, current_user: dict = Depends(require_action("spools.delete", scope="write:spools")), db: Session = Depends(get_db)):
    """Delete a spool (or archive it)."""
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool:
        raise HTTPException(status_code=404, detail="Spool not found")
    require_org_write(current_user, spool.org_id, "spool")

    # Archive instead of delete
    spool.status = SpoolStatus.ARCHIVED
    db.flush()
    clear_spool_crossings(db, spool_id)
    db.commit()

    return {"success": True, "message": "Spool archived"}


# ====================================================================
# Spool Actions (load/unload/use/weigh)
# ====================================================================

@router.post("/{spool_id}/load", tags=["Spools"])
def load_spool(spool_id: int, request: SpoolLoadRequest, current_user: dict = Depends(require_action("spools.edit", scope="write:spools")), db: Session = Depends(get_db)):
    """Load a spool into a printer slot."""
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool:
        raise HTTPException(status_code=404, detail="Spool not found")
    if not check_org_write(current_user, spool.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Spool not found")

    printer = db.query(Printer).filter(Printer.id == request.printer_id).first()
    if not printer or not (check_org_write(current_user, printer.org_id, operate=True) or printer.shared):
        raise HTTPException(status_code=404, detail="Printer not found")
    ensure_local_filament_management(request.printer_id)

    error = spool_slot_error(db, printer, request.slot_number, printer.slot_count,
                           f"Invalid slot number (1-{printer.slot_count})")
    if error:
        raise HTTPException(status_code=400, detail=error)

    lock_slot_graph(db)
    slot = db.query(FilamentSlot).filter(
        FilamentSlot.printer_id == request.printer_id,
        FilamentSlot.slot_number == request.slot_number,
    ).first()
    if not slot:
        slot = FilamentSlot(printer_id=request.printer_id, slot_number=request.slot_number)
        db.add(slot)
    assign_slot(db, slot, spool_id, current_user)
    slot.spool_confirmed = True

    db.commit()

    return {
        "success": True,
        "spool_id": spool_id,
        "printer": printer.name,
        "slot": request.slot_number,
    }


@router.post("/{spool_id}/unload", tags=["Spools"])
def unload_spool(
    spool_id: int,
    storage_location: Optional[str] = None,
    current_user: dict = Depends(require_action("spools.edit", scope="write:spools")), db: Session = Depends(get_db)
):
    """Unload a spool from printer to storage."""
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool:
        raise HTTPException(status_code=404, detail="Spool not found")
    if not check_org_write(current_user, spool.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Spool not found")

    unload_spool_graph(db, spool, current_user)
    spool.storage_location = storage_location

    db.commit()

    return {"success": True, "message": "Spool unloaded"}


@router.post("/{spool_id}/use", tags=["Spools"])
@router.patch("/{spool_id}/use", tags=["Spools"])
@notify_after_spool_session_commit
def use_spool(
    spool_id: int,
    body: SpoolUseRequest,
    request: Request,
    # Stacked auth (Phase 2 canonical) — param name `body` so `request` is
    # the raw FastAPI Request (middleware dry-run flag lives here).
    current_user: dict = Depends(require_action("spools.edit")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE, "write:spools")),
    db: Session = Depends(get_db),
):
    """Record filament usage from a spool (consume_spool).

    Agent-surface v1.9.0 Phase 2. Accepts both POST (legacy) and PATCH
    (MCP's consume_spool shape) on the same handler. Body accepts either
    `weight_used_g` (legacy) or `grams` (MCP) — resolved before use.
    """
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool or not check_org_write(current_user, spool.org_id, operate=True):
        raise OdinError(
            ErrorCode.spool_not_found,
            f"Spool {spool_id} not found",
            status=404,
        )

    current_remaining = spool.remaining_weight_g
    if current_remaining is None:
        raise OdinError(ErrorCode.resource_conflict, "This spool has no known remaining weight. Weigh it first.", status=409, retriable=False)

    try:
        grams, length_meta = resolve_spool_use(body, spool.filament)
    except ValueError as e:
        raise OdinError(ErrorCode.validation_failed, str(e), status=400, retriable=False)

    new_remaining = max(0, current_remaining - grams)
    will_deplete = new_remaining <= 0

    if is_dry_run(request):
        return dry_run_preview(
            would_execute={
                "action": "consume_spool",
                "spool_id": spool_id,
                "grams_consumed": grams,
                "current_remaining_g": current_remaining,
                "new_remaining_g": new_remaining,
                "would_deplete_to_empty": will_deplete,
                "would_insert_usage_row": True,
                "job_id": body.job_id,
                **(length_meta or {}),
            },
            next_actions=[
                next_action("list_spools", {}, "verify remaining weights"),
            ],
            notes="Would update spools.remaining_weight_g and insert a spool_usage row.",
        )

    # A manual adjustment leaves the automatic job deduction available.
    from core.filament_ledger import record_manual_usage
    from core.print_attempts import sqlalchemy_runner
    db.flush()
    record_manual_usage(sqlalchemy_runner(db), spool.id, grams, job_id=body.job_id, notes=body.notes)
    db.refresh(spool)
    if will_deplete:
        spool.status = SpoolStatus.EMPTY
    log_audit(db, "use", "spool", spool_id, {"weight_used_g": grams, "remaining": spool.remaining_weight_g, **(length_meta or {})})
    db.commit()
    return {
        "success": True,
        "remaining_weight_g": spool.remaining_weight_g,
        "percent_remaining": spool.percent_remaining,
        "status": spool.status.value,
        "next_actions": build_next_actions(
            next_action("list_spools", {}, "verify remaining weights"),
        ),
    }


@router.post("/{spool_id}/weigh", tags=["Spools"])
@notify_after_spool_session_commit
def weigh_spool(spool_id: int, request: SpoolWeighRequest, current_user: dict = Depends(require_action("spools.edit", scope="write:spools")), db: Session = Depends(get_db)):
    """Update spool weight from scale measurement."""
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool:
        raise HTTPException(status_code=404, detail="Spool not found")
    if not check_org_write(current_user, spool.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Spool not found")
    if spool.spool_weight_g is None:
        raise HTTPException(status_code=409, detail=(
            "This spool has no empty-spool weight on record. Edit the spool, enter the "
            "weight of the empty spool, then weigh it again."))

    old_weight = spool.remaining_weight_g
    new_weight = max(0, request.gross_weight_g - spool.spool_weight_g)
    from core.filament_ledger import record_weighed_spool
    from core.print_attempts import sqlalchemy_runner
    db.flush()
    record_weighed_spool(sqlalchemy_runner(db), spool.id, new_weight)
    db.refresh(spool)

    # Check if empty
    if spool.remaining_weight_g <= 10:  # Less than 10g = effectively empty
        spool.status = SpoolStatus.EMPTY

    db.commit()

    return {
        "success": True,
        "old_weight_g": old_weight,
        "new_weight_g": new_weight,
        "percent_remaining": spool.percent_remaining,
    }


# ====================================================================
# Drying
# ====================================================================

@router.post("/{spool_id}/dry", tags=["Spools"])
def log_drying_session(
    spool_id: int,
    duration_hours: float,
    temp_c: Optional[float] = None,
    method: str = "dryer",
    notes: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_action("spools.edit", scope="write:spools")),
):
    """Log a filament drying session for a spool."""
    from modules.inventory.models import DryingLog
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool:
        raise HTTPException(status_code=404, detail="Spool not found")
    if not check_org_write(current_user, spool.org_id, operate=True):
        raise HTTPException(status_code=404, detail="Spool not found")

    drying_log = DryingLog(
        spool_id=spool_id,
        duration_hours=duration_hours,
        temp_c=temp_c,
        method=method,
        notes=notes,
    )
    db.add(drying_log)
    db.flush()
    db.refresh(drying_log)

    log_audit(db, "create", "drying_log", drying_log.id, {"spool_id": spool_id, "duration_hours": duration_hours, "method": method})
    db.commit()

    return {
        "id": drying_log.id,
        "spool_id": drying_log.spool_id,
        "dried_at": drying_log.dried_at.isoformat() if drying_log.dried_at else None,
        "duration_hours": drying_log.duration_hours,
        "temp_c": drying_log.temp_c,
        "method": drying_log.method,
        "notes": drying_log.notes,
    }


@router.get("/{spool_id}/drying-history", tags=["Spools"])
def get_drying_history(spool_id: int, current_user: dict = Depends(require_role("viewer", scope="read:spools")), db: Session = Depends(get_db)):
    """Get drying session history for a spool."""
    from modules.inventory.models import DryingLog
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool:
        raise HTTPException(status_code=404, detail="Spool not found")
    if not check_org_access(current_user, spool.org_id):
        raise HTTPException(status_code=404, detail="Spool not found")

    logs = (
        db.query(DryingLog)
        .filter(DryingLog.spool_id == spool_id)
        .order_by(DryingLog.dried_at.desc())
        .all()
    )
    return [
        {
            "id": l.id,
            "dried_at": l.dried_at.isoformat() if l.dried_at else None,
            "duration_hours": l.duration_hours,
            "temp_c": l.temp_c,
            "method": l.method,
            "notes": l.notes,
        }
        for l in logs
    ]
