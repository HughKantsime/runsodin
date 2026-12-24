"""Shared plate-plan access, storage and sliced-file linking. Caller owns the transaction."""
from datetime import datetime, timezone
import json
import re
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text

from core.interfaces.education_policy import assert_generic_model_reference_allowed
from core.model_preview_access import accessible_preview_file, is_education_owned_file
from core.print_file_binding import target_printer
from core.print_payload_snapshot import PayloadChanged, PayloadUnavailable, stage_payload
from core.rbac import _check_token_scope, _is_platform_superadmin, check_org_access
from core.rbac_policy import action_roles
from modules.models_library import mesh_isolation, plate_cache
from modules.models_library.file_management import _generic_parent, _file_has_active_jobs
from modules.models_library.queue_payload import printer_payload_refusal

NO_GEOMETRY = "This file has no model geometry. Upload the 3MF project file to plan with it."
CHANGED = "This file changed since the plan was made. Rebuild the plan."
REFUSED = "ODIN could not read this model within the file limits. Try a smaller 3MF project."
_PREFIX = re.compile(r"odin-plan-([0-9a-f]{8})-plate-([1-9][0-9]{0,1})(?![0-9])", re.I)


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def check_student(db, actor):
    if db.execute(text("SELECT 1 FROM education_cost_center_grants g JOIN education_cost_centers c "
                       "ON c.id=g.cost_center_id AND c.org_id=g.org_id WHERE g.user_id=:uid AND g.org_id=:org "
                       "AND g.role='student' AND g.state='active' AND c.state='active' LIMIT 1"),
                  dict(uid=actor["id"], org=actor.get("group_id"))).first():
        raise HTTPException(403, "Students must submit prints for teacher review.")


def source(db, actor, file_id):
    # Use the library listing proof even in the upload transaction. It never commits a refusal.
    row = accessible_preview_file(db, file_id, actor, listing=True)
    if is_education_owned_file(db, file_id, row.stored_path):
        raise HTTPException(404, "Print file not found.")
    _generic_parent(db, row, actor)
    assert_generic_model_reference_allowed(db, row.model_id)
    file = db.execute(text("SELECT id, org_id, model_id, file_hash, stored_path, blob_state, compatible_api_types, "
                           "bed_x_mm, bed_y_mm FROM print_files WHERE id=:id"), dict(id=file_id)).first()
    if not file or (file.org_id, file.model_id, file.stored_path) != (row.org_id, row.model_id, row.stored_path):
        raise HTTPException(404, "Print file not found.")
    return file


def printer(db, actor, printer_id):
    row = db.execute(text("SELECT id, name, model, org_id, shared, api_type, is_active, bed_x_mm, bed_y_mm "
                          "FROM printers WHERE id=:id"), dict(id=printer_id)).first()
    if not row or not (check_org_access(actor, row.org_id) or row.shared):
        raise HTTPException(404, "Printer not found.")
    return row


def inspect_file(function, *args):
    try:
        return function(*args)
    except mesh_isolation.Busy as busy:
        raise HTTPException(429, "ODIN is checking other files. Try again shortly.",
                            headers={"Retry-After": str(busy.retry_after)}) from None
    except PayloadChanged:
        raise HTTPException(409, CHANGED) from None
    except (PayloadUnavailable, OSError):
        raise HTTPException(409, "The file is unavailable. Upload it again.") from None


def footprints(row):
    if Path(row.stored_path or '').suffix.lower() in ('.gcode', '.bgcode'):
        return []
    boxes = inspect_file(plate_cache.footprints_for_row, row)
    if boxes is None:
        raise HTTPException(422, REFUSED)
    return boxes


def decode(row):
    plan = dict(row._mapping)
    plan["items"] = json.loads(plan.pop("items_json"))
    plan["layout"] = json.loads(plan.pop("layout_json"))
    return plan


def authorize(db, actor, row, *, write=False):
    if (not row or not check_org_access(actor, row.org_id)
            or (write and row.org_id is None and actor.get("group_id") is not None)):
        raise HTTPException(404, "Plate plan not found.")
    plan = decode(row)
    sources = {}
    for item in plan["items"]:
        file_id = item["print_file_id"]
        if file_id not in sources:
            file = source(db, actor, file_id)
            if file.org_id not in (None, row.org_id):
                raise HTTPException(404, "Plate plan not found.")
            sources[file_id] = file
    for plate in plan["layout"]:
        linked = plate["sliced_print_file_id"]
        if linked is not None and source(db, actor, linked).org_id != row.org_id:
            raise HTTPException(404, "Plate plan not found.")
    return plan, sources


def get_plan(db, actor, plan_id, *, write=False):
    row = db.execute(text("SELECT * FROM plate_plans WHERE id=:id"), dict(id=plan_id)).first()
    return authorize(db, actor, row, write=write)


def find_plate(plan, n):
    if not 1 <= n <= len(plan["layout"]):
        raise HTTPException(404, "Plate not found.")
    return plan["layout"][n-1]


def _verify_slice(row):
    with stage_payload(row.stored_path, row.file_hash) as snapshot:
        if snapshot.path.lower().endswith(".3mf"):
            return mesh_isolation.analyze_blocking(snapshot.path, mode="sliced").status == "ok"
        return True  # stage_payload accepts only 3MF, G-code and binary G-code


def link(db, actor, plan, n, file_id, *, automatic=False):
    plate = find_plate(plan, n)
    if automatic and plate["sliced_print_file_id"] is not None:
        return
    if file_id is not None:
        row = source(db, actor, file_id)
        if row.org_id != plan["org_id"]:
            raise HTTPException(404, "Print file not found.")
        target = printer(db, actor, plan["printer_id"])
        if (row.blob_state != "present" or target_printer(db, file_id) not in (None, target.id)
                or printer_payload_refusal(row, target) or _file_has_active_jobs(db, file_id)
                or not inspect_file(_verify_slice, row)):
            raise HTTPException(422, "Choose a sliced file that can be queued on this printer.")
    plate["sliced_print_file_id"] = file_id
    saved = db.execute(text("UPDATE plate_plans SET layout_json=:layout, updated_at=:updated "
                            "WHERE id=:id AND updated_at=:previous"),
                       dict(id=plan["id"], layout=json.dumps(plan["layout"]), updated=now(),
                            previous=plan["updated_at"]))
    if saved.rowcount != 1:
        raise HTTPException(409, "This plan changed. Refresh it and try again.")
    return dict(plan_id=plan["id"], plate=n, print_file_id=file_id, automatic=automatic)


def auto_link(db, actor, filename, file_id):
    """An optional link never takes over a plate or grants the uploader plan access."""
    match = _PREFIX.match(filename or "")
    if not match:
        return
    from license_manager import require_feature
    try:
        require_feature("plate_planner")
        if not _is_platform_superadmin(actor) and actor["role"] not in action_roles(db, "plate_plans.manage"):
            return
        if not actor.get("_slicer"):
            _check_token_scope(actor, "write:jobs")
        check_student(db, actor)
        rows = db.execute(text("SELECT * FROM plate_plans WHERE org_id IS NOT DISTINCT FROM :org "
                               "AND id LIKE :prefix LIMIT 2"),
                          dict(org=actor.get("group_id"), prefix=match[1].lower() + "%")).all()
        if len(rows) == 1:
            plan, _ = authorize(db, actor, rows[0], write=True)
            return link(db, actor, plan, int(match[2]), file_id, automatic=True)
    except HTTPException:
        # A denied, ambiguous, busy or stale link must not reject an otherwise valid upload.
        return
