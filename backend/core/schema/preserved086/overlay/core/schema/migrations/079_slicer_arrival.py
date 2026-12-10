"""Keep the destination with its revocable slicer credential on both databases."""
from sqlalchemy import inspect
from core.schema.migrator import MigrationError, validate_column_shape

MIGRATION_ID = "python:079-slicer-arrival"
COLUMNS = {"arrival": "TEXT", "printer_id": "INTEGER", "cost_center_id": "INTEGER"}


def apply(connection):
    if connection.dialect.name not in ("sqlite", "postgresql"):
        raise MigrationError("Unsupported slicer token database")
    existing = {column["name"] for column in inspect(connection).get_columns("api_tokens")}
    for name, definition in COLUMNS.items():
        if name not in existing:
            connection.exec_driver_sql(f"ALTER TABLE api_tokens ADD COLUMN {name} {definition}")
    validate(connection)


def validate(connection):
    for name, definition in COLUMNS.items():
        validate_column_shape(connection, "api_tokens", name, definition)
