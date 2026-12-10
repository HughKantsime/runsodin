"""Signed farm event subscriptions and their delivery history."""
from sqlalchemy import (
    Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, JSON,
    MetaData, String, Table, Text, UniqueConstraint, func, inspect, true,
)
from sqlalchemy.schema import CreateTable
from core.schema.migrator import MigrationError

MIGRATION_ID = "python:082-automation-hooks"
references = MetaData()
groups = Table("groups", references, Column("id", Integer, primary_key=True))
users = Table("users", references, Column("id", Integer, primary_key=True))


def tables(metadata):
    def stamp(name):
        return Column(name, DateTime(timezone=True), nullable=False, server_default=func.now())

    hooks = Table("automation_hooks", metadata,
        Column("id", Integer, primary_key=True),
        Column("org_id", Integer, ForeignKey(groups.c.id, ondelete="CASCADE"), index=True),
        Column("created_by", Integer, ForeignKey(users.c.id, ondelete="SET NULL")),
        Column("name", String(100), nullable=False), Column("target_url", Text, nullable=False),
        Column("secret", Text, nullable=False), Column("events", JSON, nullable=False),
        Column("is_enabled", Boolean, nullable=False, server_default=true()), Column("disabled_reason", Text),
        Column("consecutive_failures", Integer, nullable=False, server_default="0"),
        stamp("created_at"), stamp("updated_at"), Column("last_delivery_at", DateTime(timezone=True)),
        sqlite_autoincrement=True)
    deliveries = Table("automation_hook_deliveries", metadata,
        Column("id", Integer, primary_key=True),
        Column("hook_id", Integer, ForeignKey(hooks.c.id, ondelete="CASCADE"), nullable=False),
        Column("event_id", String(36), nullable=False), Column("event", String(64), nullable=False),
        Column("payload", Text, nullable=False), Column("status", String(10), nullable=False, server_default="pending"),
        Column("attempts", Integer, nullable=False, server_default="0"), stamp("next_attempt_at"),
        Column("last_status_code", Integer), Column("last_error", Text),
        stamp("created_at"), Column("delivered_at", DateTime(timezone=True)),
        UniqueConstraint("hook_id", "event_id"), CheckConstraint("status IN ('pending','delivered','failed')",
                                                               name="ck_automation_delivery_status"),
        Index("ix_automation_due", "status", "next_attempt_at"), Index("ix_automation_created", "created_at"),
        sqlite_autoincrement=True)
    return hooks, deliveries


def apply(connection):
    for table in tables(MetaData()):
        if not inspect(connection).has_table(table.name):
            connection.execute(CreateTable(table))
        for index in sorted(table.indexes, key=lambda index: index.name):
            index.create(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    schema = inspect(connection)
    for table in tables(MetaData()):
        columns = schema.get_columns(table.name) if schema.has_table(table.name) else []
        if ([(c["name"], c["type"].compile(dialect=connection.dialect), c["nullable"]) for c in columns]
                != [(c.name, c.type.compile(dialect=connection.dialect), c.nullable) for c in table.columns]
                or schema.get_pk_constraint(table.name)["constrained_columns"] != ["id"]):
            raise MigrationError("Automation hook columns differ")
        # PostgreSQL also reflects the backing index of each UNIQUE constraint.
        # The constraint itself is checked separately on both engines.
        indexes = {(i["name"], tuple(i["column_names"]), bool(i["unique"])) for i in schema.get_indexes(table.name)
                   if not i.get("duplicates_constraint")}
        if (indexes != {(i.name, tuple(i.columns.keys()), bool(i.unique)) for i in table.indexes}
                or {tuple(c["column_names"]) for c in schema.get_unique_constraints(table.name)}
                != {tuple(c.columns.keys()) for c in table.constraints if isinstance(c, UniqueConstraint)}
                or {c["name"] for c in schema.get_check_constraints(table.name)}
                != {c.name for c in table.constraints if isinstance(c, CheckConstraint)}):
            raise MigrationError("Automation hook constraints differ")
        if {(f["constrained_columns"][0], f["referred_table"], f["options"].get("ondelete"))
            for f in schema.get_foreign_keys(table.name)} != {
                (f.parent.name, f.column.table.name, f.ondelete) for f in table.foreign_keys}:
            raise MigrationError("Automation hook foreign keys differ")
