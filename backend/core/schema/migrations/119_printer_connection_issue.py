"""Last actionable connection refusal and the UTC time it changed."""
from sqlalchemy import TIMESTAMP, String, inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:119-printer-connection-issue"
COLUMNS = {"connection_issue": String(32), "connection_issue_at": TIMESTAMP()}
ADD_COLUMN = {
    "connection_issue": "ALTER TABLE printers ADD COLUMN connection_issue VARCHAR(32)",
    "connection_issue_at": "ALTER TABLE printers ADD COLUMN connection_issue_at TIMESTAMP",
}


def apply(connection):
    existing = {c["name"] for c in inspect(connection).get_columns("printers")}
    for name, statement in ADD_COLUMN.items():
        if name not in existing:
            connection.exec_driver_sql(statement)
    validate(connection)


def validate(connection):
    dialect = connection.dialect
    columns = {c["name"]: c for c in inspect(connection).get_columns("printers")}
    for name, kind in COLUMNS.items():
        column = columns.get(name)
        if (not column or column["type"].compile(dialect=dialect) != kind.compile(dialect=dialect)
                or not column["nullable"] or column["default"] is not None
                or column.get("computed") or column.get("identity")):
            raise MigrationError(f"printers.{name} column differs")
