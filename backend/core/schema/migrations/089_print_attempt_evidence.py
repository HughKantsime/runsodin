"""Append-only observations about a physical print, independent of its scheduled job."""
from sqlalchemy import CheckConstraint, Column, DateTime, Index, Integer, JSON, MetaData, String, Table, inspect, text

from core.schema.migrator import MigrationError, validate_column_shape

MIGRATION_ID = "python:089-print-attempt-evidence"
TABLE = "print_attempt_evidence"
history = Table(TABLE, MetaData(),
    Column("id", Integer, primary_key=True),
    Column("print_job_id", Integer, nullable=False),
    Column("print_birth_nonce", String(32), nullable=False),
    Column("kind", String(12), nullable=False),
    Column("slot", Integer),
    Column("payload", JSON, nullable=False),
    Column("recorded_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
    CheckConstraint("(kind='tray' AND slot IS NOT NULL AND slot BETWEEN 0 AND 15) OR "
                    "(kind IN ('incomplete','link') AND slot IS NULL)", name="ck_attempt_evidence_slot"))
identity = (history.c.print_job_id, history.c.print_birth_nonce, history.c.kind)
Index("uq_attempt_evidence_slot", *identity, history.c.slot, unique=True)
# NULL slots are distinct under regular uniqueness on both supported databases.
Index("uq_attempt_evidence_marker", *identity, unique=True,
      sqlite_where=text("slot IS NULL"), postgresql_where=text("slot IS NULL"))


def sqlite_triggers():
    triggers = {
        f"{TABLE}_no_{op.lower()}": f"CREATE TRIGGER {TABLE}_no_{op.lower()} BEFORE {op} ON {TABLE} "
        "BEGIN SELECT RAISE(ABORT, 'immutable print attempt evidence'); END" for op in ("UPDATE", "DELETE")
    }
    # SQLite REPLACE can delete a row without firing its delete trigger. Keep the
    # first observation even if a caller requests that conflict algorithm.
    name = TABLE + "_no_replace"
    triggers[name] = (f"CREATE TRIGGER {name} BEFORE INSERT ON {TABLE} WHEN EXISTS "
                      f"(SELECT 1 FROM {TABLE} WHERE id=NEW.id OR "
                      "(print_job_id=NEW.print_job_id AND print_birth_nonce=NEW.print_birth_nonce "
                      "AND kind=NEW.kind AND slot IS NEW.slot)) BEGIN SELECT RAISE(IGNORE); END")
    return triggers


def pg_triggers():
    # The immutable evidence trigger function is installed and validated by migration 061.
    return {(TABLE, name): f"CREATE TRIGGER {name} BEFORE {action} ON public.{TABLE} "
            f"FOR EACH {scope} EXECUTE FUNCTION odin_print_filament_evidence_immutable()"
            for name, action, scope in ((TABLE + "_immutable", "DELETE OR UPDATE", "ROW"),
                                        (TABLE + "_no_truncate", "TRUNCATE", "STATEMENT"))}


def apply(connection):
    if "legacy_tray_id_cutoff" not in {c["name"] for c in inspect(connection).get_columns("print_jobs")}:
        # Creation and ledger timestamps can tie. Keep the cutoff on the rows
        # present now so a later insert reusing even the same ID gets NULL.
        connection.exec_driver_sql("ALTER TABLE print_jobs ADD COLUMN legacy_tray_id_cutoff BIGINT")
        connection.exec_driver_sql("UPDATE print_jobs SET legacy_tray_id_cutoff = (SELECT MAX(id) FROM print_jobs)")
    if not inspect(connection).has_table(TABLE):
        history.create(connection)
        definitions = sqlite_triggers() if connection.dialect.name == "sqlite" else pg_triggers()
        for ddl in definitions.values():
            connection.exec_driver_sql(ddl.replace("EXECUTE FUNCTION odin_", "EXECUTE FUNCTION public.odin_"))
    validate(connection)


def validate(connection):
    validate_column_shape(connection, "print_jobs", "legacy_tray_id_cutoff", "BIGINT")
    schema = inspect(connection)
    dialect = connection.dialect
    columns = schema.get_columns(TABLE) if schema.has_table(TABLE) else []
    if ([(c["name"], c["type"].compile(dialect=dialect), c["nullable"]) for c in columns]
            != [(c.name, c.type.compile(dialect=dialect), c.nullable) for c in history.c]
            or str(columns[-1]["default"]).lower() != "current_timestamp"
            or schema.get_pk_constraint(TABLE)["constrained_columns"] != ["id"]
            or schema.get_foreign_keys(TABLE) or schema.get_unique_constraints(TABLE)
            or [c["name"] for c in schema.get_check_constraints(TABLE)] != ["ck_attempt_evidence_slot"]):
        raise MigrationError("Print attempt evidence table differs")
    if any(c["default"] is not None for c in columns[1:-1]):
        raise MigrationError("Print attempt evidence defaults differ")
    # Compare the native check as reflected by the same dialect (PostgreSQL
    # rewrites IN and BETWEEN). Only the temporary reference carries no indexes.
    reference = history.to_metadata(MetaData(), name="_check_print_attempt_evidence")
    reference.indexes.clear()
    reference._prefixes = ["TEMPORARY"]
    reference.create(connection)
    try:
        temp_schema = "temp" if dialect.name == "sqlite" else connection.scalar(text(
            "SELECT nspname FROM pg_namespace WHERE oid=pg_my_temp_schema()"))
        if schema.get_check_constraints(TABLE) != schema.get_check_constraints(reference.name, schema=temp_schema):
            raise MigrationError("Print attempt evidence slot constraint differs")
    finally:
        reference.drop(connection)
    indexes = schema.get_indexes(TABLE)
    actual = {i["name"]: (i["column_names"], bool(i["unique"]),
                          str(i.get("dialect_options", {}).get(dialect.name + "_where", "")).strip("()").lower())
              for i in indexes}
    keys = [c.name for c in identity]
    if actual != {"uq_attempt_evidence_slot": (keys + ["slot"], True, ""),
                  "uq_attempt_evidence_marker": (keys, True, "slot is null")}:
        raise MigrationError("Print attempt evidence uniqueness differs")
    if dialect.name == "sqlite":
        triggers = dict(connection.execute(text("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=:t"),
                                           {"t": TABLE}).all())
        expected = sqlite_triggers()
    else:
        guards = connection.exec_driver_sql(
            "SELECT tgname,pg_get_triggerdef(oid),tgenabled='O' AND "
            "tgfoid='public.odin_print_filament_evidence_immutable()'::regprocedure FROM pg_trigger "
            "WHERE tgrelid='public.print_attempt_evidence'::regclass AND NOT tgisinternal")
        triggers = {(TABLE, name): ddl.replace("EXECUTE FUNCTION public.", "EXECUTE FUNCTION ") if valid else None
                    for name, ddl, valid in guards}
        expected = pg_triggers()
    if triggers != expected:
        raise MigrationError("Print attempt evidence immutability differs")
