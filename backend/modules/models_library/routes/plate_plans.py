"""Plan one printer's plates and hand the projects to the operator's slicer."""
import json
import math
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text

from core.audit import audit_download, log_audit
from core.db import get_db
from core.rbac import require_action, _is_platform_superadmin
from license_manager import feature_gate
from modules.models_library import plate_plans as plans
from modules.models_library.plate_packing import ItemError, MAX_COPIES, pack
from modules.models_library.plate_project import item_key, project

router = APIRouter(tags=["Plate plans"], dependencies=[Depends(feature_gate("plate_planner"))])


def _planner(scope):
    def check(actor=Depends(require_action("plate_plans.manage", scope=scope)), db=Depends(get_db)):
        plans.check_student(db, actor)
        return actor
    return check


read = _planner("read:jobs")
write = _planner("write:jobs")
Id = Annotated[int, Field(strict=True, ge=1, le=2147483647)]
Distance = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]


class LinkVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: str | None = None


class SlicedFile(LinkVersion):
    print_file_id: Id


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    print_file_id: Id
    object: str = Field(pattern=r"^[1-9][0-9]{0,5}$")
    count: int = Field(strict=True, ge=1)


class PlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00]+$")]
    printer_id: Id
    spacing_mm: Distance = 5
    margin_mm: Distance = 5
    items: list[Item] = Field(min_length=1, max_length=MAX_COPIES)


class PlanUpdate(PlanInput):
    expected_updated_at: str


@router.get("/print-files/{file_id}/footprints")
def file_footprints(file_id: Annotated[int, Path(ge=1, le=2147483647)], actor=Depends(read), db=Depends(get_db)):
    boxes = plans.footprints(plans.source(db, actor, file_id))
    return {"footprints": boxes, "reason": None if boxes else plans.NO_GEOMETRY}


def _arrange(db, actor, body):
    if sum(i.count for i in body.items) > MAX_COPIES:
        raise HTTPException(422, "A plan can have at most 500 copies.")
    target = plans.printer(db, actor, body.printer_id)
    org = actor.get("group_id")
    if org is None and target.org_id is not None and not _is_platform_superadmin(actor):
        raise HTTPException(404, "Printer not found.")
    if not all(v and math.isfinite(v) and v > 0 for v in (target.bed_x_mm, target.bed_y_mm)):
        raise HTTPException(422, "Set this printer's bed size first")
    files, items = {}, {}
    for request in body.items:
        fid = request.print_file_id
        if fid not in files:
            row = plans.source(db, actor, fid)
            if row.org_id not in (None, org) and not _is_platform_superadmin(actor):
                raise HTTPException(404, "Print file not found.")
            if not plans.present(row):
                raise HTTPException(409, plans.DELETED)
            boxes = plans.footprints(row)
            if not boxes:
                raise HTTPException(422, plans.NO_GEOMETRY)
            files[fid] = row.file_hash, {b["object"]: b for b in boxes}
        digest, by_key = files[fid]
        box = by_key.get(request.object)
        if not box:
            raise HTTPException(422, "Choose an object in this file.")
        key = item_key(request.model_dump())
        if key not in items:
            items[key] = dict(print_file_id=fid, payload_sha256=digest, count=0,
                              **{k: box[k] for k in ("object", "name", "w", "d", "h")})
        items[key]["count"] += request.count
    try:
        packed = pack(target.bed_x_mm, target.bed_y_mm,
                      [(key, i["w"], i["d"], i["count"]) for key, i in items.items()],
                      spacing=body.spacing_mm, margin=body.margin_mm)
    except ItemError as error:
        raise HTTPException(422, f"{items[error.key]['name']} {error.reason}") from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    layout = [dict(plate=n, placements=ps, sliced_print_file_id=None, sliced_sha256=None)
              for n, ps in enumerate(packed, 1)]
    return dict(org=org, name=body.name, printer=target.id, model=target.model or target.name,
                x=target.bed_x_mm, y=target.bed_y_mm, spacing=body.spacing_mm, margin=body.margin_mm,
                items=json.dumps(list(items.values())), layout=json.dumps(layout), updated=plans.now())


def _checked_plan(db, actor, plan_id):
    try:
        return plans.get_plan(db, actor, plan_id)[0]
    except HTTPException:
        db.rollback()
        raise


@router.post("/plate-plans")
def create_plan(body: PlanInput, actor=Depends(write), db=Depends(get_db)):
    values = _arrange(db, actor, body)
    plan_id = uuid4().hex
    db.execute(text("""INSERT INTO plate_plans (id,org_id,name,printer_id,printer_model,bed_x_mm,bed_y_mm,
        spacing_mm,margin_mm,items_json,layout_json,revision,created_by_user_id,created_at,updated_at)
        VALUES (:id,:org,:name,:printer,:model,:x,:y,:spacing,:margin,:items,:layout,1,:uid,:updated,:updated)"""),
               dict(values, id=plan_id, uid=actor["id"]))
    plan = _checked_plan(db, actor, plan_id)
    log_audit(db, "plate_plan.created", "plate_plan", details={"plan_id": plan_id})
    db.commit()
    return plan


@router.get("/plate-plans")
def list_plans(actor=Depends(read), db=Depends(get_db)):
    rows = db.execute(text("SELECT * FROM plate_plans WHERE org_id=:org OR org_id IS NULL OR :all_orgs=1 "
                           "ORDER BY updated_at DESC, id"), dict(org=actor.get("group_id"),
                                                               all_orgs=int(_is_platform_superadmin(actor))))
    result = []
    for row in rows:
        try:
            result.append(plans.authorize(db, actor, row)[0])
        except HTTPException as exc:
            if exc.status_code not in (403, 404, 409):
                raise
    return result


@router.get("/plate-plans/{plan_id}")
def read_plan(plan_id: str, actor=Depends(read), db=Depends(get_db)):
    return plans.get_plan(db, actor, plan_id)[0]


@router.put("/plate-plans/{plan_id}")
def update_plan(plan_id: str, body: PlanUpdate, actor=Depends(write), db=Depends(get_db)):
    prior, _ = plans.get_plan(db, actor, plan_id, write=True, expected_updated_at=body.expected_updated_at)
    values = _arrange(db, actor, body)
    if values["org"] not in (None, prior["org_id"]):
        raise HTTPException(404, "Plate plan not found.")
    saved = db.execute(text("""UPDATE plate_plans SET name=:name, printer_id=:printer, printer_model=:model,
        bed_x_mm=:x, bed_y_mm=:y, spacing_mm=:spacing, margin_mm=:margin, items_json=:items,
        layout_json=:layout, revision=revision+1, updated_at=:updated WHERE id=:id AND updated_at=:previous"""),
                       dict(values, id=plan_id, previous=prior["updated_at"]))
    if saved.rowcount != 1:
        raise HTTPException(409, plans.CONFLICT)
    plan = _checked_plan(db, actor, plan_id)
    log_audit(db, "plate_plan.updated", "plate_plan", details={"plan_id": plan_id})
    db.commit()
    return plan


@router.delete("/plate-plans/{plan_id}", status_code=204)
def delete_plan(plan_id: str, actor=Depends(write), db=Depends(get_db)):
    plans.get_plan(db, actor, plan_id, write=True)
    db.execute(text("DELETE FROM plate_plans WHERE id=:id"), dict(id=plan_id))
    log_audit(db, "plate_plan.deleted", "plate_plan", details={"plan_id": plan_id})
    db.commit()


@router.get("/plate-plans/{plan_id}/plan.json")
def export_plan(plan_id: str, actor=Depends(read), db=Depends(get_db)):
    plan, _ = plans.get_plan(db, actor, plan_id)
    boxes = {item_key(i): [] for i in plan["items"]}
    for plate in plan["layout"]:
        for p in plate["placements"]:
            boxes[p["key"]].append({k: p[k] for k in ("x", "y", "w", "d")})
    audit_download(db, "plate_plan.downloaded", "plate_plan", details=dict(plan_id=plan_id, format="json"))
    return dict(printer_model=plan["printer_model"], bed=dict(x_mm=plan["bed_x_mm"], y_mm=plan["bed_y_mm"]),
                items=[dict(name=i["name"], role="item", count=i["count"], footprints=boxes[item_key(i)])
                       for i in plan["items"]], filaments=[])


@router.get("/plate-plans/{plan_id}/plates/{n}/project.3mf")
def export_plate(plan_id: str, n: int, actor=Depends(read), db=Depends(get_db)):
    plan, sources = plans.get_plan(db, actor, plan_id)
    content = project(plan, plans.find_plate(plan, n), sources)
    filename = f'odin-plan-{plan_id[:8]}-r{plan["revision"]}-plate-{n}.3mf'
    audit_download(db, "plate_plan.downloaded", "plate_plan", details=dict(plan_id=plan_id, plate=n, format="3mf"))
    return Response(content, media_type="model/3mf", headers={
        "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


def _link(db, actor, plan_id, n, file_id, expected_updated_at):
    plan, _ = plans.get_plan(db, actor, plan_id, write=True, expected_updated_at=expected_updated_at)
    details = plans.link(db, actor, plan, n, file_id)
    plan = _checked_plan(db, actor, plan_id)
    log_audit(db, "plate_plan.linked" if file_id else "plate_plan.unlinked", "plate_plan", details=details)
    db.commit()
    return plan


@router.post("/plate-plans/{plan_id}/plates/{n}/sliced")
def link_slice(plan_id: str, n: int, body: SlicedFile, actor=Depends(write), db=Depends(get_db)):
    return _link(db, actor, plan_id, n, body.print_file_id, body.expected_updated_at)


@router.delete("/plate-plans/{plan_id}/plates/{n}/sliced")
def unlink_slice(plan_id: str, n: int, body: LinkVersion | None = None, expected_updated_at: str | None = None,
                 actor=Depends(write), db=Depends(get_db)):
    if body and body.expected_updated_at is not None:
        if expected_updated_at is not None and expected_updated_at != body.expected_updated_at:
            raise HTTPException(409, plans.CONFLICT)
        expected_updated_at = body.expected_updated_at
    return _link(db, actor, plan_id, n, None, expected_updated_at)
