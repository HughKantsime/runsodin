"""Design and print labels for numbered pieces."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from core.traceability import lock_policy_scope
from core.dependencies import log_audit
from core.rbac import _get_org_filter, _is_platform_superadmin, is_scoped_token, require_action, token_scope_granted
from core.rbac_policy import action_roles
from license_manager import feature_gate
from modules.inventory.label_layout import PIECE_FIELDS, DesignInput, Layout, NewDesign
from modules.inventory.label_render import max_labels_per_request, piece_image, png, render_pages
from modules.inventory.models import LabelDesign
from modules.inventory.routes.label_designs import Database, _check_layout, _delete, _describe, _design, _save, _visible
from modules.jobs.services import find_piece, job_pieces, owner_access, piece_record, print_facts, visible_piece_references

router = APIRouter(prefix="/serials/labels", tags=["Serial labels"], dependencies=[Depends(feature_gate("traceability"))])
Reader = Annotated[dict, Depends(require_action("jobs.traceability", scope="read:jobs"))]
Manager = Annotated[dict, Depends(require_action("jobs.inspection_policy", scope="write:jobs"))]


@router.get("/designs")
def designs(user: Reader, db: Database, org_id: int | None = None):
    org = _get_org_filter(user, org_id)
    rows = _visible(db, LabelDesign, user, org).filter(LabelDesign.subject == "piece").order_by(LabelDesign.name, LabelDesign.id)
    catalogue = [_design(db, user, "serial", org, subject="piece"), *(_describe(row, user) for row in rows)]
    platform = _is_platform_superadmin(user)
    write_scope = not is_scoped_token(user) or token_scope_granted(user.get("_token_scopes", []), "write:jobs")
    manage = write_scope and (platform or (user["role"] == "admin" and "admin" in action_roles(db, "jobs.inspection_policy")))
    for design in catalogue:
        design["editable"] = manage and not design["builtin"] and (platform or design["org_id"] == user.get("group_id"))
        design["max_labels_per_request"] = max_labels_per_request(Layout.model_validate(design["spec"]))
    return {"designs": catalogue, "fields": PIECE_FIELDS, "shared_fields": PIECE_FIELDS, "org_id": org, "can_share": platform and manage}


@router.post("/designs", status_code=201)
def create_design(data: NewDesign, user: Manager, db: Database):
    if data.org_id is not None and not 1 <= data.org_id < 2**63:
        raise HTTPException(422, "Choose an existing organization.")
    owner_access(db, user, data.org_id, lock_scope=lock_policy_scope)
    return _save(LabelDesign(org_id=data.org_id, subject="piece"), data, user, db)


def writable_design(db, user, design_id):
    row = _design(db, user, design_id, _get_org_filter(user), write=True, subject="piece")
    owner_access(db, user, row.org_id)
    return row


@router.put("/designs/{design_id}")
def update_design(design_id: str, data: DesignInput, user: Manager, db: Database):
    return _save(writable_design(db, user, design_id), data, user, db)


@router.delete("/designs/{design_id}", status_code=204)
def delete_design(design_id: str, user: Manager, db: Database):
    _delete(db, writable_design(db, user, design_id))


@router.post("/preview")
def preview(spec: Layout, user: Manager, db: Database, serial: str | None = None, org_id: Annotated[int | None, Query(ge=0, lt=2**63)] = None):
    org = user.get("group_id") if org_id is None else org_id or None
    owner_access(db, user, org)
    _check_layout(spec, db, org, "piece")
    record = {"serial": "W-0042", "piece_index": 2, "piece_count": 4, "job_id": 12, "job_name": "Bracket print",
              "completed_at": "2026-12-04", "printer_name": "Printer 1", "model_name": "Mounting bracket",
              "product_name": "Bracket", "product_sku": "BR-01", "order_number": "1001"}
    if serial is not None:
        piece, job = find_piece(db, user, serial, org_id)
        record = piece_record(db, user, piece, job, details=True)
        log_audit(db, "serial_number.read", "job", job["id"], {"attempt": piece["attempt"], "piece_index": piece["piece_index"]})
    try:
        raw = png(piece_image(spec, record))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return Response(raw, media_type="image/png", headers={"Cache-Control": "private, no-store"})


@router.get("/render")
def render(design_id: str, job_id: int, user: Reader, db: Database, attempt: Annotated[int | None, Query(ge=0)] = None,
           serials: str | None = None, format: Literal["png", "pdf"] = "png", page: Annotated[int | None, Query(ge=1)] = None):
    job, seq, pieces = job_pieces(db, user, job_id, attempt)
    design = _design(db, user, design_id, _get_org_filter(user), subject="piece")
    if design["org_id"] is not None and design["org_id"] != job["charged_to_org_id"]:
        raise HTTPException(404, "Label design not found.")
    count = len(pieces)
    selected = [s.strip() for s in serials.split(",")] if serials is not None else [p["serial"] for p in pieces]
    if len(selected) > 200:
        raise HTTPException(422, "Select at most 200 pieces at a time.")
    indexed = {piece["serial"]: piece for piece in pieces}
    if not selected or any(s not in indexed for s in selected):
        raise HTTPException(404, "Serial number not found.")
    if len(set(selected)) != len(selected):
        raise HTTPException(422, "Select each serial number once.")
    layout = Layout.model_validate(design["spec"])
    common = print_facts(db, job, seq) | {"piece_count": count}
    references = {}

    def paint(serial):
        piece = indexed[serial]
        key = (piece["model_id"], piece["product_id"], piece["order_item_id"])
        if key not in references:
            references[key] = visible_piece_references(db, user, piece, job)
        return piece_image(layout, piece | common | references[key])

    try:
        raw, pages = render_pages(layout, selected, paint, format, page)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    log_audit(db, "serial_numbers.read", "job", job_id, {"attempt": seq})
    db.commit()
    return Response(raw, media_type="image/png" if format == "png" else "application/pdf",
                    headers={"X-Page-Count": str(pages), "Cache-Control": "private, no-store",
                             "Content-Disposition": f'inline; filename="serial-labels.{format}"'})
