"""
modules/jobs/schemas.py — Pydantic schemas for the jobs domain.
"""

from datetime import datetime
from typing import Optional, List, Union, Any, Literal
from pydantic import BaseModel, Field, ConfigDict, StrictInt, field_serializer, field_validator, model_serializer, model_validator

from core.base import JobStatus, FilamentType
from core.printer_reservations import ReservationView
from core.datetime_wire import to_wire
from modules.jobs.not_before import utc, validate_start


# ============== Job Schemas ==============

# Named priority levels accepted on input -> stored integer rank.
PRIORITY_LEVELS = {
    'urgent': 1, 'highest': 1, 'high': 2, 'normal': 3, 'medium': 3,
    'low': 4, 'lowest': 5,
}

class _StartRequest(BaseModel):
    hold_start_until_due: bool = Field(default=False, exclude=True)

    @model_validator(mode='after')
    def validate_start_request(self):
        if self.hold_start_until_due and (self.due_date is None or 'not_before' in self.model_fields_set):
            raise ValueError("To hold the start, enter a finish time and leave the start time empty.")
        return self

    _start = field_validator('not_before', check_fields=False)(validate_start)

    @field_validator('due_date', check_fields=False)
    @classmethod
    def normalize_due(cls, value):
        return utc(value) if value is not None else None


class JobBase(BaseModel):
    item_name: str = Field(..., min_length=1, max_length=200)
    model_id: Optional[int] = None
    quantity: int = Field(default=1, ge=1, le=10000)
    # Stored as an integer rank (1 = highest ... 5 = lowest). Named levels
    # (urgent/high/normal/low) are accepted on input and normalized here so the
    # scheduler never sees TEXT priorities.
    priority: int = Field(default=3)
    duration_hours: Optional[float] = None
    colors_required: Optional[str] = None  # Comma-separated
    filament_type: Optional[FilamentType] = None
    notes: Optional[str] = None
    hold: bool = False
    due_date: Optional[datetime] = None
    not_before: Optional[datetime] = None
    required_tags: Optional[List[str]] = []
    target_type: Optional[str] = "specific"  # specific, model, protocol
    target_filter: Optional[str] = None  # machine_type or protocol name when target_type != specific

    @field_validator('required_tags', mode='before')
    @classmethod
    def coerce_tags_none(cls, v):
        """DB stores NULL for empty tags — coerce to empty list."""
        if v is None:
            return []
        return v

    @field_validator('priority', mode='before')
    @classmethod
    def validate_priority_range(cls, v):
        """Normalize named levels to ranks and keep integer ranks within 0–10."""
        if isinstance(v, bool):
            raise ValueError('priority must be an integer rank or a named level')
        if isinstance(v, str):
            label = v.strip().lower()
            if label in PRIORITY_LEVELS:
                return PRIORITY_LEVELS[label]
            if label.isdigit():
                v = int(label)
            else:
                raise ValueError(
                    'priority must be an integer rank or one of: ' + ', '.join(PRIORITY_LEVELS)
                )
        if isinstance(v, int):
            if v < 0 or v > 10:
                raise ValueError('priority must be between 0 and 10')
        return v


class JobCreate(JobBase, _StartRequest):
    model_revision_id: Optional[int] = None
    # Specific-printer target: with target_type='specific' the scheduler only
    # places this job on the chosen printer. None = any compatible printer.
    printer_id: Optional[int] = Field(default=None, ge=1)


class JobUpdate(_StartRequest):
    ams_file_revision: Optional[str] = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    # Entries ({source_slot, target_slot}) or the stored vector GET serves; never coerced.
    ams_mapping: Optional[Union[list[dict[str, Any]], list[StrictInt]]] = None
    item_name: Optional[str] = None
    model_id: Optional[int] = None
    quantity: Optional[int] = Field(default=None, ge=1, le=10000)
    priority: Optional[int] = Field(default=None, ge=0, le=10)
    # Accepted only so PATCH can refuse it explicitly (422): status changes go
    # through the guarded lifecycle and approval endpoints.
    status: Optional[JobStatus] = None
    # The scheduler's current assignment, not a pin. On a pinned job it must equal
    # the pin (after any pinned_printer_id in the same PATCH), else 409.
    printer_id: Optional[int] = None
    scheduled_start: Optional[datetime] = None
    scheduled_end: Optional[datetime] = None
    duration_hours: Optional[float] = None
    colors_required: Optional[str] = None
    filament_type: Optional[FilamentType] = None
    notes: Optional[str] = None
    hold: Optional[bool] = None
    is_locked: Optional[bool] = None
    due_date: Optional[datetime] = None
    not_before: Optional[datetime] = None
    # Explicit specific-printer pin: a printer id pins (replacing a model or
    # protocol target), None clears a specific pin (model/protocol targets are
    # kept). Only this field changes a pin; printer_id never does.
    pinned_printer_id: Optional[int] = Field(default=None, ge=1)

    @field_validator('quantity', 'hold', 'is_locked', mode='before')
    @classmethod
    def require_explicit_operational_value(cls, value):
        if value is None:
            raise ValueError('Choose an explicit quantity, hold or lock value')
        return value


class _PinView:
    """Attribute view of a Job ORM row that adds the computed pin fields."""

    def __init__(self, job, pin, issue):
        self._job = job
        self.pinned_printer_id = pin
        self.pinned_printer_issue = issue

    def __getattr__(self, name):
        return getattr(self._job, name)


class AMSSlotNozzle(BaseModel):
    source_index: int
    slot_number: int
    nozzle: Optional[str] = None


class WaitingReason(BaseModel):
    """Why a queued job is not printing (modules.jobs.waiting_reason). Computed on read."""
    code: Literal["awaiting_approval", "on_hold", "scheduled_later", "needs_filament_mapping",
                  "printer_offline", "plug_wake_failed", "printer_busy", "dispatch_refused", "quiet_hours", "staggered_start", "plate_clear", "printer_reserved",
                  "outside_available_hours", "longer_than_available_hours", "circuit_limit", "no_printer_can_run_it",
                  "printer_offline_long"]
    circuit_name: Optional[str] = None
    detail: Optional[str] = None
    until: Optional[datetime] = None
    # The printer to open, only when the caller may read it.
    printer_id: Optional[int] = None
    ahead: Optional[int] = None
    hours: Optional[int] = None
    nozzle: Optional[dict[str, str]] = None

    @model_serializer(mode='wrap')
    def serialize_waiting_reason(self, handler):
        result = handler(self)
        if self.code == 'printer_offline_long':
            return {'code': self.code, 'hours': self.hours}
        result.pop('hours', None)
        if self.circuit_name is None:
            result.pop('circuit_name', None)
        if not self.ahead:
            result.pop('ahead', None)
        if self.nozzle is None:
            result.pop('nozzle', None)
        return result


class JobResponse(JobBase):
    outcome_correction_blocked: bool = False
    no_start_state: Optional[Literal["needs_check", "recorded"]] = None
    dispatch_unavailable: bool = False
    print_file_missing: bool = False
    next_on_printer: Optional[Literal["next", "waiting"]] = None
    experimental_manual_dispatch: bool = False
    experimental_dispatch_disabled_reason: Optional[str] = None
    printer_has_dispatch_claim: bool = False

    @model_serializer(mode='wrap')
    def serialize_recovery_hint(self, handler):
        # An absent hint conveys no evidence about claims outside the caller's scope.
        result = handler(self)
        if result.get('file_print_record') is None:
            result.pop('file_print_record', None)
        if not self.outcome_correction_blocked:
            result.pop('outcome_correction_blocked', None)
        if self.no_start_state is None:
            result.pop('no_start_state', None)
        if not self.dispatch_unavailable:
            result.pop('dispatch_unavailable', None)
        if self.next_on_printer is None:
            result.pop('next_on_printer', None)
        if not self.print_file_missing:
            result.pop('print_file_missing', None)
        if not self.experimental_manual_dispatch:
            result.pop('experimental_manual_dispatch', None)
        if not self.experimental_dispatch_disabled_reason:
            result.pop('experimental_dispatch_disabled_reason', None)
        if not self.printer_has_dispatch_claim:
            result.pop('printer_has_dispatch_claim', None)
        return result

    ams_slot_nozzles: List[AMSSlotNozzle] = Field(default_factory=list)
    # Set on GET /jobs and GET /jobs/{id}; None when printing, finished, or simply next in the queue.
    waiting_reason: Optional[WaitingReason] = None
    display_name: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)

    # Legacy NULLs are unknown read values, never fabricated production facts.
    quantity: Optional[int] = Field(default=None, ge=1, le=10000)
    hold: Optional[bool] = None

    # Override: relax min_length for response — DB may contain empty strings from
    # MQTT auto-created jobs or legacy data. Input validation stays on JobBase.
    item_name: str = Field(..., max_length=200)

    @field_validator('priority', mode='before')
    @classmethod
    def validate_priority_range(cls, v):
        """Read path: coerce legacy TEXT priorities to ranks, never fail a row."""
        if isinstance(v, int) and not isinstance(v, bool):
            return v
        if isinstance(v, str):
            label = v.strip().lower()
            if label.isdigit():
                return int(label)
            return PRIORITY_LEVELS.get(label, 3)
        return 3

    id: int
    status: JobStatus
    printer_id: Optional[int] = None
    scheduled_start: Optional[datetime] = None
    scheduled_end: Optional[datetime] = None
    actual_start: Optional[datetime] = None
    actual_end: Optional[datetime] = None
    match_score: Optional[int] = None
    is_locked: Optional[bool] = None
    created_at: datetime
    updated_at: datetime
    colors_list: List[str] = []
    effective_duration: Optional[float] = None

    # Cost tracking
    estimated_cost: Optional[float] = None
    suggested_price: Optional[float] = None

    # Stored dispatch selection; read-only, with the job's existing visibility.
    ams_mapping: Optional[List[int]] = None

    # Model versioning
    model_revision_id: Optional[int] = None

    # Order fulfillment
    order_item_id: Optional[int] = None
    order_id: Optional[int] = None
    order_label: Optional[str] = None
    quantity_on_bed: Optional[int] = 1

    # Queue order set by drag-and-drop reorder (None = not manually placed)
    queue_position: Optional[int] = None

    # Explicit specific-printer pin (target_type 'specific' + target_filter
    # printer id) and, when it blocks scheduling, why
    # ('pinned_printer_missing' | 'pinned_printer_inactive').
    pinned_printer_id: Optional[int] = None
    pinned_printer_issue: Optional[str] = None

    @model_validator(mode='before')
    @classmethod
    def _expose_pin(cls, data):
        if isinstance(data, dict) or not hasattr(data, '__table__'):
            return data
        from sqlalchemy.orm import object_session
        from modules.jobs.pinning import job_pin, cached_job_issue
        # One printer read per session (cached), not one query per job row.
        return _PinView(data, job_pin(data), cached_job_issue(object_session(data), data))

    # Approval workflow. These describe the job row itself and are only
    # served on org-scoped job routes (same visibility as the job).
    submitted_by: Optional[int] = None
    approved_by: Optional[int] = None
    approved_at: Optional[datetime] = None
    rejected_reason: Optional[str] = None
    charged_to_org_id: Optional[int] = None

    # Failure logging
    fail_reason: Optional[str] = None
    fail_notes: Optional[str] = None

    # Read-side attendance & deadline facts (computed on read, never stored)
    expected_end: Optional[datetime] = None
    finish_attended: Optional[bool] = None
    ready_at: Optional[datetime] = None
    deadline_state: Optional[Literal["late", "tight"]] = None

    # Expanded relations (optional) — local summary schemas to avoid cross-module imports
    printer: Optional["_PrinterSummary"] = None
    model: Optional["_ModelSummary"] = None

    @field_serializer('scheduled_start', 'scheduled_end', 'actual_start', 'actual_end',
                      'due_date', 'not_before', 'approved_at', 'created_at', 'updated_at', 'ready_at', 'expected_end', when_used='json')
    def _wire_datetime(self, value):
        """The apps decode one form only: naive UTC "YYYY-MM-DDTHH:MM:SS".

        A stored "+00:00"/"Z"/fractional value reaches here as an aware datetime and
        would otherwise be sent with a zone, failing the app's whole list decode.
        JSON mode only: python-mode dumps keep real datetimes for internal callers.
        """
        return to_wire(value)


class PrintCounts(BaseModel):
    completed: int
    failed: int
    stopped: int


class FilePrintRecord(PrintCounts):
    total: int
    last_failed_reason: Optional[str]
    on_this_printer: Optional[PrintCounts]


class LibraryNameMatch(BaseModel):
    file_id: int
    file_name: str
    model_id: Optional[int]
    model_name: Optional[str]


class JobListItem(JobResponse):
    name_match: Optional[LibraryNameMatch] = Field(
        default=None, description="A library file matched by name only. ODIN did not see the file that printed.")


class JobDetailResponse(JobListItem):
    file_print_record: Optional[FilePrintRecord] = None
    manual_print_id: Optional[int] = None
    manual_print_name: Optional[str] = None
    move_printer_ids: Optional[List[int]] = None  # Only pending and scheduled jobs have move destinations.
    ams_preview: Optional[dict] = None
    ams_mapping_editable: bool = False


class _PrinterSummary(BaseModel):
    """Inline printer summary for job responses (avoids cross-module import)."""
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    model: Optional[str] = None
    is_active: bool = True
    loaded_colors: List[str] = []


class _ModelSummary(BaseModel):
    """Inline model summary for job responses (avoids cross-module import)."""
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str


# Resolve forward refs
JobResponse.model_rebuild()


class JobSummary(BaseModel):
    """Lighter job response for timeline views."""
    display_name: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)

    @field_validator('priority', mode='before')
    @classmethod
    def validate_priority_range(cls, v):
        """Read path: coerce legacy TEXT priorities to ranks, never fail a row."""
        if isinstance(v, int) and not isinstance(v, bool):
            return v
        if isinstance(v, str):
            label = v.strip().lower()
            if label.isdigit():
                return int(label)
            return PRIORITY_LEVELS.get(label, 3)
        return 3

    id: int
    item_name: str
    status: JobStatus
    priority: Union[int, str]
    printer_id: Optional[int] = None
    printer_name: Optional[str] = None
    scheduled_start: Optional[datetime] = None
    scheduled_end: Optional[datetime] = None
    duration_hours: Optional[float] = None
    colors_list: List[str] = []
    match_score: Optional[int] = None
    finish_attended: Optional[bool] = None
    ready_at: Optional[datetime] = None
    deadline_state: Optional[Literal["late", "tight"]] = None

    @field_serializer('scheduled_start', 'scheduled_end', 'ready_at', when_used='json')
    def _wire_datetime(self, value):
        return to_wire(value)


# ============== Scheduler Schemas ==============

class SchedulerConfig(BaseModel):
    """Configuration for a scheduler run."""
    model_config = ConfigDict(strict=True)
    blackout_start: str = "22:30"  # HH:MM format
    blackout_end: str = "05:30"
    setup_duration_slots: int = 1  # 15-min slots for color change
    horizon_days: int = 7  # How far ahead to schedule


class SchedulerRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_at: datetime
    total_jobs: int
    scheduled_count: int
    skipped_count: int
    setup_blocks: int
    avg_match_score: Optional[float] = None
    avg_job_duration: Optional[float] = None
    notes: Optional[str] = None


class ScheduleResult(BaseModel):
    """Result of running the scheduler."""
    success: bool
    run_id: int
    scheduled: int
    skipped: int
    setup_blocks: int
    message: str
    jobs: List[JobSummary] = []


# ============== Timeline Schemas ==============

class TimelineSlot(BaseModel):
    """A single time slot on the timeline."""
    display_name: Optional[str] = None
    start: datetime
    end: datetime
    printer_id: int
    printer_name: str
    job_id: Optional[int] = None
    item_name: Optional[str] = None
    status: Optional[JobStatus] = None
    mqtt_job_id: Optional[int] = None
    is_setup: bool = False  # True for color change blocks
    colors: List[str] = []
    finish_attended: Optional[bool] = None
    ready_at: Optional[datetime] = None
    deadline_state: Optional[Literal["late", "tight"]] = None

    @field_serializer('start', 'end', 'ready_at', when_used='json')
    def _wire_datetime(self, value):
        return to_wire(value)


class TimelineWindow(BaseModel):
    """An attended time window within the timeline range (UTC)."""
    start: datetime
    end: datetime

    @field_serializer('start', 'end', when_used='json')
    def _wire_datetime(self, value):
        return to_wire(value)


class UnavailableWindow(BaseModel):
    printer_id: int
    starts_at: datetime
    ends_at: datetime


class TimelineResponse(BaseModel):
    """Full timeline view data."""
    start_date: datetime
    end_date: datetime
    slot_duration_minutes: int = 30
    printers: List[Any] = []  # List[PrinterSummary] — avoid cross-domain circular import
    slots: List[TimelineSlot]
    attended_hours_enabled: bool = False
    unavailable: list[UnavailableWindow] = Field(default_factory=list)
    reservations: list[ReservationView] = Field(default_factory=list)
    reservations_enabled: bool = False
    reservations_mode: Literal["all", "maintenance"] | None = None
    farm_timezone: str = "UTC"
    attended_windows: List[TimelineWindow] = Field(default_factory=list)

    @field_serializer('start_date', 'end_date', when_used='json')
    def _wire_datetime(self, value):
        return to_wire(value)
