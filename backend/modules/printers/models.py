"""
modules/printers/models.py — ORM models for the printers domain.

Owns tables: printers, filament_slots, nozzle_lifecycle
"""

from datetime import datetime
from typing import List, Optional
from sqlalchemy import (
    Column, Integer, String, Float, DateTime, TIMESTAMP, Boolean,
    ForeignKey, Enum as SQLEnum, Text, JSON, cast, select
)
from sqlalchemy.orm import column_property, relationship
from sqlalchemy.sql import func, false

from core.base import Base, FilamentType, _ENUM_VALUES
from core.models import SystemConfig
from core.printer_display_facts import ATTENTION_PREFIX, attention_print_error


from importlib import import_module


class PrinterReservation(Base):
    __table__ = import_module("core.schema.migrations.085_printer_reservations").table(Base.metadata)


class Printer(Base):
    """
    A physical 3D printer in the farm.

    Tracks basic info and current filament state.
    """
    __tablename__ = "printers"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), unique=True, nullable=False)  # e.g., "X1C", "P1S-01"
    nickname = Column(String(100), nullable=True)  # Friendly display name
    model = Column(String(100))  # e.g., "Bambu Lab X1 Carbon"
    slot_count = Column(Integer, default=4)  # Number of AMS slots
    is_active = Column(Boolean, default=True)  # Available for scheduling
    display_order = Column(Integer, default=0)  # For manual ordering in UI
    camera_url = Column(String, nullable=True)  # RTSP camera URL
    camera_enabled = Column(Boolean, default=True)  # Whether to show camera

    # Optional: for future printer API integration
    api_type = Column(String(50))  # "bambu", "octoprint", "moonraker", etc.
    api_host = Column(String(255))
    api_key = Column(String(255))

    # User preferences
    is_favorite = Column(Boolean, default=False)

    # Heartbeat
    last_seen = Column(DateTime, nullable=True)

    # Live telemetry (updated by MQTT/Moonraker monitors)
    bed_temp = Column(Float, nullable=True)
    bed_target_temp = Column(Float, nullable=True)
    nozzle_temp = Column(Float, nullable=True)
    nozzle_target_temp = Column(Float, nullable=True)
    nozzle_1_temp = Column(Float, nullable=True)
    nozzle_1_target_temp = Column(Float, nullable=True)
    nozzle_1_temp_observed_at = Column(DateTime(timezone=True), nullable=True)
    nozzle_1_target_observed_at = Column(DateTime(timezone=True), nullable=True)
    _attention_evidence = column_property(
        select(cast(SystemConfig.value, Text)).where(SystemConfig.key == ATTENTION_PREFIX + cast(id, String))
        .correlate_except(SystemConfig).scalar_subquery(),
    )
    gcode_state = Column(String(20), nullable=True)
    print_stage = Column(String(50), nullable=True)
    hms_errors = Column(Text, nullable=True)
    lights_on = Column(Boolean, nullable=True)
    lights_toggled_at = Column(DateTime, nullable=True)
    nozzle_type = Column(String(20), nullable=True)
    nozzle_diameter = Column(Float, nullable=True)
    fan_speed = Column(Integer, nullable=True)
    bed_x_mm = Column(Float, nullable=True)
    bed_y_mm = Column(Float, nullable=True)

    # Smart plug integration
    plug_type = Column(String(20), nullable=True)         # 'tasmota', 'homeassistant', 'mqtt'
    plug_host = Column(String(255), nullable=True)        # IP or HA URL
    plug_entity_id = Column(String(255), nullable=True)   # HA entity_id or MQTT topic
    plug_auth_token = Column(Text, nullable=True)         # HA long-lived access token
    plug_auto_on = Column(Boolean, default=True)          # Auto power-on before print
    plug_auto_off = Column(Boolean, default=True)         # Auto power-off after print
    plug_cooldown_minutes = Column(Integer, default=5)    # Delay before auto-off
    plug_power_state = Column(Boolean, nullable=True)     # Last known power state
    plug_energy_kwh = Column(Float, default=0)            # Cumulative energy

    # Care counters (universal - tracked internally for all printer types)
    total_print_hours = Column(Float, default=0)
    total_print_count = Column(Integer, default=0)
    hours_since_maintenance = Column(Float, default=0)
    prints_since_maintenance = Column(Integer, default=0)

    # Error tracking (universal)
    last_error_code = Column(String(50), nullable=True)
    last_error_message = Column(Text, nullable=True)
    last_error_at = Column(DateTime, nullable=True)

    # Camera auto-discovery
    camera_discovered = Column(Boolean, default=False)

    # Tags for fleet organization
    tags = Column(JSON, default=list)  # ["Room A", "PLA-only", "Production"]

    # Timelapse
    timelapse_enabled = Column(Boolean, default=False)

    # H2D / machine variant detection
    machine_type = Column(String(20), nullable=True)  # "X1C", "P1S", "H2D", etc.

    # Organization scoping
    org_id = Column(Integer, nullable=True)
    shared = Column(Boolean, default=False)

    # Metadata
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Post-027 additions follow existing columns so fresh and upgraded DDL agree.
    installed_nozzles = Column(JSON, nullable=True)

    # Relationships
    ace_status = Column(Text)
    total_filament_g = Column(Float, nullable=False, server_default="0")

    bed_clear_minutes = Column(Integer, nullable=True)
    wait_for_plate_clear = Column(Boolean, nullable=False, server_default=false())
    ams_reported_units = Column(Text)
    # Migration 107 added this in SQL. Keep its position on fresh installs too.
    plug_energy_source = Column(String(255))
    connection_issue = Column(String(32))
    connection_issue_at = Column(TIMESTAMP)
    plug_wake_failed_at = Column(TIMESTAMP(timezone=True))

    filament_slots = relationship("FilamentSlot", back_populates="printer", cascade="all, delete-orphan", order_by="FilamentSlot.slot_number")
    jobs = relationship("Job", back_populates="printer", passive_deletes=True)

    @property
    def state_needs_attention(self) -> bool:
        from modules.printers.dispatch_readiness import state_needs_attention
        error = (attention_print_error(self._attention_evidence)
                 if self.api_type == 'bambu' and (self.gcode_state or '').upper() == 'FAILED' else None)
        return state_needs_attention(self.gcode_state, self.api_type, error)

    @property
    def has_api_key(self) -> bool:
        """Whether an API key / credential is configured (exposed safely without leaking the secret)."""
        return bool(self.api_key)

    @property
    def loaded_colors(self) -> List[str]:
        """Get list of currently loaded colors."""
        from modules.printers.bambu_slots import unreported_slots
        missing = unreported_slots(self)
        return [slot.color.lower() for slot in self.filament_slots
                if slot.color and not slot.do_not_feed and slot.slot_number not in missing
                and slot.device_status != 'runout']

    def __repr__(self):
        return f"<Printer {self.name}>"


class FilamentSlot(Base):
    """
    A single filament slot on a printer (e.g., AMS slot 1-4).

    Tracks what's currently loaded.
    """
    __tablename__ = "filament_slots"

    id = Column(Integer, primary_key=True)
    printer_id = Column(Integer, ForeignKey("printers.id", ondelete="CASCADE"), nullable=False)
    slot_number = Column(Integer, nullable=False)  # 1-4 typically

    # What's loaded
    filament_type = Column(SQLEnum(FilamentType, values_callable=_ENUM_VALUES), default=FilamentType.EMPTY)
    color = Column(String(50))  # e.g., "black", "white", "red matte"
    color_hex = Column(String(7))  # e.g., "#FF0000" for UI display

    # Spoolman integration
    spoolman_spool_id = Column(Integer)  # Link to Spoolman spool

    # Local spool tracking
    assigned_spool_id = Column(Integer, ForeignKey("spools.id", ondelete="SET NULL"), nullable=True)
    spool_confirmed = Column(Boolean, default=False)

    # Metadata
    loaded_at = Column(DateTime, server_default=func.now())

    tray_observation = Column(Text)
    do_not_feed = Column(Boolean, nullable=False, default=False, server_default=false())
    do_not_feed_note = Column(String(200))
    reported_type = Column(Text)
    reported_color_hex = Column(Text)
    edited_at = Column(TIMESTAMP)

    # Relationships
    printer = relationship("Printer", back_populates="filament_slots")
    assigned_spool = relationship("Spool", foreign_keys=[assigned_spool_id])

    @property
    def nozzle(self) -> Optional[str]:
        return getattr(self.printer, 'slot_nozzles', {}).get(self.slot_number)

    @property
    def device_status(self) -> Optional[str]:
        """The S1's last ACE report is independent of the saved spool assignment."""
        from core.display_json import display_object
        from modules.printers.dispatch_support import is_kobra_s1
        if not is_kobra_s1(self.printer):
            return None
        report = self.printer.ace_status
        cached, slots = getattr(self.printer, '_ace_display_slots', (None, None))
        if report != cached:
            slots = (display_object(report) or {}).get('slots')
            self.printer._ace_display_slots = (report, slots)
        if not isinstance(slots, list):
            return None
        matches = [s for s in slots if isinstance(s, dict) and s.get('index') == self.slot_number - 1]
        if len(matches) != 1:
            return 'unreported'
        status = matches[0].get('status')
        return status if status in ('ready', 'empty', 'runout', 'unreported') else 'moving'

    @property
    def remaining(self) -> Optional[float]:
        """Current Bambu measurement, or the assigned balance for other printers."""
        from core.display_json import display_tray_state
        if self.tray_observation:
            return display_tray_state(self.tray_observation).get('remaining')
        if self.printer and self.printer.api_type == 'bambu':
            return None
        if self.assigned_spool and self.assigned_spool.initial_weight_g and self.assigned_spool.initial_weight_g > 0:
            if self.assigned_spool.remaining_weight_g is not None:
                return round((self.assigned_spool.remaining_weight_g / self.assigned_spool.initial_weight_g) * 100, 1)
        return None

    @property
    def material_type(self) -> Optional[str]:
        """Human-readable material type string for the frontend."""
        if self.filament_type and self.filament_type.value != 'empty':
            return self.filament_type.value
        return None

    def __repr__(self):
        return f"<FilamentSlot {self.printer_id}:{self.slot_number} - {self.color}>"


class NozzleLifecycle(Base):
    """Track nozzle installs, retirements, and accumulated usage.
    DUAL SCHEMA: also defined in docker/entrypoint.sh (TELEMETRYEOF). Keep in sync."""
    __tablename__ = "nozzle_lifecycle"

    id = Column(Integer, primary_key=True)
    printer_id = Column(Integer, ForeignKey("printers.id", ondelete="CASCADE"), nullable=False)
    nozzle_type = Column(String(20), nullable=True)
    nozzle_diameter = Column(Float, nullable=True)
    installed_at = Column(DateTime, server_default=func.now())
    removed_at = Column(DateTime, nullable=True)
    print_hours_accumulated = Column(Float, default=0)
    print_count = Column(Integer, default=0)
    notes = Column(Text, nullable=True)

    printer = relationship("Printer", passive_deletes=True)


# A recycled printer id must never inherit another printer's maintenance state.
from sqlalchemy import event as _maintenance_event


@_maintenance_event.listens_for(Printer, 'after_delete')
def _delete_maintenance_state(mapper, connection, target):
    from core.printer_maintenance import delete_maintenance
    from core.printer_presence import bed_reading_key, last_online_key
    from core.printer_display_facts import ATTENTION_PREFIX, plate_clear_key
    from sqlalchemy import text
    delete_maintenance(connection, target.id)
    connection.execute(text('DELETE FROM system_config WHERE key IN (:plate, :attention, :last_online, :bed)'),
                       {'plate': plate_clear_key(target.id), 'attention': f'{ATTENTION_PREFIX}{target.id}',
                        'last_online': last_online_key(str(target.id)), 'bed': bed_reading_key(target.id)})
