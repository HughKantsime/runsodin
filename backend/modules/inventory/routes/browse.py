"""Inventory search, group summaries, exports and storage locations."""
from collections import Counter
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from core.audit import audit_download
from core.db import get_db
from core.dependencies import log_audit
from core.models import SystemConfig
from core.rbac import _get_org_filter, check_org_write, require_action, require_role, should_filter_org
from license_manager import require_feature
from modules.inventory.list_exports import FILAMENT_EXPORT_PARAMS, csv_download, csv_value, export_filter_presence
from modules.inventory.filament_record import FILAMENT_RECORD_FIELDS, clean_optional_text
from modules.inventory.list_records import filament_records, spool_records
from modules.inventory.listing import LibraryFilters, SpoolFields, search_filters, select_rows
from modules.inventory.models import Spool
from modules.inventory.slot_assignments import lock_slot_graph

router = APIRouter(tags=["Inventory"])
Viewer = Annotated[dict, Depends(require_role("viewer", scope="read:spools"))]
Editor = Annotated[dict, Depends(require_action("spools.edit", scope="write:spools"))]
Database = Annotated[Session, Depends(get_db)]
Filters = Annotated[LibraryFilters, Depends()]
Fields = Annotated[SpoolFields, Depends()]


@router.get("/spools/groups")
def spool_groups(by: Literal["material", "brand", "storage_location", "filament_id", "status"],
                request: Request, filters: Filters, fields: Fields, current_user: Viewer, db: Database):
    groups = {}
    field = "filament_" + by if by in ("material", "brand") else by
    for row, _ in select_rows(spool_records(db, current_user, request, fields), filters, fields, page=False):
        key = row[field]
        group = groups.setdefault(key, {"key": key, "count": 0, "remaining_weight_g": 0, "low_stock": 0})
        group["count"] += 1
        group["remaining_weight_g"] += row["remaining_weight_g"] or 0
        group["low_stock"] += int(row["is_low_stock"])
    return list(groups.values())


@router.get("/inventory/search")
def inventory_search(q: str, request: Request, current_user: Viewer, db: Database, org_id: int | None = None):
    filters = search_filters(q)
    fields = SpoolFields(org_id=org_id)
    spools = select_rows(spool_records(db, current_user, request, fields), filters, fields)
    filaments = select_rows(filament_records(db, request), filters)
    return {"spools": [row for row, _ in spools], "filaments": [row for row, _ in filaments]}


@router.get("/filaments/export")
def export_filaments(request: Request, response: Response, current_user: Viewer, db: Database,
                     filters: Filters, format: Literal["csv", "json"] = "csv"):
    require_feature("csv_export")
    rows = [row for row, _ in select_rows(filament_records(db, request), filters, response=response)]
    if format == "csv":
        columns = ["id", "brand", "name", "material", "color_hex", "cost_per_gram", *FILAMENT_RECORD_FIELDS,
                   "custom_fields"]
        result = csv_download("filaments", columns, ([csv_value(r[k]) for k in columns] for r in rows), response)
    else:
        result = rows
    audit_filters = export_filter_presence(request.query_params, FILAMENT_EXPORT_PARAMS)
    audit_download(db, "export.downloaded", details={"export": "filaments", "filters": audit_filters})
    return result


def location_key(org):
    return f"inventory.locations.{org if org is not None else 'global'}"


def visible_spools(db, user, org):
    query = db.query(Spool)
    if should_filter_org(user, org):
        query = query.filter((Spool.org_id == org) | Spool.org_id.is_(None))
    return query


@router.get("/spools/locations")
def locations(current_user: Viewer, db: Database, org_id: int | None = None):
    org = _get_org_filter(current_user, org_id)
    counts = Counter(name for name, in visible_spools(db, current_user, org).with_entities(Spool.storage_location)
                     if name)
    setting = db.get(SystemConfig, location_key(org))
    order = dict.fromkeys(setting.value if setting else [])
    order.update(dict.fromkeys(sorted(counts, key=lambda s: (s.casefold(), s))))
    return [{"name": name, "count": counts[name]} for name in order if name in counts]


def location_name(value):
    name = clean_optional_text(value, 100, "Location")
    if not name:
        raise ValueError("Enter a location name.")
    return name


class LocationOrder(BaseModel):
    order: list[str] = Field(max_length=500)

    @field_validator("order")
    @classmethod
    def names(cls, value):
        return list(dict.fromkeys(location_name(name) for name in value))


@router.put("/spools/locations/order")
def save_order(body: LocationOrder, current_user: Editor, db: Database, org_id: int | None = None):
    key = location_key(_get_org_filter(current_user, org_id))
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    insert = dialect.insert(SystemConfig).values(key=key, value=body.order)
    db.execute(insert.on_conflict_do_update(index_elements=[SystemConfig.key], set_={"value": insert.excluded.value}))
    log_audit(db, "inventory.locations_ordered", "spools", details={"count": len(body.order)})
    db.commit()
    return body


class Rename(BaseModel):
    source: str = Field(alias="from")
    to: str

    _destination = field_validator("to")(location_name)


@router.post("/spools/locations/rename")
def rename_location(body: Rename, current_user: Editor, db: Database, org_id: int | None = None):
    org = _get_org_filter(current_user, org_id)
    lock_slot_graph(db)
    query = visible_spools(db, current_user, org)
    merged = body.source != body.to and query.filter_by(storage_location=body.to).first() is not None
    written = skipped = 0
    for spool in query.filter_by(storage_location=body.source).order_by(Spool.id).with_for_update():
        if check_org_write(current_user, spool.org_id):
            spool.storage_location = body.to
            written += 1
        else:
            skipped += 1
    if written and body.source != body.to:
        setting = db.query(SystemConfig).filter_by(key=location_key(org)).with_for_update().first()
        if setting and body.source in setting.value:
            order = []
            for name in setting.value:
                if name == body.source:
                    if skipped:
                        order.append(name)
                    if body.to not in setting.value:
                        order.append(body.to)
                else:
                    order.append(name)
            setting.value = order
    result = {"written": written, "skipped": skipped, "merged": bool(written and merged)}
    log_audit(db, "inventory.location_renamed", "spools", details={**result, "from": body.source, "to": body.to})
    db.commit()
    return result
