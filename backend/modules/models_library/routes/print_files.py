"""O.D.I.N. — Print File Upload and Management."""

from asyncio import CancelledError
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status, UploadFile, File, Form
from starlette.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from core.rate_limit import limiter
from core.request_worker import run_transaction
from sqlalchemy.orm import Session
from sqlalchemy import text
from typing import Optional
import json
import logging
import os
from functools import partial
import shutil
from pathlib import Path
from sqlalchemy.exc import OperationalError
from core.dependencies import log_audit
from modules.models_library.schemas import FileScheduleOptions
from modules.models_library import gcode_facts, plate_plans, upload_stream
from modules.models_library.library_search import LibraryFilters

from core.budgets import admission_settings, admit_budget
from core.quota import charge_job_quota, remember_job_charge
from core.display_names import filename_stem, display_names
from core.base import stored_filament_value
from core.audit import audit_download
from core.db import get_db
from core.db_compat import execute_insert_returning_id
from core.errors import ErrorCode, OdinError
from core.middleware.dry_run import dry_run_preview, is_dry_run
from core.rbac import AGENT_WRITE_SCOPE, check_org_access, check_org_write, require_any_scope, require_role, require_action
from core.responses import build_next_actions, next_action
from modules.models_library.printer_fit import uploaded_file_fit
from modules.models_library.upload_storage import (
    ALLOWED_PRINT_FILE_EXTENSIONS, _get_accessible_printer, _validate_studio_print_file_name,
    _studio_print_notes, _normalize_model_name, _fresh_upload_actor, _visible_upload_duplicate,
    _owned_queue_file, _own_upload_model, _new_upload_path,
)
from core.print_file_limits import MAX_PLATE_JSON_BYTES, MIB, UPLOAD_EXPANSION_REFUSALS
from modules.models_library.upload_stream import UploadPrecheckRoute

log = logging.getLogger("odin.api")

router = APIRouter(tags=["Print Files"], route_class=UploadPrecheckRoute)

def _parse_studio_profile_metadata(raw: Optional[str]) -> Optional[dict]:
    """Parse Studio's JSON profile_metadata multipart field."""
    if raw in (None, ""):
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OdinError(
            ErrorCode.validation_failed,
            f"profile_metadata must be valid JSON: {exc.msg}",
            status=400,
            retriable=False,
        ) from exc
    if not isinstance(parsed, dict):
        raise OdinError(
            ErrorCode.validation_failed,
            "profile_metadata must be a JSON object",
            status=400,
            retriable=False,
        )
    return parsed


MESH_EXTRACTION_TIMEOUT_SECONDS = 30


async def _analyze_3mf_upload(path, name=None):
    """Isolated analysis of an uploaded 3MF; 429 with Retry-After when the install is busy.
    ``name`` is the user's filename, the project-name fallback when the 3MF has no Title."""
    from modules.models_library.mesh_isolation import Busy, analyze_3mf_isolated
    try:
        return await analyze_3mf_isolated(path, timeout=MESH_EXTRACTION_TIMEOUT_SECONDS, name=name)
    except Busy as busy:
        raise HTTPException(status_code=429, detail="3MF analysis is busy; try again shortly",
                            headers={"Retry-After": str(busy.retry_after)}) from None


async def _extract_preview_mesh(path):
    """Mesh preview or None. Runs in a bounded child process (time, memory, pool)."""
    from modules.models_library.mesh_isolation import extract_mesh_isolated
    mesh = await extract_mesh_isolated(path, timeout=MESH_EXTRACTION_TIMEOUT_SECONDS)
    if mesh is None:
        log.info("3MF mesh preview not produced (refused, too large or too slow)")
    return mesh


@router.post("/print-files/upload")
@limiter.limit("30/minute")
async def upload_3mf(
    request: Request,
    file: UploadFile = File(...),
    target_printer_id: Optional[int] = Form(None),
    current_user: dict = Depends(require_action("upload.upload", scope="write:models")), db: Session = Depends(get_db)
):
    """Upload and parse a print file (.3mf, .gcode, or .bgcode)."""
    return await store_print_file(file, target_printer_id, current_user, db,
                                  disk_checked_bytes=getattr(request.state, "disk_checked_bytes", 0))


async def store_print_file(file, target_printer_id, current_user, db, *, required_scope="write:models", stage_job=None, stage_link=None, disk_checked_bytes=0):
    from modules.models_library import print_file_meta as pfm
    from core.print_file_binding import bind_file, clear_binding
    if target_printer_id is not None:
        _get_accessible_printer(db, target_printer_id, current_user, allow_shared=True)

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_PRINT_FILE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Only .3mf, .gcode, and .bgcode files are supported")

    tmp_path, file_hash = await upload_stream.write_upload(file, ext, disk_checked_bytes=disk_checked_bytes)
    stored_path = file_id = None
    final_created = commit_started = False

    def bind_upload(db, actor, file_id):
        if target_printer_id is not None:
            _get_accessible_printer(db, target_printer_id, actor, allow_shared=True)
        # A rebuilt database can reuse the id of a deleted file.
        clear_binding(db, file_id)
        bind_file(db, file_id, target_printer_id)
        return plate_plans.auto_link(db, actor, file.filename, file_id)

    def persist_upload(db, current_user, stage_job):
        nonlocal stored_path, file_id, final_created, commit_started
        current_user = _fresh_upload_actor(db, current_user, required_scope)
        if stage_job is not None:
            # Take budget authority before any file or quota writes.
            stage_job = partial(stage_job, prepared_settings=admission_settings(db, current_user.get("group_id")))
            retained = _owned_queue_file(db, file_hash, current_user, ext)
            if retained is not None:
                if details := plate_plans.auto_link(db, current_user, file.filename, retained["id"]):
                    log_audit(db, "plate_plan.linked", "plate_plan", details=details)
                stage_job(retained["id"], retained["model_id"], file_hash)
                commit_started = True
                db.commit()
                return retained
        duplicate_info = _visible_upload_duplicate(db, file_hash, current_user) if stage_job is None else None

        if ext == ".3mf":
            file_id = execute_insert_returning_id(db, """
                INSERT INTO print_files (
                    filename, project_name, print_time_seconds, total_weight_grams,
                    layer_count, layer_height, nozzle_diameter, printer_model,
                    supports_used, bed_type, filaments_json, thumbnail_b64, mesh_data,
                    file_hash, org_id, created_by, plate_count
                ) VALUES (
                    :filename, :project_name, :print_time_seconds, :total_weight_grams,
                    :layer_count, :layer_height, :nozzle_diameter, :printer_model,
                    :supports_used, :bed_type, :filaments_json, :thumbnail_b64, :mesh_json,
                    :file_hash, :org_id, :created_by, :plate_count
                )
            """, {
                "plate_count": plate_count,
                "filename": file.filename,
                "project_name": metadata.project_name,
                "print_time_seconds": metadata.print_time_seconds,
                "total_weight_grams": metadata.total_weight_grams,
                "layer_count": metadata.layer_count,
                "layer_height": metadata.layer_height,
                "nozzle_diameter": metadata.nozzle_diameter,
                "printer_model": metadata.printer_model,
                "supports_used": metadata.supports_used,
                "bed_type": metadata.bed_type,
                "filaments_json": json.dumps([{
                    "slot": f.slot,
                    "type": f.type,
                    "color": f.color,
                    "color_stated": f.color_stated,
                    "used_meters": f.used_meters,
                    "used_grams": f.used_grams
                } for f in metadata.filaments]),
                "thumbnail_b64": metadata.thumbnail_b64,
                "mesh_json": mesh_json,
                "file_hash": file_hash,
                "org_id": current_user.get("group_id"),
                "created_by": current_user["id"],
            })

            # Check for existing model with same name (multi-variant support)
            normalized_name = _normalize_model_name(filename_stem(file.filename))
            existing_model = None if target_printer_id is not None else _own_upload_model(db, normalized_name, filename_stem(file.filename), current_user.get("group_id"))

            color_req = {}
            for f_item in metadata.filaments:
                color_req[f"slot{f_item.slot}"] = {
                    "color": f_item.color,
                    "grams": round(f_item.used_grams, 2) if f_item.used_grams else 0
                }

            fil_type = "PLA"
            if metadata.filaments:
                fil_type = stored_filament_value(metadata.filaments[0].type)

            if existing_model:
                # Attach as variant to existing model
                model_id = existing_model[0]
                is_new_model = False
                db.execute(text("UPDATE print_files SET model_id = :mid WHERE id = :fid"),
                           {"mid": model_id, "fid": file_id})
                stored_quantity = db.execute(text("SELECT quantity_per_bed FROM models WHERE id = :mid"),
                                             {"mid": model_id}).scalar()
            else:
                stored_quantity = default_quantity
                # Create new model
                model_id = execute_insert_returning_id(db, """
                    INSERT INTO models (
                        name, build_time_hours, default_filament_type,
                        color_requirements, thumbnail_b64, print_file_id, category, org_id,
                        quantity_per_bed
                    ) VALUES (
                        :name, :build_time_hours, :filament_type,
                        :color_requirements, :thumbnail_b64, :print_file_id, :category, :org_id,
                        :quantity_per_bed
                    )
                """, {
                    "quantity_per_bed": default_quantity,
                    "name": normalized_name,
                    "build_time_hours": round(metadata.print_time_seconds / 3600.0, 2),
                    "filament_type": fil_type,
                    "color_requirements": json.dumps(color_req),
                    "thumbnail_b64": metadata.thumbnail_b64,
                    "print_file_id": file_id,
                    "category": "Uploaded",
                    "org_id": current_user.get("group_id")
                })
                is_new_model = True
                db.execute(text("UPDATE print_files SET model_id = :mid WHERE id = :fid"),
                           {"mid": model_id, "fid": file_id})

            # Persist file to disk
            destination = _new_upload_path(file_id, file.filename)
            with open(destination, "xb") as output:
                stored_path = str(destination)
                final_created = True
                with open(tmp_path, "rb") as source:
                    shutil.copyfileobj(source, output)
            db.execute(text("UPDATE print_files SET stored_path = :p, original_filename = :fn, storage_bytes = :size WHERE id = :id"),
                       {"p": stored_path, "fn": file.filename, "size": os.path.getsize(tmp_path), "id": file_id})

            # Bed/compatibility metadata, read by the isolated 3MF analysis
            meta = analysis.file_meta
            from modules.models_library.mesh_isolation import quick_print_readiness
            db.execute(text(
                "UPDATE print_files SET bed_x_mm = :x, bed_y_mm = :y, "
                "compatible_api_types = :types, compatibility_facts_json = :facts WHERE id = :id"
            ), {
                "x": meta["bed_x_mm"],
                "y": meta["bed_y_mm"],
                "types": meta["compatible_api_types"],
                "facts": json.dumps(meta["safety_facts"], sort_keys=True),
                "id": file_id,
            })

            if details := bind_upload(db, current_user, file_id):
                log_audit(db, "plate_plan.linked", "plate_plan", details=details)
            if stage_link is not None:
                log_audit(db, "print_file_added_from_folder", "print_file", file_id, stage_link(file_id))
            if stage_job is not None:
                stage_job(file_id, model_id, file_hash)
            log_audit(db, "print_file_uploaded", "print_file", file_id, {"target_printer_id": target_printer_id})
            if current_user.get("_slicer", {}).get("arrival") == "library":
                from core.slicer_tokens import audit
                audit(db, current_user, "stored", file_id)
            db.flush()
            commit_started = True
            db.commit()
            if required_scope == "submit:slicer":
                return {"id": file_id, "model_id": model_id, "model_name": normalized_name}

            return {
                "id": file_id,
                "display_name": display_names(db, "print_file", [file_id], current_user)[file_id],
                "filename": file.filename,
                "project_name": metadata.project_name,
                "print_time_seconds": metadata.print_time_seconds,
                "print_time_formatted": metadata.print_time_formatted(),
                "total_weight_grams": metadata.total_weight_grams,
                "layer_count": metadata.layer_count,
                "filaments": [{
                    "slot": f.slot,
                    "type": f.type,
                    "color": f.color,
                    "used_grams": f.used_grams
                } for f in metadata.filaments],
                "thumbnail_b64": metadata.thumbnail_b64,
                "is_sliced": metadata.print_time_seconds > 0,
                **quick_print_readiness(analysis.plate1_gcode),
                "model_id": model_id,
                "is_new_model": is_new_model,
                "quantity_per_bed": stored_quantity,  # model's stored sellable pieces per plate
                "printer_model": metadata.printer_model,
                "objects": plate_objects,
                "has_mesh": mesh_data is not None,
                "bed_x_mm": meta["bed_x_mm"],
                "bed_y_mm": meta["bed_y_mm"],
                "compatible_api_types": meta["compatible_api_types"],
                "compatibility_facts": meta["safety_facts"],
                "duplicate": duplicate_info,
                "target_printer_id": target_printer_id,
                **uploaded_file_fit(db, current_user, file_id),
            }

        else:
            from modules.models_library.threemf_parser import FileTooLargeError, format_print_time

            project_name = filename_stem(file.filename)
            normalized_name = _normalize_model_name(project_name)
            file_id = execute_insert_returning_id(db, """
                INSERT INTO print_files (filename, project_name, filaments_json, file_hash, org_id, created_by)
                VALUES (:filename, :project_name, :filaments_json, :file_hash, :org_id, :created_by)
            """, {"filename": file.filename, "project_name": project_name, "file_hash": file_hash,
                  "filaments_json": json.dumps([]), "org_id": current_user.get("group_id"), "created_by": current_user["id"]})

            # Persist file to disk
            destination = _new_upload_path(file_id, file.filename)
            with open(destination, "xb") as output:
                stored_path = str(destination)
                final_created = True
                with open(tmp_path, "rb") as source:
                    shutil.copyfileobj(source, output)
            seconds = plate.get("print_time_seconds")
            existing_model = None if target_printer_id is not None else _own_upload_model(db, normalized_name, project_name, current_user.get("group_id"))
            if existing_model:
                model_id = existing_model[0]
            else:
                material = plate["filaments"][0]["type"] if plate.get("filaments") else None
                model_id = execute_insert_returning_id(db, """
                    INSERT INTO models (name, build_time_hours, default_filament_type, print_file_id, category, org_id)
                    VALUES (:name, :hours, :material, :print_file_id, 'Uploaded', :org_id)
                """, {"name": normalized_name, "hours": gcode_facts.build_time_hours(seconds), "print_file_id": file_id,
                      "material": stored_filament_value(material if material != "Unknown" else None),
                      "org_id": current_user.get("group_id")})
            db.execute(text("""
                UPDATE print_files SET stored_path=:path, original_filename=:name, storage_bytes=:size,
                    model_id=:model, print_time_seconds=:seconds, total_weight_grams=:grams, layer_height=:height
                WHERE id=:id
            """), {"path": stored_path, "name": file.filename, "size": os.path.getsize(tmp_path), "model": model_id,
                   "seconds": seconds, "grams": plate.get("weight_grams"), "height": plate.get("layer_height"), "id": file_id})

            # Extract bed/compatibility metadata and persist
            try:
                meta = pfm.extract_print_file_meta(stored_path, ext)
            except (FileTooLargeError, MemoryError):
                raise HTTPException(status_code=400, detail="The file is too large to check.") from None
            db.execute(text(
                "UPDATE print_files SET bed_x_mm = :x, bed_y_mm = :y, "
                "compatible_api_types = :types, compatibility_facts_json = :facts WHERE id = :id"
            ), {
                "x": meta["bed_x_mm"],
                "y": meta["bed_y_mm"],
                "types": meta["compatible_api_types"],
                "facts": json.dumps(meta["safety_facts"], sort_keys=True),
                "id": file_id,
            })

            if details := bind_upload(db, current_user, file_id):
                log_audit(db, "plate_plan.linked", "plate_plan", details=details)
            if stage_link is not None:
                log_audit(db, "print_file_added_from_folder", "print_file", file_id, stage_link(file_id))
            if stage_job is not None:
                stage_job(file_id, model_id, file_hash)
            log_audit(db, "print_file_uploaded", "print_file", file_id, {"target_printer_id": target_printer_id})
            if current_user.get("_slicer", {}).get("arrival") == "library":
                from core.slicer_tokens import audit
                audit(db, current_user, "stored", file_id)
            db.flush()
            commit_started = True
            db.commit()
            if required_scope == "submit:slicer":
                return {"id": file_id, "model_id": model_id, "model_name": normalized_name}

            return {
                "id": file_id,
                "display_name": display_names(db, "print_file", [file_id], current_user)[file_id],
                "filename": file.filename,
                "project_name": project_name,
                "print_time_seconds": seconds or 0,
                "print_time_formatted": format_print_time(seconds or 0),
                "total_weight_grams": plate.get("weight_grams"),
                "layer_height": plate.get("layer_height"),
                "layer_count": None,
                "filaments": [],
                "thumbnail_b64": None,
                "is_sliced": True,
                "quick_print_ready": True,
                "quick_print_blocked_reason": None,
                "model_id": model_id,
                "is_new_model": existing_model is None,
                "printer_model": None,
                "objects": [],
                "has_mesh": False,
                "bed_x_mm": meta["bed_x_mm"],
                "bed_y_mm": meta["bed_y_mm"],
                "compatible_api_types": meta["compatible_api_types"],
                "compatibility_facts": meta["safety_facts"],
                "duplicate": duplicate_info,
                "target_printer_id": target_printer_id,
                **uploaded_file_fit(db, current_user, file_id),
            }

    try:
        if "_slicer_plate" in current_user:
            from core.print_payload import validate_plate
            await run_in_threadpool(validate_plate, tmp_path, current_user["_slicer_plate"], "bambu" if ext == ".3mf" else "")
        if ext == ".3mf":
            # A bounded child process parses the untrusted package.
            # The user's filename names the model when the 3MF has no Title (cert-fix-D F04-4.2-06).
            analysis = await _analyze_3mf_upload(tmp_path, name=os.path.basename(file.filename or "") or None)
            if analysis.status in UPLOAD_EXPANSION_REFUSALS:
                raise HTTPException(status_code=400, detail=UPLOAD_EXPANSION_REFUSALS[analysis.status])
            if analysis.status == "too_many_members":
                raise HTTPException(status_code=400, detail="File rejected: the .3mf has too many archive members.")
            if analysis.status == "plate_json_too_large":
                raise HTTPException(status_code=400, detail=f"File rejected: a plate description (Metadata/plate_N.json) exceeds {MAX_PLATE_JSON_BYTES // MIB} MiB.")
            if analysis.status == "safety_member_too_large":
                raise HTTPException(status_code=400, detail="File rejected: metadata in this .3mf file is too large to check.")
            if analysis.status == "bad_zip":
                raise HTTPException(status_code=400, detail="Invalid .3mf file (bad zip structure).")
            if analysis.status != "ok" or not analysis.metadata:
                raise HTTPException(status_code=400, detail="Failed to parse .3mf file")
            from modules.models_library.threemf_parser import metadata_from_dict
            metadata = metadata_from_dict(analysis.metadata)
            plate_objects = analysis.plate_objects
            plate_count = analysis.plate_count
            # Default sellable pieces = objects checked by default (wipe towers excluded).
            default_quantity = sum(1 for obj in plate_objects if isinstance(obj, dict) and obj.get("checked")) or 1
            mesh_data = analysis.mesh
            if mesh_data is None:
                log.info("3MF mesh preview not produced (refused, too large or too slow)")
            mesh_json = json.dumps(mesh_data, allow_nan=False) if mesh_data else None
        else:
            # write_upload already hashed these bytes. Read optional facts before taking the upload lock.
            try:
                _, facts = await run_in_threadpool(gcode_facts.read_facts, tmp_path)
                plate = facts["plates"][0] if facts else {}
            except Exception:
                plate = {}

        # Acquire the upload lock, recheck authority and finish the write in one worker.
        return await run_transaction(persist_upload, db, current_user, stage_job)
    except (Exception, CancelledError) as exc:
        rollback_failed = False
        try:
            db.rollback()
        except Exception:
            rollback_failed = True
        uncertain = commit_started or rollback_failed
        if final_created and not uncertain:
            try:
                Path(stored_path).unlink(missing_ok=True)
            except OSError:
                log.warning("Upload cleanup failed for file %s", file_id)
        if uncertain:
            log.warning("Upload transaction outcome unknown for file %s; payload retained", file_id)
        if isinstance(exc, CancelledError):
            raise
        if uncertain:
            reference = f" with file reference {file_id}" if file_id is not None else ""
            raise HTTPException(status_code=500, detail=f"Upload outcome is uncertain. Contact support{reference} before retrying.") from None
        if required_scope == "submit:slicer" and isinstance(exc, OSError):
            raise
        if isinstance(exc, (HTTPException, OdinError)):
            raise
        busy = isinstance(exc, OperationalError) and (
            getattr(getattr(exc, "orig", None), "sqlstate", None) == "55P03"
            or "database is locked" in str(getattr(exc, "orig", "")))
        if busy:
            raise HTTPException(status_code=409, detail="Another upload is in progress; retry this upload") from None
        log.warning("Print file upload failed (%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Unable to save print file upload") from None
    finally:
        os.unlink(tmp_path)


@router.post("/prints", status_code=status.HTTP_201_CREATED, tags=["Studio"])
async def submit_studio_print(
    request: Request,
    file: UploadFile = File(...),
    target_printer_id: int = Form(...),
    profile_metadata: Optional[str] = Form(None),
    note: Optional[str] = Form(None),
    current_user: dict = Depends(require_action("jobs.create")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE)),
    db: Session = Depends(get_db),
):
    """Queue an ODIN Studio sliced file without starting printer hardware.

    Studio sends multipart `file`, `target_printer_id`, optional
    `profile_metadata`, and optional `note`. This endpoint deliberately queues
    only: it creates a pending job linked to the uploaded print file and never
    calls dispatch/MQTT/FTP printer-start code.
    """
    filename = file.filename or ""
    _validate_studio_print_file_name(filename)
    parsed_profile_metadata = _parse_studio_profile_metadata(profile_metadata)
    printer = _get_accessible_printer(db, target_printer_id, current_user)
    from modules.models_library.queue_payload import PRINTER_PAYLOAD_SUFFIXES, TARGET_FIELDS, capture
    initial_target = capture(printer, TARGET_FIELDS)
    from modules.jobs.services import require_active_pin_printer
    require_active_pin_printer(printer)
    if Path(filename).suffix.lower() not in PRINTER_PAYLOAD_SUFFIXES.get(printer.api_type, ()):
        raise HTTPException(400, 'Uploaded file is incompatible with the selected printer API')

    if is_dry_run(request):
        return JSONResponse(status_code=200, content=dry_run_preview(
            would_execute={
                "action": "queue_studio_print",
                "filename": filename,
                "target_printer_id": target_printer_id,
                "profile_metadata": parsed_profile_metadata,
                "note": note,
                "start_mode": "queue_only",
                "dispatch_required": True,
            },
            next_actions=[
                next_action(
                    "submit_print",
                    {"target_printer_id": target_printer_id, "dry_run": False},
                    "queue the sliced file after preview",
                ),
            ],
            notes=(
                "Would persist the uploaded file, create a pending job linked "
                "to it, and assign the target printer. No DB, filesystem, or "
                "printer side effects run on dry-run."
            ),
        ))

    from core.interfaces.queue_creation import require_queue_creation_provider
    queue_creator = require_queue_creation_provider()

    uploaded = await upload_3mf(
        request=request,
        file=file,
        target_printer_id=target_printer_id,
        current_user=current_user,
        db=db,
    )
    file_id = uploaded["id"]
    filaments = uploaded.get("filaments") or []
    colors = [f.get("color") for f in filaments if f.get("color")]
    duration_seconds = uploaded.get("print_time_seconds") or 0
    duration_hours = duration_seconds / 3600.0 if duration_seconds else 0
    notes = _studio_print_notes(note, parsed_profile_metadata)

    from core.model_preview_access import accessible_preview_file
    from modules.models_library.file_management import (
        _assert_generic_payload, _generic_parent, _rollback_file_transaction,
        assert_generic_model_reference_allowed,
    )
    from modules.models_library.queue_payload import (
        FILE_FIELDS, lock_queue_reference, assert_unchanged,
        verified_queue_payload, assert_payload_unchanged, file_snapshot_predicate,
    )
    def _queue_uploaded():
        # Blocking: row locks, payload hashing and the bounded plate check of the
        # stored package run in a worker thread, never on the event loop.
        try:
            db.execute(text('UPDATE print_files SET id=id WHERE id=:id'), {'id': file_id})
            row = accessible_preview_file(db, file_id, current_user)
            _assert_generic_payload(db, row)
            if row.job_id is not None or row.model_id != uploaded.get('model_id'):
                raise HTTPException(409, 'Uploaded file changed; refresh before scheduling')
            if row.model_id is not None:
                lock_queue_reference(db, 'models', row.model_id, ('id', 'org_id'))
            parent = _generic_parent(db, row, current_user)
            assert_generic_model_reference_allowed(db, row.model_id)
            target = lock_queue_reference(db, 'printers', target_printer_id, TARGET_FIELDS)
            if target is None or not check_org_write(current_user, target.org_id, operate=True):
                raise HTTPException(404, 'Printer not found')
            target_capture = capture(target, TARGET_FIELDS)
            if target_capture != initial_target:
                raise HTTPException(409, 'Selected printer changed during upload; refresh before scheduling')
            file_capture = capture(row, FILE_FIELDS)
            parent_capture = capture(parent, ('id', 'org_id'))
            with verified_queue_payload(row, target) as payload_hash:
                assert_unchanged(db, 'print_files', file_capture)
                assert_unchanged(db, 'models', parent_capture)
                assert_unchanged(db, 'printers', target_capture)
            admit_budget(db, current_user, current_user.get("group_id"), None)
            charge = charge_job_quota(db, current_user)
            job = queue_creator.stage_values(db, {
                "item_name": display_names(db, "print_file", [row.id], current_user)[row.id],
                "model_id": row.model_id, "print_file_id": row.id,
                "payload_sha256": payload_hash, "plate_index": 0, "duration_hours": duration_hours,
                "colors_required": ",".join(colors), "quantity": 1, "priority": 5,
                "status": "pending", "printer_id": target_printer_id,
                # A printer chosen in ODIN Studio is an explicit choice: pin it.
                **({"target_type": "specific", "target_filter": str(target_printer_id)} if target_printer_id is not None else {"target_type": "specific"}),
                "hold": False, "is_locked": False, "notes": notes,
                "charged_to_user_id": current_user.get("id") if current_user else None,
                "charged_to_org_id": current_user.get("group_id") if current_user else None,
            }, current_user)
            remember_job_charge(db, charge, [job.id])
            job_id = job.id
            assert_unchanged(db, 'print_files', file_capture)
            assert_unchanged(db, 'models', parent_capture)
            assert_unchanged(db, 'printers', target_capture)
            _assert_generic_payload(db, row)
            assert_generic_model_reference_allowed(db, row.model_id)
            assert_payload_unchanged(row.stored_path, payload_hash)
            predicate, parameters = file_snapshot_predicate(file_capture)
            linked = db.execute(text(f'UPDATE print_files SET job_id=:job WHERE {predicate} AND job_id IS NULL'),  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- columns checked against the FILE_FIELDS allowlist in file_snapshot_predicate; values are bound
                                {**parameters, 'job': job_id})
            if linked.rowcount != 1:
                raise HTTPException(409, 'Print file changed; refresh before scheduling')
            db.commit()
            return job_id
        except (HTTPException, OdinError):
            _rollback_file_transaction(db, file_id)
            raise
        except Exception as exc:
            _rollback_file_transaction(db, file_id)
            log.warning('Studio queue failed for file %s (%s)', file_id, type(exc).__name__)
            raise HTTPException(500, 'Unable to queue uploaded print file. Refresh before retrying.') from None

    job_id = await run_in_threadpool(_queue_uploaded)
    queued_position = db.execute(
        text("SELECT COUNT(*) FROM jobs WHERE status IN ('pending', 'scheduled') AND id <= :id"),
        {"id": job_id},
    ).scalar()

    return {
        "id": str(job_id),
        "status": "queued",
        "queued_position": queued_position,
        "job_id": job_id,
        "file_id": file_id,
        "target_printer_id": target_printer_id,
        "target_printer_name": printer._mapping.get("name"),
        "project_name": uploaded.get("project_name"),
        "dispatch_required": True,
        "start_mode": "queue_only",
        "next_actions": build_next_actions(
            next_action("get_job", {"id": job_id}, "confirm the queued Studio job"),
            next_action("dispatch_job", {"job_id": job_id}, "start the physical print only after operator approval"),
        ),
    }


@router.get("/print-files")
def list_print_files(limit: int = Query(default=20, ge=1, le=100), include_scheduled: bool = False, filters: LibraryFilters = Depends(),
                     org_id: Optional[int] = None,
                     current_user: dict = Depends(require_role("viewer", scope="read:models")), db: Session = Depends(get_db)):
    from modules.models_library.file_management import list_generic_files
    return list_generic_files(db, current_user, limit, include_scheduled, filters, org_id=org_id)


@router.get("/print-files/{file_id}")
def get_print_file(file_id: int, printer_id: Optional[int] = None, current_user: dict = Depends(require_role("viewer", scope="read:models")), db: Session = Depends(get_db)):
    from modules.models_library.file_management import read_generic_file
    return read_generic_file(db, file_id, current_user, printer_id)


@router.delete("/print-files/{file_id}")
def delete_print_file(file_id: int, current_user: dict = Depends(require_action("upload.delete", scope="write:models")), db: Session = Depends(get_db)):
    from modules.models_library.file_management import delete_generic_file
    return delete_generic_file(db, file_id, current_user)


@router.post("/print-files/{file_id}/schedule")
def schedule_print_file(file_id: int, printer_id: Optional[int] = None, options: Optional[FileScheduleOptions] = None,
                        current_user: dict = Depends(require_action("upload.schedule", scope="write:jobs")), db: Session = Depends(get_db)):
    from modules.models_library.file_management import schedule_generic_file
    from ._models_helpers import require_schedule_options
    require_schedule_options(db, current_user, printer_id, options)
    return schedule_generic_file(db, file_id, printer_id, current_user, options.ams_mapping if options else None,
                                 hold=options.hold if options else False)


@router.get("/print-files/{file_id}/mesh", tags=["3D Viewer"])
async def get_print_file_mesh(file_id: int, current_user: dict = Depends(require_role("viewer", scope="read:models")), db: Session = Depends(get_db)):
    """Get geometry only after file and Education audience authorization."""
    from core.model_preview_access import accessible_preview_file, preview_not_found
    row = accessible_preview_file(db, file_id, current_user)
    if not row.mesh_data:
        raise preview_not_found()
    try:
        mesh = json.loads(row.mesh_data)
    except (TypeError, ValueError):
        raise preview_not_found() from None
    audit_download(db, "print_file.downloaded", "print_file", file_id, {"what": "mesh"})
    return mesh


@router.get("/models/{model_id}/mesh", tags=["3D Viewer"])
async def get_model_mesh(model_id: int, current_user: dict = Depends(require_role("viewer", scope="read:models")), db: Session = Depends(get_db)):
    """Authorize both the model and its linked original file."""
    from core.model_preview_access import preview_not_found
    model = db.execute(text("SELECT print_file_id,org_id FROM models WHERE id=:id"), {"id": model_id}).fetchone()
    if not model or not model.print_file_id or not check_org_access(current_user, model.org_id):
        raise preview_not_found()
    return await get_print_file_mesh(model.print_file_id, current_user, db)
