"""One open pair of cumulative meter readings per printer."""
from sqlalchemy import Column, Float, Integer, MetaData, String, Table, Text, TIMESTAMP, inspect, text

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:094-plug-energy-open"
TABLE = "plug_energy_open"

readings = Table(
    TABLE, MetaData(),
    Column("printer_id", Integer, primary_key=True, autoincrement=False),
    Column("print_job_id", Integer, nullable=False, unique=True),
    Column("plug_fingerprint", String(64), nullable=False),
    Column("meter_epoch", Text),
    Column("start_kwh", Float, nullable=False),
    # The sweep falls back to this instant when print_jobs.ended_at is absent.
    Column("started_at", TIMESTAMP(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
    Column("end_claimed_at", TIMESTAMP(timezone=True)),
    Column("end_kwh", Float),
)


def validate(connection):
    schema = inspect(connection)
    if not schema.has_table(TABLE):
        raise MigrationError("Open plug energy table missing")
    columns = schema.get_columns(TABLE)
    if ([c["name"] for c in columns] != list(readings.c.keys())
            or any(not isinstance(c["type"], type(col.type))
                   or c["nullable"] != col.nullable
                   or c["default"] != ("CURRENT_TIMESTAMP" if col.name == "started_at" else None)
                   for c, col in zip(columns, readings.c))
            or (connection.dialect.name == "postgresql" and
                any(not c["type"].timezone for c in columns if c["name"] in ("started_at", "end_claimed_at")))
            or columns[2]["type"].length != 64
            or schema.get_pk_constraint(TABLE)["constrained_columns"] != ["printer_id"]
            or [u["column_names"] for u in schema.get_unique_constraints(TABLE)] != [["print_job_id"]]
            or schema.get_foreign_keys(TABLE)):
        raise MigrationError("Open plug energy table shape differs")


def apply(connection):
    readings.create(connection, checkfirst=True)
    validate(connection)
