"""Spoolman preview and transactional import service (F27 slice B)."""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.base import SpoolStatus
from core.dependencies import log_audit
from core.economic_source_creation import _create_spool
from core.rbac import check_org_access
from modules.inventory.models import FilamentLibrary, Spool
from modules.inventory.routes.spools import _serialize_spoolman_link
from modules.inventory.stock import break_seal

DEFAULT_SPOOL_TARE_G = 250.0
AUDIT_ID_CAP = 50
SPOOLMAN_FILAMENT_LOCK_CLASS = 1330071888  # pg_advisory_xact_lock(class, spoolman_filament_id)


def _canonical_row(row: dict) -> dict:
    if row.get("refused_text"):
        return {"id": row.get("id"), "refused_text": True}
    return {"id": row.get("id"), "refused_text": False, "data": row.get("data")}


def compute_snapshot(projected_rows: list[dict], *, include_archived: bool = False) -> str:
    """SHA-256 digest over the canonical projected Spoolman rows."""
    canonical = [_canonical_row(r) for r in projected_rows]
    canonical.sort(
        key=lambda item: (
            item["id"] is None,
            item["id"] if item["id"] is not None else 0,
            json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=True),
        )
    )
    payload = json.dumps(
        {"include_archived": bool(include_archived), "rows": canonical},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def resolve_import_weights(spool_data: dict) -> Optional[tuple[float, float, float]]:
    """Return (initial_weight_g, spool_weight_g, remaining_weight_g), or None if no usable initial weight."""
    filament = spool_data.get("filament") or {}
    vendor = filament.get("vendor") or {}

    spool_initial = spool_data.get("initial_weight")
    filament_weight = filament.get("weight")
    if spool_initial is not None and spool_initial > 0:
        initial = float(spool_initial)
    elif filament_weight is not None and filament_weight > 0:
        initial = float(filament_weight)
    else:
        return None

    if spool_data.get("spool_weight") is not None:
        tare = float(spool_data["spool_weight"])
    elif filament.get("spool_weight") is not None:
        tare = float(filament["spool_weight"])
    elif vendor.get("empty_spool_weight") is not None:
        tare = float(vendor["empty_spool_weight"])
    else:
        tare = DEFAULT_SPOOL_TARE_G

    used = spool_data.get("used_weight")
    rem = spool_data.get("remaining_weight")
    if used is not None:
        remaining = max(0.0, min(initial, initial - float(used)))
    elif rem is not None:
        remaining = max(0.0, min(initial, float(rem)))
    else:
        remaining = initial

    return initial, tare, remaining


def _filament_present(filament: Any) -> bool:
    if not isinstance(filament, dict):
        return False
    vendor = filament.get("vendor") or {}
    return any(
        value is not None
        for value in (
            filament.get("id"),
            filament.get("name"),
            filament.get("material"),
            vendor.get("name"),
            filament.get("color_hex"),
            filament.get("weight"),
        )
    )


def _filament_identity(filament: dict) -> tuple[str, str, str]:
    vendor = filament.get("vendor") or {}
    brand = (vendor.get("name") or "Unknown").strip()
    material = (filament.get("material") or "PLA").strip()
    name = (filament.get("name") or filament.get("material") or "Unnamed").strip()
    return brand, name, material


def _triple_key(brand: str, name: str, material: str) -> tuple[str, str, str]:
    return (brand.strip().lower(), name.strip().lower(), (material or "").strip().lower())


def _build_new_filament_spec(filament: dict, key: str) -> dict:
    brand, name, material = _filament_identity(filament)
    vendor = filament.get("vendor") or {}
    empty_tare = (
        filament["spool_weight"]
        if filament.get("spool_weight") is not None
        else vendor.get("empty_spool_weight")
    )
    nozzle_temp = filament.get("settings_extruder_temp")
    bed_temp = filament.get("settings_bed_temp")
    return {
        "key": key,
        "spoolman_filament_id": filament.get("id"),
        "brand": brand,
        "name": name,
        "material": material,
        "color_hex": filament.get("color_hex"),
        "density_g_cm3": filament.get("density"),
        "diameter_mm": filament.get("diameter"),
        "net_weight_g": filament.get("weight"),
        "empty_spool_weight_g": empty_tare,
        "nozzle_temp_min_c": nozzle_temp,
        "nozzle_temp_max_c": nozzle_temp,
        "bed_temp_min_c": bed_temp,
        "bed_temp_max_c": bed_temp,
        "article_number": filament.get("article_number"),
        "multi_color_hexes": filament.get("multi_color_hexes"),
        "multi_color_direction": filament.get("multi_color_direction"),
    }


def classify_spoolman_spools(
    db: Session,
    current_user: dict,
    projected_rows: list[dict],
    *,
    include_archived: bool = False,
) -> dict[str, Any]:
    """Classify projected Spoolman rows against the current ODIN database without writing."""
    existing_links: dict[int, list[tuple[int, Optional[str], Optional[int]]]] = {}
    for sid, qr_code, org_id, sm_id in (
        db.query(Spool.id, Spool.qr_code, Spool.org_id, Spool.spoolman_spool_id)
        .filter(Spool.spoolman_spool_id.isnot(None))
        .order_by(Spool.id)
        .all()
    ):
        existing_links.setdefault(sm_id, []).append((sid, qr_code, org_id))

    library_rows = db.query(FilamentLibrary).order_by(FilamentLibrary.id).all()
    by_sm_filament_id: dict[int, FilamentLibrary] = {
        row.spoolman_filament_id: row
        for row in library_rows
        if row.spoolman_filament_id is not None
    }
    by_triple: dict[tuple[str, str, str], list[FilamentLibrary]] = {}
    for row in library_rows:
        by_triple.setdefault(_triple_key(row.brand, row.name, row.material or ""), []).append(row)

    seen_ids: set[int] = set()
    new_rows: list[dict] = []
    linked_rows: list[dict] = []
    skipped_rows: list[dict] = []
    filaments_by_key: dict[str, dict] = {}
    linked_elsewhere = 0
    ignored_values = 0

    for row in projected_rows:
        sm_id = row.get("id")
        row_ignored = int(row.get("ignored_values") or 0)

        if sm_id is not None and sm_id in existing_links:
            if sm_id in seen_ids:
                continue
            seen_ids.add(sm_id)
            visible = [link for link in existing_links[sm_id] if check_org_access(current_user, link[2])]
            if not visible:
                linked_elsewhere += 1
                continue
            ignored_values += row_ignored
            odin_id, odin_qr, _ = visible[0]
            data = row.get("data") if not row.get("refused_text") else None
            fil = data.get("filament") if isinstance(data, dict) else None
            if _filament_present(fil):
                brand, name, material = _filament_identity(fil)
                color_hex = fil.get("color_hex")
            else:
                brand = name = material = color_hex = None
            linked_rows.append({
                "spoolman_spool_id": sm_id,
                "odin_spool_id": odin_id,
                "odin_qr_code": odin_qr,
                "brand": brand,
                "name": name,
                "material": material,
                "color_hex": color_hex,
                "remaining_weight_g": data.get("remaining_weight") if isinstance(data, dict) else None,
            })
            continue

        ignored_values += row_ignored

        if row.get("refused_text"):
            skipped_rows.append({
                "spoolman_spool_id": sm_id,
                "brand": None,
                "name": None,
                "material": None,
                "reason_code": "refused_text",
                "reason": "Text contains unsupported control characters.",
            })
            continue

        data = row.get("data") or {}
        fil = data.get("filament")
        has_fil = _filament_present(fil)
        brand, name, material = _filament_identity(fil) if has_fil else (None, None, None)

        if sm_id is None:
            skipped_rows.append({
                "spoolman_spool_id": None,
                "brand": brand,
                "name": name,
                "material": material,
                "reason_code": "invalid_id",
                "reason": "Missing or invalid Spoolman spool ID.",
            })
            continue

        if sm_id in seen_ids:
            skipped_rows.append({
                "spoolman_spool_id": sm_id,
                "brand": brand,
                "name": name,
                "material": material,
                "reason_code": "duplicate_id",
                "reason": "Duplicate Spoolman spool ID.",
            })
            continue
        seen_ids.add(sm_id)

        if data.get("archived") and not include_archived:
            skipped_rows.append({
                "spoolman_spool_id": sm_id,
                "brand": brand,
                "name": name,
                "material": material,
                "reason_code": "archived",
                "reason": "Archived in Spoolman.",
            })
            continue

        if not has_fil:
            skipped_rows.append({
                "spoolman_spool_id": sm_id,
                "brand": None,
                "name": None,
                "material": None,
                "reason_code": "no_filament",
                "reason": "No filament assigned in Spoolman.",
            })
            continue

        weights = resolve_import_weights(data)
        if weights is None:
            skipped_rows.append({
                "spoolman_spool_id": sm_id,
                "brand": brand,
                "name": name,
                "material": material,
                "reason_code": "no_initial_weight",
                "reason": "No usable initial weight on the spool or filament.",
            })
            continue

        initial_g, tare_g, remaining_g = weights
        sf_id = fil.get("id")
        matched: Optional[FilamentLibrary] = None
        if sf_id is not None and sf_id in by_sm_filament_id:
            matched = by_sm_filament_id[sf_id]
        else:
            candidates = by_triple.get(_triple_key(brand, name, material), [])
            if len(candidates) == 1:
                matched = candidates[0]

        if matched is not None:
            filament_action = "existing"
            existing_filament_id = matched.id
            filament_label = f"{matched.brand} {matched.name} ({matched.material})"
            filament_create_key = None
        else:
            filament_action = "create"
            existing_filament_id = None
            filament_label = f"{brand} {name} ({material})"
            filament_create_key = f"id:{sf_id}" if sf_id is not None else f"triple:{brand.lower()}|{name.lower()}|{material.lower()}"
            if filament_create_key not in filaments_by_key:
                filaments_by_key[filament_create_key] = _build_new_filament_spec(fil, filament_create_key)

        vendor_name = (fil.get("vendor") or {}).get("name")
        new_rows.append({
            "spoolman_spool_id": sm_id,
            "brand": brand,
            "name": name,
            "material": material,
            "color_hex": fil.get("color_hex"),
            "initial_weight_g": initial_g,
            "remaining_weight_g": remaining_g,
            "spool_weight_g": tare_g,
            "archived": bool(data.get("archived")),
            "storage_location": data.get("location"),
            "lot_number": data.get("lot_nr"),
            "price": data.get("price"),
            "notes": data.get("comment"),
            "filament_action": filament_action,
            "existing_filament_id": existing_filament_id,
            "filament_label": filament_label,
            "filament_create_key": filament_create_key,
            "ignored_values": row_ignored,
            "_vendor_name": vendor_name,
        })

    return {
        "new": new_rows,
        "linked": linked_rows,
        "skipped": skipped_rows,
        "linked_elsewhere": linked_elsewhere,
        "ignored_values": ignored_values,
        "filaments_by_key": filaments_by_key,
    }


def build_import_preview(
    db: Session,
    current_user: dict,
    projected_rows: list[dict],
    *,
    include_archived: bool = False,
) -> dict[str, Any]:
    """Return the JSON-safe preview payload for POST /api/spoolman/import/preview."""
    plan = classify_spoolman_spools(db, current_user, projected_rows, include_archived=include_archived)
    snapshot = compute_snapshot(projected_rows, include_archived=include_archived)
    public_new = [{k: v for k, v in row.items() if not k.startswith("_")} for row in plan["new"]]
    filaments_to_create = list(plan["filaments_by_key"].values())
    return {
        "snapshot": snapshot,
        "include_archived": bool(include_archived),
        "totals": {
            "new": len(public_new),
            "linked": len(plan["linked"]),
            "linked_elsewhere": plan["linked_elsewhere"],
            "skipped": len(plan["skipped"]),
            "filaments_to_create": len(filaments_to_create),
            "ignored_values": plan["ignored_values"],
        },
        "new": public_new,
        "linked": plan["linked"],
        "skipped": plan["skipped"],
        "filaments_to_create": filaments_to_create,
        "ignored_values": plan["ignored_values"],
    }


def _serialize_spoolman_filament(db: Session, spoolman_filament_id: int) -> None:
    connection = db.connection()
    if connection.dialect.name == "postgresql":
        connection.execute(
            text("SELECT pg_advisory_xact_lock(:lock_class, :key)"),
            {"lock_class": SPOOLMAN_FILAMENT_LOCK_CLASS, "key": int(spoolman_filament_id)},
        )


def confirm_spoolman_import(
    db: Session,
    current_user: dict,
    projected_rows: list[dict],
    *,
    snapshot: str,
    spool_ids: Optional[list[int]] = None,
    include_archived: bool = False,
) -> dict[str, Any]:
    """Verify snapshot, lock Spoolman links, create missing filaments and spools in one transaction."""
    actual_snapshot = compute_snapshot(projected_rows, include_archived=include_archived)
    if not isinstance(snapshot, str) or snapshot != actual_snapshot:
        raise HTTPException(
            status_code=409,
            detail="Spoolman changed since the preview. Preview again.",
        )

    # End any read-only transaction before acquiring SQLite BEGIN IMMEDIATE / PG advisory locks.
    db.rollback()

    candidate_spool_ids = sorted({
        row["id"] for row in projected_rows
        if row.get("id") is not None and not row.get("refused_text")
    })
    candidate_filament_ids = sorted({
        row["data"]["filament"]["id"]
        for row in projected_rows
        if not row.get("refused_text")
        and isinstance(row.get("data"), dict)
        and isinstance(row["data"].get("filament"), dict)
        and row["data"]["filament"].get("id") is not None
    })

    for sm_spool_id in candidate_spool_ids:
        _serialize_spoolman_link(db, sm_spool_id)
    for sm_filament_id in candidate_filament_ids:
        _serialize_spoolman_filament(db, sm_filament_id)

    plan = classify_spoolman_spools(db, current_user, projected_rows, include_archived=include_archived)
    new_by_id = {row["spoolman_spool_id"]: row for row in plan["new"]}

    if spool_ids is not None:
        requested = list(dict.fromkeys(spool_ids))
        invalid = [sid for sid in requested if sid not in new_by_id]
        if invalid:
            db.rollback()
            raise HTTPException(
                status_code=400,
                detail="One or more selected spools are not available to import.",
            )
        selected_rows = [new_by_id[sid] for sid in requested]
    else:
        selected_rows = plan["new"]

    created_filament_ids: list[int] = []
    created_filaments_by_key: dict[str, int] = {}
    created_spool_ids: list[int] = []

    dialect = db.get_bind().dialect
    actor_org = current_user.get("group_id") if current_user else None
    global_authority = bool(current_user and current_user.get("role") == "admin" and actor_org is None)
    attestation: dict[str, Any] = {}
    if type(actor_org) is int and actor_org > 0:
        attestation = {"owner_org_id": actor_org}
    elif actor_org is None and global_authority:
        attestation = {"owner_org_id": None, "global_authority": True}

    for row in selected_rows:
        if row["filament_action"] == "existing":
            filament_id = row["existing_filament_id"]
        else:
            key = row["filament_create_key"]
            if key not in created_filaments_by_key:
                spec = plan["filaments_by_key"][key]
                filament_row = FilamentLibrary(
                    brand=spec["brand"],
                    name=spec["name"],
                    material=spec["material"],
                    color_hex=spec["color_hex"],
                    is_custom=True,
                    spoolman_filament_id=spec["spoolman_filament_id"],
                    density_g_cm3=spec["density_g_cm3"],
                    diameter_mm=spec["diameter_mm"],
                    net_weight_g=spec["net_weight_g"],
                    empty_spool_weight_g=spec["empty_spool_weight_g"],
                    nozzle_temp_min_c=spec["nozzle_temp_min_c"],
                    nozzle_temp_max_c=spec["nozzle_temp_max_c"],
                    bed_temp_min_c=spec["bed_temp_min_c"],
                    bed_temp_max_c=spec["bed_temp_max_c"],
                    article_number=spec["article_number"],
                    multi_color_hexes=spec["multi_color_hexes"],
                    multi_color_direction=spec["multi_color_direction"],
                )
                db.add(filament_row)
                db.flush()
                created_filaments_by_key[key] = filament_row.id
                created_filament_ids.append(filament_row.id)
            filament_id = created_filaments_by_key[key]

        qr_code = f"SPL-{uuid.uuid4().hex[:8].upper()}"
        status = SpoolStatus.ARCHIVED if (include_archived and row["archived"]) else SpoolStatus.ACTIVE
        values = dict(
            filament_id=filament_id,
            qr_code=qr_code,
            initial_weight_g=row["initial_weight_g"],
            remaining_weight_g=row["remaining_weight_g"],
            spool_weight_g=row["spool_weight_g"],
            price=row["price"],
            vendor=row["_vendor_name"],
            lot_number=row["lot_number"],
            storage_location=row["storage_location"],
            notes=row["notes"],
            low_stock_threshold_g=50,
            spoolman_spool_id=row["spoolman_spool_id"],
            status=status,
            org_id=actor_org,
        )
        for col_name, col_value in list(values.items()):
            processor = Spool.__table__.c[col_name].type.dialect_impl(dialect).bind_processor(dialect)
            if processor is not None:
                values[col_name] = processor(col_value)
        created = _create_spool(db, values, **attestation)
        break_seal(db, created.id)
        created_spool_ids.append(created.id)

    if created_spool_ids or created_filament_ids:
        audit_details = {
            "created_spools": len(created_spool_ids),
            "created_filaments": len(created_filament_ids),
            "skipped": len(plan["skipped"]),
            "linked": len(plan["linked"]),
            "linked_elsewhere": plan["linked_elsewhere"],
            "ignored_values": plan["ignored_values"],
            "spool_ids": created_spool_ids[:AUDIT_ID_CAP],
            "spool_ids_truncated": len(created_spool_ids) > AUDIT_ID_CAP,
            "filament_ids": created_filament_ids[:AUDIT_ID_CAP],
            "filament_ids_truncated": len(created_filament_ids) > AUDIT_ID_CAP,
        }
        log_audit(db, "spoolman.imported", "spool", None, audit_details)
    db.commit()

    return {
        "created_spools": len(created_spool_ids),
        "created_filaments": len(created_filament_ids),
        "skipped": len(plan["skipped"]),
        "linked": len(plan["linked"]),
        "linked_elsewhere": plan["linked_elsewhere"],
        "ignored_values": plan["ignored_values"],
        "spool_ids": created_spool_ids,
        "filament_ids": created_filament_ids,
    }
