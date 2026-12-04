"""Saved spool label layouts. Shared names are unique even when org_id is NULL."""
from sqlalchemy import Column, DateTime, Index, Integer, JSON, MetaData, String, Table, func, inspect, text

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:077-label-designs"
TABLE = "label_designs"


def _table():
    return Table(
        TABLE, MetaData(),
        Column("id", Integer, primary_key=True), Column("org_id", Integer),
        Column("name", String(60), nullable=False), Column("spec", JSON, nullable=False),
        Column("created_at", DateTime, nullable=False, server_default=func.now()),
        Column("updated_at", DateTime, nullable=False, server_default=func.now()),
        Index("uq_label_design_org_name", "org_id", "name", unique=True),
        Index("uq_label_design_shared_name", "name", unique=True,
              sqlite_where=text("org_id IS NULL"), postgresql_where=text("org_id IS NULL")),
    )


def apply(connection):
    table = _table()
    table.create(connection, checkfirst=True)
    for index in table.indexes:
        index.create(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    dialect = connection.dialect
    if dialect.name not in ("sqlite", "postgresql") or not schema.has_table(TABLE):
        raise MigrationError("Label designs table is missing or unsupported")
    expected = _table()
    columns = {c["name"]: c for c in schema.get_columns(TABLE)}
    # Migration 083 adds `subject` and validates it there; this table's own columns must be intact.
    if set(columns) - {"subject"} != set(expected.columns.keys()):
        raise MigrationError("Label design columns differ")
    for col in expected.columns:
        found = columns[col.name]
        if (found["type"].compile(dialect=dialect) != col.type.compile(dialect=dialect)
                or bool(found["nullable"]) != col.nullable or found.get("computed") or found.get("identity")):
            raise MigrationError(f"Label design column {col.name} differs")
        default = str(found["default"]).lower()
        if col.name in ("created_at", "updated_at") and default not in ("now()", "current_timestamp"):
            raise MigrationError("Label design timestamp default differs")
        if col.name in ("org_id", "name", "spec") and found["default"] is not None:
            raise MigrationError("Label design column default differs")
    if schema.get_pk_constraint(TABLE)["constrained_columns"] != ["id"]:
        raise MigrationError("Label design primary key differs")
    indexes = {i["name"]: i for i in schema.get_indexes(TABLE)}
    for idx in expected.indexes:
        found = indexes.get(idx.name)
        if not found or not found["unique"] or found["column_names"] != list(idx.columns.keys()):
            raise MigrationError("Label design name index differs")
        where = str(found.get("dialect_options", {}).get(dialect.name + "_where", "")).strip("()").lower()
        if where != ("org_id is null" if idx.name == "uq_label_design_shared_name" else ""):
            raise MigrationError("Label design name index condition differs")
