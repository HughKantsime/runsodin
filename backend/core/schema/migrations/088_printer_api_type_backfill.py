"""Repair legacy printer type spellings once, in the ledger transaction."""
from sqlalchemy import text

from core.schema.migrator import validate_column_shape

MIGRATION_ID = "python:088-printer-api-type-backfill"

# Frozen from printers.support_levels at 088. Later adapters must not change this migration.
KNOWN_TYPES = frozenset({
    "bambu", "moonraker", "prusalink", "elegoo", "anycubic_lan", "octoprint", "elegoo_cc2", "ultimaker",
})


def _canonical_type(stored):
    if not isinstance(stored, str):
        return stored
    kind = stored.strip().lower()
    if not kind:
        return None
    return kind if kind in KNOWN_TYPES else stored


def validate(connection):
    validate_column_shape(connection, "printers", "api_type", "VARCHAR(50)")


def apply(connection):
    validate(connection)
    rows = connection.execute(text("SELECT id, api_type FROM printers WHERE api_type IS NOT NULL")).all()
    for printer_id, stored in rows:
        canonical = _canonical_type(stored)
        if canonical != stored:
            connection.execute(text("UPDATE printers SET api_type=:canonical WHERE id=:id AND api_type=:stored"),
                               {"canonical": canonical, "id": printer_id, "stored": stored})
