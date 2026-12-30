"""UTC time of the last failed dispatch wake, until the plug is replaced."""
from sqlalchemy import TIMESTAMP, inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:120-plug-wake-failed"
COLUMN = "plug_wake_failed_at"
KIND = TIMESTAMP(timezone=True)


def apply(connection):
    if COLUMN not in {c["name"] for c in inspect(connection).get_columns("printers")}:
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql("ALTER TABLE printers ADD COLUMN plug_wake_failed_at TIMESTAMP WITH TIME ZONE")
        else:
            connection.exec_driver_sql("ALTER TABLE printers ADD COLUMN plug_wake_failed_at TIMESTAMP")
    validate(connection)


def validate(connection):
    column = next((c for c in inspect(connection).get_columns("printers") if c["name"] == COLUMN), None)
    dialect = connection.dialect
    if (not column or column["type"].compile(dialect=dialect) != KIND.compile(dialect=dialect)
            or not column["nullable"] or column["default"] is not None
            or column.get("computed") or column.get("identity")):
        raise MigrationError("printers.plug_wake_failed_at column differs")
