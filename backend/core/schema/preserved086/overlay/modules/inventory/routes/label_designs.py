"""Organization-owned label designs, draft previews and printable pages."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from core.db import get_db
from core.dependencies import log_audit
from core.rbac import _get_org_filter, _is_platform_superadmin, check_org_write, require_action, require_org_write, require_role, should_filter_org
from core.rbac_policy import action_roles
from modules.inventory.custom_fields import definitions_for_org, load_spool_definitions_index
from modules.inventory.label_layout import BUILTIN, PIECE_FIELDS, DesignInput, Layout, NewDesign, builtin_layout, field_names
from modules.inventory.label_render import label_image, max_labels_per_request, png, render_pages
from modules.inventory.models import LabelDesign, Spool

router = APIRouter(prefix="/spools/labels", tags=["Spool labels"])
Reader = Annotated[dict, Depends(require_role("viewer", scope="read:spools"))]
# Preview is a POST: like every non-GET route it needs a write scope (the read-only token census).
Designer = Annotated[dict, Depends(require_action("spools.edit", scope="write:spools"))]
Editor = Annotated[dict, Depends(require_action("spools.edit", scope="write:spools"))]
Database = Annotated[Session, Depends(get_db)]


def _visible(db, model, user, org):
    query = db.query(model)
    if should_filter_org(user, org):
        query = query.filter((model.org_id == org) | model.org_id.is_(None))
    return query


def _describe(row, user):
    return {"id": str(row.id), "name": row.name, "org_id": row.org_id, "spec": row.spec,
            "builtin": False, "editable": check_org_write(user, row.org_id)}


def _design(db, user, design_id, org, write=False, subject="spool"):
    if design_id in (BUILTIN if subject == "spool" else ("serial",)):
        if write:
            raise HTTPException(403, "Built-in label designs are read-only.")
        return {"id": design_id, "name": design_id.capitalize(), "org_id": None, "builtin": True,
                "editable": False, "spec": builtin_layout(design_id).model_dump()}
    row = None
    if design_id.isascii() and design_id.isdigit() and len(design_id) <= 10:
        query = _visible(db, LabelDesign, user, org).filter(LabelDesign.subject == subject, LabelDesign.id == int(design_id))
        row = (query.with_for_update() if write else query).first()
    if row is None:
        raise HTTPException(404, "Label design not found.")
    if write:
        require_org_write(user, row.org_id, "label design")
    return row if write else _describe(row, user)


def _fields(db, org):
    return field_names(definitions_for_org(db, "spool", org), definitions_for_org(db, "filament", None))


def _check_layout(layout, db, org, subject="spool"):
    try:
        layout.check_fields(PIECE_FIELDS if subject == "piece" else _fields(db, org), subject)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _save(row, data, user, db):
    _check_layout(data.spec, db, row.org_id, row.subject)
    is_new = row.id is None
    values = {"name": data.name, "spec": data.spec.model_dump()}
    try:
        if is_new:
            row.name, row.spec = values["name"], values["spec"]
            db.add(row)
            db.flush()
        else:
            # SQLite does not implement SELECT FOR UPDATE. Recheck ownership in the write.
            if not _owned_row(db, row).update(values, synchronize_session=False):
                raise HTTPException(404, "Label design not found.")
            db.refresh(row)
        result = _describe(row, user)
        log_audit(db, "label_design.created" if is_new else "label_design.updated", "label_design", row.id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A label design with that name already exists.") from exc
    return result


def _owned_row(db, row):
    return db.query(LabelDesign).filter(LabelDesign.id == row.id, LabelDesign.org_id == row.org_id)


@router.get("/designs")
def designs(user: Reader, db: Database, org_id: int | None = None):
    org = _get_org_filter(user, org_id)
    rows = _visible(db, LabelDesign, user, org).filter(LabelDesign.subject == "spool").order_by(LabelDesign.name, LabelDesign.id)
    catalogue = [*(_design(db, user, key, org) for key in BUILTIN), *(_describe(row, user) for row in rows)]
    can_edit = _is_platform_superadmin(user) or user.get("role") in action_roles(db, "spools.edit")
    for design in catalogue:
        design["editable"] = can_edit and design["editable"]
        design["max_labels_per_request"] = max_labels_per_request(Layout.model_validate(design["spec"]))
    return {
        "designs": catalogue,
        "fields": _fields(db, org), "shared_fields": _fields(db, None),
        "can_share": can_edit and check_org_write(user, None), "org_id": org,
    }


@router.post("/designs", status_code=201)
def create_design(data: NewDesign, user: Editor, db: Database):
    try:
        require_org_write(user, data.org_id, "label design")
    except HTTPException as exc:
        # Creation checks a requested owner, not the existence of a saved design.
        if exc.status_code == 404:
            raise HTTPException(403, "You cannot create a label design for that owner.") from exc
        raise
    if data.org_id is not None:
        # SQLite can only bind signed 64-bit integer IDs.
        if not -(2**63) <= data.org_id < 2**63 or not db.scalar(
            text("SELECT 1 FROM groups WHERE id = :id AND is_org IS TRUE"), {"id": data.org_id}
        ):
            raise HTTPException(422, "Choose an existing organisation.")
    return _save(LabelDesign(org_id=data.org_id, subject="spool"), data, user, db)


@router.put("/designs/{design_id}")
def update_design(design_id: str, data: DesignInput, user: Editor, db: Database):
    return _save(_design(db, user, design_id, _get_org_filter(user), write=True), data, user, db)


@router.delete("/designs/{design_id}", status_code=204)
def delete_design(design_id: str, user: Editor, db: Database):
    row = _design(db, user, design_id, _get_org_filter(user), write=True)
    _delete(db, row)


def _delete(db, row):
    if not _owned_row(db, row).delete(synchronize_session=False):
        raise HTTPException(404, "Label design not found.")
    log_audit(db, "label_design.deleted", "label_design", row.id)
    db.commit()


def _spools(db, user, org, ids):
    rows = _visible(db, Spool, user, org).options(joinedload(Spool.filament)).filter(Spool.id.in_(ids)).all()
    if len(rows) != len(set(ids)):
        raise HTTPException(404, "Spool not found.")
    indexed = {row.id: row for row in rows}
    return [indexed[i] for i in ids]


def _painter(layout, db, user, org):
    spool_defs = load_spool_definitions_index(db, user, org)
    filament_defs = definitions_for_org(db, "filament", None)
    return lambda spool: label_image(layout, spool, spool_defs.for_spool_org(spool.org_id), filament_defs)


@router.post("/preview")
def preview(spec: Layout, spool_id: int, user: Designer, db: Database, shared: bool = False, org_id: int | None = None):
    org = _get_org_filter(user, org_id)
    spool, = _spools(db, user, org, [spool_id])
    _check_layout(spec, db, None if shared else org)
    try:
        raw = png(_painter(spec, db, user, org)(spool))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(raw, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.get("/render")
def render(design_id: str, spool_ids: str, user: Reader, db: Database,
           format: Literal["png", "pdf"] = "png", page: Annotated[int | None, Query(ge=1)] = None,
           org_id: int | None = None):
    parts = [part.strip() for part in spool_ids.split(",")]
    if len(parts) > 200:
        raise HTTPException(422, "Select at most 200 spools at a time.")
    if any(not part.isascii() or not part.isdigit() or len(part) > 10 or int(part) < 1 for part in parts):
        raise HTTPException(422, "Choose valid spool IDs.")
    org = _get_org_filter(user, org_id)
    design = _design(db, user, design_id, org)
    selected = _spools(db, user, org, [int(part) for part in parts])
    layout = Layout.model_validate(design["spec"])
    make_label = _painter(layout, db, user, org)
    try:
        raw, count = render_pages(layout, selected, make_label, format, page)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(raw, media_type="image/png" if format == "png" else "application/pdf",
                    headers={"X-Page-Count": str(count), "Cache-Control": "private, no-store",
                             "Content-Disposition": f'inline; filename="spool-labels.{format}"'})
