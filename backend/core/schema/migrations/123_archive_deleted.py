"""Keep a deliberate archive deletion separate from a missed completion."""
from sqlalchemy import TIMESTAMP, inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:123-archive-deleted"
COLUMN = "archive_deleted_at"


def apply(connection):
    if COLUMN not in {c["name"] for c in inspect(connection).get_columns("print_jobs")}:
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql("ALTER TABLE print_jobs ADD COLUMN archive_deleted_at TIMESTAMP WITH TIME ZONE")
        else:
            connection.exec_driver_sql("ALTER TABLE print_jobs ADD COLUMN archive_deleted_at TIMESTAMP")
    validate(connection)


def validate(connection):
    column = next((c for c in inspect(connection).get_columns("print_jobs") if c["name"] == COLUMN), None)
    dialect = connection.dialect
    if (not column or column["type"].compile(dialect=dialect) != TIMESTAMP(timezone=True).compile(dialect=dialect)
            or not column["nullable"] or column["default"] is not None
            or column.get("computed") or column.get("identity")):
        raise MigrationError("print_jobs.archive_deleted_at column differs")
