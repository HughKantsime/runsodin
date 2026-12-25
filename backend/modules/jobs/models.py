"""
modules/jobs/models.py — ORM models for the jobs domain.

Owns tables: jobs, scheduler_runs, print_presets

Note: Job has ForeignKeys to printers.id and models.id — referenced by
table name string to avoid cross-module model imports.
"""

from datetime import datetime
from typing import List
from typing import Optional
from sqlalchemy import (
    Column, Integer, String, Float, DateTime, Boolean,
    ForeignKey, Enum as SQLEnum, Text, JSON, event
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from core.base import DEFAULT_JOB_PRIORITY, Base, JobStatus, FilamentType, _ENUM_VALUES


from importlib import import_module


_serial_tables = import_module("core.schema.migrations.084_serial_packing").tables(Base.metadata)


class SerialSequence(Base):
    __table__ = _serial_tables[0]


class PieceSerial(Base):
    __table__ = _serial_tables[1]


def known_duration_hours(job_hours, model_hours, quantity) -> Optional[float]:
    """Total estimated print time when both the per-print time and count are known."""
    hours = job_hours or model_hours
    if hours and hours > 0 and quantity and quantity > 0:
        return hours * quantity
    return None


class Job(Base):
    """
    A print job in the queue.

    This is the core scheduling unit.
    """
    __tablename__ = "jobs"

    @property
    def display_name(self):
        from core.display_names import display_names, human_name
        from sqlalchemy.orm import object_session
        if hasattr(self, '_read_display_name'):
            return self._read_display_name
        db = object_session(self)
        if db is not None and self.id is not None:
            return display_names(db, 'job', [self.id]).get(self.id, human_name(self.item_name))
        return human_name(self.item_name)


    id = Column(Integer, primary_key=True)

    # What to print
    model_id = Column(Integer, ForeignKey("models.id", ondelete="SET NULL"), nullable=True)
    model_revision_id = Column(Integer, nullable=True)
    # Unverified library hint only. Never use this to select a payload.
    name_matched_file_id = Column(Integer, nullable=True)
    # Exact archived payload and print options; legacy jobs retain model lookup.
    print_file_id = Column(Integer, nullable=True)
    payload_sha256 = Column(String(64), nullable=True)
    plate_index = Column(Integer, nullable=True)
    ams_mapping = Column(JSON, nullable=True)
    item_name = Column(String(200), nullable=False)  # Can override model name
    quantity = Column(Integer, default=1)

    # Scheduling
    status = Column(SQLEnum(JobStatus, values_callable=_ENUM_VALUES), default=JobStatus.PENDING)
    priority = Column(Integer, default=DEFAULT_JOB_PRIORITY)  # 1 = highest, 5 = lowest

    # Assignment (filled by scheduler)
    printer_id = Column(Integer, ForeignKey("printers.id", ondelete="SET NULL"), nullable=True)
    scheduled_start = Column(DateTime)
    scheduled_end = Column(DateTime)

    # Actual times (filled during/after print)
    actual_start = Column(DateTime)
    actual_end = Column(DateTime)

    # Duration in hours (can be overridden from model default)
    duration_hours = Column(Float)

    # Colors needed for this specific job (overrides model if set)
    # Stored as comma-separated: "black, white, red matte"
    colors_required = Column(String(500))

    # Filament type override
    filament_type = Column(SQLEnum(FilamentType, values_callable=_ENUM_VALUES))

    # Scheduler metrics
    match_score = Column(Integer)  # How well this matched the printer state

    # Flags
    is_locked = Column(Boolean, default=False)  # Don't reschedule
    hold = Column(Boolean, default=False)  # Temporarily hold from scheduling

    # Notes
    notes = Column(Text)

    # Cost tracking (calculated at job creation)
    estimated_cost = Column(Float, nullable=True)
    suggested_price = Column(Float, nullable=True)

    # Order fulfillment linkage
    order_item_id = Column(Integer, ForeignKey("order_items.id", ondelete="SET NULL"), nullable=True)
    quantity_on_bed = Column(Integer, default=1)  # How many pieces this job produces
    due_date = Column(DateTime, nullable=True)

    # Job approval workflow (v0.18.0)
    submitted_by = Column(Integer, nullable=True)
    approved_by = Column(Integer, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    rejected_reason = Column(Text, nullable=True)

    # Failure logging (v0.18.0)
    fail_reason = Column(String(100), nullable=True)   # Category: spaghetti, adhesion, clog, etc.
    fail_notes = Column(Text, nullable=True)            # Freeform notes

    # Chargeback tracking
    charged_to_user_id = Column(Integer, nullable=True)
    charged_to_org_id = Column(Integer, nullable=True)

    # User preferences
    is_favorite = Column(Boolean, default=False)

    # Scheduler constraints
    required_tags = Column(JSON, default=list)  # Only schedule on printers with these tags
    target_type = Column(String(20), default="specific")  # specific, model, protocol
    target_filter = Column(String(100), nullable=True)  # machine_type or protocol name

    # Queue ordering
    queue_position = Column(Integer, nullable=True)

    # Metadata
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    not_before = Column(DateTime, nullable=True)

    # Relationships (string-based to avoid cross-module import)
    model = relationship("Model", back_populates="jobs")
    printer = relationship("Printer", back_populates="jobs")

    @hybrid_property
    def effective_priority(self):
        return DEFAULT_JOB_PRIORITY if self.priority is None else self.priority

    @effective_priority.expression
    def effective_priority(cls):
        return func.coalesce(cls.priority, DEFAULT_JOB_PRIORITY)

    @property
    def colors_list(self) -> List[str]:
        """Get colors as a list."""
        if not self.colors_required:
            if self.model:
                return self.model.required_colors
            return []
        return [c.strip().lower() for c in self.colors_required.split(",") if c.strip()]

    @property
    def known_duration(self) -> Optional[float]:
        model_hours = self.model.build_time_hours if not self.duration_hours and self.model else None
        return known_duration_hours(self.duration_hours, model_hours, self.quantity)

    @property
    def effective_duration(self) -> Optional[float]:
        """Get duration without inventing a count for unknown legacy quantity."""
        if self.quantity is None:
            return None
        if self.duration_hours:
            return self.duration_hours * self.quantity
        if self.model and self.model.build_time_hours:
            return self.model.build_time_hours * self.quantity
        return 1.0  # Default 1 hour if unknown

    def __repr__(self):
        return f"<Job {self.id}: {self.item_name} ({self.status.value})>"


class SchedulerRun(Base):
    """
    Log of scheduler executions for debugging and metrics.
    """
    __tablename__ = "scheduler_runs"

    id = Column(Integer, primary_key=True)
    run_at = Column(DateTime, server_default=func.now())

    # Metrics
    total_jobs = Column(Integer, default=0)
    scheduled_count = Column(Integer, default=0)
    skipped_count = Column(Integer, default=0)
    setup_blocks = Column(Integer, default=0)  # Color changes needed
    avg_match_score = Column(Float)
    avg_job_duration = Column(Float)

    # Debug info
    notes = Column(Text)


class PrintPreset(Base):
    """Reusable print job preset/template."""
    __tablename__ = "print_presets"

    id = Column(Integer, primary_key=True)
    name = Column(String(200), unique=True, nullable=False)
    model_id = Column(Integer, ForeignKey("models.id", ondelete="SET NULL"), nullable=True)
    item_name = Column(String(200))
    quantity = Column(Integer, default=1)
    priority = Column(Integer, default=3)
    duration_hours = Column(Float, nullable=True)
    colors_required = Column(String(500), nullable=True)
    filament_type = Column(SQLEnum(FilamentType, values_callable=_ENUM_VALUES), nullable=True)
    required_tags = Column(JSON, default=list)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    model = relationship("Model", passive_deletes=True)


# All ORM queue, repeat, preset, order, archive and Education births share this hook.
from core.job_identity import before_job_insert
event.listen(Job, "before_insert", before_job_insert)
