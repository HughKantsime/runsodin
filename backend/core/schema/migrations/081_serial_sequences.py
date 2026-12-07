"""Per-owner numbering rules and immutable serials for completed pieces."""
from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey,
                        Index, Integer, MetaData, String, Table, UniqueConstraint, func, inspect, text)
from sqlalchemy.schema import CreateTable
from core.schema.migrator import MigrationError

MIGRATION_ID = "python:081-serial-sequences"
references = MetaData()
groups = Table("groups", references, Column("id", Integer, primary_key=True))
jobs = Table("jobs", references, Column("id", Integer, primary_key=True))


def tables(metadata):
    def owner(ondelete):
        return Column("org_id", Integer, ForeignKey(groups.c.id, ondelete=ondelete))

    def stamp(name):
        return Column(name, DateTime(timezone=True), nullable=False, server_default=func.now())

    seq = Table("serial_sequences", metadata,
        Column("id", Integer, primary_key=True), owner("CASCADE"), Column("name", String(80), nullable=False),
        Column("scope_kind", String(7), nullable=False), Column("scope_id", Integer),
        Column("prefix", String(16), nullable=False), Column("date_part", String(8), nullable=False),
        Column("pad", Integer, nullable=False), Column("next_value", BigInteger, nullable=False),
        Column("reset", String(7), nullable=False), Column("period_key", String(8), nullable=False),
        Column("active", Boolean, nullable=False), stamp("created_at"), stamp("updated_at"),
        CheckConstraint("pad BETWEEN 1 AND 12 AND next_value >= 1", name="ck_serial_counter"),
        CheckConstraint("date_part IN ('','YYYY','YYYYMM','YYYYMMDD')", name="ck_serial_date"),
        CheckConstraint("reset='never' OR (reset='yearly' AND length(date_part)>=4) OR "
                        "(reset='monthly' AND length(date_part)>=6) OR (reset='daily' AND length(date_part)=8)",
                        name="ck_serial_reset"),
        CheckConstraint("(scope_kind='all' AND scope_id IS NULL) OR "
                        "(scope_kind IN ('product','model') AND scope_id IS NOT NULL AND scope_id > 0)", name="ck_serial_scope"))
    # NULLs are distinct in ordinary unique indexes on both supported engines.
    for shared in (False, True):
        for general in (False, True):
            columns = ([] if shared else [seq.c.org_id]) + [seq.c.scope_kind]
            if not general:
                columns.append(seq.c.scope_id)
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text -- partial-index predicate built from literals chosen by the two loop booleans; no values
            where = text("active AND org_id IS " + ("NULL" if shared else "NOT NULL") +
                         " AND scope_id IS " + ("NULL" if general else "NOT NULL"))
            Index(f"uq_serial_scope_{int(shared)}_{int(general)}", *columns, unique=True,
                  sqlite_where=where, postgresql_where=where)
    piece = Table("piece_serials", metadata,
        Column("id", Integer, primary_key=True), Column("serial", String(64), nullable=False), owner("CASCADE"),
        Column("sequence_id", Integer, ForeignKey(seq.c.id, ondelete="RESTRICT"), nullable=False),
        Column("job_id", Integer, ForeignKey(jobs.c.id, ondelete="RESTRICT"), nullable=False),
        Column("attempt", Integer, nullable=False), Column("piece_index", Integer, nullable=False),
        Column("order_item_id", Integer, index=True), Column("product_id", Integer), Column("model_id", Integer),
        stamp("created_at"), UniqueConstraint("org_id", "serial"), UniqueConstraint("job_id", "attempt", "piece_index"),
        Index("ix_piece_serial_lookup", "serial"),
        Index("uq_piece_serial_shared", "serial", unique=True,
              sqlite_where=text("org_id IS NULL"), postgresql_where=text("org_id IS NULL")))
    return seq, piece


def apply(connection):
    for table in tables(MetaData()):
        if not inspect(connection).has_table(table.name):
            connection.execute(CreateTable(table))
        # Table.indexes is a set: create in name order so every database gets the same page layout.
        for index in sorted(table.indexes, key=lambda index: index.name):
            index.create(connection, checkfirst=True)
    validate(connection)


def _condition(condition):
    return " ".join(str(condition).lower().replace("(", "").replace(")", "").split())


def validate(connection):
    schema = inspect(connection)
    for table in tables(MetaData()):
        columns = schema.get_columns(table.name) if schema.has_table(table.name) else []
        # Migration 084 adds the packed_* columns and validates them there.
        columns = [c for c in columns if not c["name"].startswith("packed_")]
        if ([(c["name"], c["type"].compile(dialect=connection.dialect), c["nullable"]) for c in columns]
                != [(c.name, c.type.compile(dialect=connection.dialect), c.nullable) for c in table.columns]
                or schema.get_pk_constraint(table.name)["constrained_columns"] != ["id"]):
            raise MigrationError("Serial number columns differ")
        checks = {c["name"] for c in schema.get_check_constraints(table.name)}
        if checks != {c.name for c in table.constraints if isinstance(c, CheckConstraint)}:
            raise MigrationError("Serial number check constraints differ")
        indexes = {i["name"]: i for i in schema.get_indexes(table.name)}
        for idx in table.indexes:
            found = indexes.get(idx.name, {})
            key = connection.dialect.name + "_where"
            if (not found or bool(found.get("unique")) != bool(idx.unique) or found.get("column_names") != list(idx.columns.keys())
                or _condition(found.get("dialect_options", {}).get(key)) != _condition(idx.kwargs.get(key))):
                raise MigrationError("Serial number uniqueness index differs")
        unique = {tuple(c["column_names"]) for c in schema.get_unique_constraints(table.name)}
        if unique != {tuple(c.columns.keys()) for c in table.constraints if isinstance(c, UniqueConstraint)}:
            raise MigrationError("Serial number uniqueness constraint differs")
        actual = {(tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"]),
                   f.get("options", {}).get("ondelete")) for f in schema.get_foreign_keys(table.name)
                  if not f["constrained_columns"][0].startswith("packed_")}
        expected = {((f.parent.name,), f.column.table.name, (f.column.name,), f.ondelete) for f in table.foreign_keys}
        if actual != expected:
            raise MigrationError("Serial number foreign key differs")
