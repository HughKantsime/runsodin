"""Last reported Bambu AMS units. Existing printers start with no evidence."""
from sqlalchemy import inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:095-ams-reported-units"


def _column(connection):
    return next((column for column in inspect(connection).get_columns("printers")
                 if column["name"] == "ams_reported_units"), None)


def apply(connection):
    if _column(connection) is None:
        connection.exec_driver_sql("ALTER TABLE printers ADD COLUMN ams_reported_units TEXT")
    validate(connection)


def validate(connection):
    column = _column(connection)
    if (not column or str(column["type"]) != "TEXT" or not column["nullable"]
            or column["default"] is not None or column.get("computed") or column.get("identity")):
        raise MigrationError("printers.ams_reported_units column shape differs")
