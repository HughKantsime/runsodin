"""
modules/system/models.py — ORM models for the system domain.

Owns tables: maintenance_tasks, maintenance_logs
"""

import json
from datetime import datetime
from sqlalchemy import (
    Column, Integer, String, Float, DateTime, Boolean,
    ForeignKey, Text
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from sqlalchemy.types import TypeDecorator

from core.base import Base


class TargetValues(TypeDecorator):
    """A list on the task, stored as JSON in a nullable TEXT column on both databases."""
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return json.dumps(value) if value is not None else None

    def process_result_value(self, value, dialect):
        return json.loads(value) if value is not None else None


class MaintenanceTask(Base):
    """Template for a recurring maintenance task."""
    __tablename__ = "maintenance_tasks"

    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    printer_model_filter = Column(String(100), nullable=True)  # Legacy substring rule when applies_to is NULL
    interval_print_hours = Column(Float, nullable=True)        # Service every X print hours
    interval_days = Column(Integer, nullable=True)             # Service every X calendar days
    estimated_cost = Column(Float, default=0)
    estimated_downtime_min = Column(Integer, default=30)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, server_default=func.now())

    applies_to = Column(Text, nullable=True)
    applies_to_values = Column(TargetValues, nullable=True)

    interval_print_count = Column(Integer)
    interval_filament_g = Column(Float)

    logs = relationship("MaintenanceLog", back_populates="task")


class MaintenanceLog(Base):
    """Record of maintenance performed on a printer."""
    __tablename__ = "maintenance_logs"

    id = Column(Integer, primary_key=True)
    printer_id = Column(Integer, ForeignKey("printers.id", ondelete="CASCADE"), nullable=False)
    task_id = Column(Integer, ForeignKey("maintenance_tasks.id", ondelete="SET NULL"), nullable=True)
    task_name = Column(String(200), nullable=False)
    performed_at = Column(DateTime, server_default=func.now())
    performed_by = Column(String(100), nullable=True)
    notes = Column(Text, nullable=True)
    cost = Column(Float, default=0)
    downtime_minutes = Column(Integer, default=0)
    print_hours_at_service = Column(Float, default=0)  # Odometer reading when serviced

    print_count_at_service = Column(Integer)
    filament_g_at_service = Column(Float)

    printer = relationship("Printer")
    task = relationship("MaintenanceTask", back_populates="logs")
