"""Existing inventory list projections, shared by list, search, grouping and export."""
from fastapi import HTTPException
from core.base import SpoolStatus
from core.enum_filters import enum_filter
from core.rbac import _get_org_filter, get_org_scope, should_filter_org, check_org_write
from core.tray_identity import bound_reading
from core.spool_weight_changes import is_low_stock
from modules.inventory.catalogue import catalogue_fields
from modules.inventory.custom_fields import (
    parse_custom_query_filters, filter_spools_by_custom_fields, load_spool_definitions_index,
    load_filament_definitions_map, project_custom_fields, filter_filaments_by_custom_fields,
)
from modules.inventory.filament_record import spool_length_fields, filament_record_fields
from modules.inventory.models import Spool, SpoolTag, FilamentLibrary
from modules.inventory.spool_tags import normalize_tag_uid, tags_by_spool_ids
from modules.inventory.stock import spools_with_seals, read_spool_seal, spool_color_hex


def spool_records(db, current_user, request, fields):
    status, filament_id, printer_id = fields.status, fields.filament_id, fields.printer_id
    org_id, tag = fields.org_id, fields.tag
    raw_custom_filters = parse_custom_query_filters(request)
    query = spools_with_seals(db)

    if status:
        query = query.filter(Spool.status == enum_filter(status, SpoolStatus, "status"))
    if filament_id:
        query = query.filter(Spool.filament_id == filament_id)
    if printer_id:
        query = query.filter(Spool.location_printer_id == printer_id)
    if tag is not None:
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
            "is_low_stock": is_low_stock(s.remaining_weight_g, s.low_stock_threshold_g),
            **spool_length_fields(s),
            "custom_fields": defs_index.project(s),
            "tags": tags_map.get(s.id, []),
        }
        # Always present: the web picks each spool's applicable definitions by its organisation.
        spool_dict["org_id"] = s.org_id
        spool_dict.update(bound_reading(observation, s, s.location_printer_id, s.location_slot))
        result.append((spool_dict, s))

    return result


def filament_records(db, request):
    raw_custom_filters = parse_custom_query_filters(request)
    query = db.query(FilamentLibrary)
    defs_by_key = load_filament_definitions_map(db)
    library_filaments = filter_filaments_by_custom_fields(query.all(), raw_custom_filters, defs_by_key)
    result = []
    for f in library_filaments:
        result.append(({
            "id": f"lib_{f.id}",
            "source": "library",
            **catalogue_fields(f),
            **filament_record_fields(f),
            "custom_fields": project_custom_fields(f.custom_fields, defs_by_key),
            "brand": f.brand,
            "name": f.name,
            "material": f.material,
            "color_hex": f.color_hex,
            "cost_per_gram": f.cost_per_gram,
            "display_name": f"{f.brand} {f.name} ({f.material})",
        }, f))
    return result
