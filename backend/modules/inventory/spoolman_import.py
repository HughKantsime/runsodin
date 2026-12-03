"""Spoolman preview and transactional import service (F27 slice B)."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from core.base import SpoolStatus
from core.dependencies import log_audit
from core.rbac import check_org_access
from modules.inventory.custom_fields import (
    assign_custom_fields, load_filament_definitions_map, load_spool_definitions_index,
    validate_and_merge_custom_fields, validate_custom_value,
)
from modules.inventory.models import FilamentLibrary, Spool
from modules.inventory.routes.spools import _serialize_spoolman_link
from modules.inventory.spool_insert import _insert_spool_record

DEFAULT_SPOOL_TARE_G = 250.0
AUDIT_ID_CAP = 50
CUSTOM_KEY_PREVIEW_CAP = 100


def _digest(value) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _shape_extra_value(value, definition):
    if definition.field_type == "choice":
        if definition.multi_choice and isinstance(value, str):
            return [value]
        if not definition.multi_choice and isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
            return value[0]
    elif definition.field_type == "datetime" and isinstance(value, str):
        raw = value.strip(" ")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:[.,]\d+)?", raw):
            return raw + "Z"
    return value


class _ImportCustomFields:
    def __init__(self, definitions):
        self.definitions = definitions
        self.summary = {}
        self.source_hashes = {}
        self.matched_definitions = {}

    def map_row(self, row_id, extra):
        cleaned = {}
        if not extra:
            return cleaned
        # Even an unusable value or a change that cleans to the same value makes the preview stale.
        self.source_hashes[row_id] = _digest(extra)
        seen = set()
        for name in sorted(extra):
            key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
            definition = self.definitions.get(key)
            if name not in self.summary:
                self.summary[name] = {
                    "spoolman_key": name, "odin_key": key if definition else None,
                    "label": definition.label if definition else None,
                    "status": "mapped" if definition else "unmapped",
                    "rows": 0, "usable": 0, "not_usable": 0,
                }
            entry = self.summary[name]
            entry["rows"] += 1
            if definition is None:
                continue
            if key not in self.matched_definitions:
                self.matched_definitions[key] = (
                    definition.id, definition.org_id, definition.label, definition.field_type,
                    definition.multi_choice, definition.choices, definition.sort_order,
                )
            if key in seen:
                entry["not_usable"] += 1
                continue
            seen.add(key)
            try:
                value = validate_custom_value(_shape_extra_value(extra[name], definition), definition)
            except ValueError:
                value = None
            if value is None:
                entry["not_usable"] += 1
            else:
                cleaned[key] = value
                entry["usable"] += 1
        return cleaned

    def write(self, record, values):
        if values:
            assign_custom_fields(record, validate_and_merge_custom_fields(None, values, self.definitions))
        return len(values)


def compute_snapshot(plan: dict, *, include_archived: bool) -> str:
    """Hash import decisions and stable opening fields, independently of upstream order."""
    fields = ("spoolman_spool_id", "filament_action", "existing_filament_id", "filament_create_key",
              "initial_weight_g", "spool_weight_g", "archived", "storage_location", "lot_number", "price", "notes",
              "custom_fields")
    new = sorted(plan["new"], key=lambda row: row["spoolman_spool_id"])
    skipped = [(row["spoolman_spool_id"], row["reason_code"]) for row in plan["skipped"]]
    classification = {
        "include_archived": include_archived,
        "new": [{field: row[field] for field in fields} for row in new],
        "filaments_to_create": plan["filaments_by_key"],
        "custom_field_inputs": {
            entity: (mapping.source_hashes, mapping.matched_definitions)
            for entity, mapping in plan["custom_fields"].items()
        },
        "linked": sorted(row["spoolman_spool_id"] for row in plan["linked"]),
        "linked_elsewhere": plan["linked_elsewhere"],
        "skipped": sorted(skipped, key=lambda row: (row[0] or 0, row[1])),
    }
    return _digest(classification)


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


def _filament_identity(filament: dict) -> tuple[str, Optional[str], Optional[str]]:
    vendor = filament.get("vendor") or {}
    brand = (vendor.get("name") or "Unknown").strip()
    material = filament.get("material")
    name = filament.get("name") or material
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
    spool_fields = _ImportCustomFields(
        load_spool_definitions_index(db, current_user).for_spool_org(current_user.get("group_id"))
    )
    filament_fields = _ImportCustomFields(load_filament_definitions_map(db))

    for row in projected_rows:
        sm_id = row.get("id")
        row_ignored = int(row.get("ignored_values") or 0)

        if sm_id is not None and sm_id in existing_links:
            visible = [link for link in existing_links[sm_id] if check_org_access(current_user, link[2])]
            if not visible:
                linked_elsewhere += 1
                continue
            ignored_values += row_ignored
            if sm_id in seen_ids:
                skipped_rows.append({
                    "spoolman_spool_id": sm_id,
                    "brand": None, "name": None, "material": None,
                    "reason_code": "duplicate_id", "reason": "Duplicate Spoolman spool ID.",
                })
                continue
            seen_ids.add(sm_id)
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
        has_fil = isinstance(fil, dict)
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

        if not material:
            skipped_rows.append({
                "spoolman_spool_id": sm_id, "brand": brand, "name": name, "material": None,
                "reason_code": "no_material", "reason": "No material on the filament in Spoolman.",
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
                spec = _build_new_filament_spec(fil, filament_create_key)
                spec["custom_fields"] = filament_fields.map_row(filament_create_key, fil.get("extra"))
                filaments_by_key[filament_create_key] = spec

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
            "custom_fields": spool_fields.map_row(sm_id, data.get("extra")),
        })

    return {
        "new": new_rows,
        "linked": linked_rows,
        "skipped": skipped_rows,
        "linked_elsewhere": linked_elsewhere,
        "ignored_values": ignored_values,
        "filaments_by_key": filaments_by_key,
        "custom_fields": {"spool": spool_fields, "filament": filament_fields},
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
    snapshot = compute_snapshot(plan, include_archived=include_archived)
    public_new = [{k: v for k, v in row.items() if not k.startswith("_")} for row in plan["new"]]
    filaments_to_create = list(plan["filaments_by_key"].values())
    summaries = {entity: mapping.summary for entity, mapping in plan["custom_fields"].items()}
    return {
        "snapshot": snapshot,
        "include_archived": bool(include_archived),
        "totals": {
            "new": len(public_new),
            "linked": len(plan["linked"]),
            "linked_elsewhere": plan["linked_elsewhere"],
            "skipped": len(plan["skipped"]),
            "filaments_to_create": len(filaments_to_create),
            "custom_values": (sum(len(row["custom_fields"]) for row in public_new)
                              + sum(len(fil["custom_fields"]) for fil in filaments_to_create)),
            "ignored_values": plan["ignored_values"],
        },
        "new": public_new,
        "linked": plan["linked"],
        "skipped": plan["skipped"],
        "filaments_to_create": filaments_to_create,
        "custom_fields": {
            **{entity: [summary[k] for k in sorted(summary)[:CUSTOM_KEY_PREVIEW_CAP]]
               for entity, summary in summaries.items()},
            "truncated": any(len(summary) > CUSTOM_KEY_PREVIEW_CAP for summary in summaries.values()),
        },
        "ignored_values": plan["ignored_values"],
    }


def confirm_spoolman_import(
    db: Session,
    current_user: dict,
    projected_rows: list[dict],
    *,
    snapshot: str,
    spool_ids: Optional[list[int]] = None,
    include_archived: bool = False,
    custom_fields: bool = True,
) -> dict[str, Any]:
    """Verify snapshot, lock Spoolman links, create missing filaments and spools in one transaction."""
    # Acquire the exclusive import gate before classifying against current ODIN links.
    db.rollback()
    _serialize_spoolman_link(db, 0)
    plan = classify_spoolman_spools(db, current_user, projected_rows, include_archived=include_archived)
    if snapshot != compute_snapshot(plan, include_archived=include_archived):
        db.rollback()
        raise HTTPException(status_code=409, detail="Spoolman changed since the preview. Preview again.")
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
    custom_values = 0

    actor_org = current_user.get("group_id")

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
                if custom_fields:
                    custom_values += plan["custom_fields"]["filament"].write(filament_row, spec["custom_fields"])
                db.add(filament_row)
                db.flush()
                created_filaments_by_key[key] = filament_row.id
                created_filament_ids.append(filament_row.id)
            filament_id = created_filaments_by_key[key]

        status = SpoolStatus.ARCHIVED if (include_archived and row["archived"]) else SpoolStatus.ACTIVE
        values = dict(
            filament_id=filament_id,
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
        created = _insert_spool_record(db, current_user, values)
        if custom_fields and row["custom_fields"]:
            spool = db.get(Spool, created.id)
            if spool is None:
                raise RuntimeError("Fresh spool could not be loaded")
            custom_values += plan["custom_fields"]["spool"].write(spool, row["custom_fields"])
        created_spool_ids.append(created.id)

    if created_spool_ids or created_filament_ids:
        audit_details = {
            "custom_values": custom_values,
            "custom_keys_unmapped": sum(entry["status"] == "unmapped"
                                        for mapping in plan["custom_fields"].values()
                                        for entry in mapping.summary.values()),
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
        "custom_values": custom_values,
        "created_filaments": len(created_filament_ids),
        "skipped": len(plan["skipped"]),
        "linked": len(plan["linked"]),
        "linked_elsewhere": plan["linked_elsewhere"],
        "ignored_values": plan["ignored_values"],
        "spool_ids": created_spool_ids,
        "filament_ids": created_filament_ids,
    }
