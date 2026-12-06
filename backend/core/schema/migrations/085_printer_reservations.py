"""Time-limited reservations for a printer, stored as UTC timestamps."""
from sqlalchemy import (CheckConstraint, Column, DateTime, ForeignKey, Index, Integer,
                        MetaData, String, Table, inspect, text)
from core.schema.migrator import MigrationError

MIGRATION_ID = "python:085-printer-reservations"
TABLE = "printer_reservations"
references = MetaData()
printers, groups, users = [Table(name, references, Column("id", Integer, primary_key=True))
                           for name in ("printers", "groups", "users")]


def table(metadata):
    return Table(TABLE, metadata,
        Column("id", Integer, primary_key=True),
        Column("printer_id", Integer, ForeignKey(printers.c.id, ondelete="CASCADE"), nullable=False),
        Column("org_id", Integer, ForeignKey(groups.c.id, ondelete="CASCADE")),
        Column("reserved_for_user_id", Integer, ForeignKey(users.c.id, ondelete="CASCADE")),
        Column("starts_at", DateTime, nullable=False), Column("ends_at", DateTime, nullable=False),
        Column("note", String(120), nullable=False),
        Column("created_by", Integer, ForeignKey(users.c.id, ondelete="CASCADE"), nullable=False),
        Column("created_at", DateTime, nullable=False), Column("cancelled_at", DateTime),
        CheckConstraint("ends_at > starts_at", name="ck_reservation_order"),
        CheckConstraint("length(note) <= 120", name="ck_reservation_note"),
        CheckConstraint("julianday(ends_at) - julianday(starts_at) <= 14",
                        name="ck_reservation_length").ddl_if(dialect="sqlite"),
        CheckConstraint("ends_at - starts_at <= interval '14 days'",
                        name="ck_reservation_length").ddl_if(dialect="postgresql"),
        Index("ix_printer_reservation_window", "printer_id", "starts_at", "ends_at"),
        sqlite_autoincrement=True)


def apply(connection):
    target = table(MetaData())
    target.create(connection, checkfirst=True)
    validate(connection)


def validate(connection):
    target = table(MetaData())
    schema = inspect(connection)
    dialect = connection.dialect
    cols = schema.get_columns(TABLE) if schema.has_table(TABLE) else []
    if ([(c["name"], c["type"].compile(dialect=dialect), c["nullable"]) for c in cols]
            != [(c.name, c.type.compile(dialect=dialect), c.nullable) for c in target.columns]
            or schema.get_pk_constraint(TABLE)["constrained_columns"] != ["id"]
            or any(c["default"] is not None for c in cols if c["name"] != "id")):
        raise MigrationError("Printer reservation columns differ")
    expected_default = None
    if dialect.name == "postgresql":
        sequence = connection.scalar(text("SELECT pg_get_serial_sequence('printer_reservations', 'id')"))
        if sequence is None:
            raise MigrationError("Printer reservation ID sequence is missing")
        expected_default = connection.scalar(text("SELECT format('nextval(%L::regclass)', CAST(CAST(:seq AS regclass) AS text))"),
                                             {"seq": sequence})
    if cols[0]["default"] != expected_default or any(c.get("computed") or c.get("identity") for c in cols):
        raise MigrationError("Printer reservation defaults differ")
    if {(tuple(f["constrained_columns"]), f["referred_table"], tuple(f["referred_columns"]),
         f["options"].get("ondelete")) for f in schema.get_foreign_keys(TABLE)} != {
            ((f.parent.name,), f.column.table.name, ("id",), "CASCADE") for f in target.foreign_keys}:
        raise MigrationError("Printer reservation foreign keys differ")
    if ({(i["name"], tuple(i["column_names"]), bool(i["unique"])) for i in schema.get_indexes(TABLE)}
            != {("ix_printer_reservation_window", ("printer_id", "starts_at", "ends_at"), False)}
            or any(i.get("dialect_options", {}).get(dialect.name + "_where") is not None
                   for i in schema.get_indexes(TABLE))
            or schema.get_unique_constraints(TABLE)):
        raise MigrationError("Printer reservation indexes differ")
    def normalized(expr):
        return "".join(expr.lower().split()).translate(str.maketrans("", "", "()"))
    checks = {c["name"]: normalized(c["sqltext"]) for c in schema.get_check_constraints(TABLE)}
    length = ("julianday(ends_at)-julianday(starts_at)<=14" if dialect.name == "sqlite"
              else "ends_at-starts_at<='14 days'::interval")
    if checks != {"ck_reservation_order": normalized("ends_at > starts_at"),
                  "ck_reservation_note": normalized("length(note) <= 120" if dialect.name == "sqlite" else "length(note::text) <= 120"),
                  "ck_reservation_length": normalized(length)}:
        raise MigrationError("Printer reservation limits differ")
