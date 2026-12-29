"""
modules/printers/schemas.py — Pydantic schemas for the printers domain.
"""

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Literal, Optional, List
from pydantic import StrictBool, StrictInt, BaseModel, Field, ConfigDict, computed_field, field_validator, field_serializer, model_serializer, model_validator

from core.base import FilamentType
from core.schemas import read_null_as_default, reject_explicit_null
from modules.printers.dispatch_readiness import DisplayState, display_state, state_needs_attention
from modules.printers.services import prepare_printer_create


# ============== Filament Slot Schemas ==============

class FilamentSlotBase(BaseModel):
    slot_number: int = Field(..., ge=1)  # No upper bound — Bambu virtual trays use 513+
    filament_type: FilamentType = FilamentType.PLA
    color: Optional[str] = None
    color_hex: Optional[str] = None
    spoolman_spool_id: Optional[int] = None
    assigned_spool_id: Optional[int] = None
    spool_confirmed: Optional[bool] = None


class FilamentSlotCreate(FilamentSlotBase):
    @field_validator("filament_type", mode="before")
    @classmethod
    def exact_material_label(cls, value):
        if isinstance(value, str) and value in {
            "ASA-AERO", "ASA-CF", "PET-CF", "PPA-CF", "PPS-CF", "TPU-AMS"
        }:
            return FilamentType.from_bambu_code(value)
        return value


class FilamentSlotUpdate(BaseModel):
    @field_validator("filament_type", mode="before")
    @classmethod
    def exact_material_label(cls, value):
        if isinstance(value, str) and value in {
            "ASA-AERO", "ASA-CF", "PET-CF", "PPA-CF", "PPS-CF", "TPU-AMS"
        }:
            return FilamentType.from_bambu_code(value)
        return value

    do_not_feed: Optional[StrictBool] = None
    do_not_feed_note: Optional[str] = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def feed_policy(self):
        if "do_not_feed" in self.model_fields_set and self.do_not_feed is None:
            raise ValueError("do_not_feed must be a boolean")
        return self

    filament_type: Optional[FilamentType] = None
    color: Optional[str] = None
    color_hex: Optional[str] = None
    spoolman_spool_id: Optional[int] = None
    assigned_spool_id: Optional[int] = None
    spool_confirmed: Optional[bool] = None


class PrinterTrayReading(BaseModel):
    grams: int
    nominal_g: Optional[int]
    disagrees: bool
    observed_at: str
    printer_id: int


class FilamentSlotResponse(FilamentSlotBase):
    reported_by_printer: bool = True
    device_status: Optional[Literal['ready', 'empty', 'runout', 'moving', 'unreported']] = None
    catalogue_name: Optional[str] = None
    catalogue_choices: list[dict] = Field(default_factory=list)
    do_not_feed: bool = False
    do_not_feed_note: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)

    id: int
    printer_id: int
    loaded_at: Optional[datetime] = None
    edited_at: Optional[datetime] = None
    remaining: Optional[float] = None
    remaining_weight: Optional[float] = None  # grams left on the assigned spool
    spool_change_pending: bool = False
    printer_reading: Optional[PrinterTrayReading] = None
    observed_state: Optional[str] = None
    externally_fed: bool = False
    rack_filament: Optional[dict] = None
    preset_id: Optional[str] = None
    preset: Optional[str] = None
    brand: Optional[str] = None
    material_type: Optional[str] = None
    display_name: Optional[str] = None
    mapping_status: Optional[str] = None
    external_spool_id: Optional[str | int] = None

    @model_serializer(mode='wrap')
    def _optional_tray_fields(self, serialize):
        values = serialize(self)
        if self.printer_reading is None:
            values.pop('printer_reading', None)
        if self.edited_at is None:
            values.pop('edited_at', None)
        if self.preset_id is None:
            values.pop('preset_id', None)
        if self.device_status is None:
            values.pop('device_status', None)
        return values

    @model_validator(mode='before')
    @classmethod
    def _slot_spool_grams(cls, data):
        """From a FilamentSlot row: add the assigned spool's remaining grams."""
        if isinstance(data, dict) or not hasattr(data, 'assigned_spool'):
            return data
        values = {name: getattr(data, name) for name in cls.model_fields if name != 'remaining_weight' and hasattr(data, name)}
        spool = data.assigned_spool
        from core.tray_identity import bound_reading, preset_label
        from core.display_json import display_object
        from modules.printers.printer_models import is_rack_printer, printer_rack
        observation = display_object(data.tray_observation)
        state = observation or {}
        from modules.printers.bambu_slots import unreported_slots
        values['reported_by_printer'] = data.slot_number not in unreported_slots(data.printer)
        rack = is_rack_printer(data.printer)
        identified = printer_rack(data.printer)
        if identified:
            reading = (display_object(state.get('rack_filament_sources')) or {}).get('vir_slot', {})
            if isinstance(reading, dict) and (reading.get('type') or reading.get('preset') or
                                              reading.get('color') not in (None, '', '00000000')):
                values['rack_filament'] = {**reading, 'id': 256 - data.slot_number}
            if state.get('ams_unit') == identified.unit:
                values['preset_id'] = (display_object(state.get('observed')) or {}).get('preset') or None
            else:
                state = {}  # Old fixed-printer confirmations are unrelated to these positions.
        if rack and not identified:
            if isinstance(state.get('rack_filament'), dict):
                values['rack_filament'] = {**state['rack_filament'], 'source': 'printer'}
            state = {}  # Rack readings do not participate in ODIN spool confirmation.
            values['spool_change_pending'] = False
        else:
            values['spool_change_pending'] = bool(data.tray_observation and observation is None) or state.get('pending', False)
        values.update(bound_reading(state, spool, data.printer_id, data.slot_number))
        values['observed_state'] = state.get('id')
        # A missing initial weight prevents a percentage, not a known gram
        # balance on an operator-managed non-Bambu spool (spec item 1).
        unknown_bambu = data.printer and data.printer.api_type == 'bambu' and data.remaining is None
        values['remaining_weight'] = float(spool.remaining_weight_g) if (not unknown_bambu or values.get('printer_reading')) and spool is not None and spool.remaining_weight_g is not None else None
        observed = state.get('observed', {})
        if state and isinstance(observed, dict):
            values['preset'] = preset_label(state) if all(
                observed.get(key) is None or isinstance(observed[key], str)
                for key in ('type', 'sub_brand')) else None
            values['brand'] = spool.filament.brand if spool and spool.filament else None
            values['color'] = f'{spool.filament.brand} {spool.filament.name}'.strip() if spool and spool.filament else values['preset']
            if observed.get('exists') is False:
                values.update(color=None, brand=None, preset=None)
        if identified:
            from modules.printers.rack_filament import external_filament
            external = external_filament(data.slot_number, data.filament_type, observation)
            if external:
                values.update(external, material_type=external['filament_type'], color=None, brand=None, preset=None)
        return values


class PrinterFilamentSlotResponse(FilamentSlotResponse):
    nozzle: Literal['left', 'right'] | None = Field(default=None, description=(
        "On a two-nozzle Bambu printer this is the nozzle the AMS slot feeds (left or right), "
        "or null for other printers and slots without a fresh reading."))


# ============== Printer Schemas ==============

class PrinterBase(BaseModel):
    wait_for_plate_clear: bool = False
    bed_clear_minutes: Optional[int] = Field(default=None, strict=True, ge=0, le=120)
    name: str = Field(..., min_length=1, max_length=100)
    model: Optional[str] = None
    slot_count: int = Field(default=4, ge=1, le=16)
    is_active: bool = True
    api_type: Optional[str] = None
    api_host: Optional[str] = None
    # api_key is intentionally excluded — write-only credential, never returned in responses
    camera_url: Optional[str] = None
    nickname: Optional[str] = None
    ace_status: Optional[str] = None
    # Live telemetry
    bed_temp: Optional[float] = None
    bed_target_temp: Optional[float] = None
    nozzle_temp: Optional[float] = None
    nozzle_target_temp: Optional[float] = None
    gcode_state: Optional[str] = None
    print_stage: Optional[str] = None
    hms_errors: Optional[str] = None
    lights_on: Optional[bool] = None
    installed_nozzles: Optional[list[dict]] = None
    nozzle_type: Optional[str] = None
    nozzle_diameter: Optional[float] = None
    fan_speed: Optional[int] = None
    bed_x_mm: Optional[float] = None
    bed_y_mm: Optional[float] = None
    last_seen: Optional[datetime] = None
    # Care counters (universal)
    total_print_hours: Optional[float] = None
    total_print_count: Optional[int] = None
    hours_since_maintenance: Optional[float] = None
    prints_since_maintenance: Optional[int] = None
    # Error tracking (universal)
    last_error_code: Optional[str] = None
    last_error_message: Optional[str] = None
    last_error_at: Optional[datetime] = None
    # Camera auto-discovery
    camera_discovered: Optional[bool] = None
    # Tags
    tags: List[str] = []
    # Timelapse
    timelapse_enabled: bool = False
    # Machine type (H2D, X1C, P1S, etc.)
    machine_type: Optional[str] = None


class PrinterCreate(PrinterBase):
    api_key: Optional[str] = None  # Write-only credential
    initial_slots: Optional[List[FilamentSlotCreate]] = None
    shared: bool = False

    _prepare_create = model_validator(mode='before')(prepare_printer_create)

    @model_validator(mode='after')
    def default_bambu_bed(self):
        from modules.printers.printer_models import BAMBU_BEDS, bambu_model_name
        dims = BAMBU_BEDS.get(bambu_model_name(self.model)) if self.api_type == 'bambu' else None
        if dims and self.bed_x_mm is None and self.bed_y_mm is None:
            self.bed_x_mm, self.bed_y_mm = dims
        return self


class PrinterUpdate(BaseModel):
    wait_for_plate_clear: bool = False
    bed_clear_minutes: Optional[int] = Field(default=None, strict=True, ge=0, le=120)
    _require_value = field_validator(
        'name', 'slot_count', 'is_active', 'tags', 'timelapse_enabled', 'shared'
    )(reject_explicit_null)

    name: Optional[str] = None
    model: Optional[str] = None
    machine_type: Optional[str] = Field(default=None, max_length=20)
    slot_count: Optional[int] = Field(default=None, ge=1, le=256)
    is_active: Optional[bool] = None
    api_type: Optional[str] = None
    api_host: Optional[str] = None
    api_key: Optional[str] = None
    camera_url: Optional[str] = None
    nickname: Optional[str] = None
    tags: Optional[List[str]] = None
    timelapse_enabled: Optional[bool] = None
    shared: Optional[bool] = None
    bed_x_mm: Optional[float] = None
    bed_y_mm: Optional[float] = None


class PrinterMaintenance(BaseModel):
    state: Literal['ok', 'warn', 'hold'] = 'ok'
    note: str = ''
    set_by: Optional[int] = None
    set_by_name: Optional[str] = None
    set_at: Optional[str] = None


class PlateClearConfirmation(BaseModel):
    """Omitted fields preserve legacy presses; hidden-job readers confirm presence only."""
    model_config = ConfigDict(extra='forbid')
    expected_release_job_id: Optional[StrictInt] = None
    expected_has_waiting_job: StrictBool = False


class PlateClearJob(BaseModel):
    id: int
    name: str


class LastPrintOutcome(BaseModel):
    print_id: int
    answer: Optional[Literal['good', 'reject']]
    by: Optional[str]
    at: Optional[str]
    allowed: bool
    reason_label: Optional[str] = None


class PlateClearState(BaseModel):
    needed: bool
    has_waiting_job: bool
    releases_job: Optional[PlateClearJob] = None
    last_print_ended_at: Optional[datetime] = None


class PendingControl(BaseModel):
    action: Literal["pause", "resume", "stop"]
    sent_at: datetime
    deadline_at: datetime


class AmsDrying(BaseModel):
    unit: int
    label: Optional[str] = None
    status: str
    minutes_left: Optional[int]
    target_temp_c: Optional[int]
    filament: Optional[str]


class AvailabilityState(BaseModel):
    available: bool
    until: datetime | None


def offline_issue(value, info):
    from core.printer_presence import is_online
    from modules.printers.connection_reasons import ACTIONABLE_ISSUES
    if value in ACTIONABLE_ISSUES and not is_online(
            info.data.get("gcode_state"), info.data.get("last_seen"), datetime.now(timezone.utc)):
        return value
    return None


class PrinterResponse(PrinterBase):
    connection_issue: Optional[str] = None
    _offline_issue = field_validator("connection_issue")(offline_issue)
    availability: AvailabilityState | None = None
    planning_skipped_hours: int | None = None
    # Older edits accepted counts above the creation limit.
    slot_count: int = 4
    _legacy_defaults = field_validator('tags', 'timelapse_enabled', 'shared', mode='before')(read_null_as_default)

    @computed_field
    @property
    def display_state(self) -> DisplayState:
        return display_state(self.gcode_state, self.state_needs_attention, self.api_type)

    state_needs_attention: bool = Field(default_factory=lambda data: state_needs_attention(data.get('gcode_state')))
    mc_percent: Optional[float] = None
    mc_remaining_time: Optional[float] = None
    layer_num: Optional[int] = None
    total_layer_num: Optional[int] = None
    speed_level: Optional[int] = None
    speed_percent: Optional[float] = None
    telemetry_at: Optional[datetime] = None

    @field_serializer('telemetry_at')
    def _telemetry_timestamp(self, value):
        return value.isoformat(timespec='microseconds').replace('+00:00', 'Z') if value else None

    training_warnings: list[str] = Field(default_factory=list)
    hms_model_prefix: str = Field(default='', exclude=True)

    @field_serializer('last_error_message')
    def _last_error_text(self, value):
        from modules.printers.hms_codes import display_last_error
        return display_last_error(self)

    @field_serializer('hms_errors')
    def _active_hms(self, value):
        import json
        from modules.printers.hms_codes import display_hms_errors
        from core.hms_state import display_entries
        try:
            stored = json.loads(value or '[]')
            if not isinstance(stored, list):
                return '[]' if self.api_type == 'bambu' else value
            entries = display_entries(stored)
            if self.api_type != 'bambu':
                return value if entries == stored else json.dumps(entries)
            return json.dumps(display_hms_errors(entries, self.hms_model_prefix))
        except (ValueError, KeyError, TypeError):
            return '[]' if self.api_type == 'bambu' else value

    feeding_slot: Optional[int] = Field(default=None, description=(
        "ODIN reports the feeding slot only when the printer reports it. Slot numbers start at 1."))
    feeding_state: Literal['ams_slot', 'external_spool', 'none', 'unknown', 'unsupported'] = Field(default='unknown', description=(
        "ams_slot identifies a reported feeding slot. Bambu printers can also report external_spool "
        "for the external spool or none for no loaded tray. unknown means there is no current report. "
        "unsupported means ODIN does not show the feeding slot for this printer model."))
    feeding_observed_at: Optional[datetime] = Field(default=None, description=(
        "UTC time when ODIN received the feeding report, or null when the feeding state is unknown or unsupported."))
    ams_drying: Optional[list[AmsDrying]] = None
    ams_humidity: Optional[dict[str, int | None]] = None
    chamber_temp: Optional[float] = None
    plate_clear_confirmed_at: Optional[datetime] = None
    last_print_outcome: Optional[LastPrintOutcome] = None
    plate_clear: Optional[PlateClearState] = None
    @field_serializer('print_stage')
    def _pause_stage_text(self, value):
        from modules.printers.monitors.pause_cause import display_stage
        return display_stage(value, self.hms_model_prefix) if self.gcode_state == 'PAUSE' else value

    current_print_display_name: Optional[str] = None
    maintenance: PrinterMaintenance = Field(default_factory=PrinterMaintenance)
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: Optional[datetime]
    updated_at: datetime
    filament_slots: List[PrinterFilamentSlotResponse] = []
    filament_source: Optional[str] = None
    filament_source_status: Optional[str] = None
    loaded_colors: List[str] = []
    tags: List[str] = []
    shared: bool = False
    org_id: Optional[int] = None
    plug_type: Optional[str] = None
    has_api_key: bool = False  # Safe boolean — never exposes the actual credential
    # NULL is reported as disabled: go2rtc and /cameras only stream TRUE.
    camera_enabled: bool = True
    org_write_allowed: bool = False
    dispatch_needs_recovery: bool = Field(False, description="This printer has an unresolved start the administrator can review.")
    # camera_url is the camera actually streamed: the configured URL, or the one
    # generated from credentials (Bambu RTSPS or a credential-free chamber marker). Always masked.
    camera_source: Optional[str] = None  # 'configured' | 'auto' | None
    # Job sending and controls on an Experimental printer type are off until a superadmin opts the printer in.
    experimental_actions_enabled: bool = False
    experimental_send_jobs: bool = False

    @model_serializer(mode='wrap')
    def _optional_printer_settings(self, serialize):
        values = serialize(self)
        if not self.dispatch_needs_recovery:
            values.pop('dispatch_needs_recovery', None)
        if self.ams_drying is None:
            values.pop('ams_drying', None)
        if self.ams_humidity is None:
            values.pop('ams_humidity', None)
        if self.plug_type is None:
            values.pop('plug_type', None)
        if self.api_type != 'elegoo_cc2':
            values.pop('experimental_send_jobs', None)
        return values

    unidentified_rack: bool = False
    pending_control: Optional[PendingControl] = None

    @computed_field
    @property
    def unproven_controls(self) -> List[str]:
        from modules.printers.support_levels import control_proof
        return [a for a in ("pause", "resume", "stop") if control_proof(self, a) == "unproven"]

    @computed_field
    @property
    def unavailable_controls(self) -> List[str]:
        from modules.printers.support_levels import control_proof
        return [a for a in ("pause", "resume", "stop") if control_proof(self, a) == "not_working"]

    @computed_field
    @property
    def support_level(self) -> Optional[str]:
        """'supported' | 'experimental' | 'unsupported'; None for a manual printer."""
        from modules.printers.support_levels import support_level as level_of
        from modules.printers.printer_models import is_p3c
        return 'experimental' if is_p3c(self) else level_of(self.api_type)

    @computed_field
    @property
    def support_source(self) -> Optional[str]:
        from modules.printers.printer_models import identified_h3c, is_p3c, P3C_MONITORING
        if is_p3c(self):
            return P3C_MONITORING
        from modules.printers.support_levels import support_source
        return support_source(self.api_type, h3c=self.api_type == 'bambu' and identified_h3c(self),
                              unidentified_rack=self.unidentified_rack)

    @model_validator(mode='before')
    @classmethod
    def _printer_facts(cls, data):
        if isinstance(data, Mapping):
            from modules.printers.printer_models import is_p3c
            if is_p3c(data):
                data = {**data, 'model': 'P3C', 'feeding_slot': None, 'feeding_state': 'unsupported', 'feeding_observed_at': None}
            state = data.get('gcode_state')
            if (data.get('api_type') == 'bambu' and isinstance(state, str) and state.upper() == 'FAILED'
                    and 'state_needs_attention' not in data):
                if 'print_error' not in data:
                    raise ValueError('Bambu FAILED requires state_needs_attention or print_error')
                return {**data, 'state_needs_attention': state_needs_attention(state, 'bambu', data['print_error'])}
            return data
        if not hasattr(data, 'api_type'):
            return data
        from modules.printers.camera_urls import get_camera_url, split_url_userinfo
        values = {name: getattr(data, name) for name in cls.model_fields if name != 'camera_source' and hasattr(data, name)}
        from modules.printers.printer_models import BAMBU_MODEL_COVERAGE, printer_rack, printer_prefix, is_rack_printer
        layout = printer_rack(data)
        if layout and layout.model == 'P3C':
            values.update(feeding_slot=None, feeding_state='unsupported', feeding_observed_at=None,
                          hms_model_prefix=BAMBU_MODEL_COVERAGE['identity'][layout.model][3])
        elif data.api_type == 'bambu':
            values['hms_model_prefix'] = printer_prefix(data)
        rack = bool(layout) or is_rack_printer(data)
        if rack or values.get('installed_nozzles'):
            from modules.printers.nozzle_capability import display_nozzles
            values['installed_nozzles'] = display_nozzles(values.get('installed_nozzles'), rack=rack)
        if rack:
            values['unidentified_rack'] = not layout
            values['model'] = layout.model if layout else 'H3C'
        url = None if layout and layout.model == 'P3C' and not data.camera_url else get_camera_url(data)
        # Legacy plaintext userinfo can still be shown masked for editing.
        values['camera_url'] = url
        if not url and isinstance(data.camera_url, str) and split_url_userinfo(data.camera_url)[1] is not None:
            values['camera_url'] = data.camera_url
        values['camera_source'] = None if not url else ('configured' if data.camera_url else 'auto')
        return values

    @field_validator('camera_enabled', mode='before')
    @classmethod
    def _camera_enabled_flag(cls, v):
        return bool(v)

    @field_validator('camera_url', mode='before')
    @classmethod
    def _sanitize_camera_url(cls, v):
        """Strip credentials from RTSP camera URLs before returning to clients.

        Credentialed URLs are stored Fernet-encrypted; decrypt first so the
        client gets ``rtsp://***@host/...`` rather than ciphertext.
        """
        from modules.printers.route_utils import masked_camera_url
        return masked_camera_url(v)


class PrinterPrintTimes(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    factor: float
    samples: int
    used_for_planning: bool = False


class PrinterDetailResponse(PrinterResponse):
    firmware_version: Optional[str] = None
    firmware_update: Optional[str] = None
    firmware_since: Optional[datetime] = None
    real_print_times: Optional[PrinterPrintTimes] = None

    @classmethod
    def with_times(cls, printer, times, used_for_planning):
        # The filament ledger already built a checked response instead of an ORM row.
        if isinstance(printer, PrinterResponse):
            printer = cls.model_construct(**{name: getattr(printer, name) for name in PrinterResponse.model_fields})
        printer.real_print_times = PrinterPrintTimes(
            factor=times.factor, samples=times.samples, used_for_planning=used_for_planning) if times else None
        return printer


class PrinterSummary(BaseModel):
    """Lighter printer response for lists."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    model: Optional[str] = None
    is_active: bool
    loaded_colors: List[str] = []
    gcode_state: Optional[str] = Field(None, exclude=True)
    last_seen: Optional[datetime] = Field(None, exclude=True)
    connection_issue: Optional[str] = None
    _offline_issue = field_validator("connection_issue")(offline_issue)


# ============== Nozzle Lifecycle Schemas ==============

class NozzleLifecycleBase(BaseModel):
    nozzle_type: Optional[str] = None
    nozzle_diameter: Optional[float] = None
    notes: Optional[str] = None


class NozzleInstall(NozzleLifecycleBase):
    nozzle_type: Optional[str] = Field(default=None, max_length=20)
    nozzle_diameter: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)

    @field_validator("nozzle_diameter", mode="before")
    @classmethod
    def reject_boolean_diameter(cls, value):
        if isinstance(value, bool):
            raise ValueError("Nozzle diameter must be a positive finite number")
        return value


class NozzleLifecycleResponse(NozzleLifecycleBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    printer_id: int
    installed_at: datetime
    removed_at: Optional[datetime] = None
    print_hours_accumulated: Optional[float] = 0
    print_count: Optional[int] = 0


# ============== Telemetry Schemas ==============

class TelemetryDataPoint(BaseModel):
    recorded_at: datetime
    bed_temp: Optional[float] = None
    nozzle_temp: Optional[float] = None
    bed_target: Optional[float] = None
    nozzle_target: Optional[float] = None
    fan_speed: Optional[int] = None


class HmsErrorHistoryEntry(BaseModel):
    id: int
    printer_id: int
    code: str
    message: Optional[str] = None
    severity: str = "warning"
    source: str = "bambu_hms"
    occurred_at: datetime


# ============== Spoolman Integration ==============

class SpoolmanSpool(BaseModel):
    """Spool data from Spoolman API."""
    id: int
    filament_name: str
    filament_type: str
    color_name: Optional[str] = None
    color_hex: Optional[str] = None
    remaining_weight: Optional[float] = None


class SpoolmanSyncResult(BaseModel):
    """Result of syncing with Spoolman."""
    success: bool
    spools_found: int
    slots_updated: int
    message: str
