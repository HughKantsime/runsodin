"""Allow signed deliveries, ledger identities and durable retry scheduling."""
from importlib import import_module
from uuid import uuid4

from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from core.print_attempts import sqlalchemy_runner
from core.schema.migrator import MigrationError, validate_column_shape
from core.spoolman_settings import get_spoolman_url, spoolman_server_id

MIGRATION_ID = "python:090-spoolman-delivery"
TABLE = "filament_delivery_outbox"
QUANTITY = "grams_used <> 0 AND grams_used >= -1.7976931348623157e308 AND grams_used <= 1.7976931348623157e308"
LEGACY = import_module("core.schema.migrations.007_attempt_accounting")
STATE_CHECK = "state IN ('pending','in_flight','sent','failed','outcome_unknown','set_aside')"

SQLITE_TABLE = f"""CREATE TABLE filament_delivery_outbox (
    id VARCHAR(64) NOT NULL PRIMARY KEY, print_job_id INTEGER, spool_id INTEGER NOT NULL,
    spoolman_spool_id INTEGER NOT NULL, grams_used FLOAT NOT NULL, state VARCHAR(20) NOT NULL,
    attempt_started_at DATETIME, outcome_reason TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, usage_id INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at DATETIME,
    legacy BOOLEAN NOT NULL DEFAULT FALSE, legacy_hold BOOLEAN NOT NULL DEFAULT FALSE,
    upstream_used_before FLOAT, spool_birth_nonce TEXT, server_id TEXT,
    orphan_resend BOOLEAN NOT NULL DEFAULT FALSE,
    CONSTRAINT fk_filament_delivery_usage FOREIGN KEY(usage_id) REFERENCES spool_usage(id) ON DELETE SET NULL,
    CONSTRAINT ck_filament_delivery_signed CHECK (legacy OR ({QUANTITY})),
    CONSTRAINT ck_filament_delivery_state CHECK ({STATE_CHECK})
)"""
INDEXES = {
    "uq_filament_delivery_attempt_spool": "CREATE UNIQUE INDEX uq_filament_delivery_attempt_spool ON filament_delivery_outbox(print_job_id,spool_id) WHERE print_job_id IS NOT NULL",
    "uq_filament_delivery_usage": "CREATE UNIQUE INDEX uq_filament_delivery_usage ON filament_delivery_outbox(usage_id) WHERE usage_id IS NOT NULL",
    "ix_filament_delivery_local_queue": "CREATE INDEX ix_filament_delivery_local_queue ON filament_delivery_outbox(spool_id,created_at,id) WHERE state<>'sent'",
    "ix_filament_delivery_queue": "CREATE INDEX ix_filament_delivery_queue ON filament_delivery_outbox(spoolman_spool_id,created_at,id) WHERE state<>'sent'",
}


def apply(connection):
    if connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    if "usage_id" in {c["name"] for c in inspect(connection).get_columns(TABLE)}:
        validate(connection)
        return
    LEGACY._validate_outbox(connection)
    if {c["name"] for c in inspect(connection).get_columns(TABLE)} != set(LEGACY.outbox.c.keys()):
        raise MigrationError("Unexpected columns on the existing Spoolman delivery table")
    if connection.dialect.name == "sqlite" and connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE tbl_name='filament_delivery_outbox' "
        "AND type IN ('index','trigger') AND sql IS NOT NULL LIMIT 1"
    ).first():
        raise MigrationError("Unexpected index or trigger on the existing Spoolman delivery table")
    if connection.dialect.name == "sqlite":
        # The 039 insert guard can reference purchase evidence before 025 is adopted.
        # Keep SQLite from reparsing unrelated triggers during this rename.
        legacy_alter = connection.exec_driver_sql("PRAGMA legacy_alter_table").scalar_one()
        connection.exec_driver_sql("PRAGMA legacy_alter_table=ON")
        try:
            connection.exec_driver_sql("ALTER TABLE filament_delivery_outbox RENAME TO filament_delivery_legacy")
        finally:
            connection.exec_driver_sql(f"PRAGMA legacy_alter_table={int(legacy_alter)}")
        connection.exec_driver_sql(SQLITE_TABLE)
        names = ", ".join(LEGACY.outbox.columns.keys())
        connection.exec_driver_sql(f"INSERT INTO filament_delivery_outbox ({names}, legacy) SELECT {names}, TRUE FROM filament_delivery_legacy")
        connection.exec_driver_sql("DROP TABLE filament_delivery_legacy")
    else:
        connection.exec_driver_sql(f"""ALTER TABLE filament_delivery_outbox
            ALTER COLUMN print_job_id DROP NOT NULL, DROP CONSTRAINT ck_filament_delivery_nonnegative,
            DROP CONSTRAINT uq_filament_delivery_attempt_spool,
            ADD COLUMN legacy BOOLEAN NOT NULL DEFAULT TRUE,
            ADD COLUMN legacy_hold BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN upstream_used_before FLOAT, ADD COLUMN spool_birth_nonce TEXT, ADD COLUMN server_id TEXT,
            ADD COLUMN orphan_resend BOOLEAN NOT NULL DEFAULT FALSE,
            DROP CONSTRAINT ck_filament_delivery_state,
            ADD CONSTRAINT ck_filament_delivery_state CHECK ({STATE_CHECK}),
            ADD CONSTRAINT ck_filament_delivery_signed CHECK (legacy OR ({QUANTITY})),
            ADD COLUMN usage_id INTEGER,
            ADD CONSTRAINT fk_filament_delivery_usage FOREIGN KEY(usage_id) REFERENCES spool_usage(id) ON DELETE SET NULL,
            ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN next_attempt_at TIMESTAMP WITH TIME ZONE""")
        connection.exec_driver_sql("ALTER TABLE filament_delivery_outbox ALTER COLUMN legacy SET DEFAULT FALSE")
    # Only the initial upgrade may bind old rows. Re-adoption must preserve NULLs.
    server = spoolman_server_id(get_spoolman_url(run=sqlalchemy_runner(connection)))
    if server:
        connection.execute(text("UPDATE filament_delivery_outbox SET server_id=:server"), {"server": server})
    # A reused number is not proof of ownership. Ties (including SQLite's
    # second-resolution defaults) cannot distinguish two successive spools.
    if "created_at" in {c["name"] for c in inspect(connection).get_columns("spools")}:
        if connection.dialect.name == "sqlite":
            older = "julianday(s.created_at) < julianday(filament_delivery_outbox.created_at)"
        else:
            # Spool timestamps are naive UTC. The outbox already stores an instant.
            older = ("EXTRACT(EPOCH FROM s.created_at AT TIME ZONE 'UTC') < "
                     "EXTRACT(EPOCH FROM filament_delivery_outbox.created_at)")
        connection.exec_driver_sql(f"""UPDATE filament_delivery_outbox SET spool_birth_nonce=(
            SELECT s.economic_birth_nonce FROM spools s
            WHERE s.id=filament_delivery_outbox.spool_id AND {older})""")
    for ddl in INDEXES.values():
        connection.exec_driver_sql(ddl)


def _validate_checks(connection):
    # PostgreSQL rewrites floating point bounds and state lists. Exercise the
    # actual checks, rolling back even a successful probe on an adopted table.
    insert = text("""INSERT INTO filament_delivery_outbox
        (id, spool_id, spoolman_spool_id, grams_used, state, legacy)
        VALUES (:id, 1, 1, :grams, :state, :legacy)""")

    def probe(grams, state="pending", *, legacy=False, forbidden=None):
        savepoint = connection.begin_nested()
        try:
            connection.execute(insert, dict(id=uuid4().hex, grams=grams, state=state, legacy=legacy))
        except IntegrityError as error:
            name = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
            if not forbidden or (name != forbidden and forbidden not in str(error.orig)):
                raise MigrationError("Spoolman delivery checks differ") from error
        else:
            if forbidden:
                raise MigrationError("Spoolman delivery check missing: " + forbidden)
        finally:
            savepoint.rollback()

    for grams in (0, float("inf"), float("-inf")):
        probe(grams, forbidden="ck_filament_delivery_signed")
    probe(1, "invalid", forbidden="ck_filament_delivery_state")
    probe(0, legacy=True)
    for state in ("pending", "in_flight", "sent", "failed", "outcome_unknown", "set_aside"):
        probe(-1.5, state)


def validate(connection):
    inspector = inspect(connection)
    pg = connection.dialect.name == "postgresql"
    clock = "TIMESTAMP WITH TIME ZONE" if pg else "DATETIME"
    columns = {"id": "VARCHAR(64) NOT NULL", "print_job_id": "INTEGER", "spool_id": "INTEGER NOT NULL",
               "spoolman_spool_id": "INTEGER NOT NULL", "grams_used": "FLOAT NOT NULL", "state": "VARCHAR(20) NOT NULL",
               "attempt_started_at": clock, "outcome_reason": "TEXT", "created_at": clock + " DEFAULT CURRENT_TIMESTAMP",
               "updated_at": clock + " DEFAULT CURRENT_TIMESTAMP", "usage_id": "INTEGER",
               "attempts": "INTEGER NOT NULL DEFAULT 0", "next_attempt_at": clock,
               "legacy": "BOOLEAN NOT NULL DEFAULT FALSE", "legacy_hold": "BOOLEAN NOT NULL DEFAULT FALSE",
               "upstream_used_before": "FLOAT", "spool_birth_nonce": "TEXT", "server_id": "TEXT",
               "orphan_resend": "BOOLEAN NOT NULL DEFAULT FALSE"}
    for name, shape in columns.items():
        validate_column_shape(connection, TABLE, name, shape)
    if inspector.get_pk_constraint(TABLE)["constrained_columns"] != ["id"]:
        raise MigrationError("Spoolman delivery identity differs")
    keys = inspector.get_foreign_keys(TABLE)
    if len(keys) != 1 or (keys[0]["constrained_columns"], keys[0]["referred_table"], keys[0]["referred_columns"],
                          keys[0].get("options", {}).get("ondelete")) != (["usage_id"], "spool_usage", ["id"], "SET NULL"):
        raise MigrationError("Spoolman delivery usage reference differs")
    normal = LEGACY._normal_check
    _validate_checks(connection)
    indexes = {i["name"]: (i["column_names"], bool(i["unique"]),
                           normal(i.get("dialect_options", {}).get(connection.dialect.name + "_where", "")))
               for i in inspector.get_indexes(TABLE)}
    queue = "state<>'sent'"
    if (indexes.get("uq_filament_delivery_attempt_spool") != (["print_job_id", "spool_id"], True, "print_job_idisnotnull") or
            indexes.get("uq_filament_delivery_usage") != (["usage_id"], True, "usage_idisnotnull") or
            indexes.get("ix_filament_delivery_local_queue") != (["spool_id", "created_at", "id"], False, queue) or
            indexes.get("ix_filament_delivery_queue") != (["spoolman_spool_id", "created_at", "id"], False, queue)):
        raise MigrationError("Spoolman delivery indexes differ")


def validate_attempt_accounting(connection):
    """007 still owns its columns and usage index after the outbox upgrade."""
    for table, columns in LEGACY.COLUMNS.items():
        for name, shape in columns.items():
            validate_column_shape(connection, table, name, shape)
    LEGACY._validate_usage_index(connection)
    validate(connection)
