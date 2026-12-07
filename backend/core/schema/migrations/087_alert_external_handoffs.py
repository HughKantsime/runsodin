"""Immediate external copies owed by a committed alert."""
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, MetaData, String, Table, Text, inspect, text

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:087-alert-external-handoffs"
TABLE = "alert_external_handoffs"


def table(metadata, name=TABLE):
    parents = MetaData()
    def parent(column, relation):
        target = Table(relation, parents, Column("id", Integer, primary_key=True))
        return Column(column, Integer, ForeignKey(target.c.id, ondelete="CASCADE"))

    return Table(name, metadata,
        Column("id", String(32), primary_key=True),
        parent("user_id", "users"), parent("org_id", "groups"), parent("printer_id", "printers"),
        parent("job_id", "jobs"), parent("spool_id", "spools"),
        Column("channel", String(16), nullable=False), Column("destination", String(68)),
        Column("fingerprint", String(32)), Column("alert_type", String(64), nullable=False),
        Column("severity", String(16), nullable=False), Column("title", Text, nullable=False),
        Column("message", Text), Column("source", String(8), nullable=False),
        Column("claim_key", String(100)), Column("claimed_at", DateTime(timezone=True)),
        Column("detection_id", Integer), Column("attempts", Integer, nullable=False, server_default=text("0")),
        Column("admin_database_alert", Boolean, nullable=False, server_default=text("FALSE")),
        Column("operator_scoped", Boolean, nullable=False, server_default=text("FALSE")),
        Column("boot_id", String(64), nullable=False),
        Column("lease_until", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
        Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
        Index("ix_" + name + "_created", "created_at", "id"))


def _shape(connection, name):
    schema = inspect(connection)
    return (
        [(c["name"], c["type"].compile(dialect=connection.dialect), c["nullable"], c["default"],
          c.get("identity"), c.get("computed")) for c in schema.get_columns(name)],
        schema.get_pk_constraint(name)["constrained_columns"],
        sorted((f["constrained_columns"], f["referred_schema"], f["referred_table"], f["referred_columns"],
                f["options"]) for f in schema.get_foreign_keys(name)),
        [(i["name"].replace(name, "table"), i["column_names"], i["unique"], i.get("dialect_options"))
         for i in schema.get_indexes(name)],
        schema.get_unique_constraints(name), schema.get_check_constraints(name),
    )


def validate(connection):
    if not inspect(connection).has_table(TABLE):
        raise MigrationError("External handoff table missing")
    reference = table(MetaData(), "_validate_external_handoffs")
    reference.create(connection)
    try:
        if _shape(connection, TABLE) != _shape(connection, reference.name):
            raise MigrationError("External handoff table shape differs")
        if connection.dialect.name == "postgresql" and connection.scalar(text(
            "SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass(:name) AND NOT convalidated"
        ), {"name": TABLE}):
            raise MigrationError("External handoff constraints are not validated")
    finally:
        reference.drop(connection)


def apply(connection):
    table(MetaData()).create(connection, checkfirst=True)
    validate(connection)
