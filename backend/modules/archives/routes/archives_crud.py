"""O.D.I.N. — Print Archive CRUD, Tags, AMS Preview, Reprint, and File Preview."""
from license_manager import require_feature

from core.rbac import should_filter_org

# Domain: archives
# Depends on: core, printers, jobs, organizations
# Owns tables: print_archives

import hashlib
import hmac
import csv
import io
import json
import logging
import os
from typing import Annotated, List, Optional, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel as PydanticBaseModel, Field, StrictInt
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.exc import OperationalError

from core.display_names import name_payloads, human_name
from modules.jobs.services import annotate_print_failures
from core.audit import audit_download, export_filters
from core.db import get_db
from core.farm_time import farm_zone
from core.dependencies import get_current_user, log_audit
from core.rbac import check_org_access, check_org_write, require_org_write, get_org_scope, require_action, require_role, require_superadmin

log = logging.getLogger("odin.api")
router = APIRouter()
PREVIEW_STORAGE_ROOT = "/data"


# ──────────────────────────────────────────────
# Pydantic models
# ──────────────────────────────────────────────

class ArchiveNotesUpdate(PydanticBaseModel):
    notes: Optional[str] = None


class TagsUpdate(PydanticBaseModel):
    tags: List[str]


class TagRename(PydanticBaseModel):
    old: str
    new: str


class ReprintRequest(PydanticBaseModel):
    printer_id: int
    ams_mapping: Optional[List[dict]] = None
    plate_index: StrictInt = Field(default=0, ge=0)


# ──────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────

from modules.archives.archive_payload import archive_row_to_dict as _archive_row_to_dict
from modules.archives.settlement_data import archive_statuses
from modules.archives.materials import add_materials


from modules.archives.archive_queries import ARCHIVE_PRINTER_NAME, build_archive_query as _build_archive_query


from modules.archives.access import archive_visibility, assert_archive_access


def _check_archive_org_access(db, archive_id, current_user):
    assert_archive_access(db, archive_id, current_user)


def _apply_org_scope(conditions, params, current_user, join_clauses=None):
    predicate, bindings = archive_visibility(current_user)
    conditions.append(predicate)
    params.update(bindings)
    return ""


# ──────────────────────────────────────────────
# Archive CRUD
# ──────────────────────────────────────────────

class OwnershipReconciliation(PydanticBaseModel):
    limit: StrictInt = Field(default=100, ge=1, le=100)
    after_archive_id: StrictInt = Field(default=0, ge=0)


@router.post("/archives/reconcile-ownership", tags=["Archives"])
def reconcile_archive_ownership(body: OwnershipReconciliation,
    user=Depends(require_superadmin(scope="write:jobs")), db: Session=Depends(get_db)):
    from modules.archives.legacy_ownership import resolve_legacy_archive_ownership
    try:
        result=resolve_legacy_archive_ownership(db,limit=body.limit,after_archive_id=body.after_archive_id)
        db.commit()
        return result
    except OperationalError as exc:
        db.rollback()
        if getattr(exc.orig, 'sqlstate', None) == '55P03':
            raise HTTPException(409, 'Archive repair is temporarily busy. Retry after current activity finishes.') from None
        raise
    except Exception:
        db.rollback()
        raise


@router.get("/archives", tags=["Archives"])
def list_archives(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    printer_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    tag: Optional[str] = Query(None),
    accounting: Optional[Literal["unresolved", "reconciliation_required"]] = Query(None),
    user=Depends(require_role("viewer", scope="read:jobs")),
    db: Session = Depends(get_db),
):
    """List print archives with pagination and filters."""
    conditions = []
    params = {}
    zone = farm_zone(db)
    _build_archive_query(conditions, params, printer_id, status, search,
                         start_date, end_date, None, tag, zone=zone)

    if accounting:
        conditions.append("a.accounting_state = :accounting")
        params["accounting"] = accounting

    # Org scoping — main query already JOINs printers as p
    org = get_org_scope(user)
    predicate, bindings = archive_visibility(user)
    conditions.append(predicate)
    params.update(bindings)

    statuses = None
    if accounting == 'unresolved':
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        conditions.append('a.completed_at>=:accounting_since AND a.completed_at<=:accounting_now')
        params.update(accounting_since=now - timedelta(days=30), accounting_now=now)
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — conditions are fixed predicates from _build_archive_query and archive_visibility; every value is a bound parameter.
        candidates = db.execute(text('SELECT a.* FROM print_archives a WHERE ' + ' AND '.join(conditions)), params).mappings().all()
        statuses = archive_statuses(db, candidates)
        eligible = [identifier for identifier, status in statuses.items() if status['settleable']]
        conditions.append('a.id IN (' + ','.join(f':eligible{i}' for i in range(len(eligible))) + ')' if eligible else '1=0')
        params.update({f'eligible{i}': identifier for i, identifier in enumerate(eligible)})

    where = " AND ".join(conditions) if conditions else "1=1"
    offset = (page - 1) * per_page

    # Count query needs the printer JOIN for org scoping
    count_join = " LEFT JOIN printers p ON a.printer_id = p.id" if should_filter_org(user, org) else ""
    total = db.execute(
        text(f"SELECT COUNT(*) FROM print_archives a{count_join} WHERE {where}"), params  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
    ).scalar() or 0

    rows = db.execute(
        text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
            f"SELECT a.*, {ARCHIVE_PRINTER_NAME} AS printer_name, p.nickname AS printer_nickname "
            f"FROM print_archives a "
            f"LEFT JOIN printers p ON p.id = a.printer_id "
            f"WHERE {where} "
            f"ORDER BY a.created_at DESC LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": per_page, "offset": offset},
    ).fetchall()

    if statuses is None:
        statuses = archive_statuses(db, [dict(r._mapping) for r in rows])
    items = [_archive_row_to_dict(r, db, user, statuses[r.id]) for r in rows]
    return {
        "farm_timezone": zone.key,
        "items": annotate_print_failures(db, name_payloads(db, 'archive', add_materials(db, items, user), user), archive=True, user=user),
        "total": total,
        "page": page,
        "per_page": per_page,
    }


@router.get("/archives/compare", tags=["Archives"])
def compare_archives(
    a: int = Query(..., description="First archive ID"),
    b: int = Query(..., description="Second archive ID"),
    user=Depends(require_role("viewer", scope="read:jobs")),
    db: Session = Depends(get_db),
):
    """Side-by-side comparison of two archive entries."""
    row_a = db.execute(
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragment: the ARCHIVE_PRINTER_NAME module constant; archive id is bound
        text(
            f"SELECT a.*, {ARCHIVE_PRINTER_NAME} AS printer_name, p.nickname AS printer_nickname "
            "FROM print_archives a LEFT JOIN printers p ON p.id = a.printer_id "
            "WHERE a.id = :id"
        ),
        {"id": a},
    ).fetchone()
    row_b = db.execute(
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragment: the ARCHIVE_PRINTER_NAME module constant; archive id is bound
        text(
            f"SELECT a.*, {ARCHIVE_PRINTER_NAME} AS printer_name, p.nickname AS printer_nickname "
            "FROM print_archives a LEFT JOIN printers p ON p.id = a.printer_id "
            "WHERE a.id = :id"
        ),
        {"id": b},
    ).fetchone()

    if not row_a or not row_b:
        raise HTTPException(status_code=404, detail="One or both archives not found")

    _check_archive_org_access(db, dict(row_a._mapping)["id"], user)
    _check_archive_org_access(db, dict(row_b._mapping)["id"], user)

    statuses = archive_statuses(db, [dict(row_a._mapping), dict(row_b._mapping)])
    da = name_payloads(db, 'archive', [_archive_row_to_dict(row_a, db, user, statuses[a])], user)[0]
    db_dict = name_payloads(db, 'archive', [_archive_row_to_dict(row_b, db, user, statuses[b])], user)[0]

    add_materials(db, [da, db_dict], user)

    # Build diff — fields that differ between a and b
    compare_fields = [
        "printer_display", "status", "actual_duration_seconds",
        "filament_used_grams", "cost_estimate", "started_at", "completed_at",
    ]
    diff = {}
    for f in compare_fields:
        va = da.get(f)
        vb = db_dict.get(f)
        if va != vb:
            diff[f] = {"a": va, "b": vb}

    return {"a": da, "b": db_dict, "diff": diff}


@router.get("/archives/log", tags=["Archives"])
def archive_log(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    printer_id: Optional[int] = Query(None),
    user_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    tag: Optional[str] = Query(None),
    user=Depends(require_role("viewer", scope="read:jobs")),
    db: Session = Depends(get_db),
):
    """Chronological print log — flat rows sorted by completed_at desc."""
    conditions = []
    params = {}
    _build_archive_query(conditions, params, printer_id, status, search,
                         start_date, end_date, user_id, tag, zone=farm_zone(db))

    # Org scoping — main query already JOINs printers as p
    org = get_org_scope(user)
    predicate, bindings = archive_visibility(user)
    conditions.append(predicate)
    params.update(bindings)

    where = " AND ".join(conditions) if conditions else "1=1"
    offset = (page - 1) * per_page

    count_join = " LEFT JOIN printers p ON a.printer_id = p.id" if should_filter_org(user, org) else ""
    total = db.execute(
        text(f"SELECT COUNT(*) FROM print_archives a{count_join} WHERE {where}"), params  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
    ).scalar() or 0

    rows = db.execute(
        text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
            f"SELECT a.id, a.org_id, a.consumption_json, a.print_job_id, a.print_name, a.printer_id, a.user_id, a.status, "
            f"a.started_at, a.completed_at, a.actual_duration_seconds, "
            f"a.filament_used_grams, a.cost_estimate, a.tags, a.notes AS recording_note, "
            f"{ARCHIVE_PRINTER_NAME} AS printer_name, p.nickname AS printer_nickname, "
            f"u.username AS user_name "
            f"FROM print_archives a "
            f"LEFT JOIN printers p ON p.id = a.printer_id "
            f"LEFT JOIN users u ON u.id = a.user_id "
            f"WHERE {where} "
            f"ORDER BY a.completed_at DESC LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": per_page, "offset": offset},
    ).fetchall()

    items = []
    for r in rows:
        d = dict(r._mapping)
        d["printer_display"] = (
            d.get("printer_nickname") or d.get("printer_name")
            or f"Printer {d.get('printer_id')}"
        )
        raw_tags = d.get("tags") or ""
        d["tags"] = [t.strip() for t in raw_tags.split(",") if t.strip()] if raw_tags else []
        items.append(d)

    add_materials(db, items, user)
    for item in items:
        del item["org_id"], item["consumption_json"]
    return {"items": annotate_print_failures(db, name_payloads(db, 'archive', items, user), archive=True, user=user), "total": total, "page": page, "per_page": per_page}


@router.get("/archives/log/export", tags=["Archives"])
def export_archive_log(
    printer_id: Optional[int] = Query(None),
    user_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    tag: Optional[str] = Query(None),
    user=Depends(require_role("viewer", scope="read:jobs")),
    db: Session = Depends(get_db),
):
    """Export print log as CSV."""
    require_feature("csv_export")
    conditions = []
    params = {}
    _build_archive_query(conditions, params, printer_id, status, search,
                         start_date, end_date, user_id, tag, zone=farm_zone(db))

    # Org scoping — main query already JOINs printers as p
    org = get_org_scope(user)
    predicate, bindings = archive_visibility(user)
    conditions.append(predicate)
    params.update(bindings)

    where = " AND ".join(conditions) if conditions else "1=1"

    rows = db.execute(
        text(  # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- verified safe — see docs/SEMGREP_TRIAGE.md (params bound, f-string interpolates only allowlisted/internal symbols)
            f"SELECT a.id, a.org_id, a.consumption_json, a.print_name, a.status, a.started_at, a.completed_at, "
            f"a.actual_duration_seconds, a.filament_used_grams, a.cost_estimate, "
            f"a.tags, {ARCHIVE_PRINTER_NAME} AS printer_name, u.username AS user_name "
            f"FROM print_archives a "
            f"LEFT JOIN printers p ON p.id = a.printer_id "
            f"LEFT JOIN users u ON u.id = a.user_id "
            f"WHERE {where} "
            f"ORDER BY a.completed_at DESC"
        ),
        params,
    ).mappings()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "Print Name", "Printer", "User", "Status",
        "Started", "Completed", "Duration (s)",
        "Filament (g)", "Cost", "Tags", "Materials", "Material source",
    ])
    for batch in rows.partitions(200):
        for d in add_materials(db, [dict(row) for row in batch], user):
            writer.writerow([
                d.get("print_name", ""),
                d.get("printer_name", ""),
                d.get("user_name", ""),
                d.get("status", ""),
                d.get("started_at", ""),
                d.get("completed_at", ""),
                d.get("actual_duration_seconds", ""),
                d.get("filament_used_grams", ""),
                d.get("cost_estimate", ""),
                d.get("tags", ""), json.dumps(d["materials"]), d["material_source"],
            ])

    audit_download(db, "export.downloaded", details={"export": "archive-print-log",
        "filters": export_filters(printer_id=printer_id, user_id=user_id, status=status,
                                  search=search, start_date=start_date, end_date=end_date, tag=tag)})
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=print_log.csv"},
    )


@router.get("/archives/{archive_id}", tags=["Archives"])
def get_archive(
    archive_id: int,
    user=Depends(require_role("viewer", scope="read:jobs")),
    db: Session = Depends(get_db),
):
    """Get a single print archive with full detail."""
    row = db.execute(
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- constant fragment: the ARCHIVE_PRINTER_NAME module constant; archive id is bound
        text(
            f"SELECT a.*, {ARCHIVE_PRINTER_NAME} AS printer_name, p.nickname AS printer_nickname "
            "FROM print_archives a "
            "LEFT JOIN printers p ON p.id = a.printer_id "
            "WHERE a.id = :id"
        ),
        {"id": archive_id},
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Archive not found")
    _check_archive_org_access(db, dict(row._mapping)["id"], user)
    return annotate_print_failures(db, name_payloads(db, 'archive', add_materials(db, [_archive_row_to_dict(row, db, user)], user), user), archive=True, user=user)[0]


@router.patch("/archives/{archive_id}", tags=["Archives"])
def update_archive(
    archive_id: int,
    body: ArchiveNotesUpdate,
    user=Depends(require_role("operator", scope="write:jobs")),
    db: Session = Depends(get_db),
):
    """Update archive notes."""
    org_id = assert_archive_access(db, archive_id, user)
    require_org_write(user, org_id, "archive")

    db.execute(
        text("UPDATE print_archives SET notes = :notes WHERE id = :id"),
        {"notes": body.notes, "id": archive_id},
    )
    db.commit()
    return {"status": "updated"}


@router.delete("/archives/{archive_id}", tags=["Archives"])
def delete_archive(
    archive_id: int,
    user=Depends(require_role("admin", scope="write:jobs")),
    db: Session = Depends(get_db),
):
    """Delete a print archive. Admin only."""
    org_id = assert_archive_access(db, archive_id, user)
    require_org_write(user, org_id, "archive")

    # Serialize with creation on the print row. Check for duplicates in a
    # fresh statement after any concurrent deletion has finished.
    print_id = db.scalar(text(
        "UPDATE print_jobs SET id=id WHERE id=(SELECT print_job_id FROM print_archives WHERE id=:id) "
        "RETURNING id"), {"id": archive_id})
    if print_id is not None:
        db.execute(text(
            "UPDATE print_jobs SET archive_deleted_at=CURRENT_TIMESTAMP WHERE id=:print_id "
            "AND NOT EXISTS (SELECT 1 FROM print_archives WHERE print_job_id=:print_id AND id<>:id)"),
            {"print_id": print_id, "id": archive_id})
    db.execute(text("DELETE FROM print_archives WHERE id = :id"), {"id": archive_id})
    db.commit()
    return {"status": "deleted"}


# ──────────────────────────────────────────────
# Tag Management (per-archive)
# ──────────────────────────────────────────────

@router.patch("/archives/{archive_id}/tags", tags=["Archives"])
def update_archive_tags(
    archive_id: int,
    body: TagsUpdate,
    user=Depends(require_role("operator", scope="write:jobs")),
    db: Session = Depends(get_db),
):
    """Set tags on an archive entry."""
    org_id = assert_archive_access(db, archive_id, user)
    require_org_write(user, org_id, "archive")

    # Store as comma-separated, trimmed, deduplicated
    clean = list(dict.fromkeys(t.strip() for t in body.tags if t.strip()))
    tags_str = ", ".join(clean) if clean else ""

    db.execute(
        text("UPDATE print_archives SET tags = :tags WHERE id = :id"),
        {"tags": tags_str, "id": archive_id},
    )
    db.commit()
    return {"tags": clean}


# ──────────────────────────────────────────────
# Reprint with AMS Mapping
# ──────────────────────────────────────────────

@router.get("/archives/{archive_id}/ams-preview", tags=["Archives"])
def ams_preview(
    archive_id: int,
    printer_id: Optional[int] = Query(None),
    user=Depends(require_role("viewer", scope="read:jobs")),
    db: Session = Depends(get_db),
    plate_index: Annotated[Optional[int], Query(ge=0)] = None,
):
    """Return filament requirements from an archive's file alongside a printer's AMS state."""
    archive = db.execute(
        text("SELECT * FROM print_archives WHERE id = :id"), {"id": archive_id}
    ).fetchone()
    if not archive:
        raise HTTPException(status_code=404, detail="Archive not found")

    ad = dict(archive._mapping)
    _check_archive_org_access(db, ad["id"], user)

    # Try to find the associated print_file for filament metadata
    required = []
    file_id = ad.get("print_file_id")
    if file_id:
        from core.model_preview_access import accessible_preview_file
        pf = accessible_preview_file(db, file_id, user)
        filaments_json = pf.filaments_json
        if printer_id:
            # Use the same hardware-aware picker for reprints and schedules.
            from modules.printers.services import is_h3c_printer, is_kobra_s1
            target = db.execute(text("SELECT api_type,model,machine_type FROM printers WHERE id=:id"), {"id": printer_id}).mappings().first()
            if target and (is_kobra_s1(target) or is_h3c_printer(target)):
                from core.ams_mapping import preview
                return preview(db, filaments_json, printer_id, user, stored_path=pf.stored_path, plate_index=plate_index)
        if filaments_json:
            try:
                from core.print_payload import source_filaments
                filaments = source_filaments(filaments_json)
                for f in filaments:
                    required.append({
                        "slot": f["slot"],
                        "color": f.get("color", ""),
                        "material": f.get("type", f.get("material", "")),
                    })
            except (json.JSONDecodeError, TypeError):
                pass

    # Get target printer's AMS state if provided
    available = []
    if printer_id:
        from modules.printers.models import Printer, FilamentSlot
        printer = db.query(Printer).filter(Printer.id == printer_id).first()
        if not printer or not (check_org_access(user, printer.org_id) or printer.shared):
            raise HTTPException(404, "Printer not found")
        if printer:
            slots = db.query(FilamentSlot).filter(
                FilamentSlot.printer_id == printer_id
            ).order_by(FilamentSlot.slot_number).all()
            from modules.inventory.services import enrich_catalogue_slots
            enrich_catalogue_slots(db, [printer], user)
            for s in slots:
                available.append({
                    "catalogue_name": s.catalogue_name,
                    "filament_type": getattr(s.filament_type, 'value', s.filament_type),
                    "slot": s.slot_number,
                    "do_not_feed": bool(s.do_not_feed),
                    "color": s.color or "",
                    "color_hex": s.color_hex or "",
                    "material": s.material_type or "",
                    "spool_id": s.assigned_spool_id,
                })

        from core.ams_mapping import add_preview_nozzles, selectable_slots
        available = selectable_slots(db, printer_id, printer.api_type, available)
        add_preview_nozzles(db, printer, user, required, available, pf.stored_path if file_id else None, plate_index)

    from modules.archives.ams_mapping import suggest_mapping
    suggested = suggest_mapping(required, available)
    return {"required": required, "available": available, "suggested_mapping": suggested}


@router.post("/archives/{archive_id}/reprint", tags=["Archives"])
def reprint_archive(
    archive_id: int,
    body: ReprintRequest,
    user=Depends(require_action("jobs.create", scope="write:jobs")),  # a reprint creates a job
    db: Session = Depends(get_db),
):
    """Reprint an archived job on a specified printer with optional AMS remapping."""
    from core.interfaces.queue_creation import require_queue_creation_provider
    queue_creator = require_queue_creation_provider()
    archive = db.execute(
        text("SELECT * FROM print_archives WHERE id = :id"), {"id": archive_id}
    ).fetchone()
    if not archive:
        raise HTTPException(status_code=404, detail="Archive not found")

    ad = dict(archive._mapping)
    org_id = assert_archive_access(db, archive_id, user)
    require_org_write(user, org_id, "archive", operate=True)

    from modules.printers.models import Printer, FilamentSlot
    from modules.models_library.models import Model
    from modules.jobs.models import Job
    from core.print_payload import validate_plate
    from core.registry import registry

    printer = db.query(Printer).filter(Printer.id == body.printer_id).first()
    if not printer or not (check_org_write(user, printer.org_id, operate=True) or printer.shared):
        raise HTTPException(404, "Printer not found")
    from modules.jobs.services import require_active_pin_printer
    require_active_pin_printer(printer)
    file = db.execute(text("SELECT * FROM print_files WHERE id=:id"),
                      {"id": ad.get("print_file_id")}).mappings().first()
    model = db.query(Model).filter(Model.id == file["model_id"]).first() if file else None
    if (not file or not model or not check_org_write(user, model.org_id, operate=True)
            or not check_org_write(user, file["org_id"], operate=True)):
        raise HTTPException(400, "Original print file or model not available for reprint")
    policy = registry.get_provider("EducationPolicyProvider")
    if policy is None:
        raise HTTPException(503, "Education policy unavailable")
    policy.assert_generic_model_reference_allowed(db, model.id)
    if db.execute(text("SELECT 1 FROM education_submissions WHERE print_file_id=:id"),
                  {"id": file["id"]}).first():
        raise HTTPException(409, "Education files require the Education approval workflow")
    file_path = file["stored_path"]
    if not file_path or not os.path.isfile(file_path):
        raise HTTPException(400, "Original print file not available for reprint")
    digest = hashlib.sha256()
    try:
        with open(file_path, "rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        raise HTTPException(400, "Original print file is unreadable") from None
    payload_hash = digest.hexdigest()
    for expected in (ad.get("file_hash"), file["file_hash"]):
        if expected and not hmac.compare_digest(str(expected).lower(), payload_hash):
            raise HTTPException(400, "Original print file contents changed")
    validate_plate(file_path, body.plate_index, printer.api_type)
    from core.ams_mapping import validate_for_printer
    mapping = validate_for_printer(db, body.ams_mapping, file['filaments_json'], printer.id, user, stored_path=file['stored_path'], plate_index=body.plate_index)
    identity = user if isinstance(user, dict) else vars(user)
    new_job = Job(
        item_name=human_name(model_name=model.name, original_filename=file['original_filename']),
        model_id=model.id, print_file_id=file["id"], payload_sha256=payload_hash, plate_index=body.plate_index,
        ams_mapping=mapping, printer_id=printer.id, priority=5, status="pending",
        submitted_by=identity.get("id"), charged_to_user_id=identity.get("id"),
        charged_to_org_id=identity.get("group_id"), quantity=1, hold=False,
        # The reprint dialog's printer (and its AMS mapping) is an explicit choice: pin it.
        is_locked=False, target_type="specific", target_filter=str(printer.id),
    )

    queue_creator.stage_job(db, new_job, identity)
    if mapping is not None:
        from core.ams_mapping import mapping_audit_details
        db.flush()
        log_audit(db, 'job.ams_mapping_changed', 'job', new_job.id, mapping_audit_details(new_job))
    db.commit()
    db.refresh(new_job)

    return {
        "status": "created",
        "job_id": new_job.id,
        "message": f"Reprint job created for printer {printer.name or printer.id}",
    }


# ──────────────────────────────────────────────
# File Preview (3D model serving)
# ──────────────────────────────────────────────

@router.get("/files/{file_id}/preview-model", tags=["Archives"])
def preview_model(
    file_id: int,
    user=Depends(require_role("viewer", scope="read:models")),
    db: Session = Depends(get_db),
):
    """Stream a 3MF or STL file for 3D model preview."""
    from core.model_preview_access import accessible_preview_file, preview_not_found
    row = accessible_preview_file(db, file_id, user)
    stored_path = row.stored_path
    original_name = row.original_filename or "model"
    if not stored_path:
        raise preview_not_found()
    from pathlib import Path
    real_path = Path(stored_path).resolve()
    roots = [Path(PREVIEW_STORAGE_ROOT).resolve()]
    configured_root = os.environ.get("PRINT_FILE_STORAGE_ROOT")
    if configured_root:
        configured = Path(configured_root)
        if not configured.is_absolute():
            raise HTTPException(status_code=400, detail="Print file storage root must be an absolute path")
        roots.append(configured.resolve())
    if not any(real_path.is_relative_to(root) for root in roots):
        raise HTTPException(status_code=400, detail="Invalid file path")
    if not os.path.exists(real_path):
        raise preview_not_found()

    # Determine media type
    ext = os.path.splitext(original_name)[1].lower()
    media_types = {
        ".3mf": "application/vnd.ms-package.3dmanufacturing-3dmodel+xml",
        ".stl": "application/sla",
        ".obj": "text/plain",
    }
    media_type = media_types.get(ext, "application/octet-stream")

    audit_download(db, "print_file.downloaded", "print_file", file_id, {"what": "model"})
    return FileResponse(
        real_path,
        media_type=media_type,
        filename=original_name,
    )
