"""One optional MQTT meter topic and its most recent report per printer."""
from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, MetaData, String, Table, Text, inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:107-plug-energy-source"
TABLE = "plug_energy_reading"
printers = Table("printers", MetaData(), Column("id", Integer, primary_key=True))
readings = Table(
    TABLE, MetaData(),
    Column("printer_id", Integer, ForeignKey(printers.c.id, ondelete="CASCADE"), primary_key=True),
    Column("source", String(255), nullable=False),
    Column("broker", String(64), nullable=False),
    Column("total_kwh", Float, nullable=False),
    Column("power_w", Float),
    Column("meter_epoch", Text),
    Column("observed_at", DateTime, nullable=False),
)


def apply(connection):
    if not any(c["name"] == "plug_energy_source" for c in inspect(connection).get_columns("printers")):
        connection.exec_driver_sql("ALTER TABLE printers ADD COLUMN plug_energy_source VARCHAR(255)")
    readings.create(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    source = next((c for c in schema.get_columns("printers") if c["name"] == "plug_energy_source"), None)
    if (not source or str(source["type"]) != "VARCHAR(255)" or not source["nullable"]
            or source["default"] is not None or source.get("computed") or source.get("identity")):
        raise MigrationError("Plug energy source column differs")
    columns = schema.get_columns(TABLE) if schema.has_table(TABLE) else []
    if ([c["name"] for c in columns] != list(readings.c.keys())
            or any(not isinstance(c["type"], type(col.type)) or c["nullable"] != col.nullable
                   or c["default"] is not None or c.get("computed") or c.get("identity")
                   for c, col in zip(columns, readings.c))
            or columns[1]["type"].length != 255 or columns[2]["type"].length != 64
            or columns[-1]["type"].timezone
            or schema.get_pk_constraint(TABLE)["constrained_columns"] != ["printer_id"]
            or schema.get_unique_constraints(TABLE) or schema.get_check_constraints(TABLE)
            or schema.get_indexes(TABLE)):
        raise MigrationError("Plug energy reading table differs")
    if [(f["constrained_columns"], f["referred_table"], f["referred_columns"], f["options"].get("ondelete"))
            for f in schema.get_foreign_keys(TABLE)] != [(["printer_id"], "printers", ["id"], "CASCADE")]:
        raise MigrationError("Plug energy reading foreign key differs")
