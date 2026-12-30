"""Keep printer reports separate from hand-corrected slot values."""
from sqlalchemy import TIMESTAMP, Text, inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:110-slot-reports"
COLUMNS = {"reported_type": Text(), "reported_color_hex": Text(), "edited_at": TIMESTAMP()}
# Literal statements: no SQL is assembled at run time.
ADD_COLUMN = {
    "reported_type": "ALTER TABLE filament_slots ADD COLUMN reported_type TEXT",
    "reported_color_hex": "ALTER TABLE filament_slots ADD COLUMN reported_color_hex TEXT",
    "edited_at": "ALTER TABLE filament_slots ADD COLUMN edited_at TIMESTAMP",
}


def apply(connection):
    existing = {c["name"] for c in inspect(connection).get_columns("filament_slots")}
    for name, statement in ADD_COLUMN.items():
        if name not in existing:
            connection.exec_driver_sql(statement)
    validate(connection)


def validate(connection):
    dialect = connection.dialect
    columns = {c["name"]: c for c in inspect(connection).get_columns("filament_slots")}
    for name, kind in COLUMNS.items():
        column = columns.get(name)
        if (not column or column["type"].compile(dialect=dialect) != kind.compile(dialect=dialect)
                or not column["nullable"] or column["default"] is not None
                or column.get("computed") or column.get("identity")):
            raise MigrationError(f"filament_slots.{name} column differs")
