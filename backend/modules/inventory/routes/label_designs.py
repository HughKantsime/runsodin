"""Organization-owned label designs, draft previews and printable pages."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from core.db import get_db
from core.dependencies import log_audit
from core.rbac import check_org_access, require_action, require_role
from modules.inventory.custom_fields import definitions_for_org, load_spool_definitions_index
from modules.inventory.label_layout import BUILTIN, DesignInput, Layout, NewDesign, builtin_layout, field_names
from modules.inventory.label_render import label_image, png, render_pages
from modules.inventory.models import LabelDesign, Spool

router = APIRouter(prefix="/spools/labels", tags=["Spool labels"])
Reader = Annotated[dict, Depends(require_role("viewer", scope="read:spools"))]
Designer = Annotated[dict, Depends(require_action("spools.edit", scope="read:spools"))]
Editor = Annotated[dict, Depends(require_action("spools.edit", scope="write:spools"))]
Database = Annotated[Session, Depends(get_db)]


def _visible(db, user):
    org = user.get("group_id")
    return db.query(LabelDesign).filter((LabelDesign.org_id == org) | LabelDesign.org_id.is_(None))


def _describe(row, user):
    return {"id": str(row.id), "name": row.name, "org_id": row.org_id, "spec": row.spec,
            "builtin": False, "editable": row.org_id is not None or user.get("role") == "admin"}


def _design(db, user, design_id, write=False):
    if design_id in BUILTIN:
        if write:
            raise HTTPException(403, "Built-in label designs are read-only.")
        return {"id": design_id, "name": design_id.capitalize(), "org_id": None, "builtin": True,
                "editable": False, "spec": builtin_layout(design_id).model_dump()}
    row = None
    if design_id.isascii() and design_id.isdigit() and len(design_id) <= 10:
        query = _visible(db, user).filter(LabelDesign.id == int(design_id))
        row = (query.with_for_update() if write else query).first()
    if row is None:
        raise HTTPException(404, "Label design not found.")
    if write and row.org_id is None and user.get("role") != "admin":
        raise HTTPException(403, "Only administrators can change shared label designs.")
    return row if write else _describe(row, user)


def _fields(db, org):
    return field_names(definitions_for_org(db, "spool", org), definitions_for_org(db, "filament", None))


def _check_layout(layout, db, org):
    try:
        layout.check_fields(_fields(db, org))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _save(row, data, user, db):
    _check_layout(data.spec, db, row.org_id)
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
def designs(user: Designer, db: Database):
    return {
        "designs": [*(_design(db, user, key) for key in BUILTIN),
                    *(_describe(row, user) for row in _visible(db, user).order_by(LabelDesign.name, LabelDesign.id))],
        "fields": _fields(db, user.get("group_id")), "shared_fields": _fields(db, None),
        "can_share": user.get("role") == "admin", "org_id": user.get("group_id"),
    }


@router.post("/designs", status_code=201)
def create_design(data: NewDesign, user: Editor, db: Database):
    org = None if data.shared else user.get("group_id")
    if org is None and user.get("role") != "admin":
        raise HTTPException(403, "Only administrators can create shared label designs.")
    return _save(LabelDesign(org_id=org), data, user, db)


@router.put("/designs/{design_id}")
def update_design(design_id: str, data: DesignInput, user: Editor, db: Database):
    return _save(_design(db, user, design_id, write=True), data, user, db)


@router.delete("/designs/{design_id}", status_code=204)
def delete_design(design_id: str, user: Editor, db: Database):
    row = _design(db, user, design_id, write=True)
    if not _owned_row(db, row).delete(synchronize_session=False):
        raise HTTPException(404, "Label design not found.")
    log_audit(db, "label_design.deleted", "label_design", row.id)
    db.commit()


def _spools(db, user, ids):
    rows = db.query(Spool).options(joinedload(Spool.filament)).filter(Spool.id.in_(ids)).all()
    if len(rows) != len(set(ids)) or any(not check_org_access(user, row.org_id) for row in rows):
        raise HTTPException(404, "Spool not found.")
    indexed = {row.id: row for row in rows}
    return [indexed[i] for i in ids]


def _painter(layout, db, user):
    spool_defs = load_spool_definitions_index(db, user)
    filament_defs = definitions_for_org(db, "filament", None)
    return lambda spool: label_image(layout, spool, spool_defs.for_spool_org(spool.org_id), filament_defs)


@router.post("/preview")
def preview(spec: Layout, spool_id: int, user: Designer, db: Database, shared: bool = False):
    spool, = _spools(db, user, [spool_id])
    _check_layout(spec, db, None if shared else user.get("group_id"))
    try:
        raw = png(_painter(spec, db, user)(spool))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(raw, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.get("/render")
def render(design_id: str, spool_ids: str, user: Reader, db: Database,
           format: Literal["png", "pdf"] = "png", page: Annotated[int | None, Query(ge=1)] = None):
    parts = [part.strip() for part in spool_ids.split(",")]
    if len(parts) > 200:
        raise HTTPException(422, "Select at most 200 spools at a time.")
    if any(not part.isascii() or not part.isdigit() or len(part) > 10 or int(part) < 1 for part in parts):
        raise HTTPException(422, "Choose valid spool IDs.")
    design = _design(db, user, design_id)
    selected = _spools(db, user, [int(part) for part in parts])
    layout = Layout.model_validate(design["spec"])
    make_label = _painter(layout, db, user)
    try:
        raw, count = render_pages(layout.page, selected, make_label, format, page)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(raw, media_type="image/png" if format == "png" else "application/pdf",
                    headers={"X-Page-Count": str(count), "Cache-Control": "private, no-store",
                             "Content-Disposition": f'inline; filename="spool-labels.{format}"'})
