"""Transactional, checksummed migration runner for SQLite and PostgreSQL."""

from __future__ import annotations
from core.schema.audit_integrity_version import MODULE as AUDIT_MIGRATION_MODULE, MIGRATION_ID as AUDIT_MIGRATION_ID

import hashlib
import importlib
import inspect as python_inspect
import re
from contextvars import ContextVar
from pathlib import Path
from typing import Iterable

from sqlalchemy import Column, DateTime, MetaData, String, Table, inspect, text
from sqlalchemy.sql.sqltypes import DateTime as SQLAlchemyDateTime
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.sql import func


class MigrationError(RuntimeError):
    """Raised when migration history or execution is unsafe."""


_ACTIVE_PYTHON_MIGRATION: ContextVar[str | None] = ContextVar(
    "odin_active_python_migration", default=None
)
# Exact SQLite declarations from v1.9.12's historical container entrypoint.
# These are adoption alternatives, never definitions used to create columns.
_LEGACY_ENTRYPOINT_SHAPES = {
    ("printers", "shared", "BOOLEAN"): "BOOLEAN DEFAULT 0",
    ("printers", "tags", "JSON"): "TEXT DEFAULT '[]'",
    ("printers", "timelapse_enabled", "BOOLEAN"): "INTEGER DEFAULT 0",
    ("printers", "bed_x_mm", "FLOAT"): "REAL",
    ("printers", "bed_y_mm", "FLOAT"): "REAL",
    ("printers", "machine_type", "VARCHAR(20)"): "TEXT",
    ("spools", "pa_profile", "VARCHAR(50)"): "TEXT",
    ("spools", "low_stock_threshold_g", "INTEGER"): "INTEGER DEFAULT 50",
    ("jobs", "required_tags", "JSON"): "TEXT DEFAULT '[]'",
    ("jobs", "target_type", "VARCHAR(20)"): "TEXT DEFAULT 'specific'",
    ("jobs", "target_filter", "VARCHAR(100)"): "TEXT",
    ("vision_settings", "build_plate_empty_enabled", "INTEGER"): "INTEGER DEFAULT 0",
    ("vision_settings", "build_plate_empty_threshold", "FLOAT"): "REAL DEFAULT 0.70",
}


MIGRATION_TABLE = Table(
    "odin_schema_migrations",
    MetaData(),
    Column("migration_id", String(255), primary_key=True),
    Column("checksum", String(64), nullable=False),
    Column("dialect", String(32), nullable=False),
    Column("applied_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

_ALTER_ADD_RE = re.compile(
    r"^ALTER\s+TABLE\s+([A-Za-z_][A-Za-z0-9_]*)\s+ADD\s+COLUMN\s+"
    r"([A-Za-z_][A-Za-z0-9_]*)\s+(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_CREATE_INDEX_RE = re.compile(
    r"^CREATE\s+(UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"([A-Za-z_][A-Za-z0-9_]*)\s+ON\s+([A-Za-z_][A-Za-z0-9_]*)\s*"
    r"\(([^)]+)\)",
    re.IGNORECASE | re.DOTALL,
)
_ALLOWED_PYTHON_MIGRATIONS = frozenset(
    {
        "core.schema.migrations.001_legacy_columns",
        "core.schema.migrations.002_education_tenant_integrity",
        "core.schema.migrations.003_education_monitor_claims",
        "core.schema.migrations.004_quiet_hours_scoped_claims",
        "core.schema.migrations.005_order_production_snapshots",
        "core.schema.migrations.006_print_job_measurements",
        "core.schema.migrations.007_attempt_accounting",
        "core.schema.migrations.008_profile_revisions",
        "core.schema.migrations.009_cost_foundation",
        "core.schema.migrations.010_h2d_nozzle_observations",
        "core.schema.migrations.011_dispatch_claims",
        "core.schema.migrations.012_dispatch_receipts",
        "core.schema.migrations.013_observation_received_time",
        "core.schema.migrations.014_dispatch_senders",
        "core.schema.migrations.015_timelapse_retirements",
        "core.schema.migrations.016_timelapse_ownership",
        "core.schema.migrations.017_timelapse_recovery",
        "core.schema.migrations.018_timelapse_unlinks",
        "core.schema.migrations.019_timelapse_publications",
        "core.schema.migrations.020_ams_evidence",
        "core.schema.migrations.021_economic_identity",
        "core.schema.migrations.022_economic_source_lifetimes",
        "core.schema.migrations.023_timelapse_retirement_membership",
        "core.schema.migrations.024_audit_actor",
        "core.schema.migrations.025_spool_purchase_evidence",
        "core.schema.migrations.026_global_order_origins",
        "core.schema.migrations.027_power_target_operations",
        # Post-027: keep in step with bootstrap.POST027_MIGRATIONS.
        "core.schema.migrations.032_quiet_hours_deferred_deliveries",
        "core.schema.migrations.033_timelapse_capture_tenancy",
        "core.schema.migrations.034_alert_outbox",
        "core.schema.migrations.035_production_acceptance",
        "core.schema.migrations.037_education_memberships",
        "core.schema.migrations.038_dispatch_recovery",
        "core.schema.migrations.039_measured_filament",
        "core.schema.migrations.040_job_foundation",
        "core.schema.migrations.041_inventory_color",
        "core.schema.migrations.042_dispatch_capability",
        "core.schema.migrations.043_recipe_configuration",
        "core.schema.migrations.044_spool_tray_uuid",
        "core.schema.migrations.045_pause_cancel_alerts",
        "core.schema.migrations.046_tray_identity",
        "core.schema.migrations.047_audit_integrity",
        "core.schema.migrations.048_training_signoff",
        "core.schema.migrations.049_education_classes",
        "core.schema.migrations.050_education_program_reports",
        "core.schema.migrations.051_roster_sync",
        "core.schema.migrations.052_traceability",
        "core.schema.migrations.053_term_retention",
        "core.schema.migrations.054_controlled_parts",
        "core.schema.migrations.055_controlled_history",
        "core.schema.migrations.056_dispatch_recovery_global",
        "core.schema.migrations.057_slot_feed_policy",
        "core.schema.migrations.058_filament_catalogue",
        "core.schema.migrations.059_six_materials",
        "core.schema.migrations.060_print_files_stored_path_index",
        "core.schema.migrations.061_print_filament_evidence",
        "core.schema.migrations.062_ams_humidity_percent",
        "core.schema.migrations.063_mfa_recovery_codes",
        "core.schema.migrations.064_mfa_code_attempts",
        "core.schema.migrations.065_mfa_last_totp_step",
        "core.schema.migrations.066_maintenance_task_targets",
        "core.schema.migrations.067_printer_offline_alert",
        "core.schema.migrations.068_maintenance_intervals",
        "core.schema.migrations.069_alert_send_claims",
        "core.schema.migrations.070_printer_delete_history",
        "core.schema.migrations.071_spool_weight_readings",
        "core.schema.migrations.072_filament_record",
        "core.schema.migrations.073_spoolman_filament_id",
        "core.schema.migrations.074_open_catalogue",
        "core.schema.migrations.075_custom_fields",
        "core.schema.migrations.076_spool_tags",
        "core.schema.migrations.077_label_designs",
        "core.schema.migrations.078_job_not_before_printer_bed_clear",
        "core.schema.migrations.079_slicer_arrival",
        "core.schema.migrations.080_first_layer_done_alert",
        "core.schema.migrations.081_serial_sequences",
        "core.schema.migrations.082_automation_hooks",
        "core.schema.migrations.083_label_subject",
        "core.schema.migrations.084_serial_packing",
        "core.schema.migrations.085_printer_reservations",
        "core.schema.migrations.086_plate_clear_gate",
        "core.schema.migrations.087_alert_external_handoffs",
        "core.schema.migrations.088_printer_api_type_backfill",
        "core.schema.migrations.089_print_attempt_evidence",
        "core.schema.migrations.090_spoolman_delivery",
        "core.schema.migrations.091_timelapse_frame_retirement",
        "core.schema.migrations.092_timelapse_publication_recovery",
        "core.schema.migrations.093_print_started_alert",
        "core.schema.migrations.094_plug_energy_open",
        "core.schema.migrations.095_ams_reported_units",
        "core.schema.migrations.096_power_unsent",
        "core.schema.migrations.097_store_orders",
        "core.schema.migrations.098_power_attested",
        "core.schema.migrations.099_timelapse_archive",
        "core.schema.migrations.100_library_folders",
        "core.schema.migrations.101_ams_drying",
        "core.schema.migrations.102_timelapse_original",
        "core.schema.migrations.103_printer_firmware",
        "core.schema.migrations.104_timelapse_removal",
        "core.schema.migrations.105_pctg",
        "core.schema.migrations.106_printer_availability",
        "core.schema.migrations.107_plug_energy_source",
        "core.schema.migrations.108_system_alert_type",
        "core.schema.migrations.109_printer_pause_log",
        "core.schema.migrations.110_slot_reports",
        "core.schema.migrations.111_traceability_fields",
        "core.schema.migrations.112_filament_corrections",
        "core.schema.migrations.113_plate_plans",
        "core.schema.migrations.114_ams_evidence_v2",
        "core.schema.migrations.115_drop_folders",
        "core.schema.migrations.116_job_name_match",
        "core.schema.migrations.117_restricted_print_names",
        "core.schema.migrations.118_power_circuits",
        "core.schema.migrations.119_printer_connection_issue",
        "core.schema.migrations.120_plug_wake_failed",
        "core.schema.migrations.121_file_print_record",
        "core.schema.migrations.122_library_list_indexes",
        "core.schema.migrations.123_archive_deleted",
        "core.schema.migrations.036_ctec_pilot",
    }
)


def strip_sql_comments(sql: str) -> str:
    """Strip SQL `--` comments; repository migrations contain no quoted `--`."""
    output: list[str] = []
    for line in sql.splitlines():
        marker = line.find("--")
        output.append(line[:marker] if marker >= 0 else line)
    return "\n".join(output)


def split_sql_statements(sql: str) -> list[str]:
    """Split the repository's simple migration SQL after comments are removed."""
    return [
        statement.strip()
        for statement in strip_sql_comments(sql).split(";")
        if statement.strip()
    ]


def translate_statement(statement: str, dialect: str) -> str:
    if dialect != "postgresql":
        return statement
    translated = re.sub(
        r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b",
        "BIGSERIAL PRIMARY KEY",
        statement,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"DEFAULT\s*\(\s*datetime\s*\(\s*'now'\s*\)\s*\)",
        "DEFAULT CURRENT_TIMESTAMP",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"\bDATETIME\b",
        "TIMESTAMP WITH TIME ZONE",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"\bBOOLEAN\s+DEFAULT\s+0\b",
        "BOOLEAN DEFAULT FALSE",
        translated,
        flags=re.IGNORECASE,
    )
    translated = re.sub(
        r"\bBOOLEAN\s+DEFAULT\s+1\b",
        "BOOLEAN DEFAULT TRUE",
        translated,
        flags=re.IGNORECASE,
    )
    return translated


def _checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def acquire_schema_writer_lock(connection: Connection) -> None:
    """Bound the existing PostgreSQL writer fence in the caller transaction."""
    if connection.dialect.name != "postgresql":
        return
    if connection.connection.driver_connection.autocommit:
        raise MigrationError("Schema writer transaction required")
    bound = int(connection.execute(text("SELECT setting FROM pg_settings WHERE name='lock_timeout'")).scalar_one())
    if bound == 0 or bound > 2000:
        connection.execute(text("SELECT set_config('lock_timeout','2000',true)"))
    connection.execute(text("SELECT pg_advisory_xact_lock(71403114720480978)"))


def ensure_ledger(connection: Connection) -> None:
    MIGRATION_TABLE.create(bind=connection, checkfirst=True)


def _recorded(connection: Connection, migration_id: str) -> tuple[str, str] | None:
    row = connection.execute(
        text(
            "SELECT checksum, dialect FROM odin_schema_migrations "
            "WHERE migration_id = :migration_id"
        ),
        {"migration_id": migration_id},
    ).fetchone()
    return (str(row[0]), str(row[1])) if row else None


def _column_exists(connection: Connection, table_name: str, column_name: str) -> bool:
    inspector = inspect(connection)
    if table_name not in inspector.get_table_names():
        return False
    return column_name in {
        column["name"] for column in inspector.get_columns(table_name)
    }


def _normalized_type(value: object) -> str:
    if isinstance(value, SQLAlchemyDateTime):
        return "TIMESTAMP WITH TIME ZONE" if value.timezone else "DATETIME"
    normalized = re.sub(r"\s+", " ", str(value).upper().strip())
    return normalized.replace("CHARACTER VARYING", "VARCHAR").replace(
        "DOUBLE PRECISION", "FLOAT"
    )


def _expected_type(definition: str) -> str:
    match = re.match(
        r"(TIMESTAMP(?:\s+WITH(?:OUT)?\s+TIME\s+ZONE)?|DATETIME|"
        r"VARCHAR(?:\s*\(\s*\d+\s*\))?|BOOLEAN|INTEGER|BIGINT|FLOAT|REAL|TEXT|JSON)"
        r"(?![A-Za-z0-9_])",
        definition.strip(),
        re.IGNORECASE,
    )
    if not match:
        raise MigrationError(f"Unsupported migration column definition: {definition}")
    return re.sub(r"\s*\(\s*", "(", re.sub(r"\s*\)\s*", ")", _normalized_type(match.group(1))))


def _normalized_default(value: object | None) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    while normalized.startswith("(") and normalized.endswith(")"):
        normalized = normalized[1:-1].strip()
    normalized = re.sub(r"::[A-Za-z_][A-Za-z0-9_ ]*(?:\[\])?$", "", normalized)
    if len(normalized) >= 2 and normalized[0] == normalized[-1] == "'":
        normalized = normalized[1:-1].replace("''", "'")
    normalized = normalized.lower()
    if normalized in {"0", "false"}:
        return "false"
    if normalized in {"1", "true"}:
        return "true"
    return normalized


def _reflected_default(
    connection: Connection,
    table_name: str,
    column_name: str,
    fallback: object | None,
) -> object | None:
    if connection.dialect.name != "sqlite":
        return fallback
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        raise MigrationError(f"Unsafe migration table identifier: {table_name}")
    for row in connection.exec_driver_sql(f'PRAGMA table_info("{table_name}")'):
        if row[1] == column_name:
            return row[4]
    return fallback


def validate_column_shape(
    connection: Connection,
    table_name: str,
    column_name: str,
    definition: str,
) -> None:
    """Validate canonical shape or a source-proven, migration-scoped predecessor."""
    try:
        _validate_column_shape_exact(connection, table_name, column_name, definition)
    except MigrationError:
        # Existing 1.9.x SQLite installations can already contain integer seconds.
        # Adopt only that exact measurement declaration; never create it or relax
        # default/nullability validation or PostgreSQL contracts.
        if (
            connection.dialect.name == "sqlite"
            and _ACTIVE_PYTHON_MIGRATION.get() == "python:006-print-job-measurements"
            and (table_name, column_name, definition)
            == ("print_jobs", "print_duration_seconds", "REAL")
        ):
            _validate_column_shape_exact(connection, table_name, column_name, "INTEGER")
            return
        legacy = _LEGACY_ENTRYPOINT_SHAPES.get((table_name, column_name, definition))
        if (
            connection.dialect.name != "sqlite"
            or _ACTIVE_PYTHON_MIGRATION.get() != "python:001-legacy-columns"
            or legacy is None
        ):
            raise
        _validate_column_shape_exact(connection, table_name, column_name, legacy)


def _validate_column_shape_exact(
    connection: Connection,
    table_name: str,
    column_name: str,
    definition: str,
) -> None:
    """Fail closed when an adopted column differs from its migration contract."""
    columns = {
        column["name"]: column
        for column in inspect(connection).get_columns(table_name)
    }
    column = columns.get(column_name)
    if column is None:
        raise MigrationError(f"Migration column is missing: {table_name}.{column_name}")
    if _normalized_type(column["type"]) != _expected_type(definition):
        raise MigrationError(
            f"Migration column shape mismatch: {table_name}.{column_name}"
        )

    expected_nullable = "NOT NULL" not in definition.upper()
    if bool(column.get("nullable", True)) != expected_nullable:
        raise MigrationError(
            f"Migration column shape mismatch: {table_name}.{column_name}"
        )

    default_match = re.search(
        r"\bDEFAULT\s+('(?:''|[^'])*'|[^\s,]+)", definition, re.IGNORECASE
    )
    expected_default = _normalized_default(default_match.group(1)) if default_match else None
    actual_default = _reflected_default(
        connection, table_name, column_name, column.get("default")
    )
    if _normalized_default(actual_default) != expected_default:
        raise MigrationError(
            f"Migration column shape mismatch: {table_name}.{column_name}"
        )

    reference = re.search(
        r"\bREFERENCES\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*"
        r"([A-Za-z_][A-Za-z0-9_]*)\s*\)",
        definition,
        re.IGNORECASE,
    )
    if reference:
        expected_target = f"{reference.group(1)}.{reference.group(2)}"
        targets = {
            f"{foreign_key['referred_table']}.{remote}"
            for foreign_key in inspect(connection).get_foreign_keys(table_name)
            if column_name in foreign_key.get("constrained_columns", [])
            for remote in foreign_key.get("referred_columns", [])
        }
        if targets != {expected_target}:
            raise MigrationError(
                f"Migration column shape mismatch: {table_name}.{column_name}"
            )


def _validate_index_shape(
    connection: Connection,
    table_name: str,
    index_name: str,
    columns: list[str],
    unique: bool,
) -> bool:
    matches = [
        item
        for item in inspect(connection).get_indexes(table_name)
        if item.get("name") == index_name
    ]
    if not matches:
        return False
    item = matches[0]
    if list(item.get("column_names") or []) != columns or bool(item.get("unique")) != unique:
        raise MigrationError(f"Migration index shape mismatch: {index_name}")
    return True


def apply_migration_file(
    connection: Connection,
    path: Path,
    *,
    migration_id: str,
) -> bool:
    """Apply and record one migration inside the caller's transaction."""
    ensure_ledger(connection)
    dialect = connection.dialect.name
    checksum = _checksum(path)
    prior = _recorded(connection, migration_id)
    if prior:
        if prior != (checksum, dialect):
            raise MigrationError(f"Migration history mismatch: {migration_id}")
        return False

    for original in split_sql_statements(path.read_text(encoding="utf-8")):
        statement = translate_statement(original, dialect)
        alter = _ALTER_ADD_RE.match(statement)
        if alter:
            table_name, column_name, definition = alter.groups()
            if _column_exists(connection, table_name, column_name):
                # v1.9.12's initial idempotency schema required explicit ISO
                # timestamps without a default. Migration 006 supplies a
                # default only when adding the column to an older schema.
                # Adopt that exact historical shape without changing data or
                # weakening validation for other columns/migrations.
                if (
                    connection.dialect.name == "sqlite"
                    and migration_id == "core/migrations/006_idempotency_keys_upgrade.sql"
                    and table_name == "idempotency_keys"
                    and column_name == "updated_at"
                    and definition.strip() == "TEXT NOT NULL DEFAULT ''"
                    and _reflected_default(connection, table_name, column_name, None) is None
                ):
                    definition = "TEXT NOT NULL"
                validate_column_shape(connection, table_name, column_name, definition)
                continue
        create_index = _CREATE_INDEX_RE.match(statement)
        if create_index:
            unique_marker, index_name, table_name, column_list = create_index.groups()
            indexed_columns = [
                item.strip().split()[0].strip('"')
                for item in column_list.split(",")
            ]
            if not set(indexed_columns).issubset(
                {
                    column["name"]
                    for column in inspect(connection).get_columns(table_name)
                }
            ):
                # A later migration may add these columns and owns creation of
                # the corresponding index. This is required when adopting an
                # unledgered intermediate schema.
                continue
            if _validate_index_shape(
                connection,
                table_name,
                index_name,
                indexed_columns,
                bool(unique_marker),
            ):
                continue
        connection.execute(text(statement))
        if alter:
            validate_column_shape(connection, table_name, column_name, definition)
        elif create_index and not _validate_index_shape(
            connection,
            table_name,
            index_name,
            indexed_columns,
            bool(unique_marker),
        ):
            raise MigrationError(f"Migration index is missing: {index_name}")

    connection.execute(
        MIGRATION_TABLE.insert().values(
            migration_id=migration_id,
            checksum=checksum,
            dialect=dialect,
        )
    )
    return True


def apply_publication_migration_group(connection: Connection) -> list[str]:
    """Reuse 019 only inside the uninterrupted 019..023 bootstrap sequence."""
    group_transaction = connection.get_transaction()
    applied = []
    publication_transaction = None
    for name, migration_id in (
        ('core.schema.migrations.019_timelapse_publications', 'python:019-timelapse-publications'),
        ('core.schema.migrations.020_ams_evidence', 'python:020-ams-evidence'),
        ('core.schema.migrations.021_economic_identity', 'python:021-economic-identity'),
        ('core.schema.migrations.022_economic_source_lifetimes', 'python:022-economic-source-lifetimes'),
        ('core.schema.migrations.023_timelapse_retirement_membership', 'python:023-timelapse-retirement-membership'),
    ):
        if apply_python_migration(connection, name, _publication_transaction=publication_transaction):
            applied.append(migration_id)
            # An apply or ledger insert can fire triggers. Recheck after either.
            publication_transaction = None
        elif name == 'core.schema.migrations.019_timelapse_publications' and connection.dialect.name == 'sqlite':
            # 019 holds the SQLite writer lock. Applied 020 checks AMS tables
            # with temporary DDL and a zero-row update (no SQLite row triggers).
            # Applied 021/022 only read economic data and schema. On PostgreSQL,
            # 020's temporary DDL can fire database-wide event triggers in this
            # transaction, even with SHARE locks. Repeat 019 there.
            publication_transaction = group_transaction
    return applied


def apply_python_migration(connection: Connection, module_name: str, *, _publication_transaction=None) -> bool:
    """Apply one source-checksummed Python migration module."""
    ensure_ledger(connection)
    if module_name not in _ALLOWED_PYTHON_MIGRATIONS:
        raise MigrationError(f"Unsupported Python migration: {module_name}")
    module = importlib.import_module(module_name)  # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import -- exact module name is checked against a closed allowlist
    migration_id = str(module.MIGRATION_ID)
    source_path = Path(python_inspect.getsourcefile(module) or "")
    if not source_path.is_file():
        raise MigrationError(f"Cannot checksum Python migration: {migration_id}")
    checksum = _checksum(source_path)
    dialect = connection.dialect.name
    prior = _recorded(connection, migration_id)
    # 2.0.46's 055 could only finish on SQLite when its MAX was an INTEGER;
    # PostgreSQL uses its native sequence. Keep those exact ledger rows valid
    # across the 2.0.47 reference-scan fix, without rewriting released history.
    superseded_055 = (
        migration_id == 'python:055-controlled-history'
        and prior == ('5c11304c296f9ebc4a414a776a6438fd81cfdba2c0a119e20f93f95b114ff6e2', dialect)
    )
    if prior and prior != (checksum, dialect) and not superseded_055:
        raise MigrationError(f"Migration history mismatch: {migration_id}")
    publication_successor = False
    if migration_id in ('python:019-timelapse-publications', 'python:023-timelapse-retirement-membership'):
        # A missing journal is created by 019. An existing journal may already
        # have 091's DDL even when the ledger is being rebuilt.
        from core import timelapse_frame_retirement as retirement
        if inspect(connection).has_table(retirement.namespaces.name):
            publication_successor = retirement.expanded(connection)
            if not publication_successor and _recorded(connection, 'python:091-timelapse-frame-retirement'):
                raise MigrationError('Publication columns differ')
        from core import timelapse_publication_recovery as recovery
        if not recovery.expanded(connection) and _recorded(connection, 'python:092-timelapse-publication-recovery'):
            raise MigrationError('Publication columns differ')
    if migration_id == 'python:091-timelapse-frame-retirement':
        from core import timelapse_publication_recovery as recovery
        publication_successor = recovery.expanded(connection)
    table_successor = None
    if migration_id == "python:007-attempt-accounting":
        schema = inspect(connection)
        if schema.has_table("filament_delivery_outbox") and any(c["name"] == "usage_id" for c in schema.get_columns("filament_delivery_outbox")):
            table_successor = importlib.import_module("core.schema.migrations.090_spoolman_delivery")
    if dialect == 'postgresql' and migration_id == 'python:059-six-materials':
        # Fresh ORM tables and restored databases may already have the expanded enum.
        pctg = importlib.import_module('core.schema.migrations.105_pctg')
        if module._shape(connection) == pctg.CURRENT:
            table_successor = pctg
    if migration_id == "python:077-label-designs":
        schema = inspect(connection)
        if schema.has_table("label_designs") and any(c["name"] == "subject" for c in schema.get_columns("label_designs")):
            # Adopt the expanded table even if its DDL preceded the ledger entry.
            table_successor = importlib.import_module("core.schema.migrations.083_label_subject")
    if migration_id == "python:081-serial-sequences":
        schema = inspect(connection)
        if schema.has_table("piece_serials") and any(c["name"] == "packed_order_id" for c in schema.get_columns("piece_serials")):
            table_successor = importlib.import_module("core.schema.migrations.084_serial_packing")
    if migration_id == 'python:099-timelapse-archive':
        archive = importlib.import_module('core.schema.migrations.102_timelapse_original')
        if archive.expanded(connection):
            table_successor = archive
    alert_successors = ()
    if dialect == 'postgresql' and migration_id in (
            'python:067-printer-offline-alert', 'python:080-first-layer-done-alert', 'python:093-print-started-alert'):
        system = importlib.import_module('core.schema.migrations.108_system_alert_type')
        started = system.started
        chain = (started.offline, started.first_layer, started, system)
        successors = chain[chain.index(module) + 1:]
        if prior and any(_recorded(connection, successor.MIGRATION_ID) for successor in successors):
            # The recorded successor validates the live enum later in this bootstrap.
            return False
        alert_successors = tuple(successor.CURRENT for successor in successors)
    if migration_id == 'python:096-power-unsent':
        attested = importlib.import_module('core.schema.migrations.098_power_attested')
        if attested.current(connection):
            table_successor = attested
    context_token = _ACTIVE_PYTHON_MIGRATION.set(migration_id)

    def validate():
        if table_successor and migration_id == "python:007-attempt-accounting":
            table_successor.validate_attempt_accounting(connection)
        elif table_successor:
            table_successor.validate(connection)
        elif alert_successors:
            # Restores may have advanced the enum before recording its ledger entries.
            if started.offline.shape(connection) not in (module.CURRENT, *alert_successors):
                raise MigrationError('Alert enum labels differ')
        elif migration_id == 'python:027-power-target-operations':
            importlib.import_module('core.schema.migrations.098_power_attested').validate_legacy(connection)
        elif migration_id == 'python:020-ams-evidence':
            importlib.import_module('core.schema.migrations.114_ams_evidence_v2').validate_legacy(connection)
        elif migration_id == 'python:012-dispatch-receipts':
            source = source_path.parents[2] / 'dispatch_receipt_schema.py'
            if _checksum(source) != module.SCHEMA_SOURCE_SHA256:
                raise MigrationError('Dispatch receipt source contract changed')
            receipt_revision = importlib.import_module('core.schema.migrations.043_recipe_configuration')
            receipt_revision.validate_legacy(connection)
        elif migration_id in ('python:045-pause-cancel-alerts', AUDIT_MIGRATION_ID):
            # 047 owns the legacy enum checks and the surviving audit objects.
            # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import -- AUDIT_MIGRATION_MODULE is derived solely from the literal MIGRATION_ID in core.schema.audit_integrity_version
            audit = module if migration_id == AUDIT_MIGRATION_ID else importlib.import_module(AUDIT_MIGRATION_MODULE)
            labels = audit.alert_labels(connection) if dialect == 'postgresql' else ()
            if 'printer_offline' in labels:
                if 'system' in labels:
                    importlib.import_module('core.schema.migrations.108_system_alert_type').validate(connection)
                elif 'print_started' in labels:
                    importlib.import_module('core.schema.migrations.093_print_started_alert').validate(connection)
                elif 'first_layer_done' in labels:
                    importlib.import_module('core.schema.migrations.080_first_layer_done_alert').validate(connection)
                else:
                    importlib.import_module('core.schema.migrations.067_printer_offline_alert').validate(connection)
                if migration_id == AUDIT_MIGRATION_ID:
                    from core.schema.audit_after_offline import validate_audit_objects
                    validate_audit_objects(audit, connection)
            elif migration_id == AUDIT_MIGRATION_ID:
                audit.validate(connection)
            else:
                audit.validate_alert_legacy(connection)
        elif migration_id == 'python:024-audit-actor' and inspect(connection).has_table('audit_chain_state'):
            module._source()
            # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import -- AUDIT_MIGRATION_MODULE is derived solely from the literal MIGRATION_ID in core.schema.audit_integrity_version
            importlib.import_module(AUDIT_MIGRATION_MODULE).validate_actor_legacy(connection)
        elif migration_id == 'python:019-timelapse-publications':
            from core.schema.timelapse_publication_bootstrap_validation import validate_publications
            validate_publications(module, connection)
        elif migration_id == 'python:023-timelapse-retirement-membership':
            from core.schema.timelapse_publication_bootstrap_validation import validate_membership
            validate_membership(module, connection, _publication_transaction if prior else None)
        elif migration_id == 'python:091-timelapse-frame-retirement' and publication_successor:
            importlib.import_module('core.schema.migrations.092_timelapse_publication_recovery').validate(connection)
        elif migration_id == 'python:002-education-tenant-integrity':
            from core.schema.education_archive_validation import validate_education_with_archive
            validate_education_with_archive(module, connection)
        else:
            if migration_id == 'python:055-controlled-history':
                from core.schema.job_identity_repair import repair_job_identity
                repair_job_identity(connection)
            module.validate(connection)
    try:
        if prior:
            validate()
            return False
        if (migration_id == 'python:045-pause-cancel-alerts' and connection.dialect.name == 'postgresql'
                # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import -- AUDIT_MIGRATION_MODULE is derived solely from the literal MIGRATION_ID in core.schema.audit_integrity_version
                and 'audit_integrity' in importlib.import_module(AUDIT_MIGRATION_MODULE).alert_labels(connection)):
            validate()
        elif migration_id == AUDIT_MIGRATION_ID and dialect == 'postgresql' and 'printer_offline' in module.alert_labels(connection):
            # 067 superseded 047's enum. Require its one-time backfill as well
            # as the schema objects checked by validate() before adopting 047.
            from core.schema.audit_after_offline import validate_audit_backfill
            validate_audit_backfill(module, connection)
        elif table_successor:
            pass  # The successor validates the expanded table below.
        elif alert_successors and started.offline.shape(connection) in alert_successors:
            pass  # Adopt the pre-applied enum after validation below.
        elif migration_id == 'python:024-audit-actor' and inspect(connection).has_table('audit_chain_state'):
            validate()
        elif migration_id == 'python:027-power-target-operations' and inspect(connection).has_table('power_target_operations'):
            importlib.import_module('core.schema.migrations.098_power_attested').adopt_empty(connection)
        elif migration_id == 'python:020-ams-evidence' and inspect(connection).has_table('ams_report_trays'):
            # A restored tray table may already have 114's check before ledger adoption.
            validate()
        elif migration_id == 'python:012-dispatch-receipts' and inspect(connection).has_table('dispatch_attempt_receipts'):
            validate()
        elif publication_successor:
            pass  # Both frozen apply paths use the pre-091 table check. Validate the exact successor below.
        else:
            module.apply(connection)
        validate()
    finally:
        _ACTIVE_PYTHON_MIGRATION.reset(context_token)
    connection.execute(
        MIGRATION_TABLE.insert().values(
            migration_id=migration_id,
            checksum=checksum,
            dialect=dialect,
        )
    )
    return True


def apply_dedicated_python_migration(engine: Engine, module_name: str) -> bool:
    """Apply a migration that owns its connection and transaction boundary.

    SQLite cannot change ``PRAGMA foreign_keys`` inside an active transaction.
    The Education ownership migration therefore checks out one connection,
    disables enforcement before ``BEGIN IMMEDIATE``, records the migration in
    the same transaction as its DDL/data work, and restores enforcement before
    the connection is returned to the pool.  A connection whose pragma cannot
    be restored is invalidated and the pool is disposed.
    """
    if module_name not in _ALLOWED_PYTHON_MIGRATIONS:
        raise MigrationError(f"Unsupported Python migration: {module_name}")

    if engine.dialect.name != "sqlite":
        with engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                acquire_schema_writer_lock(connection)
            return apply_python_migration(connection, module_name)

    connection = engine.connect()
    restore_error: Exception | None = None
    try:
        if connection.in_transaction():
            raise MigrationError(
                "Dedicated SQLite migration received an active transaction"
            )

        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        disabled = int(
            connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
        )
        connection.commit()
        if disabled != 0:
            raise MigrationError(
                "Dedicated SQLite migration could not disable foreign keys"
            )

        connection.exec_driver_sql("BEGIN IMMEDIATE")
        applied = apply_python_migration(connection, module_name)
        violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise MigrationError(
                f"Dedicated SQLite migration produced foreign-key violations: {violations[:5]}"
            )
        connection.commit()
        return applied
    except Exception:
        if connection.in_transaction():
            connection.rollback()
        raise
    finally:
        try:
            if connection.in_transaction():
                connection.rollback()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            enabled = int(
                connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
            )
            connection.commit()
            if enabled != 1:
                raise MigrationError(
                    "Dedicated SQLite migration could not restore foreign keys"
                )
        except Exception as exc:  # pragma restoration is a startup-fatal error
            restore_error = exc
            if connection.in_transaction():
                connection.rollback()
            connection.invalidate()
            engine.dispose()
        finally:
            connection.close()
        if restore_error is not None:
            raise MigrationError(
                "Dedicated SQLite migration left foreign-key state uncertain"
            ) from restore_error


def run_migration_files(
    engine: Engine,
    files: Iterable[tuple[str, Path]],
) -> list[str]:
    applied: list[str] = []
    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            acquire_schema_writer_lock(connection)
        for migration_id, path in files:
            if apply_migration_file(connection, path, migration_id=migration_id):
                applied.append(migration_id)
    return applied
