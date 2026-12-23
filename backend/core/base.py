"""
core/base.py — Declarative Base and shared enums.

All ORM models import Base from here.
All shared enums (used across multiple domain modules) live here
to avoid circular imports between domain modules.
"""

from enum import Enum
from sqlalchemy import Enum as SQLEnum
from sqlalchemy.orm import declarative_base

Base = declarative_base()

# SQLAlchemy 2.x defaults to using enum member NAMES as DB values.
# We want member VALUES (lowercase strings) instead.
_ENUM_VALUES = lambda x: [e.value for e in x]


DEFAULT_JOB_PRIORITY = 3


class JobStatus(str, Enum):
    PENDING = "pending"
    SUBMITTED = "submitted"
    REJECTED = "rejected"
    SCHEDULED = "scheduled"
    PRINTING = "printing"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class OrderStatus(str, Enum):
    """Status progression for orders."""
    PENDING = "pending"           # Order received, no jobs started
    IN_PROGRESS = "in_progress"   # At least 1 job printing/scheduled
    PARTIAL = "partial"           # Some jobs complete, not all
    FULFILLED = "fulfilled"       # All jobs complete, ready to ship
    SHIPPED = "shipped"           # Out the door, tracking entered
    CANCELLED = "cancelled"


class FilamentType(str, Enum):
    """
    Filament types including Bambu Lab codes (PLA-S, PLA-CF, PA-CF, etc.)
    """
    EMPTY = "empty"  # Slot has no filament loaded
    UNKNOWN = "Unknown"  # Unrecognized filament type from printer

    # === Standard Materials (backwards compatible) ===
    PLA = "PLA"
    PETG = "PETG"
    ABS = "ABS"
    ASA = "ASA"
    TPU = "TPU"
    PA = "PA"           # Nylon
    PC = "PC"           # Polycarbonate
    PVA = "PVA"
    OTHER = "OTHER"

    # === Bambu PLA Variants ===
    PLA_SUPPORT = "PLA_SUPPORT"    # Bambu PLA-S
    PLA_CF = "PLA_CF"              # Carbon Fiber PLA

    # === Bambu PETG Variants ===
    PETG_CF = "PETG_CF"            # Carbon Fiber PETG

    # === Bambu Nylon Variants ===
    NYLON_CF = "NYLON_CF"          # PA-CF, PA6-CF
    NYLON_GF = "NYLON_GF"          # PA-GF

    # === Bambu PC Variants ===
    PC_ABS = "PC_ABS"
    PC_CF = "PC_CF"

    # === Support Materials ===
    SUPPORT = "SUPPORT"
    HIPS = "HIPS"

    # === High Performance ===
    PPS = "PPS"
    PPS_CF = "PPS_CF"

    # Exact specialty identities; appended to preserve native enum ordering.
    ASA_AERO = "ASA_AERO"
    ASA_CF = "ASA_CF"
    PET_CF = "PET_CF"
    PPA_CF = "PPA_CF"
    TPU_AMS = "TPU_AMS"
    PCTG = "PCTG"

    @classmethod
    def from_bambu_code(cls, bambu_code: str) -> 'FilamentType':
        """Convert Bambu code (e.g. PLA-S) to FilamentType."""
        if not bambu_code:
            return cls.OTHER
        mapping = {
            "PLA+": cls.PLA,  # Keep inventory labels without extending the DB enum.
            "PLA-S": cls.PLA_SUPPORT, "PLA-CF": cls.PLA_CF,
            "PETG-CF": cls.PETG_CF, "PA-CF": cls.NYLON_CF,
            "PA6-CF": cls.NYLON_CF, "PA-GF": cls.NYLON_GF,
            "PC-ABS": cls.PC_ABS, "PC-CF": cls.PC_CF,
            "PPS-CF": cls.PPS_CF,
            "ASA-AERO": cls.ASA_AERO, "ASA-CF": cls.ASA_CF,
            "PET-CF": cls.PET_CF, "PPA-CF": cls.PPA_CF,
            "TPU-AMS": cls.TPU_AMS,
        }
        normalized = bambu_code.upper().strip()
        if normalized in mapping:
            return mapping[normalized]
        try:
            return cls(normalized)
        except ValueError:
            return cls.OTHER


def slot_filament_value(raw) -> str:
    """Return the persisted slot enum value for a protocol or inventory label."""
    if isinstance(raw, FilamentType):
        return raw.value
    normalized = str(raw or "").strip().upper()
    if normalized in ("", "EMPTY"):
        return FilamentType.EMPTY.value
    if normalized == "UNKNOWN":
        return FilamentType.UNKNOWN.value
    mapped = FilamentType.from_bambu_code(normalized)
    if mapped != FilamentType.OTHER:
        return mapped.value
    # Preserve the established Moonraker and Bambu protocol aliases, then
    # validate again: some Bambu map entries aren't members of the DB enum.
    aliases = {"PA-S": "PLA_SUPPORT", "PETG-S": "PLA_SUPPORT"}
    from modules.printers.bambu_integration import map_bambu_filament_type
    return FilamentType.from_bambu_code(aliases.get(normalized, map_bambu_filament_type(normalized))).value


def stored_filament_value(raw) -> str:
    """A slicer's material label as a model's filament type can hold it: blank is PLA, as an upload always had it."""
    label = str(raw or "").strip()
    if not label:
        return FilamentType.PLA.value
    return slot_filament_value(label)


class FilamentTypeColumn(SQLEnum):
    """Reads a stored label outside the enum as its closest type, and leaves the row alone.

    SQLite stores any text, and uploads used to write the slicer's label as it came ("PLA-CF"). The
    plain enum raises on reading one, which fails every query that loads the row, so one upload took
    down the whole model list. PostgreSQL's native enum can't hold such a label.
    """

    def _object_value_for_elem(self, elem):
        try:
            return super()._object_value_for_elem(elem)
        except LookupError:
            return FilamentType(stored_filament_value(elem))


class SpoolStatus(str, Enum):
    ACTIVE = "active"
    EMPTY = "empty"
    ARCHIVED = "archived"


class AlertType(str, Enum):
    """Types of alerts the system can generate."""
    PRINT_COMPLETE = "print_complete"
    PRINT_FAILED = "print_failed"
    PRINT_PAUSED = "print_paused"
    PRINT_CANCELLED = "print_cancelled"
    PRINTER_ERROR = "printer_error"
    SPOOL_LOW = "spool_low"
    MAINTENANCE_OVERDUE = "maintenance_overdue"
    JOB_SUBMITTED = "job_submitted"
    JOB_APPROVED = "job_approved"
    JOB_REJECTED = "job_rejected"
    SPAGHETTI_DETECTED = "spaghetti_detected"
    FIRST_LAYER_ISSUE = "first_layer_issue"
    DETACHMENT_DETECTED = "detachment_detected"
    BED_COOLED = "bed_cooled"
    QUEUE_ADDED = "queue_added"
    QUEUE_SKIPPED = "queue_skipped"
    QUEUE_FAILED_START = "queue_failed_start"
    AUDIT_INTEGRITY = "audit_integrity"
    PRINTER_OFFLINE = "printer_offline"
    FIRST_LAYER_DONE = "first_layer_done"
    PRINT_STARTED = "print_started"
    SYSTEM = "system"


class AlertSeverity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


# Hygroscopic materials that benefit from drying (shared constant)
HYGROSCOPIC_TYPES = {
    "PA", "NYLON_CF", "NYLON_GF", "PPS", "PPS_CF",
    "PETG", "PETG_CF", "PCTG", "PC", "PC_ABS", "PC_CF", "TPU", "PVA",
}
