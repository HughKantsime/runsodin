"""Shared print loads, independent of printer eligibility and ownership."""
from sqlalchemy import (CheckConstraint, Column, DateTime, ForeignKey, Index, Integer,
                        MetaData, Table, Text, func, inspect, text)
from sqlalchemy.schema import CreateIndex, CreateTable

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:118-power-circuits"
references = MetaData()
printers, users = [Table(name, references, Column("id", Integer, primary_key=True))
                   for name in ("printers", "users")]
metadata = MetaData()
circuits = Table("power_circuits", metadata,
    Column("id", Integer, primary_key=True),
    Column("name", Text, nullable=False),
    Column("limit_watts", Integer, nullable=False),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
    Column("updated_by", Integer, ForeignKey(users.c.id, ondelete="SET NULL")),
    CheckConstraint("length(trim(name)) BETWEEN 1 AND 80", name="ck_circuit_name"),
    CheckConstraint("limit_watts BETWEEN 100 AND 100000", name="ck_circuit_limit"))
Index("uq_power_circuits_name", func.lower(circuits.c.name), unique=True)
members = Table("power_circuit_printers", metadata,
    Column("printer_id", Integer, ForeignKey(printers.c.id, ondelete="CASCADE"), primary_key=True, autoincrement=False),
    Column("circuit_id", Integer, ForeignKey(circuits.c.id, ondelete="CASCADE"), nullable=False, index=True),
    Column("print_watts", Integer, nullable=False),
    CheckConstraint("print_watts BETWEEN 10 AND 10000", name="ck_print_watts"))


def apply(connection):
    metadata.create_all(connection)
    validate(connection)


def validate(connection):
    dialect = connection.dialect
    schema = inspect(connection)
    for table in (circuits, members):
        name = table.name
        if not schema.has_table(name):
            raise MigrationError("Missing power circuit table")
        if dialect.name == "sqlite":
            # SQLite reflection omits expression indexes.
            stored = connection.execute(text(
                "SELECT sql FROM sqlite_master WHERE tbl_name=:name AND type IN ('table','index')"),
                {"name": name}).scalars()
            expected = [CreateTable(table), *map(CreateIndex, table.indexes)]
            if {sql.strip() for sql in stored if sql} != {str(ddl.compile(dialect=dialect)).strip() for ddl in expected}:
                raise MigrationError("Power circuit schema differs")
            continue
        columns = schema.get_columns(name)
        if ([(c["name"], c["type"].compile(dialect=dialect), c["nullable"]) for c in columns]
                != [(c.name, c.type.compile(dialect=dialect), c.nullable) for c in table.c]
                or schema.get_pk_constraint(name)["constrained_columns"] != list(table.primary_key.columns.keys())
                or {c["name"] for c in schema.get_check_constraints(name)}
                != {c.name for c in table.constraints if isinstance(c, CheckConstraint)}
                or {(tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"]),
                     f["options"].get("ondelete")) for f in schema.get_foreign_keys(name)}
                != {((f.parent.name,), f.column.table.name, ("id",), f.ondelete) for f in table.foreign_keys}):
            raise MigrationError("Power circuit schema differs")
        indexes = schema.get_indexes(name)
        expected_index, = table.indexes
        if (len(indexes) != 1 or indexes[0]["name"] != expected_index.name
                or bool(indexes[0]["unique"]) != expected_index.unique
                or indexes[0].get("dialect_options", {}).get("postgresql_where")
                or (indexes[0].get("expressions") != ["lower(name)"] if table is circuits
                    else indexes[0]["column_names"] != ["circuit_id"])):
            raise MigrationError("Power circuit index differs")
