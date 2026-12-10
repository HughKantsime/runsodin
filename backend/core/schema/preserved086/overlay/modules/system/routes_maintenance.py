"""System maintenance routes — maintenance task templates, logs, status, and seed defaults."""

import logging
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel as PydanticBaseModel, Field, StrictInt, StrictStr, field_validator
from sqlalchemy import DateTime, bindparam, cast, func, literal, or_, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from core.db import get_db
from core.db_compat import sqlite_utc_timestamp
from core.errors import ErrorCode, OdinError
from core.system_config_values import config_text
from core.middleware.dry_run import dry_run_preview, is_dry_run
from core.rbac import (AGENT_READ_SCOPE, AGENT_WRITE_SCOPE, require_any_scope, require_role, require_action,
                       check_org_access, require_org_write)
from core.responses import build_next_actions, next_action
from modules.printers.models import Printer
from modules.system.maintenance_status import _applies, compute_status, display_interval, visible_printer_query
from modules.system.models import MaintenanceTask, MaintenanceLog

log = logging.getLogger("odin.api")
router = APIRouter()


def _visible_printer_query(query, user):
    return visible_printer_query(query, user)


def _authorized_printer(db, printer_id, user, *, operate, lock=False):
    query = db.query(Printer).filter(Printer.id == printer_id)
    if lock:
        connection = db.connection()
        if connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        query = query.with_for_update()
    printer = query.first()
    if not printer or not (check_org_access(user, printer.org_id) or printer.shared):
        raise OdinError(ErrorCode.printer_not_found, "Printer not found", status=404)
    if printer.org_id is None:
        require_org_write(user, printer.org_id, "printer", operate=operate)
    return printer


# ============== Pydantic models ==============

class MaintenanceTarget(PydanticBaseModel):
    printer_model_filter: Optional[str] = Field(default=None, max_length=100)
    applies_to: Literal["all", "models", "printers"] | None = None
    applies_to_values: list[StrictInt | StrictStr] | None = Field(default=None, max_length=500)

    @field_validator("applies_to", mode="before")
    @classmethod
    def valid_target(cls, value):
        if value not in (None, "all", "models", "printers"):
            raise HTTPException(422, "Choose all printers, chosen models, or chosen printers.")
        return value

    @field_validator("applies_to_values", mode="before")
    @classmethod
    def valid_values(cls, values):
        if values is not None:
            if not isinstance(values, list) or any(type(v) not in (str, int) for v in values):
                raise HTTPException(422, "Use a list of model names or printer IDs.")
            if len(values) > 500:
                raise HTTPException(422, "Choose up to 500 models or printers.")
        return values

    def target_fields(self, db, user, task=None):
        fields = self.model_fields_set
        if not fields.intersection({"printer_model_filter", "applies_to", "applies_to_values"}):
            return {}
        mode = self.applies_to
        legacy_filter = self.printer_model_filter
        if "applies_to" not in fields and "printer_model_filter" not in fields and task:
            mode = task.applies_to
            legacy_filter = task.printer_model_filter
        values = self.applies_to_values
        if "applies_to" in fields and self.printer_model_filter:
            raise HTTPException(422, "Choose either a printer selection or a model name filter.")
        visible = visible_printer_query(db.query(Printer.id), user)
        hidden_ids = set()
        if task and task.applies_to == "printers" and task.applies_to_values:
            stored_ids = set(task.applies_to_values)
            hidden_ids = stored_ids.difference(row.id for row in visible.filter(Printer.id.in_(stored_ids)))
            if hidden_ids and mode != "printers":
                raise HTTPException(409, "This task also covers printers you cannot see. "
                                         "Ask an administrator who can see them to change what it applies to.")
        if mode in ("all", None):
            if values:
                raise HTTPException(422, "Choose models or printers before adding selections.")
        elif values is None or (not values and not hidden_ids):
            raise HTTPException(422, "Choose at least one model or printer.")
        elif mode == "models":
            if any(not isinstance(v, str) or not v.strip() or len(v) > 100 for v in values):
                raise HTTPException(422, "Use model names between 1 and 100 characters long.")
            values = [v.strip() for v in values]
        else:
            if any(type(v) is not int for v in values):
                raise HTTPException(422, "Choose printers using their numeric IDs.")
            values = list(dict.fromkeys(values))
            ids = set(values)
            # Hold the selected printers through commit so a concurrent deletion can clear this task.
            connection = db.connection()
            if connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            candidates = [pid for pid in ids if -(2**63) <= pid < 2**63]
            found = visible.filter(Printer.id.in_(candidates)).order_by(Printer.id).with_for_update(read=True)
            if ids != {row.id for row in found}:
                raise HTTPException(422, "One or more chosen printers are unavailable.")
            if hidden_ids:
                values = values + sorted(hidden_ids - ids)
                if len(values) > 500:
                    raise HTTPException(422, "Choose up to 500 models or printers.")
        return {"applies_to": mode, "applies_to_values": values or None,
                "printer_model_filter": None if mode else legacy_filter}


class MaintenanceTaskCreate(MaintenanceTarget):
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    interval_print_hours: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    interval_days: Optional[int] = Field(default=None, gt=0)
    interval_print_count: Optional[int] = Field(default=None, gt=0, strict=True, le=2147483647)
    interval_filament_g: Optional[float] = Field(default=None, gt=0, strict=True, allow_inf_nan=False)
    estimated_cost: float = Field(default=0, ge=0, allow_inf_nan=False)
    estimated_downtime_min: int = Field(default=30, ge=0)


    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if value is None or not value.strip():
            raise ValueError("Name must not be empty")
        return value


class MaintenanceTaskUpdate(MaintenanceTarget):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = None
    interval_print_hours: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    interval_days: Optional[int] = Field(default=None, gt=0)
    interval_print_count: Optional[int] = Field(default=None, gt=0, strict=True, le=2147483647)
    interval_filament_g: Optional[float] = Field(default=None, gt=0, strict=True, allow_inf_nan=False)
    estimated_cost: Optional[float] = Field(default=None, ge=0, allow_inf_nan=False)
    estimated_downtime_min: Optional[int] = Field(default=None, ge=0)
    is_active: Optional[bool] = None


    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if value is None or not value.strip():
            raise ValueError("Name must not be empty")
        return value


class MaintenanceLogCreate(PydanticBaseModel):
    printer_id: int
    task_id: Optional[int] = None
    task_name: str = Field(min_length=1, max_length=200)
    performed_by: Optional[str] = Field(default=None, max_length=100)
    notes: Optional[str] = None
    cost: float = Field(default=0, ge=0, allow_inf_nan=False)
    downtime_minutes: int = Field(default=0, ge=0)
    # Optional back-dated service time. Omitted = now. Not in the future, not before 2020-01-01.
    performed_at: Optional[datetime] = None

    @field_validator("performed_at")
    @classmethod
    def valid_performed_at(cls, value):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        value = value.astimezone(timezone.utc)
        if value > datetime.now(timezone.utc):
            raise ValueError("Service date cannot be in the future")
        if value < datetime(2020, 1, 1, tzinfo=timezone.utc):
            raise ValueError("Service date cannot be before 2020-01-01")
        # Stored like the server default: naive UTC.
        return value.replace(tzinfo=None)


    @field_validator("task_name")
    @classmethod
    def valid_name(cls, value):
        if value is None or not value.strip():
            raise ValueError("Name must not be empty")
        return value


# ============== Task templates ==============

@router.get("/maintenance/tasks", tags=["Maintenance"])
def list_maintenance_tasks(
    db: Session = Depends(get_db),
    # Stacked auth (Phase 2 canonical read shape).
    current_user: dict = Depends(require_role("viewer")),
    _agent_scope: dict = Depends(
        require_any_scope("admin", AGENT_WRITE_SCOPE, AGENT_READ_SCOPE)
    ),
):
    """List all maintenance task templates."""
    tasks = db.query(MaintenanceTask).order_by(MaintenanceTask.name).all()
    printers = (visible_printer_query(db.query(Printer.id, Printer.name, Printer.model), current_user)
                .order_by(Printer.name, Printer.id).all())
    return [_task_response(task, printers) for task in tasks]


def _task_response(t, printers):
    matches = [p for p in printers if _applies(t, p)]
    summary = {"count": len(matches), "hidden_printer_count": 0}
    values = t.applies_to_values
    if t.applies_to == "printers":
        summary["hidden_printer_count"] = len(set(values or [])) - len(matches)
        values = [p.id for p in matches]
    if t.applies_to == "printers" or (t.applies_to is None and t.printer_model_filter):
        summary["printer_names"] = [p.name for p in matches]
    return {
        "applies_to": t.applies_to,
        "applies_to_values": values,
        "applies_to_summary": summary,
        "id": t.id,
        "name": t.name,
        "description": t.description,
        "printer_model_filter": t.printer_model_filter,
        "interval_print_hours": t.interval_print_hours,
        "interval_days": t.interval_days,
        "interval_print_count": t.interval_print_count,
        "interval_filament_g": t.interval_filament_g,
        "display_interval_print_hours": display_interval(t.interval_print_hours, 1),
        "display_interval_filament_g": display_interval(t.interval_filament_g, 0),
        "estimated_cost": t.estimated_cost,
        "estimated_downtime_min": t.estimated_downtime_min,
        "is_active": t.is_active,
    }


def _printed_since(db, printer_id, since):
    """Count odometer increments strictly after service and sum overlapping print hours."""
    from core.db_compat import as_utc_datetime
    floor = as_utc_datetime(since)
    # SQLite stores both ISO and space-separated UTC dates. julianday handles
    # both, but rounds subseconds, so check its boundary candidates at full precision.
    after = ('julianday(completed_counted_at) >= julianday(:since)' if db.get_bind().dialect.name == 'sqlite'
             else 'completed_counted_at > :since')
    # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- after is one of two literals chosen by dialect; printer id and since are bound
    rows = db.execute(text(
        "SELECT started_at, ended_at, completed_counted_at FROM print_jobs WHERE printer_id = :p AND " + after).bindparams(
            bindparam("since", type_=DateTime(timezone=True))),
        {"p": printer_id, "since": floor})
    hours, prints = 0.0, 0
    for started, ended, counted_at in rows:
        try:
            if as_utc_datetime(counted_at) <= floor:
                continue
            prints += 1
            if ended is not None:
                begin = max(as_utc_datetime(started), floor)
                hours += max(0.0, (as_utc_datetime(ended) - begin).total_seconds()) / 3600.0
        except (ValueError, TypeError, AttributeError):
            continue
    return hours, prints


@router.post("/maintenance/tasks", tags=["Maintenance"])
def create_maintenance_task(data: MaintenanceTaskCreate, current_user: dict = Depends(require_action("maintenance.tasks", scope="write")), db: Session = Depends(get_db)):
    """Create a new maintenance task template."""
    task = MaintenanceTask(
        name=data.name,
        description=data.description,
        **data.target_fields(db, current_user),
        interval_print_hours=data.interval_print_hours,
        interval_days=data.interval_days,
        interval_print_count=data.interval_print_count,
        interval_filament_g=data.interval_filament_g,
        estimated_cost=data.estimated_cost,
        estimated_downtime_min=data.estimated_downtime_min,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return {"id": task.id, "name": task.name, "message": "Task created"}


@router.patch("/maintenance/tasks/{task_id}", tags=["Maintenance"])
def update_maintenance_task(task_id: int, data: MaintenanceTaskUpdate, current_user: dict = Depends(require_action("maintenance.tasks", scope="write")), db: Session = Depends(get_db)):
    """Update a maintenance task template."""
    query = db.query(MaintenanceTask).filter(MaintenanceTask.id == task_id)
    task = query.first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    changes = data.model_dump(exclude_unset=True, exclude={"printer_model_filter", "applies_to", "applies_to_values"})
    target = data.target_fields(db, current_user, task)
    if target:
        # Only merge against the selection we checked. Another edit or printer deletion
        # can change its hidden members between the read and the write.
        if task.applies_to == "printers":
            # Compare the arrays in the atomic UPDATE even when the stored JSON has different spacing.
            stored = MaintenanceTask.applies_to_values
            expected = literal(task.applies_to_values, type_=stored.type)
            if db.get_bind().dialect.name == "postgresql":
                stored, expected = cast(stored, JSONB), cast(expected, JSONB)
            else:
                stored, expected = func.json(stored), func.json(expected)
            query = query.filter_by(applies_to="printers").filter(stored.is_not_distinct_from(expected))
        else:
            query = query.filter(MaintenanceTask.applies_to.is_distinct_from("printers"))
        if not query.update({**changes, **target}, synchronize_session=False):
            raise HTTPException(409, "The task selection changed. Reload the task and try again.")
    else:
        for field, value in changes.items():
            setattr(task, field, value)
    db.commit()
    return {"id": task.id, "message": "Task updated"}


@router.delete("/maintenance/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["Maintenance"])
def delete_maintenance_task(task_id: int, current_user: dict = Depends(require_role("admin", scope="write")), db: Session = Depends(get_db)):
    """Delete a task template while preserving named service history."""
    task = db.query(MaintenanceTask).filter(MaintenanceTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    db.delete(task)
    db.commit()


# ============== Maintenance logs ==============

@router.get("/maintenance/logs", tags=["Maintenance"])
def list_maintenance_logs(
    printer_id: Optional[int] = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: dict = Depends(require_role("viewer")),
    _scope: dict = Depends(require_any_scope("read", AGENT_READ_SCOPE, AGENT_WRITE_SCOPE)),
):
    """List maintenance logs, optionally filtered by printer."""
    query = _visible_printer_query(
        db.query(MaintenanceLog).join(Printer, Printer.id == MaintenanceLog.printer_id), current_user
    ).order_by(MaintenanceLog.performed_at.desc())
    if printer_id:
        query = query.filter(MaintenanceLog.printer_id == printer_id)
    logs = query.limit(limit).all()
    return [{
        "id": l.id,
        "printer_id": l.printer_id,
        "task_id": l.task_id,
        "task_name": l.task_name,
        "performed_at": l.performed_at.isoformat() if l.performed_at else None,
        "performed_by": l.performed_by,
        "notes": l.notes,
        "cost": l.cost,
        "downtime_minutes": l.downtime_minutes,
        "print_hours_at_service": l.print_hours_at_service,
        "print_count_at_service": l.print_count_at_service,
        "filament_g_at_service": l.filament_g_at_service,
    } for l in logs]


@router.post("/maintenance/logs", tags=["Maintenance"])
def create_maintenance_log(
    data: MaintenanceLogCreate,
    request: Request,
    # Stacked auth (Phase 2 canonical) — see routes_controls.py::pause_printer.
    current_user: dict = Depends(require_action("maintenance.log")),
    _agent_scope: dict = Depends(require_any_scope("admin", AGENT_WRITE_SCOPE)),
    db: Session = Depends(get_db),
):
    """Log a maintenance action performed on a printer.

    Agent-surface (v1.9.0 Phase 2): honors X-Dry-Run, emits next_actions.
    """
    printer = _authorized_printer(db, data.printer_id, current_user, operate=True, lock=not is_dry_run(request))
    if data.task_id is not None and not db.query(MaintenanceTask).filter(MaintenanceTask.id == data.task_id).first():
        raise HTTPException(404, "Task not found")
    # Snapshot the same lifetime odometer used by the status calculation.
    total_hours = max(0.0, float(printer.total_print_hours or 0))
    total_prints = printer.total_print_count or 0
    total_grams = printer.total_filament_g
    if data.performed_at is not None:
        # A back-dated service happened at an earlier odometer reading: take off the
        # hours printed since then, so hour-based tasks don't restart from today.
        since_hours, since_prints = _printed_since(db, printer.id, data.performed_at)
        total_hours = max(0.0, total_hours - since_hours)
        # A counted row retains its completion stamp even if its status changes.
        # Missing stamps leave no way to place all increments on the service timeline.
        recorded_prints = db.scalar(text(
            "SELECT COUNT(completed_counted_at) FROM print_jobs WHERE printer_id = :printer"
        ), {"printer": printer.id})
        total_prints = None if recorded_prints < total_prints else max(0, total_prints - since_prints)
        # Read the deletion marker and dated charges in one snapshot: a concurrent
        # cascade must not disappear between the history check and the sum.
        used, floor = 'used_at', ':floor'
        if db.get_bind().dialect.name == 'sqlite':
            used, floor = sqlite_utc_timestamp(used), sqlite_utc_timestamp(floor)
        # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- used/floor are the literal column name and bind placeholder, wrapped by sqlite_utc_timestamp on SQLite; performed_at, printer id and config key are bound
        since_grams, undated, last_lost = db.execute(text(
            f"SELECT COALESCE(SUM(CASE WHEN {used} > {floor} THEN weight_used_g END), 0), "
            "COUNT(*) - COUNT(used_at), (SELECT value FROM system_config WHERE key=:lost_key) "
            "FROM spool_usage WHERE charged_printer_id = :printer"
        ).bindparams(bindparam("floor", type_=DateTime)), {
            "printer": printer.id, "floor": data.performed_at, "lost_key": f"maintenance_lost_use:{printer.id}",
        }).one()
        unknown = undated or (last_lost is not None and datetime.fromisoformat(config_text(last_lost)) > data.performed_at)
        total_grams = None if unknown else max(0.0, total_grams - since_grams)

    if is_dry_run(request):
        return dry_run_preview(
            would_execute={
                "action": "complete_maintenance",
                "printer_id": data.printer_id,
                "printer_name": printer.name,
                "task_id": data.task_id,
                "task_name": data.task_name,
                "notes": data.notes,
                "cost": data.cost,
                "downtime_minutes": data.downtime_minutes,
                "print_hours_at_service": total_hours,
                "print_count_at_service": total_prints,
                "filament_g_at_service": total_grams,
                "performed_at": data.performed_at.isoformat() if data.performed_at else None,
            },
            next_actions=[
                next_action(
                    "list_maintenance_tasks",
                    {"overdue_only": True},
                    "verify task no longer overdue",
                ),
            ],
            notes=("Would insert a MaintenanceLog row and reset the printer's care counters "
                   "(prints/hours since maintenance) to 0; nothing is written on dry-run."),
        )

    log_entry = MaintenanceLog(
        printer_id=data.printer_id,
        task_id=data.task_id,
        task_name=data.task_name,
        performed_by=data.performed_by,
        notes=data.notes,
        cost=data.cost,
        downtime_minutes=data.downtime_minutes,
        print_hours_at_service=total_hours,
        print_count_at_service=total_prints,
        filament_g_at_service=total_grams,
        performed_at=data.performed_at or datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(log_entry)
    # Completing maintenance resets the printer's care counters in the same
    # transaction as the log (the task's own next-due point is recomputed from
    # this log's print_hours_at_service / performed_at by the status endpoint).
    # A back-dated entry that is now the printer's newest service sets the counters to
    # what has been printed since that date; an older one leaves them alone.
    if data.performed_at is None:
        printer.hours_since_maintenance = 0
        printer.prints_since_maintenance = 0
    else:
        newest = db.query(MaintenanceLog.performed_at).filter(
            MaintenanceLog.printer_id == printer.id).order_by(MaintenanceLog.performed_at.desc()).first()
        mine = data.performed_at.astimezone(timezone.utc).replace(tzinfo=None) if data.performed_at.tzinfo else data.performed_at
        if newest is None or newest[0] is None or newest[0].replace(tzinfo=None) <= mine:
            printer.hours_since_maintenance = round(since_hours, 2)
            printer.prints_since_maintenance = since_prints
    db.commit()
    db.refresh(log_entry)
    return {
        "id": log_entry.id,
        "message": "Maintenance logged",
        "print_hours_at_service": total_hours,
        "next_actions": build_next_actions(
            next_action(
                "list_maintenance_tasks",
                {"overdue_only": True},
                "confirm task no longer overdue",
            ),
        ),
    }


@router.delete("/maintenance/logs/{log_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["Maintenance"])
def delete_maintenance_log(log_id: int, current_user: dict = Depends(require_role("admin", scope="write")), db: Session = Depends(get_db)):
    """Delete a maintenance log entry."""
    log_entry = db.query(MaintenanceLog).filter(MaintenanceLog.id == log_id).first()
    if not log_entry:
        raise HTTPException(status_code=404, detail="Log not found")
    _authorized_printer(db, log_entry.printer_id, current_user, operate=False)
    db.delete(log_entry)
    db.commit()


# ============== Maintenance status ==============

@router.get("/maintenance/status", tags=["Maintenance"])
def get_maintenance_status(db: Session = Depends(get_db), current_user: dict = Depends(require_role("viewer")), _scope: dict = Depends(require_any_scope("read", AGENT_READ_SCOPE, AGENT_WRITE_SCOPE))):
    """Get maintenance status for all active printers. Returns per-printer task health.

    The computation lives in modules/system/maintenance_status.py (shared with the hourly
    notifier). Each printer also carries `failure_rate` (30/90 days); a printer with no
    maintenance task shows the implicit "General service" task (`is_default: true`).
    """
    return compute_status(db, current_user)


# ============== Seed defaults ==============

@router.post("/maintenance/seed-defaults", tags=["Maintenance"])
def seed_default_maintenance_tasks(current_user: dict = Depends(require_role("admin", scope="write")), db: Session = Depends(get_db)):
    """Seed default maintenance tasks for common Bambu Lab printer models."""
    defaults = [
        {"name": "General Cleaning", "description": "Clean build plate, wipe exterior, clear debris from print area",
         "printer_model_filter": None, "interval_print_hours": 50, "interval_days": 14,
         "estimated_cost": 0, "estimated_downtime_min": 15},
        {"name": "Nozzle Inspection", "description": "Check nozzle for wear, clogs, or damage — replace if needed",
         "printer_model_filter": None, "interval_print_hours": 500, "interval_days": None,
         "estimated_cost": 8, "estimated_downtime_min": 15},
        {"name": "Build Plate Check", "description": "Inspect build plate surface — clean, re-level, or replace if worn",
         "printer_model_filter": None, "interval_print_hours": 1000, "interval_days": 180,
         "estimated_cost": 30, "estimated_downtime_min": 10},
        {"name": "Belt Tension Check", "description": "Verify X/Y belt tension and adjust if loose",
         "printer_model_filter": None, "interval_print_hours": 500, "interval_days": None,
         "estimated_cost": 0, "estimated_downtime_min": 20},
        {"name": "Firmware Update Check", "description": "Check for and apply firmware updates",
         "printer_model_filter": None, "interval_print_hours": None, "interval_days": 30,
         "estimated_cost": 0, "estimated_downtime_min": 15},
        {"name": "Carbon Rod Lubrication", "description": "Lubricate carbon rods on X/Y axes (X1 series)",
         "printer_model_filter": "X1", "interval_print_hours": 200, "interval_days": None,
         "estimated_cost": 5, "estimated_downtime_min": 20},
        {"name": "HEPA Filter Replacement", "description": "Replace HEPA filter in enclosure (X1 series)",
         "printer_model_filter": "X1", "interval_print_hours": 500, "interval_days": 90,
         "estimated_cost": 12, "estimated_downtime_min": 5},
        {"name": "Purge Wiper Replacement", "description": "Replace purge/wiper assembly (X1 series)",
         "printer_model_filter": "X1", "interval_print_hours": 200, "interval_days": None,
         "estimated_cost": 6, "estimated_downtime_min": 10},
        {"name": "HEPA Filter Replacement", "description": "Replace HEPA filter in enclosure (P1S)",
         "printer_model_filter": "P1S", "interval_print_hours": 500, "interval_days": 90,
         "estimated_cost": 12, "estimated_downtime_min": 5},
        {"name": "Carbon Rod Lubrication", "description": "Lubricate carbon rods on X/Y axes (P1S)",
         "printer_model_filter": "P1S", "interval_print_hours": 200, "interval_days": None,
         "estimated_cost": 5, "estimated_downtime_min": 20},
        {"name": "Hotend Cleaning", "description": "Clean hotend assembly and check for leaks (A1 series)",
         "printer_model_filter": "A1", "interval_print_hours": 300, "interval_days": None,
         "estimated_cost": 0, "estimated_downtime_min": 20},
    ]

    created = 0
    skipped = 0
    for d in defaults:
        same_rule = MaintenanceTask.applies_to.is_(None)
        if d["printer_model_filter"] is None:
            same_rule = or_(same_rule, MaintenanceTask.applies_to == "all")
        existing = db.query(MaintenanceTask).filter(
            MaintenanceTask.name == d["name"],
            same_rule, MaintenanceTask.printer_model_filter == d["printer_model_filter"]
        ).first()
        if not existing:
            task = MaintenanceTask(**d)
            db.add(task)
            created += 1
        else:
            skipped += 1

    db.commit()
    return {"message": f"Seeded {created} tasks ({skipped} already existed)", "created": created, "skipped": skipped}
