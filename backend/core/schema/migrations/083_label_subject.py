"""Distinguish printable pieces from inventory spools in saved label designs."""
from importlib import import_module

from sqlalchemy import inspect

from core.schema.migrator import MigrationError

MIGRATION_ID = "python:083-label-subject"


def apply(connection):
    if "subject" not in {c["name"] for c in inspect(connection).get_columns("label_designs")}:
        connection.exec_driver_sql(
            "ALTER TABLE label_designs ADD COLUMN subject VARCHAR(10) NOT NULL DEFAULT 'spool' "
            "CONSTRAINT ck_label_design_subject CHECK (subject IN ('spool','piece'))"
        )
    validate(connection)


def validate(connection):
    # 077 requires its exact original column set. Validate its contract here once
    # this migration owns the expanded table, including the two unique indexes.
    original = import_module("core.schema.migrations.077_label_designs")._table()
    schema = inspect(connection)
    columns = {c["name"]: c for c in schema.get_columns("label_designs")}
    if set(columns) != set(original.columns.keys()) | {"subject"}:
        raise MigrationError("Label design columns differ")
    for col in original.columns:
        found = columns[col.name]
        default = str(found["default"]).lower()
        if (found["type"].compile(dialect=connection.dialect) != col.type.compile(dialect=connection.dialect)
                or found["nullable"] != col.nullable or found.get("computed") or found.get("identity")
                or (col.name in ("created_at", "updated_at") and default not in ("now()", "current_timestamp"))
                or (col.name in ("org_id", "name", "spec") and found["default"] is not None)):
            raise MigrationError(f"Label design column {col.name} differs")
    sub = columns["subject"]
    if (str(sub["type"]) != "VARCHAR(10)" or sub["nullable"]
            or str(sub["default"]).split("::")[0].strip("()") != "'spool'"):
        raise MigrationError("Label design subject differs")
    if "ck_label_design_subject" not in {c["name"] for c in schema.get_check_constraints("label_designs")}:
        raise MigrationError("Label design subject constraint differs")
    if schema.get_pk_constraint("label_designs")["constrained_columns"] != ["id"]:
        raise MigrationError("Label design primary key differs")
    indexes = {i["name"]: i for i in schema.get_indexes("label_designs")}
    for idx in original.indexes:
        found = indexes.get(idx.name)
        if not found or not found["unique"] or found["column_names"] != list(idx.columns.keys()):
            raise MigrationError("Label design name index differs")
        where = str(found.get("dialect_options", {}).get(connection.dialect.name + "_where", "")).strip("()").lower()
        if where != ("org_id is null" if idx.name == "uq_label_design_shared_name" else ""):
            raise MigrationError("Label design name index condition differs")
