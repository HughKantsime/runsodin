"""Generate and verify ODIN's classified runtime SQLite compatibility inventory."""

from __future__ import annotations

import argparse
import ast
import json
import re
import runpy
from pathlib import Path


ROOT = Path(__file__).parents[2]
BACKEND = ROOT / "backend"
INVENTORY = ROOT / "ops" / "database_parity" / "sqlite_compatibility_inventory.json"


AUDIT_MIGRATION = runpy.run_path(str(BACKEND / 'core/schema/audit_integrity_version.py'))['MODULE']


# Include every SQLAlchemy text() site in these explicitly audited dual-provider modules.
AUDITED_TEXT_SQL = {"backend/modules/jobs/manual_run.py", "backend/modules/jobs/completion_materials.py"}


CLASSIFICATIONS: dict[str, tuple[str, str]] = {
    "backend/modules/jobs/routes/jobs_crud.py": (
        "dialect-neutral", "Job detail classifies optional history failures by SQLite result code or PostgreSQL SQLSTATE."),
    "backend/modules/jobs/file_print_record.py": (
        "sqlite-provider-only", "Optional history disables SQLite busy waits and restores the caller timeout. PostgreSQL uses transaction-local timeouts."),
    "backend/modules/jobs/completion_materials.py": (
        "dialect-neutral", "Completion reads file quantities and the tied job start with bound SQLAlchemy parameters in the caller transaction."),
    "backend/modules/jobs/manual_run.py": (
        "dialect-neutral", "Bound text runs in the caller transaction. Row locking and null-safe equality select the native SQLite or PostgreSQL spelling."),
    "backend/modules/printers/ams_drying_lease.py": (
        "sqlite-provider-only",
        "Drying reservations temporarily disable SQLite busy waits for bounded retries. PostgreSQL uses a transaction-local lock timeout.",
    ),
    "backend/modules/printers/bambu_slots.py": (
        "dialect-neutral", "Slot deletion reads audit_logs.details (JSON) with ->> on both providers and compares the extracted values as text."),
    "backend/modules/printers/monitor_commands.py": (
        "sqlite-provider-only", "The inventory flush selects a fixed SQLite busy_timeout PRAGMA or binds a transaction-local lock_timeout via set_config on PostgreSQL."),
    "backend/modules/vision/printer_native.py": ("dialect-neutral", "Printer detection correlation uses bound qmark reads through the shared monitor DBAPI adapter."),
    "backend/modules/jobs/list_query.py": ("dialect-neutral", "Job-number regular expression contains question marks; SQL uses SQLAlchemy bound parameters and portable LIKE with explicit escape."),
    "backend/modules/printers/monitors/restart_question.py": ("sqlite-provider-only", "Monitor DBAPI adapter translates BEGIN IMMEDIATE for PostgreSQL; startup reads use the shared transaction view."),
    "backend/core/restart_questions.py": ("sqlite-provider-only", "Answer uses dialect-guarded SQLite BEGIN IMMEDIATE and PostgreSQL NOWAIT membership locks; portable bound question storage."),
    "backend/core/license_clock.py": (
        "sqlite-provider-only",
        "Dialect-guarded SQLite busy_timeout PRAGMAs bound clock checkpoint writes and restore the connection timeout; PostgreSQL uses SET LOCAL lock_timeout.",
    ),
    "backend/core/bounded_table_lock.py": (
        "dialect-neutral",
        "SQLite error constants identify busy and locked refusals. Only PostgreSQL takes table locks.",
    ),
    "backend/core/license_lock.py": (
        "sqlite-provider-only",
        "Mixed sites: policy serialization is dialect guarded (SQLite BEGIN IMMEDIATE and a bounded busy_timeout PRAGMA for start admission, restoring the connection timeout; PostgreSQL SET LOCAL lock_timeout and row locks). The stored_snapshot qmark read is dialect-neutral: it runs through the shared monitor DBAPI cursor adapter on both providers.",
    ),
    "backend/core/sql_write_shape.py": (
        "dialect-neutral",
        "SQL write-shape regular expressions (INSERT OR ..., quoted identifiers) inspect statement text for runtime guards; this helper performs no database operations.",
    ),
    "backend/modules/system/backup_api_export.py": (
        "sqlite-provider-only",
        "SQLite backup export scrubs license keys from a private file copy (secure_delete PRAGMA, DELETE, VACUUM) before download; PostgreSQL exports go through pg_dump/pg_restore.",
    ),
    "backend/core/schema/audit_siem_gaps.py": ("sqlite-provider-only", "Dialect-specific transactional gap counters for SQLite and PostgreSQL append triggers."),
    "backend/core/audit_snapshot.py": ("sqlite-provider-only", "SQLite read-only snapshots use query_only and explicit BEGIN; PostgreSQL uses REPEATABLE READ READ ONLY."),
    "backend/core/audit_integrity.py": ("sqlite-provider-only", "SQLite registers a SHA-256 UDF; PostgreSQL uses native SHA-256 with the same length-prefixed UTF-8 encoding."),
    "backend/core/audit_integrity_legacy.py": ("sqlite-provider-only", "Exact forward024 shape validator admits E1 audit hash columns without changing pinned historical sources."),
    'backend/'+AUDIT_MIGRATION.replace('.', '/')+'.py': ("sqlite-provider-only", "Dialect-specific append triggers and exact reference schemas for SQLite and PostgreSQL."),
    "backend/modules/system/sqlite_backup_guards.py": ("sqlite-provider-only", "Source-owned SQLite archive schema guards, extracted from backup_service."),
    "backend/core/spool_weight_history.py": (
        "sqlite-provider-only", "Runout attribution uses a SQLite writer transaction or PostgreSQL row locks. Bound qmark SQL uses the monitor adapter."),
    "backend/core/schema/migrations/090_spoolman_delivery.py": (
        "sqlite-provider-only", "SQLite temporarily enables legacy_alter_table for the outbox rename. PostgreSQL alters the table in place."),
    "backend/core/schema/migrations/084_serial_packing.py": (
        "sqlite-provider-only", "SQLite validates packed piece foreign-key delete actions via PRAGMA; PostgreSQL uses native reflection."),
    "backend/core/schema/migrations/091_timelapse_frame_retirement.py": (
        "sqlite-provider-only", "SQLite rebuilds the frame namespace table in a dedicated transaction. PostgreSQL replaces its check constraint."),
    "backend/core/schema/migrations/092_timelapse_publication_recovery.py": (
        "sqlite-provider-only", "SQLite rebuilds the publication table with legacy_alter_table. PostgreSQL alters its columns and check constraint in place."),
    "backend/core/schema/migrations/071_spool_weight_readings.py": (
        "sqlite-provider-only", "Verify SQLite AUTOINCREMENT in sqlite_master and PostgreSQL identity and validated constraints on the native provider."),
    "backend/core/schema/migrations/070_printer_delete_history.py": (
        "sqlite-provider-only", "SQLite rebuilds the two referencing tables and restores their triggers. PostgreSQL alters the constraints and adds a printer existence guard."),
    "backend/core/schema/migrations/068_maintenance_intervals.py": (
        "sqlite-provider-only", "SQLite trigger definitions and reference actions are validated against sqlite_master and PRAGMA. PostgreSQL uses its catalogs."),
    "backend/core/schema/migrations/051_roster_sync.py": ("sqlite-provider-only", "SQLite writer promotion is dialect guarded; PostgreSQL follows D2 temporary shape validation after retained memberships and classes."),
    "backend/core/schema/migrations/116_job_name_match.py": ("sqlite-provider-only", "SQLite checks the nullable job column and absence of a foreign key with PRAGMA. PostgreSQL uses reflection."),
    "backend/core/schema/migrations/115_drop_folders.py": ("sqlite-provider-only", "SQLite checks the folder columns and unique index using table_xinfo and sqlite_master. PostgreSQL uses reflection and pg_indexes."),
    "backend/core/schema/migrations/114_ams_evidence_v2.py": ("sqlite-provider-only", "SQLite verifies the tray DDL, foreign keys and integrity and preserves indexes and triggers during replacement. PostgreSQL alters only the check."),
    "backend/core/schema/migrations/113_plate_plans.py": ("sqlite-provider-only", "SQLite checks the plate plan table and organization index in sqlite_master."),
    "backend/core/schema/migrations/112_filament_corrections.py": ("sqlite-provider-only", "SQLite checks the correction table and partial index in sqlite_master."),
    "backend/core/schema/migrations/111_traceability_fields.py": ("sqlite-provider-only", "SQLite validates the literal table definitions in sqlite_master. PostgreSQL compares reflected native constraints."),
    "backend/core/schema/migrations/052_traceability.py": ("sqlite-provider-only", "Dialect-guarded SQLite PRAGMA verifies enforced foreign-key delete actions; PostgreSQL uses native reflection."),
    "backend/core/schema/migrations/055_controlled_history.py": (
        "sqlite-provider-only", "Dialect-guarded SQLite high-water initialization uses bound qmark SQL and packaged triggers; PostgreSQL uses native sequences."),
    "backend/modules/system/sqlite_restore_identity.py": (
        "sqlite-provider-only", "Offline SQLite restore preserves the live and restored job ID floors and referenced IDs inside the rollback-protected swap."),
    "backend/modules/system/sqlite_backup_guards.py": (
        "sqlite-provider-only", "Closed packaged SQLite trigger definitions and dependency checks for backup admission; no archive SQL is executed."),
    "backend/core/job_identity.py": (
        "sqlite-provider-only", "SQLite job IDs use a writer-locked high-water allocator shared by ORM and qmark creation paths; PostgreSQL retains native sequences."),
    "backend/core/monitor_observations.py": ("dialect-neutral", "Live state JSON uses portable UPSERT with bound SQLAlchemy parameters or the shared monitor qmark DBAPI adapter."),
    "backend/core/monitor_printers.py": (
        "dialect-neutral", "Printer list refreshes catch SQLAlchemy database errors on both providers and use sqlite3 only to identify driver errors."),
    "backend/core/printer_display_facts.py": ("dialect-neutral", "Display-only JSON cache uses portable UPSERT through the shared monitor qmark adapter; API reads use bound SQLAlchemy parameters."),
    "backend/modules/inventory/rfid_identity.py": (
        "dialect-neutral", "Monitor identity helpers use literal portable SQL through the shared qmark DBAPI adapter; HTTP uses ORM queries."),
    "backend/modules/printers/monitors/nozzle_observations.py": ("dialect-neutral", "Monitor observation writes use the live database compatibility executor for qmark binding and JSON storage."),
    "backend/core/schema/migrations/042_dispatch_capability.py": ("sqlite-provider-only", "SQLite writer promotion is dialect guarded; additive JSON and bound bed-default correction use portable SQL."),
    "backend/core/schema/migrations/043_recipe_configuration.py": ("sqlite-provider-only", "SQLite writer transaction is guarded by dialect; receipt shape uses dialect-native reflection on SQLite and PostgreSQL."),
    "backend/core/schema/migrations/039_measured_filament.py": ("sqlite-provider-only", "SQLite retained-reference PRAGMA and immutable triggers; PostgreSQL uses native constraints and guarded functions."),
    "backend/modules/inventory/slot_assignments.py": (
        "sqlite-provider-only",
        "SQLite BEGIN IMMEDIATE establishes the assignment writer boundary; PostgreSQL uses sorted NOWAIT row locks and a graph recheck.",
    ),
    "backend/core/schema/migrations/037_education_memberships.py": (
        "sqlite-provider-only",
        "SQLite rebuilds retained Education ownership on a dedicated connection and verifies enforced FK actions with PRAGMA; PostgreSQL swaps and validates native constraints atomically.",
    ),
    "backend/core/schema/education_archive_validation.py": (
        "sqlite-provider-only",
        "SQLite PRAGMA verifies the exact enforced additive archive actor FK; PostgreSQL uses its reflected constraints.",
    ),
    "backend/core/account_bound_session_schema.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/account_bound_session_validation.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/account_bound_tokens.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/account_lifetime_creation.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/account_lifetime_schema.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/account_lifetime_validation.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/priced_estimate_schema.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/priced_estimate_validation.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/project_import_transaction.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/project_import_validation.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/schema/prepriced_restore_contract.py": (
        "sqlite-provider-only",
        "Unregistered prototype: not imported by bootstrap, the app or any live module. SQLite branch of a dual-dialect contract; reclassify when wired into a runtime path.",
    ),
    "backend/core/log_redaction.py": (
        "dialect-neutral",
        "Credential-redaction regular expressions (Set-Cookie headers, optional quotes) contain qmark-like fragments; this logging helper performs no database operations or SQL.",
    ),
    "backend/modules/archives/project_zip_manifest.py": (
        "dialect-neutral",
        "The bounded UTC timestamp regular expression contains a qmark-like fragment; this closed ZIP metadata parser performs no database operations or SQL.",
    ),
    'backend/core/economic_source_creation.py': ('sqlite-provider-only', 'SQLite foreign-key checks and BEGIN IMMEDIATE are provider guarded; PostgreSQL fixed internal qmark templates translate through the caller-owned executor. Classification does not certify financial valuation.'),
    'backend/core/global_order_origin_schema.py': ('sqlite-provider-only', 'SQLite catalog, enforcement PRAGMAs and writer promotion are dialect guarded; PostgreSQL uses explicit native catalog and relation-lock validation.'),
    'backend/core/schema/migrations/096_power_unsent.py': ('sqlite-provider-only', 'SQLite journal rebuild and trigger checks are dialect guarded. PostgreSQL uses native function and catalog checks.'),
    'backend/core/schema/migrations/098_power_attested.py': ('sqlite-provider-only', 'SQLite journal rebuild and trigger checks are dialect guarded. PostgreSQL uses native function and catalog checks.'),
    'backend/core/power_target_operation_schema.py': ('sqlite-provider-only', 'SQLite driver transaction and enforcement/catalog checks are dialect guarded; PostgreSQL uses separately typed catalog, finite-time and bounded lock checks.'),
    'backend/core/power_target_operations.py': ('dialect-neutral', 'Closed operation templates use the shared power schema executor for provider-specific qmark binding and timestamps; this storage helper does not authorize device commands.'),
    'backend/core/schema/migrations/021_economic_identity.py': ('sqlite-provider-only', 'SQLite declarations, trigger catalog and foreign-key PRAGMAs are guarded by dialect; PostgreSQL validates native constraints and exact guard definitions.'),
    'backend/core/schema/migrations/022_economic_source_lifetimes.py': ('sqlite-provider-only', 'SQLite lifetime DDL and retained enforcement checks are dialect guarded; PostgreSQL has its own source-owned constraints and guard validation.'),
    'backend/core/schema/migrations/033_timelapse_capture_tenancy.py': ('sqlite-provider-only', 'The foreign-key PRAGMA that reads ON DELETE and the BEGIN IMMEDIATE write lock are guarded by dialect; PostgreSQL validates the reflected constraint options.'),
    'backend/core/schema/migrations/034_alert_outbox.py': ('sqlite-provider-only', 'The foreign-key PRAGMA that reads ON DELETE and the BEGIN IMMEDIATE write lock are guarded by dialect; PostgreSQL validates the reflected constraint options.'),
    'backend/core/spool_purchase_evidence.py': ('sqlite-provider-only', 'SQLite foreign-key enforcement and writer transaction checks are dialect guarded; PostgreSQL uses finite native locks in the caller transaction.'),
    'backend/core/spool_purchase_schema.py': ('sqlite-provider-only', 'SQLite catalog, shadowing and foreign-key checks are dialect guarded; PostgreSQL uses native schema and exact canonical guard validation.'),
    'backend/modules/archives/timelapse_action_authority.py': ('sqlite-provider-only', 'SQLite foreign-key enforcement and BEGIN IMMEDIATE are dialect guarded; PostgreSQL action authority uses its own caller transaction and source locks.'),
    "backend/core/schema/migrations/020_ams_evidence.py": (
        "sqlite-provider-only",
        "Explicit SQLite branch uses canonical DDL, integrity/FK PRAGMAs and writer promotion; PostgreSQL uses native catalog reflection and locked authority",
    ),
    "backend/core/ams_source_inspection.py": (
        "dialect-neutral",
        "G-code header regular expression contains a qmark-like fragment; this bounded archive parser has no database operations or SQL.",
    ),
    "backend/core/schema/migrations/019_timelapse_publications.py": (
        "sqlite-provider-only",
        "Unregistered publication prototype: SQLite BEGIN IMMEDIATE, no-row writer promotion and retained-integrity PRAGMAs are guarded; PostgreSQL uses separate qualified native relation locks and metadata checks. Classification does not register the migration or certify restore/parity.",
    ),
    "backend/core/schema/migrations/018_timelapse_unlinks.py": (
        "sqlite-provider-only",
        "Dialect-guarded SQLite BEGIN IMMEDIATE owns additive DDL; native PostgreSQL validates exact inherited same-schema checked foreign authority and retained unlink/object phase correspondence",
    ),
    "backend/core/schema/migrations/017_timelapse_recovery.py": (
        "sqlite-provider-only",
        "SQLite-only BEGIN IMMEDIATE and table integrity/foreign-key checks; PostgreSQL separately validates exact checked same-schema nondeferrable foreign authorities and update actions",
    ),
    "backend/core/schema/migrations/016_timelapse_ownership.py": (
        "sqlite-provider-only",
        "SQLite additive DDL ownership and integrity PRAGMAs are dialect guarded; PostgreSQL uses strict native column and validated constraint inspection",
    ),
    "backend/core/schema/migrations/015_timelapse_retirements.py": (
        "sqlite-provider-only",
        "SQLite caller-owned BEGIN IMMEDIATE and PRAGMA retained-evidence checks are dialect guarded; PostgreSQL uses native validated constraint and parent-OID inspection with strict additive adoption",
    ),
    "backend/core/schema/mfa_enrollments.py": (
        "sqlite-provider-only",
        "SQLite PRAGMA foreign-key inspection is dialect guarded; PostgreSQL validates the canonical users relation and validated constraints through native metadata, with strict adoption tests on both providers",
    ),
    "backend/modules/archives/attempt_accounting.py": (
        "dialect-neutral",
        "Caller-owned SQLAlchemy or shared DBAPI transaction translates qmark SQL; actual PostgreSQL accounting, duplicate-attempt and inventory contention tests cover the boundary",
    ),
    "backend/core/schema/migrations/009_cost_foundation.py": (
        "sqlite-provider-only",
        "SQLite schema signature and statement-completeness checks are dialect guarded; PostgreSQL uses its own frozen schema contract and advisory transaction lock",
    ),
    "backend/core/schema/cost_contract_signature.py": (
        "sqlite-provider-only",
        "Explicit SQLite sqlite_master signature is separate from PostgreSQL catalog signature; both use bound values",
    ),
    "backend/core/schema/migrations/012_dispatch_receipts.py": (
        "sqlite-provider-only",
        "Dialect-guarded SQLite receipt integrity checks; PostgreSQL requires canonical validated constraints and timezone-aware contract",
    ),
    "backend/core/schema/migrations/014_dispatch_senders.py": (
        "sqlite-provider-only",
        "Explicit SQLite DDL transaction and retained-row integrity validation; PostgreSQL separately validates canonical constraints and timezone-aware storage",
    ),
    "backend/core/schema/migrations/011_dispatch_claims.py": (
        "sqlite-provider-only",
        "Dialect-guarded table-scoped integrity validation rejects incompatible retained SQLite claim rows; PostgreSQL separately requires canonical checks validated in its catalog",
    ),
    "backend/core/schema/migrations/010_h2d_nozzle_observations.py": (
        "sqlite-provider-only",
        "SQLite-only BEGIN IMMEDIATE protects additive DDL; timestamp SQL translates for PostgreSQL and adopted column shapes are checked before mutation",
    ),
    "backend/modules/printers/monitors/ams_environment.py": (
        "dialect-neutral",
        "The monitor DBAPI adapter binds qmark parameters on both providers and core.db_compat supplies the retention cutoff.",
    ),
    "backend/modules/printers/monitors/ams_inventory.py": (
        "dialect-neutral",
        "Caller-owned shared DBAPI adapter binds qmark SQL on both providers; guarded SQLite writer boundary and PostgreSQL NOWAIT locks have owned persistence tests",
    ),
    "backend/modules/printers/camera_relay.py": (
        "dialect-neutral",
        "Single read-only qmark lookup through the shared get_db DBAPI adapter, which binds qmark SQL on both providers; IS TRUE boolean predicates are valid on SQLite and PostgreSQL",
    ),
    "backend/modules/printers/monitors/light_state.py": (
        "dialect-neutral",
        "Caller-owned shared DBAPI qmark bindings; PostgreSQL timestamp cast and SQLite exact snapshot comparison protect concurrent light commands",
    ),
    "backend/modules/archives/ownership.py": (
        "dialect-neutral",
        "Authoritative job/file/Education graph reads use the shared attempt SQL adapter on SQLite and PostgreSQL; no device-sharing ownership inference",
    ),
    "backend/modules/archives/legacy_ownership.py": (
        "dialect-neutral",
        "Named SQLAlchemy queries and typed expanding paths; PostgreSQL NOWAIT source locks avoid terminal-policy inversion, SQLite no-op updates serialize its writer",
    ),
    "backend/core/schema/migrations/007_attempt_accounting.py": (
        "sqlite-provider-only",
        "BEGIN IMMEDIATE is guarded by the SQLite dialect; SQLAlchemy reflection and additive schema/index validation run on both providers with adoption and unknown-legacy preservation tests",
    ),
    "backend/core/order_production.py": (
        "dialect-neutral",
        "ORM named parameters and raw qmark operations use the shared DBAPI adapter; owned PostgreSQL production tests cover both boundaries",
    ),
    "backend/core/private_routes.py": (
        "dialect-neutral",
        "Pragma is an HTTP cache-control response header, not a SQLite statement; this HTTP response policy executes no SQL",
    ),
    "backend/modules/orders/production.py": (
        "dialect-neutral",
        "Caller-owned ORM or DBAPI transaction; named parameters translate to shared adapter qmark SQL for SQLite and PostgreSQL",
    ),
    "backend/core/schema/migrations/005_order_production_snapshots.py": (
        "sqlite-provider-only",
        "SQLite-only BEGIN IMMEDIATE guards DDL transactions; frozen SQLAlchemy tables and inspection run on both database providers",
    ),
    "backend/core/schema/migrations/006_print_job_measurements.py": (
        "sqlite-provider-only",
        "SQLite-only explicit BEGIN guards transactional ALTER; fixed nullable REAL additions and adopted-shape validation run on both providers",
    ),
    "backend/modules/system/sanitize.py": (
        "dialect-neutral",
        "Secret-filter regular expressions contain question marks; this utility executes no SQL",
    ),
    "backend/core/app.py": (
        "dialect-neutral",
        "Runtime SQL executes through the dialect-aware shared DBAPI compatibility adapter",
    ),
    "backend/core/database_config.py": (
        "sqlite-provider-only",
        "SQLite engine branch; PostgreSQL engine creation does not receive SQLite connect args",
    ),
    "backend/core/db.py": (
        "sqlite-provider-only",
        "SQLite connection event hooks guarded by the configured provider",
    ),
    "backend/core/db_compat.py": (
        "dialect-neutral",
        "Provider abstraction translates qmark SQL and normalizes insert identity semantics",
    ),
    "backend/core/db_utils.py": (
        "dialect-neutral",
        "Shared DBAPI adapter conditionally applies SQLite PRAGMAs and adapts PostgreSQL SQL",
    ),
    "backend/core/schema/migrator.py": (
        "sqlite-provider-only",
        "Dedicated SQLite branches use PRAGMA for schema inspection, migration FK toggling, and pre-commit integrity verification",
    ),
    "backend/core/schema/migrations/002_education_tenant_integrity.py": (
        "sqlite-provider-only",
        "Education migration uses guarded SQLite PRAGMA inspection while PostgreSQL uses SQLAlchemy reflection",
    ),
    "backend/core/credential_write_guard.py": (
        "dialect-neutral",
        "Runtime statement classifier: regexes contain SQL vocabulary (INSERT OR, REPLACE INTO) to recognise writes on either provider; it executes no database statement",
    ),
    "backend/modules/organizations/education_policy_inventory.py": (
        "dialect-neutral",
        "Static source-discovery regex contains SQL vocabulary and regex question marks; it executes no database statement",
    ),
    "backend/core/print_attempts.py": (
        "dialect-neutral",
        "qmark_runner translates named parameters for the shared DBAPI cursor adapter, which rewrites them for PostgreSQL",
    ),
    "backend/modules/jobs/list_query.py": (
        "sqlite-provider-only",
        "Dialect-guarded: SQLite stores job times as text in more than one shape, so ordering and finished_since compare strftime-normalised UTC seconds plus the stored six fraction digits; PostgreSQL compares real timestamps.",
    ),
    "backend/modules/jobs/state_machine.py": (
        "dialect-neutral",
        "transition_job translates named parameters to qmark only for the shared DBAPI cursor adapter, which rewrites them for PostgreSQL",
    ),
    "backend/modules/organizations/education_policy.py": (
        "dialect-neutral",
        "Central policy translates named parameters for the shared DBAPI adapter and uses sqlite3 only to classify integrity exceptions",
    ),
    "backend/core/db_integrity.py": (
        "sqlite-provider-only",
        "Read-only SQLite integrity check; the callers skip it on PostgreSQL",
    ),
    "backend/modules/system/backup_service.py": (
        "sqlite-provider-only",
        "Dedicated SQLite backup, validation, and offline restore provider",
    ),
    "backend/modules/system/routes_admin.py": (
        "sqlite-provider-only",
        "SQLite integrity-check branch; PostgreSQL uses provider-specific health checks",
    ),
    "backend/modules/archives/archive.py": (
        "dialect-neutral",
        "Insert identity is supplied by the dialect-aware DBAPI result adapter",
    ),
    "backend/modules/notifications/channels.py": (
        "dialect-neutral",
        "Qmark statements execute through the dialect-aware shared DBAPI adapter",
    ),
    "backend/modules/notifications/error_handling.py": (
        "dialect-neutral",
        "Qmark statements execute through the dialect-aware shared DBAPI adapter",
    ),
    "backend/core/quota.py": (
        "dialect-neutral",
        "qmark_runner binds named parameters as qmarks for the dialect-aware shared DBAPI adapter",
    ),
    "backend/core/pending_print_ends.py": (
        "dialect-neutral",
        "The status check binds qmark parameters through the monitor DBAPI adapter. sqlite3 only identifies operational errors.",
    ),
    "backend/modules/notifications/job_events.py": (
        "dialect-neutral",
        "Qmark and insert identity paths use the dialect-aware shared DBAPI adapter",
    ),
    "backend/modules/notifications/printer_health.py": (
        "dialect-neutral",
        "Qmark statements execute through the dialect-aware shared DBAPI adapter",
    ),
    "backend/modules/printers/monitors/mqtt_job_lifecycle.py": (
        "dialect-neutral",
        "Qmark and insert identity paths use the dialect-aware shared DBAPI adapter",
    ),
    "backend/modules/printers/monitors/mqtt_status.py": (
        "dialect-neutral",
        "Extracted MQTT status handler uses the owning monitor's live DBAPI adapter; qmark parameters translate for PostgreSQL and time expressions use core.db_compat.sql.",
    ),
    "backend/modules/printers/monitors/connection_issue.py": (
        "dialect-neutral",
        "Connection issue updates bind qmark parameters through the monitor's shared DBAPI adapter.",
    ),
    "backend/modules/printers/monitors/mqtt_printer.py": (
        "dialect-neutral",
        "Qmark statements execute through the dialect-aware shared DBAPI adapter",
    ),
    "backend/scripts/demo_seed_edu.py": (
        "sqlite-provider-only",
        "SQLite-only local EDU demo seed command",
    ),
    "backend/scripts/demo_seed_reviewer.py": (
        "sqlite-provider-only",
        "SQLite-only local reviewer demo seed command",
    ),
    "backend/scripts/seed_release_gate.py": (
        "dialect-neutral",
        "Candidate seed uses a dual-provider connection shim and provider-specific schema inspection",
    ),
    "backend/scripts/seed_edu_sandbox.py": (
        "dialect-neutral",
        "Education sandbox seed uses the dual-provider connection shim and provider-specific insert identity",
    ),
}


def _call_name(node: ast.Call) -> str:
    function = node.func
    return function.attr if isinstance(function, ast.Attribute) else ""


def _snippet(source_lines: list[str], lineno: int) -> str:
    return source_lines[lineno - 1].strip()[:240]


def _is_qmark_sql_fragment(value: str) -> bool:
    if "?" not in value:
        return False
    if re.search(r"\b(?:SELECT|INSERT|UPDATE|DELETE|VALUES|WHERE|SET)\b", value, re.I):
        return True
    return bool(
        re.search(
            r"=\s*\?(?=\s*[,)]|$)|\?\s*[,)]|[(,]\s*\?(?=\s*[,)]|$)",
            value,
        )
    )


def scan_source(relative: str, source: str) -> list[dict[str, object]]:
    """Return classified compatibility sites for one repository-relative source."""
    lines = source.splitlines()
    tree = ast.parse(source, filename=relative)
    docstrings = {
        id(owner.body[0].value)
        for owner in ast.walk(tree)
        if isinstance(owner, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and owner.body
        and isinstance(owner.body[0], ast.Expr)
        and isinstance(owner.body[0].value, ast.Constant)
        and isinstance(owner.body[0].value.value, str)
    }
    joined_string_members = {
        id(member)
        for joined in ast.walk(tree)
        if isinstance(joined, ast.JoinedStr)
        for member in ast.walk(joined)
        if member is not joined
    }
    hits: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        if (relative in AUDITED_TEXT_SQL and isinstance(node, ast.Call) and
                isinstance(node.func, ast.Name) and node.func.id == "text"):
            hits.add((node.lineno, "audited-text-sql"))
        if isinstance(node, ast.Import) and any(
            alias.name == "sqlite3" for alias in node.names
        ):
            hits.add((node.lineno, "sqlite3"))
        elif isinstance(node, ast.ImportFrom) and node.module == "sqlite3":
            hits.add((node.lineno, "sqlite3"))
        elif isinstance(node, ast.keyword) and node.arg == "check_same_thread":
            hits.add((node.lineno, "check_same_thread"))
        elif isinstance(node, ast.Attribute) and node.attr == "lastrowid":
            hits.add((node.lineno, "lastrowid"))
        elif isinstance(node, ast.JoinedStr):
            literal_text = "".join(
                member.value
                for member in node.values
                if isinstance(member, ast.Constant) and isinstance(member.value, str)
            )
            if _is_qmark_sql_fragment(literal_text):
                hits.add((node.lineno, "qmark-parameter"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            upper = node.value.upper()
            if id(node) not in docstrings and node.value == "check_same_thread":
                # SQLAlchemy supplies this SQLite-only option inside connect_args,
                # where it is represented as a dictionary key rather than a call
                # keyword argument.
                hits.add((node.lineno, "check_same_thread"))
            if upper.lstrip().startswith("DELETE FROM ") and "->>" in node.value:
                hits.add((node.lineno, "delete-json-extraction"))
            if "PRAGMA" in upper:
                hits.add((node.lineno, "PRAGMA"))
            if "LAST_INSERT_ROWID" in upper:
                hits.add((node.lineno, "last_insert_rowid"))
            if id(node) not in docstrings and id(node) not in joined_string_members and (
                _is_qmark_sql_fragment(node.value)
                or (
                    relative == "backend/core/db_utils.py"
                    and node.value.strip() == "?"
                )
            ):
                hits.add((node.lineno, "qmark-parameter"))
        if isinstance(node, ast.Call) and _call_name(node) in {"execute", "executemany"}:
            if node.args:
                # Walk the complete SQL-expression tree, not only a direct string
                # constant. This catches f-strings, concatenated fragments, and
                # generated placeholder lists such as ','.join('?' * len(ids)).
                for fragment in ast.walk(node.args[0]):
                    if isinstance(fragment, ast.JoinedStr):
                        literal_text = "".join(
                            member.value
                            for member in fragment.values
                            if isinstance(member, ast.Constant)
                            and isinstance(member.value, str)
                        )
                        if "?" in literal_text:
                            hits.add((fragment.lineno, "qmark-parameter"))
                    elif (
                        isinstance(fragment, ast.Constant)
                        and isinstance(fragment.value, str)
                        and "?" in fragment.value
                        and id(fragment) not in joined_string_members
                    ):
                        hits.add((fragment.lineno, "qmark-parameter"))

    classification = CLASSIFICATIONS.get(relative)
    if hits and classification is None:
        raise RuntimeError(f"unclassified SQLite compatibility site: {relative}")
    if not classification:
        return []
    label, reason = classification
    return [
        {
            "path": relative,
            "line": lineno,
            "pattern": pattern,
            "classification": label,
            "reason": reason,
            "source": _snippet(lines, lineno),
        }
        for lineno, pattern in sorted(hits)
    ]


def scan_file(path: Path) -> list[dict[str, object]]:
    relative = path.relative_to(ROOT).as_posix()
    return scan_source(relative, path.read_text(encoding="utf-8"))


# Hash-pinned frozen sources used only to stage historical restores; not live code.
PRESERVED_BUNDLES = (
    BACKEND / "core/schema/preserved027/bundle",
    BACKEND / "core/schema/preserved029/bundle",
    BACKEND / "core/schema/preserved034/bundle",
    BACKEND / "core/schema/preserved035/overlay",
    BACKEND / "core/schema/preserved036/overlay",
    BACKEND / "core/schema/preserved037/overlay",
    BACKEND / "core/schema/preserved038/overlay",
    BACKEND / "core/schema/preserved039/overlay",
    BACKEND / "core/schema/preserved040/overlay",
    BACKEND / "core/schema/preserved043/overlay",
    BACKEND / "core/schema/preserved044/overlay",
    BACKEND / "core/schema/preserved045/overlay",
    BACKEND / "core/schema/preserved046/overlay",
    BACKEND / "core/schema/preserved053/overlay",
    BACKEND / "core/schema/preserved055/overlay",
    BACKEND / "core/schema/preserved056/overlay",
    BACKEND / "core/schema/preserved057/overlay",
    BACKEND / "core/schema/preserved060/overlay",
    BACKEND / "core/schema/preserved062/overlay",
    BACKEND / "core/schema/preserved065/overlay",
    BACKEND / "core/schema/preserved066/overlay",
    BACKEND / "core/schema/preserved086/overlay",
    BACKEND / "core/schema/preserved090/overlay",
    BACKEND / "core/schema/preserved104/overlay",
    BACKEND / "core/schema/preserved119/overlay",
)


def generate() -> dict[str, object]:
    entries: list[dict[str, object]] = []
    for path in sorted(BACKEND.rglob("*.py")):
        if any(bundle in path.parents for bundle in PRESERVED_BUNDLES):
            continue
        entries.extend(scan_file(path))
    return {
        "schema_version": 1,
        "patterns": [
            "audited-text-sql",
            "delete-json-extraction",
            "sqlite3",
            "PRAGMA",
            "check_same_thread",
            "qmark-parameter",
            "last_insert_rowid",
            "lastrowid",
        ],
        "entries": entries,
    }


def serialized_inventory() -> str:
    return json.dumps(generate(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    generated = serialized_inventory()
    if args.write:
        INVENTORY.write_text(generated, encoding="utf-8")
        print(f"wrote {INVENTORY.relative_to(ROOT)}")
        return 0
    if not INVENTORY.is_file() or INVENTORY.read_text(encoding="utf-8") != generated:
        raise SystemExit(
            "SQLite compatibility inventory is stale; review changes and run "
            "python3 -m ops.database_parity.sqlite_compatibility_inventory --write"
        )
    print(f"SQLite compatibility inventory PASS: {len(generate()['entries'])} sites")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
