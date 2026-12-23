"""Printer observations in UTC, independent of job links and printer deletion."""
from sqlalchemy import (CheckConstraint, Column, Index, Integer, MetaData, Table,
                        Text, TIMESTAMP, inspect, text)

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:109-printer-pause-log"
TABLE = "printer_pause_log"
KINDS = "kind IN ('paused', 'resumed', 'started', 'ended')"
observations = Table(TABLE, MetaData(),
    Column("id", Integer, primary_key=True),
    Column("printer_id", Integer, nullable=False),
    Column("kind", Text, nullable=False),
    Column("occurred_at", TIMESTAMP, nullable=False),
    Column("gap_before", Integer, nullable=False, server_default=text("0")),
    Column("print_job_id", Integer),
    Column("process", Text, nullable=False),
    CheckConstraint(KINDS, name="ck_printer_pause_kind"))
window = Index("ix_printer_pause_time", observations.c.printer_id, observations.c.occurred_at)
marker = Index("ix_printer_pause_job", observations.c.print_job_id)


def apply(connection):
    observations.create(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    dialect = connection.dialect
    columns = schema.get_columns(TABLE) if schema.has_table(TABLE) else []
    if ([(c["name"], c["type"].compile(dialect=dialect), c["nullable"]) for c in columns]
            != [(c.name, c.type.compile(dialect=dialect), c.nullable) for c in observations.c]
            or schema.get_pk_constraint(TABLE)["constrained_columns"] != ["id"]
            or any(c.get("computed") or c.get("identity") for c in columns)
            or schema.get_unique_constraints(TABLE) or schema.get_foreign_keys(TABLE)):
        raise MigrationError("Printer pause log schema differs")
    default, check = None, KINDS
    if dialect.name == "postgresql":
        default = connection.scalar(text(
            "SELECT format('nextval(%L::regclass)', pg_get_serial_sequence('printer_pause_log', 'id')::regclass::text)"))
        check = "kind = ANY (ARRAY['paused'::text, 'resumed'::text, 'started'::text, 'ended'::text])"
    if [c["default"] for c in columns] != [default, None, None, None, "0", None, None]:
        raise MigrationError("Printer pause log defaults differ")
    checks = schema.get_check_constraints(TABLE)
    if (len(checks) != 1 or checks[0]["name"] != "ck_printer_pause_kind"
            or checks[0]["sqltext"] not in (check, f"({check})")):
        raise MigrationError("Printer pause log kinds differ")
    indexes = schema.get_indexes(TABLE)
    if ({i["name"]: i["column_names"] for i in indexes}
            != {window.name: ["printer_id", "occurred_at"], marker.name: ["print_job_id"]}
            or any(i["unique"] or i.get("dialect_options", {}).get(dialect.name + "_where") is not None
                   for i in indexes)):
        raise MigrationError("Printer pause log index differs")
