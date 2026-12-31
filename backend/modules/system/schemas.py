"""
modules/system/schemas.py — Pydantic schemas for the system domain.
"""

from datetime import datetime
from typing import Optional, List, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class MaintenanceTaskBase(BaseModel):
    name: str
    description: Optional[str] = None
    printer_model_filter: Optional[str] = None
    interval_print_hours: Optional[float] = None
    interval_days: Optional[int] = None
    interval_print_count: Optional[int] = Field(default=None, gt=0, strict=True, le=2147483647)
    interval_filament_g: Optional[float] = Field(default=None, gt=0, strict=True, allow_inf_nan=False)
    estimated_cost: float = 0
    estimated_downtime_min: int = 30
    is_active: bool = True


class MaintenanceTaskCreate(MaintenanceTaskBase):
    pass


class MaintenanceTaskUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    printer_model_filter: Optional[str] = None
    interval_print_hours: Optional[float] = None
    interval_days: Optional[int] = None
    interval_print_count: Optional[int] = Field(default=None, gt=0, strict=True, le=2147483647)
    interval_filament_g: Optional[float] = Field(default=None, gt=0, strict=True, allow_inf_nan=False)
    estimated_cost: Optional[float] = None
    estimated_downtime_min: Optional[int] = None
    is_active: Optional[bool] = None


class MaintenanceTaskResponse(MaintenanceTaskBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime


class MaintenanceLogBase(BaseModel):
    printer_id: int
    task_id: Optional[int] = None
    task_name: str
    performed_by: Optional[str] = None
    notes: Optional[str] = None
    cost: float = 0
    downtime_minutes: int = 0
    print_hours_at_service: float = 0
    print_count_at_service: Optional[int] = None
    filament_g_at_service: Optional[float] = None


class MaintenanceLogCreate(MaintenanceLogBase):
    pass


class MaintenanceLogResponse(MaintenanceLogBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    performed_at: datetime


# ============== General / Core Schemas ==============

class DispatchFreeze(BaseModel):
    release: Optional[str] = None
    until: Optional[str] = None


class DatabaseIntegrity(BaseModel):
    status: str
    checked_at: Optional[str] = None


class DatabaseBackup(BaseModel):
    status: str
    last_success_at: Optional[str] = None


class HealthCheck(BaseModel):
    status: str = "ok"
    version: str
    database: str
    spoolman_connected: bool = False
    dispatch_freeze: Optional[DispatchFreeze] = None
    database_integrity: Optional[DatabaseIntegrity] = None
    database_backup: Optional[DatabaseBackup] = None
    audit_integrity: Optional[dict] = None


class PaginatedResponse(BaseModel):
    """Generic paginated response wrapper."""
    items: List[Any]
    total: int
    page: int
    page_size: int
    pages: int


# PUT /config body (routes_config.update_config).
class ConfigUpdate(BaseModel):
    spoolman_url: Optional[str] = None
    spoolman_usage_reporting: Literal["legacy", "all", "manual_only", "none"] = "legacy"
    blackout_start: Optional[str] = None
    blackout_end: Optional[str] = None
    blackout_timezone: Optional[str] = None  # IANA name; the quiet-hours clock times are in it
    auto_start_gap_seconds: int = Field(default=0, strict=True, ge=0, le=1800)
    drop_folders: bool = Field(default=False, strict=True)
    allow_ams_drying_start: bool = Field(default=False, strict=True)
    auto_dispatch_enabled: bool = Field(default=False, strict=True)
    idle_start: bool = Field(default=False, strict=True)
    scheduler_real_print_times: bool = Field(default=False, strict=True)
    scheduler_auto_plan: bool = Field(default=False, strict=True)
    scheduler_skip_offline_hours: int = Field(default=0, strict=True, ge=0, le=720)
    scheduler_job_order: Literal["queue", "shortest_first", "attended_finish"] = "queue"
    scheduler_material_mode: Optional[str] = None
    farm_timezone: Optional[str] = None  # IANA name; where the farm's "today" starts. "" clears it
    attended_hours: Optional[dict] = None  # When someone is at the printers + farm bed-clear default

    @field_validator('spoolman_url')
    @classmethod
    def validate_url(cls, v):
        if v is None or v == '':
            return v
        from core.spoolman_client import SpoolmanURLRefused, check_spoolman_url_shape
        try:
            return check_spoolman_url_shape(v)  # no userinfo, query or fragment (O1)
        except SpoolmanURLRefused as exc:
            raise ValueError(str(exc)) from None

    @field_validator('blackout_start', 'blackout_end')
    @classmethod
    def validate_time(cls, v):
        if v is None:
            return v
        from core.scheduler_settings import check_blackout_clock
        return check_blackout_clock(v)

    @field_validator('blackout_timezone', 'farm_timezone')
    @classmethod
    def validate_timezone(cls, v, info):
        if v is None or (v == '' and info.field_name == 'farm_timezone'):
            return v
        from core.scheduler_settings import check_timezone
        return check_timezone(v)

    @field_validator('scheduler_material_mode')
    @classmethod
    def validate_material_mode(cls, v):
        from modules.jobs.services import scheduler_material_modes
        MODES = scheduler_material_modes()
        if v is not None and v not in MODES:
            raise ValueError("scheduler_material_mode must be 'require', 'prefer' or 'off'")
        return v

    @field_validator('attended_hours')
    @classmethod
    def validate_attended_hours_patch(cls, value):
        from fastapi import HTTPException
        from core.attended_hours import MissingTimeOffset, validate_attended_hours
        if value is not None:
            try:
                validate_attended_hours(value)
            except MissingTimeOffset as exc:
                raise HTTPException(400, str(exc)) from exc
        # Keep omitted days and fields absent for the conditional merge.
        return value


class AttendedException(BaseModel):
    start: str
    end: str


class AttendedHoursResponse(BaseModel):
    enabled: bool
    weekly: dict[str, list[tuple[str, str]]]
    visits: list[AttendedException]
    away: list[AttendedException]
    bed_clear_minutes: int
