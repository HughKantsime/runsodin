"""Opt-in physical bed confirmation before automatic dispatch."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:086-plate-clear-gate"


def _column(connection):
    return next((column for column in inspect(connection).get_columns("printers")
                 if column["name"] == "wait_for_plate_clear"), None)


def apply(connection):
    if _column(connection) is None:
        default = "0" if connection.dialect.name == "sqlite" else "false"
        connection.exec_driver_sql(
            f"ALTER TABLE printers ADD COLUMN wait_for_plate_clear BOOLEAN DEFAULT {default} NOT NULL")
    validate(connection)


def validate(connection):
    column = _column(connection)
    default = "0" if connection.dialect.name == "sqlite" else "false"
    if (not column or str(column["type"]) != "BOOLEAN" or column["nullable"]
            or column["default"] != default or column.get("computed") or column.get("identity")):
        raise MigrationError("printers.wait_for_plate_clear column shape differs")
