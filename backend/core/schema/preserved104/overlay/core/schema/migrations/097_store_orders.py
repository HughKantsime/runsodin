"""Stage read-only store orders without changing the order or product schema."""
from sqlalchemy import (CheckConstraint, Column, DateTime, Integer, MetaData, Table,
                        Text, UniqueConstraint, inspect, text)

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:097-store-orders"
metadata = MetaData()
identity = ("owner", "channel", "external_order_id", "external_line_id")
lines = Table("store_order_lines", metadata,
    Column("id", Integer, primary_key=True),
    Column("owner", Integer, nullable=False),
    Column("channel", Text, nullable=False),
    Column("external_order_id", Text, nullable=False),
    Column("external_line_id", Text, nullable=False),
    Column("order_name", Text, nullable=False),
    Column("ordered_at", DateTime, nullable=False),
    Column("fulfilment_status", Text, nullable=False),
    Column("shipping_method", Text),
    Column("variant_id", Text),
    Column("sku", Text),
    Column("title", Text),
    Column("quantity", Integer, nullable=False),
    Column("state", Text, nullable=False),
    # Keep the receipt even if the local order is deleted.
    Column("order_id", Integer),
    Column("created_at", DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")),
    UniqueConstraint(*identity, name="uq_store_line"),
    CheckConstraint("quantity > 0", name="ck_store_quantity"),
    CheckConstraint("state IN ('waiting','imported','ignored','closed_in_store')", name="ck_store_state"))

sync = Table("store_sync_state", metadata,
    Column("owner", Integer, primary_key=True),
    Column("channel", Text, primary_key=True),
    Column("last_attempt_at", DateTime),
    Column("last_success_at", DateTime),
    Column("last_error_code", Text),
    Column("failures", Integer, nullable=False, server_default=text("0")),
    Column("next_attempt_at", DateTime))


def apply(connection):
    metadata.create_all(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    dialect = connection.dialect
    for table in (lines, sync):
        columns = schema.get_columns(table.name) if schema.has_table(table.name) else []
        if ([(c["name"], c["type"].compile(dialect=dialect), c["nullable"]) for c in columns]
                != [(c.name, c.type.compile(dialect=dialect), c.nullable) for c in table.c]
                or schema.get_pk_constraint(table.name)["constrained_columns"] != table.primary_key.columns.keys()
                or schema.get_foreign_keys(table.name)
                or [u["column_names"] for u in schema.get_unique_constraints(table.name)]
                != ([list(identity)] if table is lines else [])):
            raise MigrationError(f"Store order schema differs for {table.name}")
        for column in columns:
            if column["name"] != "id":
                expected = {"failures": "0", "created_at": "current_timestamp"}.get(column["name"], "")
                if str(column["default"] or "").lower() != expected:
                    raise MigrationError(f"Store order defaults differ for {table.name}")
    # PostgreSQL rewrites IN to ANY. Compare checks after native reflection.
    reference = lines.to_metadata(MetaData(), name="_check_store_lines")
    reference._prefixes = ["TEMPORARY"]
    reference.create(connection)
    try:
        temp = "temp" if dialect.name == "sqlite" else connection.scalar(text(
            "SELECT nspname FROM pg_namespace WHERE oid=pg_my_temp_schema()"))
        if schema.get_check_constraints(lines.name) != schema.get_check_constraints(reference.name, schema=temp):
            raise MigrationError("Store order constraints differ")
    finally:
        reference.drop(connection)
