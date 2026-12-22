"""Weekly printer hours in the farm's local time."""
from sqlalchemy import (Boolean, Column, DateTime, ForeignKey, Integer, JSON,
                        MetaData, Table, false, inspect)
from core.schema.migrator import MigrationError

MIGRATION_ID = "python:105-printer-availability"
TABLE = "printer_availability"
references = MetaData()
printers, users = [Table(name, references, Column("id", Integer, primary_key=True))
                   for name in ("printers", "users")]


def table(metadata):
    return Table(TABLE, metadata,
        Column("printer_id", Integer, ForeignKey(printers.c.id, ondelete="CASCADE"), primary_key=True),
        Column("enabled", Boolean, nullable=False),
        Column("runs_past_end", Boolean, nullable=False, server_default=false()),
        Column("weekly", JSON, nullable=False),
        Column("updated_at", DateTime, nullable=False),
        Column("updated_by", Integer, ForeignKey(users.c.id, ondelete="SET NULL")))


def apply(connection):
    table(MetaData()).create(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    target = table(MetaData())
    schema = inspect(connection)
    dialect = connection.dialect
    columns = schema.get_columns(TABLE) if schema.has_table(TABLE) else []
    default = str(false().compile(dialect=dialect))
    if ([(c["name"], c["type"].compile(dialect=dialect), c["nullable"], c["default"]) for c in columns]
            != [(c.name, c.type.compile(dialect=dialect), c.nullable, default if c.server_default is not None else None)
                for c in target.c]
            or schema.get_pk_constraint(TABLE)["constrained_columns"] != ["printer_id"]
            or schema.get_unique_constraints(TABLE) or schema.get_check_constraints(TABLE)
            or schema.get_indexes(TABLE)):
        raise MigrationError("Printer availability schema differs")
    if {(tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"]),
         f["options"].get("ondelete")) for f in schema.get_foreign_keys(TABLE)} != {
            ((f.parent.name,), f.column.table.name, ("id",), f.ondelete) for f in target.foreign_keys}:
        raise MigrationError("Printer availability foreign keys differ")
