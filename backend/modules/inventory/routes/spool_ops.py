"""Spool label/QR generation, CSV export, lookup, scan-assign, and bulk operations."""
from modules.inventory.change_events import stage
from core.spool_weight_changes import clear_spool_crossings
from core.base import slot_filament_value

from modules.inventory.services import flush_bambu_inventory
from modules.inventory.slot_assignments import assign_slot, lock_slot_graph
from io import BytesIO
from typing import Annotated, Literal, Optional
import logging

import qrcode
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.base import FilamentType
from core.audit import audit_download
from core.db import get_db
from license_manager import require_feature
from core.dependencies import log_audit
from core.rbac import (check_org_access, check_org_write, require_action, require_role,
                       unscoped_write_detail)
from modules.inventory.custom_fields import (
    assign_custom_fields, definitions_for_org, load_spool_definitions_index,
    spool_csv_custom_columns, validate_and_merge_custom_fields,
)
from modules.inventory.filament_record import FILAMENT_RECORD_FIELDS, filament_record_fields, spool_length_fields
from modules.inventory.list_exports import SPOOL_EXPORT_PARAMS, csv_download, csv_value, export_filter_presence
from modules.inventory.list_records import spool_records
from modules.inventory.listing import LibraryFilters, SpoolFields, select_rows
from modules.inventory.services import cancel_unlinked_deliveries
from modules.inventory.stock import break_seal
from modules.inventory.models import Spool
from modules.printers.models import FilamentSlot, Printer
from core.interfaces.filament_ownership import ensure_local_filament_management
from ._helpers import ScanAssignRequest, ScanAssignResponse, generate_single_label, spool_slot_error, spool_slot_limit

log = logging.getLogger("odin.api")
router = APIRouter(prefix="/spools", tags=["Spools"])


@router.get("/export")
def export_spools_csv(
    request: Request, response: Response, filters: Annotated[LibraryFilters, Depends()],
    fields: Annotated[SpoolFields, Depends()], format: Literal["csv", "json"] = "csv",
    current_user: dict = Depends(require_role("viewer", scope="read:spools")), db: Session = Depends(get_db),
):
    require_feature("csv_export")
    records = select_rows(spool_records(db, current_user, request, fields), filters, fields, response)
    if format == "json":
        result = [row for row, _ in records]
    else:
        columns = ["ID", "Brand", "Name", "Material", "Color", "Initial Weight (g)", "Remaining Weight (g)",
                   "% Remaining", "Status", "Vendor", "Price", "Storage Location", "Notes", "PA Profile"]
        custom, custom_values = spool_csv_custom_columns(db, current_user, columns, fields.org_id)
        extra = []
        taken = set(columns + custom)
        for name in ("Remaining Length (mm)", *FILAMENT_RECORD_FIELDS):
            while name in taken:
                name += " (inventory)"
            extra.append(name)
            taken.add(name)

        def values(row, spool):
            filament = spool.filament
            return [spool.id, csv_value(row["filament_brand"]), csv_value(row["filament_name"]), csv_value(row["filament_material"]),
                    csv_value(spool.color_hex or (filament.color_hex if filament else "")), spool.initial_weight_g,
                    spool.remaining_weight_g, spool.percent_remaining, csv_value(row["status"]), csv_value(spool.vendor),
                    spool.price or "", csv_value(spool.storage_location), csv_value(spool.notes), csv_value(spool.pa_profile),
                    *custom_values(spool), row["remaining_length_mm"],
                    *(csv_value(v) for v in filament_record_fields(filament).values())]
        result = csv_download("spools", columns + custom + extra, (values(row, spool) for row, spool in records), response)
    audit_filters = export_filter_presence(request.query_params, SPOOL_EXPORT_PARAMS)
    audit_download(db, "export.downloaded", details={"export": "spools", "filters": audit_filters})
    return result


@router.get("/labels/batch", tags=["Spools"])
def generate_batch_labels(
    spool_ids: str,  # Comma-separated IDs
    size: str = "small",
    current_user: dict = Depends(require_role("viewer", scope="read:spools")),
    db: Session = Depends(get_db)
):
    """Generate a page of labels for multiple spools."""
    ids = [int(x.strip()) for x in spool_ids.split(",") if x.strip().isdigit()]
    if not ids:
        raise HTTPException(status_code=400, detail="No valid spool IDs provided")

    spools = db.query(Spool).filter(Spool.id.in_(ids)).all()
    if (len(spools) != len(set(ids))
            or any(not check_org_access(current_user, spool.org_id) for spool in spools)):
        raise HTTPException(status_code=404, detail="Spool not found")

    # Label dimensions
    sizes = {
        "small": (600, 300),
        "medium": (900, 600),
        "large": (1200, 900),
    }
    label_w, label_h = sizes.get(size, sizes["small"])

    # Page layout (Letter size at 300 DPI = 2550 x 3300)
    page_w, page_h = 2550, 3300
    margin = 75

    # Calculate grid
    cols = (page_w - 2 * margin) // label_w
    rows = (page_h - 2 * margin) // label_h
    labels_per_page = cols * rows

    # Create page
    page = Image.new('RGB', (page_w, page_h), 'white')

    for idx, spool in enumerate(spools[:labels_per_page]):
        row = idx // cols
        col = idx % cols

        x = margin + col * label_w
        y = margin + row * label_h

        # Generate individual label
        label = generate_single_label(spool, label_w, label_h)
        page.paste(label, (x, y))

    buffer = BytesIO()
    page.save(buffer, format="PNG", dpi=(300, 300))
    buffer.seek(0)

    return StreamingResponse(
        buffer,
        media_type="image/png",
        headers={"Content-Disposition": f"inline; filename=spool_labels_batch.png"},
    )


@router.get("/lookup/{qr_code}", tags=["Spools"])
def lookup_spool_by_qr(qr_code: str, current_user: dict = Depends(require_role("viewer", scope="read:spools")), db: Session = Depends(get_db)):
    """Look up spool details by QR code."""
    spool = db.query(Spool).filter(Spool.qr_code == qr_code).first()
    if not spool or not check_org_access(current_user, spool.org_id):
        raise HTTPException(status_code=404, detail="Spool not found")
    defs_index = load_spool_definitions_index(db, current_user)

    return {
        "id": spool.id,
        "qr_code": spool.qr_code,
        "brand": spool.filament.brand if spool.filament else None,
        "name": spool.filament.name if spool.filament else None,
        "material": spool.filament.material if spool.filament else None,
        "color_hex": spool.filament.color_hex if spool.filament else None,
        "remaining_weight": spool.remaining_weight_g,
        **spool_length_fields(spool),
        "custom_fields": defs_index.project(spool),
        "initial_weight": spool.initial_weight_g,
        "location_printer_id": spool.location_printer_id,
        "location_slot": spool.location_slot,
    }


@router.post("/scan-assign", response_model=ScanAssignResponse, tags=["Spools"])
def scan_assign_spool(
    data: ScanAssignRequest,
    current_user: dict = Depends(require_action("spools.edit", scope="write:spools")), db: Session = Depends(get_db)
):
    """
    Assign a spool to a printer slot by scanning its QR code.

    Used for:
    - Non-RFID printers (Kobra S1 with ACE)
    - Third-party filaments in Bambu AMS
    """
    # Find spool by QR code
    spool = db.query(Spool).filter(Spool.qr_code == data.qr_code).first()
    if not spool or not check_org_write(current_user, spool.org_id, operate=True):
        return ScanAssignResponse(
            success=False,
            message=f"Spool not found: {data.qr_code}",
        )

    # Find printer
    printer = db.query(Printer).filter(Printer.id == data.printer_id).first()
    if not printer or not (check_org_write(current_user, printer.org_id, operate=True) or printer.shared):
        return ScanAssignResponse(
            success=False,
            message=f"Printer not found: {data.printer_id}",
        )
    ensure_local_filament_management(data.printer_id)

    # Validate slot number
    limit = spool_slot_limit(printer)
    error = spool_slot_error(db, printer, data.slot, limit,
                           f"Invalid slot {data.slot} for {printer.name} (has {limit} slots)")
    if error:
        return ScanAssignResponse(success=False, message=error)

    flush_bambu_inventory({printer.id: printer.api_type}, db=db, spool=spool, current_user=current_user)
    lock_slot_graph(db)

    # Check if slot already has a spool assigned
    existing_slot = db.query(FilamentSlot).filter(
        FilamentSlot.printer_id == data.printer_id,
        FilamentSlot.slot_number == data.slot,
    ).first()

    if existing_slot:
        # Update existing slot
        assign_slot(db, existing_slot, spool.id, current_user)
        existing_slot.spool_confirmed = True
        existing_slot.filament_type = FilamentType(slot_filament_value(spool.filament.material if spool.filament else None))
        existing_slot.color = spool.filament.name if spool.filament else None
        existing_slot.color_hex = spool.filament.color_hex if spool.filament else None
    else:
        # Create new slot entry
        new_slot = FilamentSlot(
            printer_id=data.printer_id,
            slot_number=data.slot,
            filament_type=FilamentType(slot_filament_value(spool.filament.material if spool.filament else None)),
            color=spool.filament.name if spool.filament else None,
            color_hex=spool.filament.color_hex if spool.filament else None,
            spool_confirmed=True,
        )
        db.add(new_slot)
        assign_slot(db, new_slot, spool.id, current_user)

    log_audit(db, 'scan_assign', 'spool', spool.id,
              {'printer_id': data.printer_id, 'slot': data.slot})
    db.commit()

    spool_name = f"{spool.filament.brand} {spool.filament.name}" if spool.filament else spool.qr_code

    return ScanAssignResponse(
        success=True,
        message=f"Assigned {spool_name} to {printer.name} slot {data.slot}",
        spool_id=spool.id,
        spool_name=spool_name,
        printer_name=printer.name,
        slot=data.slot,
    )


@router.post("/bulk-update", tags=["Spools"])
async def bulk_update_spools(body: dict, current_user: dict = Depends(require_action("spools.edit", scope="write:spools")), db: Session = Depends(get_db)):
    """Bulk update spool fields for multiple spools."""
    spool_ids = body.get("spool_ids", [])
    if not spool_ids or not isinstance(spool_ids, list):
        raise HTTPException(status_code=400, detail="spool_ids list is required")
    if len(spool_ids) > 100:
        raise HTTPException(status_code=400, detail="Maximum 100 spools per batch")

    if any(type(sid) is not int or sid <= 0 for sid in spool_ids):
        raise HTTPException(status_code=400, detail="Spool IDs must be positive integers")
    # Ascending id order on every multi-spool writer (the filament ledger and
    # archive accounting lock spools the same way), so concurrent writers never
    # wait on each other in opposite orders.
    spool_ids = sorted(set(spool_ids))
    selected = db.query(Spool).filter(Spool.id.in_(spool_ids)).order_by(Spool.id).all()
    if (len(selected) != len(spool_ids)
            or any(not check_org_access(current_user, spool.org_id) for spool in selected)):
        raise HTTPException(status_code=404, detail="Spool not found")
    skipped = []
    writable_spools = []
    for spool in selected:
        if check_org_write(current_user, spool.org_id):
            writable_spools.append(spool)
        else:
            skipped.append({"spool_id": spool.id, "detail": unscoped_write_detail("spool")})
    writable_ids = [s.id for s in writable_spools]
    action = body.get("action", "")
    has_custom_fields = body.get("custom_fields") is not None
    merged_custom_by_id = {}
    if has_custom_fields:
        if action == "delete":
            raise HTTPException(status_code=400, detail="Cannot set custom fields while deleting spools")
        if action not in ("", "custom_fields", "set_custom_fields", "update", "archive", "activate"):
            raise HTTPException(status_code=400, detail=f"Unknown action: {action}")
        defs_cache = {}
        for spool in writable_spools:
            if spool.org_id not in defs_cache:
                defs_cache[spool.org_id] = definitions_for_org(db, "spool", spool.org_id)
            merged_custom_by_id[spool.id] = validate_and_merge_custom_fields(
                spool.custom_fields, body["custom_fields"], defs_cache[spool.org_id]
            )
    count = 0

    owners = {spool.id: spool.org_id for spool in writable_spools}
    if action == "archive":
        for sid in writable_ids:
            result = db.execute(text("UPDATE spools SET status = 'archived' WHERE id = :id AND status != 'archived'"),
                       {"id": sid})
            if result.rowcount:
                clear_spool_crossings(db, sid)
                stage(db, "spool", sid, owners[sid], "updated", ["status"])
            count += result.rowcount
    elif action == "activate":
        inactive_ids = {spool.id for spool in writable_spools if spool.status != "active"}
        for sid in writable_ids:
            result = db.execute(text("UPDATE spools SET status = 'active' WHERE id = :id"),
                       {"id": sid})
            if result.rowcount and sid in inactive_ids:
                stage(db, "spool", sid, owners[sid], "updated", ["status"])
            count += result.rowcount
    elif action == "delete":
        for sid in writable_ids:
            result = db.execute(text("DELETE FROM spools WHERE id = :id AND status IN ('archived', 'empty')"),
                       {"id": sid})
            if result.rowcount:
                cancel_unlinked_deliveries(db, sid, None)
                break_seal(db, sid)
                clear_spool_crossings(db, sid)
                stage(db, "spool", sid, owners[sid], "deleted", [])
            count += result.rowcount
    elif "custom_fields" in body and action in ("", "custom_fields", "set_custom_fields", "update"):
        count = len(writable_spools) if has_custom_fields else 0
    else:
        raise HTTPException(status_code=400, detail=f"Unknown action: {action}")

    if has_custom_fields:
        for spool in writable_spools:
            assign_custom_fields(spool, merged_custom_by_id[spool.id])

    audit_action = f"bulk_{action}" if action else "bulk_custom_fields"
    log_audit(db, audit_action, "spools", details=f"{count} spools")
    db.commit()
    result = {"status": "ok", "affected": count}
    if skipped:
        result["skipped"] = skipped
    return result


@router.get("/{spool_id}/qr", tags=["Spools"])
def get_spool_qr(spool_id: int, current_user: dict = Depends(require_role("viewer", scope="read:spools")), db: Session = Depends(get_db)):
    """Get QR code data for a spool."""
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool or not check_org_access(current_user, spool.org_id):
        raise HTTPException(status_code=404, detail="Spool not found")

    return {
        "qr_code": spool.qr_code,
        "spool_id": spool.id,
        "filament": f"{spool.filament.brand} {spool.filament.name}" if spool.filament else "Unknown",
        "material": spool.filament.material if spool.filament else "Unknown",
        "color_hex": spool.filament.color_hex if spool.filament else None,
    }


@router.get("/{spool_id}/label", tags=["Spools"])
def generate_spool_label(
    spool_id: int,
    size: str = "small",  # small (2x1"), medium (3x2"), large (4x3")
    current_user: dict = Depends(require_role("viewer", scope="read:spools")),
    db: Session = Depends(get_db)
):
    """Generate a printable QR label for a spool."""
    spool = db.query(Spool).filter(Spool.id == spool_id).first()
    if not spool or not check_org_access(current_user, spool.org_id):
        raise HTTPException(status_code=404, detail="Spool not found")

    # Label dimensions (at 300 DPI)
    sizes = {
        "small": (600, 300),   # 2" x 1"
        "medium": (900, 600),  # 3" x 2"
        "large": (1200, 900),  # 4" x 3"
    }
    width, height = sizes.get(size, sizes["small"])

    # Create white background
    img = Image.new('RGB', (width, height), 'white')
    draw = ImageDraw.Draw(img)

    # Generate QR code
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(spool.qr_code)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white")

    # Resize QR to fit
    qr_size = min(height - 20, width // 2 - 20)
    qr_img = qr_img.resize((qr_size, qr_size), Image.Resampling.LANCZOS)

    # Paste QR on left side
    qr_x = 10
    qr_y = (height - qr_size) // 2
    img.paste(qr_img, (qr_x, qr_y))

    # Text area starts after QR
    text_x = qr_size + 30
    text_width = width - text_x - 10

    # Try to load a font, fall back to default
    try:
        font_large = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 36)
        font_medium = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 28)
        font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 20)
    except Exception:
        font_large = ImageFont.load_default()
        font_medium = font_large
        font_small = font_large

    # Get filament info
    brand = spool.filament.brand if spool.filament else "Unknown"
    name = spool.filament.name if spool.filament else "Unknown"
    material = spool.filament.material if spool.filament else "?"
    color_hex = spool.filament.color_hex if spool.filament else None

    # Draw color swatch
    if color_hex:
        swatch_size = 40
        swatch_x = text_x
        swatch_y = 15
        hex_clean = color_hex.replace("#", "")
        try:
            rgb = tuple(int(hex_clean[i:i+2], 16) for i in (0, 2, 4))
            draw.rectangle([swatch_x, swatch_y, swatch_x + swatch_size, swatch_y + swatch_size], fill=rgb, outline="black")
        except Exception as e:
            log.debug(f"Failed to parse color hex: {e}")
        text_start_x = swatch_x + swatch_size + 10
    else:
        text_start_x = text_x
        swatch_y = 15

    # Draw text
    y = swatch_y

    # Brand - Name
    title = f"{brand} - {name}"
    draw.text((text_start_x, y), title, fill="black", font=font_large)
    y += 45

    # Material
    draw.text((text_x, y), f"Material: {material}", fill="black", font=font_medium)
    y += 35

    # Weight
    weight_text = f"Weight: {spool.initial_weight_g:.0f}g"
    draw.text((text_x, y), weight_text, fill="black", font=font_medium)
    y += 35

    # Spool ID
    draw.text((text_x, y), f"ID: {spool.qr_code}", fill="gray", font=font_small)

    # Add border
    draw.rectangle([0, 0, width-1, height-1], outline="black", width=2)

    # Return as PNG
    buffer = BytesIO()
    img.save(buffer, format="PNG", dpi=(300, 300))
    buffer.seek(0)

    return StreamingResponse(
        buffer,
        media_type="image/png",
        headers={"Content-Disposition": f"inline; filename=spool_{spool_id}_label.png"},
    )
