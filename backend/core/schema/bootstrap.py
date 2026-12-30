"""Single schema-mutating startup path shared by container and tests."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from core.base import Base
from core.audit_integrity import install_sqlite
from core.schema.migrator import (
    MIGRATION_TABLE,
    apply_dedicated_python_migration,
    apply_migration_file,
    apply_python_migration,
    apply_publication_migration_group,
    ensure_ledger,
    acquire_schema_writer_lock,
)


RAW_REQUIRED_TABLES = frozenset(
    {
        "traceability_records", "traceability_policies",
        "traceability_field_definitions", "traceability_field_values", "traceability_certificate_layouts", "filament_corrections", "plate_plans",
        "audit_actor_erasures",
        "spool_purchase_evidence",
        "cost_global_order_origins",
        "cost_global_origin_exclusions",
        "power_target_operations",
        "power_operation_observations",
        "quiet_hours_deferred_deliveries",
        "timelapse_capture_tenancy",
        "alert_outbox",
        "job_summary_outbox", "stock_snapshots", "job_timeline_events", "timeline_writer_state",
        "production_recipes", "production_acceptances", "production_stock_additions",
        "inventory_repairs",
        "cost_identities",
        "cost_order_memberships",
        "cost_job_bindings",
        "cost_attempt_bindings",
        "cost_obligations",
        "cost_attempt_participation",
        "finance_currency_settings",

        "active_sessions",
        "ams_telemetry",
        "ams_read_generations",
        "ams_current_reads",
        "ams_report_packets",
        "ams_report_trays",
        "api_tokens",
        "biometric_tokens",
        "hms_error_history",
        "idempotency_keys",
        "education_audit_events",
        "education_cost_center_grants",
        "education_cost_center_printers",
        "education_cost_centers",
        "education_commands",
        "education_notification_outbox",
        "education_monitor_claims",
        "education_rate_counters",
        "education_storage_accounts",
        "education_submissions",
        "education_upload_operations",
        "classroom_connections",
        "classroom_oauth_states",
        "classroom_course_mappings",
        "classroom_roster_identities",
        "login_attempts",
        "mfa_enrollments",
        "mfa_recovery_codes",
        "mfa_code_attempts",
        "spool_weight_readings",
        "model_revisions",
        "oidc_auth_codes",
        "oidc_config",
        "oidc_pending_states",
        "password_reset_tokens",
        "print_archives",
        "filament_delivery_outbox",
        "timelapse_retirements",
        "timelapse_ownership_anchors",
        "timelapse_retirement_objects",
        "timelapse_retirement_parents",
        "timelapse_retirement_quarantine",
        "timelapse_retirement_moves",
        "timelapse_retirement_unlinks",
        "timelapse_media_lifetimes",
        "timelapse_media_versions",
        "timelapse_frame_namespaces",
        "timelapse_frame_bindings",
        "timelapse_publications",
        "timelapse_leftovers",
        "timelapse_publication_facts",
        "timelapse_retained_versions",
        "timelapse_retirement_lifetime_bindings",
        "timelapse_retirement_members",
        "timelapse_retirement_container_receipts",
        "print_files",
        "print_jobs",
        "printer_profiles",
        "printer_profile_revisions",
        "printer_telemetry",
        "projects",
        "push_devices",
        "quiet_hours_digest_sends",
        "quiet_hours_org_digest_sends",
        "quota_usage",
        "report_schedules",
        "token_blacklist",
        "users",
        "webhooks",
        "ws_events",
        "controlled_audiences", "controlled_audience_members", "controlled_files", "controlled_jobs", "controlled_job_tombstones", "job_id_high_water", "controlled_retention_clocks",
    }
)

# Current raw inventory is literal: historical package import must not execute
# a newer migration helper before selecting its closed source contract.
POWER_OPERATION_COLUMNS = tuple("operation_nonce request_nonce owner_nonce printer_id target_key config_key destination_key purpose physical_job_id scheduled_job_id observation_key actor_user_id auth_kind authority_key state revision created_at changed_at command_started_at release_pending_at completed_at outcome cleanup_reason attested_by attested_by_name attested_at".split())

RAW_REQUIRED_TABLES = RAW_REQUIRED_TABLES | frozenset({'education_memberships', 'dispatch_recovery_history', 'terminal_filament_measurements', 'filament_cost_events', 'tray_confirmations', 'audit_chain_state', 'audit_siem_gaps', 'audit_siem_destinations', 'audit_siem_outbox', 'audit_integrity_status', 'audit_redactions', 'audit_retention_checkpoints'}) | frozenset({'education_trainings', 'education_training_records'})

RAW_REQUIRED_COLUMNS = {
    "traceability_records": frozenset("job_id attempt snapshot snapshot_sha256 captured_at inspection_result inspection_notes inspected_by inspected_at delivered_by delivered_at".split()),
    "traceability_field_definitions": frozenset("owner_id org_id field_key label kind choices required position retired".split()),
    "traceability_field_values": frozenset("job_id attempt owner_id field_key label kind value entered_by entered_at".split()),
    "plate_plans": frozenset("id org_id name printer_id printer_model bed_x_mm bed_y_mm spacing_mm margin_mm items_json layout_json revision created_by_user_id created_at updated_at".split()),
    "filament_corrections": frozenset("id archive_id print_job_id print_birth_nonce usage_id recorded_usage_id spool_id grams_recorded grams_corrected balance_changed note corrected_by_user_id corrected_at undone_at undone_by_user_id original_consumption original_total".split()),
    "traceability_certificate_layouts": frozenset("owner_id org_id sections".split()),
    "traceability_policies": frozenset("owner_id org_id target_kind target_key required".split()),
    "job_id_high_water": frozenset({"singleton", "high_water"}), "controlled_job_tombstones": frozenset({"job_id", "audience_id", "label", "printer_tag", "retention_days", "marked_at", "created_at", "audit_max_id", "rule_index", "purge_previewed_at", "retention_initial_days", "retention_changes"}), "controlled_retention_clocks": frozenset({"resource_type", "resource_id", "marked_at", "initial_days", "changes", "released_at"}),
    "controlled_audiences": frozenset({"id", "name", "created_by"}), "controlled_audience_members": frozenset({"audience_id", "user_id"}), "controlled_files": frozenset({"file_id", "label", "audience_id", "printer_tag", "retention_days", "reason", "changed_by", "marked_at", "purge_previewed_at"}),
    "controlled_jobs": frozenset({"job_id", "label", "audience_id", "printer_tag", "retention_days", "reason", "changed_by", "marked_at", "purge_previewed_at"}),
    "job_summary_outbox": frozenset("print_attempt_uid attempt_birth job_id printer_id org_id outcome observed_at delivery_state".split()),
    "stock_snapshots": frozenset("owner_scope owner_key variation location quantity calculated_at read_at".split()),
    "job_timeline_events": frozenset("id job_id print_attempt_uid printer_id org_id kind code detail actor_user_id actor_token_id occurred_at recorded_at".split()),
    "timeline_writer_state": frozenset("process_id started_at clean_shutdown last_drained_at drop_epoch error_epoch printer_ids epoch_history".split()),
    "inventory_repairs": frozenset("event_id spool_id actor_id action before_json after_json created_at".split()),
    "production_recipes": frozenset("id owner definition".split()),
    "production_acceptances": frozenset("id owner job_uid claim_token recipe_id request_hash definition".split()),
    "production_stock_additions": frozenset("id owner receipt_id destination request_body state attempts".split()),
    "power_target_operations": frozenset(POWER_OPERATION_COLUMNS),
    "power_operation_observations": frozenset({"operation_nonce", "host_boot_id", "first_seen_boottime_ns"}),
    "cost_global_order_origins": frozenset("order_uid resource_kind owner_scope owner_key origin_nonce proof_kind recorded_at".split()),
    "cost_global_origin_exclusions": frozenset("order_uid resource_kind owner_scope owner_key".split()),
    "spool_purchase_evidence": frozenset("evidence_nonce spool_uid birth_nonce resource_kind owner_scope owner_key revision currency price_decimal net_weight_g_decimal weight_basis provenance recorded_at".split()),
    "audit_actor_erasures": frozenset({"user_id", "erased_at"}),
    "audit_logs": frozenset({"actor_user_id", "actor_username", "actor_auth_kind", "prev_hash", "row_hash", "chain_seq", "hash_salt"}),
    "audit_redactions": frozenset("row_id record_id evidence".split()),
    "audit_retention_checkpoints": frozenset("first_seq evidence".split()),
    "audit_siem_gaps": frozenset("gap_id first_id last_id skipped closed".split()),
    "audit_chain_state": frozenset("id genesis head_hash head_seq siem_until".split()),
    "audit_siem_destinations": frozenset("id name kind endpoint secret enabled tls last_error last_success ca_bundle next_attempt failures lease_until lease_token".split()),
    "audit_siem_outbox": frozenset("destination_id audit_id attempts next_attempt lease_until lease_token".split()),
    "audit_integrity_status": frozenset("id checked_at result".split()),
    "cost_identities": frozenset("identity_uid resource_kind resource_id owner_scope owner_key".split()),
    "cost_order_memberships": frozenset("child_uid child_kind order_uid order_kind owner_scope owner_key".split()),
    "cost_job_bindings": frozenset("job_uid job_kind order_uid item_uid item_kind owner_scope owner_key".split()),
    "cost_attempt_bindings": frozenset("attempt_uid attempt_kind job_uid order_uid item_uid owner_scope owner_key".split()),
    "cost_obligations": frozenset("obligation_uid order_uid order_kind item_uid item_kind owner_scope owner_key source_uid source_kind allocation_key obligation_kind required_quantity evidence_state evidence_reason".split()),
    "cost_attempt_participation": frozenset("attempt_uid attempt_kind obligation_uid owner_scope owner_key state reason".split()),
    "finance_currency_settings": frozenset("owner_scope owner_key currency".split()),
    # Post-027 032: on its own MetaData (core/quiet_hours_deferral_schema.py), so listed here
    # for validation and the backup inventory.
    "timelapse_capture_tenancy": frozenset("operation_id captured_single_tenant created_at".split()),
    "alert_outbox": frozenset("id job_id alert_kind actor_user_id attempts created_at".split()),
    "quiet_hours_deferred_deliveries": frozenset("id user_id org_id scope_key channel alert_type severity title message printer_id job_id spool_id state outcome_reason created_at delivered_at".split()),

    "ams_read_generations": frozenset("generation_id printer_id owner_org_id configuration_key runtime_incarnation started_at state completed_at invalidated_at".split()),
    "ams_current_reads": frozenset("printer_id generation_id runtime_incarnation".split()),
    "ams_report_packets": frozenset("packet_sequence packet_id generation_id received_at receipt_provenance".split()),
    "ams_report_trays": frozenset("packet_sequence slot_number unit_id tray_id material material_state mechanically_ready".split()),
    "timelapse_ownership_anchors": frozenset("operation_id timelapse_id printer_id scheduled_job_id filename owner_state owner_org_id ownership_source print_file_id education_submission_id capture_printer_org_id capture_printer_shared created_at".split()),
    "timelapse_retirements": frozenset("operation_id timelapse_id printer_id owner_state owner_org_id filename root_device root_inode state revision reason_code created_at completed_at".split()),
    "timelapse_retirement_objects": frozenset("operation_id object_index relative_path kind device inode uid gid mode link_count byte_count mtime_ns ctime_ns state quarantine_name reason_code".split()),
    "timelapse_retirement_parents": frozenset("operation_id relative_path device inode uid gid mode".split()),
    "timelapse_retirement_quarantine": frozenset("operation_id device inode uid gid mode".split()),
    "timelapse_retirement_unlinks": frozenset("operation_id object_index phase".split()),
    "timelapse_media_lifetimes": frozenset("lifetime_nonce original_timelapse_id original_printer_id root_device root_inode root_uid root_gid root_mode created_at".split()),
    "timelapse_media_versions": frozenset("version_nonce lifetime_nonce".split()),
    "timelapse_frame_namespaces": frozenset("namespace_id lifetime_nonce relative_path phase device inode uid gid mode created_at retiring_reason".split()),
    "timelapse_frame_bindings": frozenset("lifetime_nonce namespace_id next_number".split()),
    "timelapse_leftovers": frozenset("id timelapse_id version_nonce relative_path byte_count reason state actor_id created_at".split()),
    "timelapse_publications": frozenset("operation_id source_nonce source_lifetime recipe_version encode_fps speed_numerator speed_denominator trim_start trim_end kind source_timelapse_id source_printer_id source_filename source_status source_preclaim_status actor_id frame_namespace_id frame_number payload_byte_count payload_digest_sha256 private_directory private_name destination_path result_nonce result_lifetime result_tid phase state revision reason_code published_ctime_ns created_at completed_at abandoned_reason abandoned_at".split()),
    "timelapse_publication_facts": frozenset("operation_id role relative_path kind device inode uid gid mode link_count byte_count mtime_ns ctime_ns digest_sha256".split()),
    "timelapse_retained_versions": frozenset("version_nonce lifetime_nonce retained_by_operation filename state retire_operation_id".split()),
    "timelapse_retirement_lifetime_bindings": frozenset("operation_id version_nonce lifetime_nonce phase object_count created_at sealed_at".split()),
    "timelapse_retirement_members": frozenset("operation_id object_index role version_nonce retained_version_nonce namespace_id publication_id fact_role fact_path".split()),
    "timelapse_retirement_container_receipts": frozenset("operation_id object_index role phase completed_at".split()),
    "timelapse_retirement_moves": frozenset("operation_id object_index kind digest_sha256 phase verified_ctime_ns".split()),
    "active_sessions": frozenset("id user_id token_jti ip_address user_agent created_at last_seen_at".split()),
    "ams_telemetry": frozenset("id printer_id ams_unit humidity temperature recorded_at humidity_percent dry_status dry_minutes_left dry_target_temp dry_filament".split()),
    "api_tokens": frozenset("id user_id name token_hash token_prefix scopes expires_at last_used_at created_at arrival printer_id cost_center_id drop_folder drop_hold".split()),
    "groups": frozenset("id name description owner_id created_at updated_at is_org branding_json settings_json".split()),
    "hms_error_history": frozenset("id printer_id code message severity source occurred_at".split()),
    "idempotency_keys": frozenset("key user_id method path request_hash auth_fingerprint state response_status response_body response_media_type created_at updated_at".split()),
    "spool_weight_readings": frozenset("id spool_id kind printer_id grams recorded_at".split()),
    "mfa_code_attempts": frozenset("user_id failure_times".split()),
    "mfa_recovery_codes": frozenset("id user_id code_salt code_hash created_at used_at".split()),
    "mfa_enrollments": frozenset("jti user_id expires_at state encrypted_pending_secret created_at consumed_at".split()),
    "login_attempts": frozenset("id ip username attempted_at success".split()),
    "model_revisions": frozenset("id model_id revision_number file_path changelog uploaded_by created_at".split()),
    "oidc_auth_codes": frozenset("code access_token expires_at".split()),
    "oidc_config": frozenset("id display_name client_id client_secret_encrypted tenant_id discovery_url scopes auto_create_users default_role default_group_id provider_type allowed_domains is_enabled created_at updated_at".split()),
    "oidc_pending_states": frozenset("state expires_at nonce".split()),
    "password_reset_tokens": frozenset("id user_id token expires_at used".split()),
    "print_archives": frozenset("id job_id print_job_id printer_id user_id print_name status started_at completed_at actual_duration_seconds filament_used_grams cost_estimate thumbnail_b64 file_path notes created_at tags plate_count plate_thumbnails print_file_id project_id energy_kwh energy_cost consumption_json file_hash".split()),
    "print_files": frozenset("id filename original_filename project_name print_time_seconds total_weight_grams layer_count layer_height nozzle_diameter printer_model supports_used bed_type filaments_json thumbnail_b64 mesh_data model_id job_id uploaded_at stored_path filament_weight_grams bed_x_mm bed_y_mm compatible_api_types file_hash plate_count org_id created_by storage_bytes blob_state compatibility_facts_json".split()),
    "print_jobs": frozenset("id printer_id job_id filename job_name started_at ended_at status progress_percent remaining_minutes total_layers current_layer bed_temp_target nozzle_temp_target filament_slots error_code scheduled_job_id created_at model_revision_id".split()),
    "printer_profile_revisions": frozenset("id profile_id revision_number raw_content file_format slicer category changelog created_by created_at".split()),
    "printer_profiles": frozenset("id created_by printer_id org_id name description slicer category file_format filament_type raw_content is_shared is_default tags last_applied_at last_applied_printer_id created_at updated_at".split()),
    "printer_telemetry": frozenset("id printer_id bed_temp nozzle_temp bed_target nozzle_target fan_speed recorded_at".split()),
    "projects": frozenset("id created_by org_id name description color status expected_parts created_at updated_at".split()),
    "quiet_hours_digest_sends": frozenset("id user_id org_id window_ended_at sent_at delivery_status scope_key".split()),
    "quiet_hours_org_digest_sends": frozenset("id org_id window_ended_at sent_at delivery_status scope_key".split()),
    "quota_usage": frozenset("id user_id period_key grams_used hours_used jobs_used updated_at".split()),
    "report_schedules": frozenset("id name report_type frequency recipients filters is_active next_run_at last_run_at created_by created_at".split()),
    "token_blacklist": frozenset("jti expires_at".split()),
    "users": frozenset("id username email password_hash role is_active last_login created_at oidc_subject oidc_provider oidc_issuer mfa_enabled mfa_secret mfa_last_totp_step quota_grams quota_hours quota_jobs quota_period theme_json group_id".split()),
    "webhooks": frozenset("id name url webhook_type alert_types is_enabled created_at updated_at".split()),
    "ws_events": frozenset("id event_type data created_at".split()),
    "education_cost_centers": frozenset("id org_id name_key code_key display_name code description state revision created_by created_at updated_at".split()),
    "education_cost_center_grants": frozenset("id org_id cost_center_id user_id role state granted_by granted_at revoked_by revoked_at".split()),
    "education_cost_center_printers": frozenset("id org_id cost_center_id printer_id state granted_by granted_at revoked_by revoked_at".split()),
    "education_commands": frozenset("org_id actor_kind actor_id action command_id request_hash state result_json created_at completed_at".split()),
    "education_upload_operations": frozenset("operation_id org_id user_id state reserved_bytes accounted_bytes expected_bytes expected_hash staging_path final_path cleanup_path reservation_released_at purge_requested_at purged_at lease_owner lease_expires_at created_at updated_at".split()),
    "education_submissions": frozenset("id org_id operation_id job_id print_file_id model_id cost_center_id submitted_by approved_printer_id approved_by status lifecycle_revision compatibility_engine_version created_at updated_at".split()),
    "education_audit_events": frozenset("event_id org_id actor_kind actor_id action command_id request_hash resource_type resource_id cost_center_id lifecycle_revision details_json result_json created_at".split()),
    "education_notification_outbox": frozenset("id event_id org_id recipient_user_id state available_at lease_owner lease_expires_at attempt_count last_error delivered_at created_at".split()),
    "education_monitor_claims": frozenset("claim_id org_id submission_id job_id printer_id authority_revision token_digest state created_at updated_at".split()),
    "education_rate_counters": frozenset("org_id scope_kind scope_id user_id bucket_kind bucket_start attempt_count updated_at".split()),
    "education_storage_accounts": frozenset("org_id scope_kind scope_id user_id reserved_bytes accounted_bytes revision updated_at".split()),
    "classroom_connections": frozenset("org_id client_id client_secret_encrypted allowed_domains account_subject account_email granted_scopes refresh_token_encrypted access_token_encrypted access_token_expires_at state last_success_at last_error_code created_by created_at updated_at".split()),
    "classroom_oauth_states": frozenset("state org_id admin_id code_verifier_encrypted redirect_uri expires_at created_at".split()),
    "classroom_course_mappings": frozenset("id org_id provider_course_id cost_center_id course_name course_section course_state last_imported_at created_at updated_at".split()),
    "classroom_roster_identities": frozenset("id org_id user_id provider_user_id normalized_email state last_seen_at created_at updated_at".split()),
}

# This migration references the raw-SQL Education schema created by the
# dedicated tenant-integrity migration below. Keep its stable migration ID,
# but apply it only after that dependency exists. Existing SQLite ledgers that
# already recorded the file remain idempotent.
POST_EDUCATION_SQL_MIGRATIONS = frozenset(
    {"modules/organizations/migrations/003_google_classroom.sql"}
)


for _economic_table in ('orders', 'order_items', 'jobs'):
    RAW_REQUIRED_COLUMNS[_economic_table] = RAW_REQUIRED_COLUMNS.get(_economic_table, frozenset()) | frozenset({'economic_uid'})
for _source_table in ('spools', 'print_jobs'):
    RAW_REQUIRED_COLUMNS[_source_table] = RAW_REQUIRED_COLUMNS.get(_source_table, frozenset()) | frozenset({'economic_uid', 'economic_birth_nonce'})
RAW_REQUIRED_COLUMNS['dispatch_recovery_history'] = frozenset('id created_at audit_id actor_id actor_identity owner_org_id charged_org_id printer_id job_id attempt_handle snapshot_handle decision reason_category facts'.split())
RAW_REQUIRED_TABLES = RAW_REQUIRED_TABLES | frozenset({'dispatch_recovery_global_history', 'print_filament_evidence', 'print_attempt_evidence', 'plug_energy_open'})
RAW_REQUIRED_COLUMNS['spool_usage'] = RAW_REQUIRED_COLUMNS.get('spool_usage', frozenset()) | {'charged_printer_id'}
RAW_REQUIRED_COLUMNS['print_archives'] |= {'deleted_printer_name'}
RAW_REQUIRED_COLUMNS['print_jobs'] |= {'completed_counted_at', 'printer_name', 'deleted_printer_org_id', 'deleted_printer_public', 'legacy_tray_id_cutoff', 'archive_deleted_at'}
RAW_REQUIRED_TABLES |= frozenset({'printer_firmware', 'timelapse_removal_confirmations', 'printer_availability'})
RAW_REQUIRED_COLUMNS['timelapse_removal_confirmations'] = frozenset('id root_device root_inode live_inode live_uid live_gid live_mode locks_inode actor_id confirmed_at superseded_at pending'.split())
RAW_REQUIRED_TABLES |= frozenset({'plug_energy_reading'})
RAW_REQUIRED_TABLES |= frozenset({'power_circuits', 'power_circuit_printers'})
RAW_REQUIRED_COLUMNS['power_circuits'] = frozenset('id name limit_watts created_at updated_at updated_by'.split())
RAW_REQUIRED_COLUMNS['power_circuit_printers'] = frozenset('printer_id circuit_id print_watts'.split())
RAW_REQUIRED_TABLES |= frozenset({'printer_pause_log'})
RAW_REQUIRED_COLUMNS['printer_pause_log'] = frozenset('id printer_id kind occurred_at gap_before print_job_id process'.split())
RAW_REQUIRED_COLUMNS['printers'] = frozenset({'plug_energy_source'})
RAW_REQUIRED_COLUMNS['plug_energy_reading'] = frozenset('printer_id source broker total_kwh power_w meter_epoch observed_at'.split())
RAW_REQUIRED_COLUMNS['printer_availability'] = frozenset('printer_id enabled runs_past_end weekly updated_at updated_by'.split())
RAW_REQUIRED_COLUMNS['printer_firmware'] = frozenset('printer_id first_seen_at version last_seen_at new_version'.split())
RAW_REQUIRED_TABLES |= frozenset({'timelapse_archive_copies', 'library_folders', 'library_folder_files'})
RAW_REQUIRED_COLUMNS['library_folders'] = frozenset('id name relpath org_id excludes created_at updated_at'.split())
RAW_REQUIRED_COLUMNS['library_folder_files'] = frozenset('id folder_id relpath print_file_id size mtime_ns added_at'.split())
RAW_REQUIRED_COLUMNS['timelapse_archive_copies'] = frozenset('nonce timelapse_id digest byte_count relative_name temporary_name phase reason attempts next_attempt_at created_at updated_at verified_at original original_changed_at'.split())
RAW_REQUIRED_TABLES |= frozenset({'store_order_lines', 'store_sync_state'})
RAW_REQUIRED_COLUMNS['store_order_lines'] = frozenset('id owner channel external_order_id external_line_id order_name ordered_at fulfilment_status shipping_method variant_id sku title quantity state order_id created_at'.split())
RAW_REQUIRED_COLUMNS['store_sync_state'] = frozenset('owner channel last_attempt_at last_success_at last_error_code failures next_attempt_at'.split())
RAW_REQUIRED_COLUMNS['plug_energy_open'] = frozenset('printer_id print_job_id plug_fingerprint meter_epoch start_kwh started_at end_claimed_at end_kwh'.split())
RAW_REQUIRED_COLUMNS['print_attempt_evidence'] = frozenset('id print_job_id print_birth_nonce kind slot payload recorded_at'.split())
RAW_REQUIRED_COLUMNS['print_filament_evidence'] = frozenset('id print_job_id print_birth_nonce kind claim source usage_id spool_id grams used_at reason recorded_at'.split())
RAW_REQUIRED_COLUMNS['dispatch_recovery_global_history'] = frozenset('id created_at audit_id actor_id actor_identity printer_id job_id attempt_handle snapshot_handle decision reason_category facts'.split())
RAW_REQUIRED_COLUMNS['terminal_filament_measurements'] = frozenset('observation_id attempt_uid attempt_birth owner_scope owner_key order_uid item_uid allocation_key outcome measurement_basis measured_grams reported_value reconciliation_reason snapshot_json created_at'.split())
RAW_REQUIRED_COLUMNS['filament_cost_events'] = frozenset('event_id observation_id revision expected_revision audit_reason spool_uid purchase_evidence_nonce currency amount_decimal reason calculation_version created_at'.split())
RAW_REQUIRED_COLUMNS['education_trainings'] = frozenset('id org_id cost_center_id school_wide name description scope_kind scope_value quiz_json pass_mark instructor_required expiry_days active revision edit_version created_by created_at'.split())
RAW_REQUIRED_COLUMNS['education_training_records'] = frozenset('training_id org_id user_id training_revision quiz_attempts failed_attempts cooldown_until quiz_score quiz_passed_at instructor_id instructor_at completed_at expires_at revoked_at'.split())
RAW_REQUIRED_TABLES |= frozenset({'education_term_policies', 'education_term_cleanup', 'education_erasure_pending'})
RAW_REQUIRED_COLUMNS['education_term_policies'] = frozenset('id org_id cost_center_id name starts_at ends_at files_days timelapses_days thumbnails_days portfolio_days created_by created_at'.split())
RAW_REQUIRED_COLUMNS['education_erasure_pending'] = frozenset({'user_id', 'identifiers_json'})
RAW_REQUIRED_COLUMNS['education_term_cleanup'] = frozenset('term_id submission_id kind state updated_at'.split())
RAW_REQUIRED_COLUMNS['filament_delivery_outbox'] = frozenset(
    'id print_job_id spool_id spoolman_spool_id grams_used state attempt_started_at outcome_reason created_at updated_at usage_id attempts next_attempt_at legacy legacy_hold upstream_used_before spool_birth_nonce server_id orphan_resend'.split())
RAW_REQUIRED_COLUMNS['tray_confirmations'] = frozenset('state_id slot_id decision spool_id previous_spool_id'.split())
RAW_REQUIRED_COLUMNS['education_classes'] = frozenset('id org_id cost_center_id title term state revision created_by created_at'.split())
RAW_REQUIRED_COLUMNS['education_assignments'] = frozenset('id org_id class_id title brief due_at max_print_seconds max_material_grams allowed_materials submission_quota auto_print_seconds auto_material_grams auto_printer_ids authorized_by state revision created_at'.split())
RAW_REQUIRED_COLUMNS['education_assignment_submissions'] = frozenset('submission_id org_id assignment_id feedback grade learning_status reviewed_by revision first_approved_at attached_at updated_at'.split())
RAW_REQUIRED_COLUMNS['education_assessment_revisions'] = frozenset('id submission_id org_id revision reviewed_by old_grade new_grade old_feedback new_feedback old_learning_status new_learning_status created_at'.split())
RAW_REQUIRED_COLUMNS['education_program_marks'] = frozenset('class_id org_id user_id participant concentrator marked_by revision updated_at'.split())
RAW_REQUIRED_COLUMNS['education_instructor_hours'] = frozenset('id class_id org_id instructor_id activity_date hours approved_by revision updated_at'.split())
RAW_REQUIRED_TABLES = RAW_REQUIRED_TABLES | frozenset(('education_program_marks', 'education_instructor_hours'))
RAW_REQUIRED_TABLES = RAW_REQUIRED_TABLES | frozenset(('education_classes', 'education_assignments', 'education_assignment_submissions', 'education_assessment_revisions'))

RAW_REQUIRED_COLUMNS['education_roster_connections'] = frozenset('id org_id provider enabled revision config_encrypted tokens_encrypted created_by connected_by'.split())
RAW_REQUIRED_COLUMNS['education_roster_courses'] = frozenset('connection_id org_id course_id class_id'.split())
RAW_REQUIRED_COLUMNS['education_roster_identities'] = frozenset('connection_id org_id subject user_id'.split())
RAW_REQUIRED_COLUMNS['education_roster_grant_links'] = frozenset('connection_id org_id subject user_id'.split())
RAW_REQUIRED_COLUMNS['education_roster_tombstones'] = frozenset('connection_id subject_hash'.split())
RAW_REQUIRED_COLUMNS['education_roster_receipts'] = frozenset('id connection_id actor_id kind payload_encrypted expires_at'.split())
RAW_REQUIRED_TABLES = RAW_REQUIRED_TABLES | frozenset(('education_roster_connections', 'education_roster_courses', 'education_roster_identities', 'education_roster_grant_links', 'education_roster_tombstones', 'education_roster_receipts'))
RAW_REQUIRED_COLUMNS['education_memberships'] = frozenset({'user_id','org_id','retained_at','ended_at'})
RAW_REQUIRED_COLUMNS['orders'] |= frozenset({'economic_global_origin_nonce'})
RAW_REQUIRED_COLUMNS['spools'] |= frozenset({'purchase_evidence_nonce','purchase_revision'})
RAW_REQUIRED_COLUMNS['cost_source_lifetimes'] = frozenset({'birth_nonce','resource_kind','resource_id','state','identity_uid','owner_scope','owner_key','job_uid','order_uid','item_uid','attempt_uid'})


def import_all_models() -> None:
    import core.models  # noqa: F401
    import core.dispatch_claim_schema  # noqa: F401
    import core.dispatch_receipt_schema  # noqa: F401
    import core.recipe_configuration_schema  # noqa: F401
    import core.dispatch_sender_schema  # noqa: F401
    import modules.archives.models  # noqa: F401
    import modules.inventory.models  # noqa: F401
    import modules.jobs.models  # noqa: F401
    import modules.models_library.models  # noqa: F401
    import modules.notifications.models  # noqa: F401
    import modules.orders.models  # noqa: F401
    import modules.organizations.branding  # noqa: F401
    import modules.printers.models  # noqa: F401
    import modules.push.models  # noqa: F401
    import modules.system.models  # noqa: F401
    import modules.vision.models  # noqa: F401


def configure_orm() -> None:
    """Daemon startup: map every model before any worker thread touches the ORM.

    A monitor process imports only what it uses; the first ORM use of a class whose
    relationships name an unimported model fails mapper configuration for the whole
    registry, and that cannot be repaired without a restart.
    """
    import_all_models()
    from sqlalchemy.orm import configure_mappers
    configure_mappers()


def migration_files(backend_root: Path) -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    core_dir = backend_root / "core" / "migrations"
    for path in sorted(core_dir.glob("*.sql")):
        files.append((path.relative_to(backend_root).as_posix(), path))
    modules_dir = backend_root / "modules"
    for module_dir in sorted(modules_dir.iterdir()):
        migration_dir = module_dir / "migrations"
        if not migration_dir.is_dir():
            continue
        for path in sorted(migration_dir.glob("*.sql")):
            migration_id = path.relative_to(backend_root).as_posix()
            if migration_id not in POST_EDUCATION_SQL_MIGRATIONS:
                files.append((migration_id, path))
    return files


def post_education_migration_files(backend_root: Path) -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    for migration_id in sorted(POST_EDUCATION_SQL_MIGRATIONS):
        path = backend_root / migration_id
        if not path.is_file():
            raise RuntimeError(f"Required post-Education migration is missing: {migration_id}")
        files.append((migration_id, path))
    return files


def _orm_manifest() -> dict[str, list[str]]:
    return {
        table.name: sorted(column.name for column in table.columns)
        for table in sorted(Base.metadata.tables.values(), key=lambda item: item.name)
    }


def _orm_checksum() -> str:
    payload = json.dumps(_orm_manifest(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


CURRENT_ORM_BASELINE = "plug_wake_failed_120"

# Post-027 migrations, applied in this order on the current path only. Each must be
# additive and must never fail because of existing user data (data-dependent
# invariants belong in the application layer). Historical PostgreSQL archives are
# staged by core/schema/preserved029 and then upgraded through this list.
# Procedure: docs/SCHEMA_MIGRATIONS.md.
POST027_MIGRATIONS = (
    ("python:032-quiet-hours-deferred-deliveries", "core.schema.migrations.032_quiet_hours_deferred_deliveries"),
    ("python:033-timelapse-capture-tenancy", "core.schema.migrations.033_timelapse_capture_tenancy"),
    ("python:034-alert-outbox", "core.schema.migrations.034_alert_outbox"),
    ("python:035-production-acceptance", "core.schema.migrations.035_production_acceptance"),
    ("python:036-ctec-pilot", "core.schema.migrations.036_ctec_pilot"),
    ("python:037-education-memberships", "core.schema.migrations.037_education_memberships"),
    ("python:038-dispatch-recovery", "core.schema.migrations.038_dispatch_recovery"),
    ("python:039-measured-filament", "core.schema.migrations.039_measured_filament"),
    ("python:040-job-foundation", "core.schema.migrations.040_job_foundation"),
    ("python:041-inventory-color", "core.schema.migrations.041_inventory_color"),
    ("python:042-dispatch-capability", "core.schema.migrations.042_dispatch_capability"),
    ("python:043-recipe-configuration", "core.schema.migrations.043_recipe_configuration"),
    ("python:044-spool-tray-uuid", "core.schema.migrations.044_spool_tray_uuid"),
    ("python:045-pause-cancel-alerts", "core.schema.migrations.045_pause_cancel_alerts"),
    ("python:046-tray-identity", "core.schema.migrations.046_tray_identity"),
    ("python:047-audit-integrity", "core.schema.migrations.047_audit_integrity"),
    ("python:048-training-signoff", "core.schema.migrations.048_training_signoff"),
    ("python:049-education-classes", "core.schema.migrations.049_education_classes"),
    ("python:050-education-program-reports", "core.schema.migrations.050_education_program_reports"),
    ("python:051-roster-sync", "core.schema.migrations.051_roster_sync"),
    ("python:052-traceability", "core.schema.migrations.052_traceability"),
    ("python:053-term-retention", "core.schema.migrations.053_term_retention"),
    ("python:054-controlled-parts", "core.schema.migrations.054_controlled_parts"),
    ("python:055-controlled-history", "core.schema.migrations.055_controlled_history"),
    ("python:056-dispatch-recovery-global", "core.schema.migrations.056_dispatch_recovery_global"),
    ("python:057-slot-feed-policy", "core.schema.migrations.057_slot_feed_policy"),
    ("python:058-filament-catalogue", "core.schema.migrations.058_filament_catalogue"),
    ("python:059-six-materials", "core.schema.migrations.059_six_materials"),
    ("python:060-print-files-stored-path-index", "core.schema.migrations.060_print_files_stored_path_index"),
    ("python:061-print-filament-evidence", "core.schema.migrations.061_print_filament_evidence"),
    ("python:062-ams-humidity-percent", "core.schema.migrations.062_ams_humidity_percent"),
    ("python:063-mfa-recovery-codes", "core.schema.migrations.063_mfa_recovery_codes"),
    ("python:064-mfa-code-attempts", "core.schema.migrations.064_mfa_code_attempts"),
    ("python:065-mfa-last-totp-step", "core.schema.migrations.065_mfa_last_totp_step"),
    ("python:066-maintenance-task-targets", "core.schema.migrations.066_maintenance_task_targets"),
    ("python:067-printer-offline-alert", "core.schema.migrations.067_printer_offline_alert"),
    ("python:068-maintenance-intervals", "core.schema.migrations.068_maintenance_intervals"),
    ("python:069-alert-send-claims", "core.schema.migrations.069_alert_send_claims"),
    ("python:070-printer-delete-history", "core.schema.migrations.070_printer_delete_history"),
    ("python:071-spool-weight-readings", "core.schema.migrations.071_spool_weight_readings"),
    ("python:072-filament-record", "core.schema.migrations.072_filament_record"),
    ("python:073-spoolman-filament-id", "core.schema.migrations.073_spoolman_filament_id"),
    ("python:074-open-catalogue", "core.schema.migrations.074_open_catalogue"),
    ("python:075-custom-fields", "core.schema.migrations.075_custom_fields"),
    ("python:076-spool-tags", "core.schema.migrations.076_spool_tags"),
    ("python:077-label-designs", "core.schema.migrations.077_label_designs"),
    ("python:078-job-not-before-printer-bed-clear", "core.schema.migrations.078_job_not_before_printer_bed_clear"),
    ("python:079-slicer-arrival", "core.schema.migrations.079_slicer_arrival"),
    ("python:080-first-layer-done-alert", "core.schema.migrations.080_first_layer_done_alert"),
    ("python:081-serial-sequences", "core.schema.migrations.081_serial_sequences"),
    ("python:082-automation-hooks", "core.schema.migrations.082_automation_hooks"),
    ("python:083-label-subject", "core.schema.migrations.083_label_subject"),
    ("python:084-serial-packing", "core.schema.migrations.084_serial_packing"),
    ("python:085-printer-reservations", "core.schema.migrations.085_printer_reservations"),
    ("python:086-plate-clear-gate", "core.schema.migrations.086_plate_clear_gate"),
    ("python:087-alert-external-handoffs", "core.schema.migrations.087_alert_external_handoffs"),
    ("python:088-printer-api-type-backfill", "core.schema.migrations.088_printer_api_type_backfill"),
    ("python:089-print-attempt-evidence", "core.schema.migrations.089_print_attempt_evidence"),
    ("python:090-spoolman-delivery", "core.schema.migrations.090_spoolman_delivery"),
    ("python:091-timelapse-frame-retirement", "core.schema.migrations.091_timelapse_frame_retirement"),
    ("python:092-timelapse-publication-recovery", "core.schema.migrations.092_timelapse_publication_recovery"),
    ("python:093-print-started-alert", "core.schema.migrations.093_print_started_alert"),
    ("python:094-plug-energy-open", "core.schema.migrations.094_plug_energy_open"),
    ("python:095-ams-reported-units", "core.schema.migrations.095_ams_reported_units"),
    ("python:096-power-unsent", "core.schema.migrations.096_power_unsent"),
    ("python:097-store-orders", "core.schema.migrations.097_store_orders"),
    ("python:098-power-attested", "core.schema.migrations.098_power_attested"),
    ("python:099-timelapse-archive", "core.schema.migrations.099_timelapse_archive"),
    ("python:100-library-folders", "core.schema.migrations.100_library_folders"),
    ("python:101-ams-drying", "core.schema.migrations.101_ams_drying"),
    ("python:102-timelapse-original", "core.schema.migrations.102_timelapse_original"),
    ("python:103-printer-firmware", "core.schema.migrations.103_printer_firmware"),
    ("python:104-timelapse-removal", "core.schema.migrations.104_timelapse_removal"),
    ("python:105-pctg", "core.schema.migrations.105_pctg"),
    ("python:106-printer-availability", "core.schema.migrations.106_printer_availability"),
    ("python:107-plug-energy-source", "core.schema.migrations.107_plug_energy_source"),
    ("python:108-system-alert-type", "core.schema.migrations.108_system_alert_type"),
    ("python:109-printer-pause-log", "core.schema.migrations.109_printer_pause_log"),
    ("python:110-slot-reports", "core.schema.migrations.110_slot_reports"),
    ("python:111-traceability-fields", "core.schema.migrations.111_traceability_fields"),
    ("python:112-filament-corrections", "core.schema.migrations.112_filament_corrections"),
    ("python:113-plate-plans", "core.schema.migrations.113_plate_plans"),
    ("python:114-ams-evidence-v2", "core.schema.migrations.114_ams_evidence_v2"),
    ("python:115-drop-folders", "core.schema.migrations.115_drop_folders"),
    ("python:116-job-name-match", "core.schema.migrations.116_job_name_match"),
    ("python:117-restricted-print-names", "core.schema.migrations.117_restricted_print_names"),
    ("python:118-power-circuits", "core.schema.migrations.118_power_circuits"),
    ("python:119-printer-connection-issue", "core.schema.migrations.119_printer_connection_issue"),
    ("python:120-plug-wake-failed", "core.schema.migrations.120_plug_wake_failed"),
    ("python:121-file-print-record", "core.schema.migrations.121_file_print_record"),
    ("python:122-library-list-indexes", "core.schema.migrations.122_library_list_indexes"),
    ("python:123-archive-deleted", "core.schema.migrations.123_archive_deleted"),
)


def _recognized_orm_checksums() -> frozenset[str]:
    """Explicit build manifests, never inferred from the database being upgraded."""
    from core.schema.migrator import MigrationError

    catalog = json.loads(Path(__file__).with_name("orm_baselines.json").read_text())
    checksums = set()
    for entry in catalog.values():
        payload = json.dumps(entry["manifest"], sort_keys=True, separators=(",", ":"))
        checksum = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        if checksum != entry["checksum"]:
            raise MigrationError("Pinned ORM baseline catalog checksum mismatch")
        checksums.add(checksum)
    return frozenset(checksums)


def _validate_orm_baseline(connection) -> None:
    """Refuse unknown build/history before any schema-mutating bootstrap phase."""
    from core.schema.migrator import MigrationError

    recognized = _recognized_orm_checksums()
    catalog = json.loads(Path(__file__).with_name("orm_baselines.json").read_text())
    if _orm_checksum() != catalog[CURRENT_ORM_BASELINE]["checksum"]:
        raise MigrationError("Current ORM manifest is not pinned for this build")
    if MIGRATION_TABLE.name not in inspect(connection).get_table_names():
        return
    row = connection.execute(
        text("SELECT checksum, dialect FROM odin_schema_migrations "
             "WHERE migration_id = 'orm-baseline:1'")
    ).fetchone()
    if row and (str(row[0]) not in recognized or str(row[1]) != connection.dialect.name):
        raise MigrationError("Migration history mismatch: orm-baseline:1")


def _record_orm_baseline(connection) -> bool:
    _validate_orm_baseline(connection)
    row = connection.execute(
        text("SELECT migration_id FROM odin_schema_migrations "
             "WHERE migration_id = 'orm-baseline:1'")
    ).fetchone()
    if row:
        return False
    connection.execute(
        MIGRATION_TABLE.insert().values(
            migration_id="orm-baseline:1",
            checksum=_orm_checksum(),
            dialect=connection.dialect.name,
        )
    )
    return True


def validate_schema(connection, *, _contract=None) -> dict[str, int]:
    from core.schema.pre026_restore_contract import check_contract,inventory_for
    check_contract(_contract)
    INVENTORY = inventory_for(_contract) if _contract is not None else None
    raw_tables=RAW_REQUIRED_TABLES if _contract is None else frozenset(INVENTORY["raw_tables"])
    raw_columns=RAW_REQUIRED_COLUMNS if _contract is None else INVENTORY["raw_columns"]
    inspector = inspect(connection)
    actual_tables = set(inspector.get_table_names())
    required_tables = (
        set(Base.metadata.tables) | set(raw_tables) | {MIGRATION_TABLE.name}
    )
    missing_tables = sorted(required_tables - actual_tables)
    if missing_tables:
        raise RuntimeError("Schema validation missing tables: " + ", ".join(missing_tables))
    for table_name, required_columns in raw_columns.items():
        actual_columns = {
            item["name"] for item in inspector.get_columns(table_name)
        }
        missing_columns = sorted(required_columns - actual_columns)
        if missing_columns:
            raise RuntimeError(
                f"Schema validation missing columns on {table_name}: "
                + ", ".join(missing_columns)
            )
    for table_name, columns in _orm_manifest().items():
        actual_columns = {
            item["name"] for item in inspect(connection).get_columns(table_name)
        }
        missing_columns = sorted(set(columns) - actual_columns)
        if missing_columns:
            raise RuntimeError(
                f"Schema validation missing columns on {table_name}: "
                + ", ".join(missing_columns)
            )
    from core.schema.mfa_enrollments import validate_enrollment_shape
    validate_enrollment_shape(connection)
    if _contract is None:
        # Recheck after all migrations: a later jobs rebuild can drop its guards.
        from importlib import import_module
        import_module('core.schema.migrations.055_controlled_history').validate(connection)
        if 'ams_report_trays' in raw_tables:
            import_module('core.schema.migrations.114_ams_evidence_v2').validate_installed(connection)
        if 'plate_plans' in raw_tables:
            import_module('core.schema.migrations.113_plate_plans').validate(connection)
        if 'filament_corrections' in raw_tables:
            import_module('core.schema.migrations.112_filament_corrections').validate(connection)
    return {"tables": len(actual_tables), "required_tables": len(required_tables)}


def _normalize_check_definition(value: str, dialect_name: str) -> str:
    normalized = " ".join(str(value or "").split())
    if dialect_name != "postgresql":
        return normalized
    normalized = re.sub(
        r"::character varying::text\b", "::character varying", normalized
    )
    return re.sub(r"(ARRAY\[[^]]*\])::text\[\]", r"\1", normalized)


def schema_manifest(connection) -> dict[str, object]:
    inspector = inspect(connection)
    manifest: dict[str, object] = {}
    for table_name in sorted(inspector.get_table_names()):
        manifest[table_name] = {
            "columns": sorted(
                (
                    column["name"],
                    str(column["type"]),
                    bool(column.get("nullable", True)),
                    str(column.get("default")),
                )
                for column in inspector.get_columns(table_name)
            ),
            "indexes": sorted(
                (
                    index["name"] or "",
                    tuple(index.get("column_names") or ()),
                    bool(index.get("unique")),
                )
                for index in inspector.get_indexes(table_name)
            ),
            "foreign_keys": sorted(
                (
                    tuple(item.get("constrained_columns") or ()),
                    item.get("referred_table") or "",
                    tuple(item.get("referred_columns") or ()),
                )
                for item in inspector.get_foreign_keys(table_name)
            ),
            "checks": sorted(
                (
                    item.get("name") or "",
                    _normalize_check_definition(
                        item.get("sqltext") or "", connection.dialect.name
                    ),
                )
                for item in inspector.get_check_constraints(table_name)
            ),
        }
    return manifest


def schema_fingerprint(connection) -> str:
    payload = json.dumps(
        schema_manifest(connection), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validate_adoptable_legacy_core(connection) -> None:
    """Reject malformed lookalike schemas before creating a migration ledger."""
    inspector = inspect(connection)
    if "users" not in inspector.get_table_names():
        return
    required = {"id", "username", "password_hash", "role", "is_active"}
    actual = {item["name"] for item in inspector.get_columns("users")}
    missing = sorted(required - actual)
    if missing:
        raise RuntimeError(
            "Schema validation missing columns on users: " + ", ".join(missing)
        )


def _bootstrap_database_contract(
    engine: Engine,
    backend_root: Path | None = None,
    *, contract=None,
) -> dict[str, object]:
    from core.schema.pre026_restore_contract import check_contract,fixed_sql_files,PRE027_RESTORE026
    check_contract(contract)
    import_all_models()
    root = backend_root or Path(__file__).resolve().parents[2]
    applied: list[str] = []
    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            acquire_schema_writer_lock(connection)
        _validate_orm_baseline(connection)
        _validate_adoptable_legacy_core(connection)
        if connection.dialect.name == "postgresql" and not inspect(connection).has_table("alerts"):
            # Fresh ORM tables must start with labels accepted by historical 045/047.
            from sqlalchemy.dialects.postgresql import ENUM
            from importlib import import_module
            offline = import_module("core.schema.migrations.067_printer_offline_alert")
            ENUM(*offline.PRIOR, name="alerttype", schema="public").create(connection, checkfirst=True)
        # The claims FK references raw-SQL users, created after this ORM phase.
        Base.metadata.create_all(bind=connection, tables=[
            table for table in Base.metadata.tables.values() if table.name not in {"alert_send_claims", "serial_sequences", "piece_serials", "automation_hooks", "automation_hook_deliveries", "printer_reservations", "alert_external_handoffs"}
        ])
        ensure_ledger(connection)
        for migration_id, path in (migration_files(root) if contract is None else fixed_sql_files(root,contract=contract)):
            if apply_migration_file(connection, path, migration_id=migration_id):
                applied.append(migration_id)
        python_migration = "core.schema.migrations.001_legacy_columns"
        if apply_python_migration(connection, python_migration):
            applied.append("python:001-legacy-columns")

    education_migration = "core.schema.migrations.002_education_tenant_integrity"
    if apply_dedicated_python_migration(engine, education_migration):
        applied.append("python:002-education-tenant-integrity")

    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            acquire_schema_writer_lock(connection)
        for migration_id, path in (post_education_migration_files(root) if contract is None else fixed_sql_files(root,post=True,contract=contract)):
            if apply_migration_file(connection, path, migration_id=migration_id):
                applied.append(migration_id)

    monitor_migration = "core.schema.migrations.003_education_monitor_claims"
    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            acquire_schema_writer_lock(connection)
        if apply_python_migration(connection, monitor_migration):
            applied.append("python:003-education-monitor-claims")

    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            acquire_schema_writer_lock(connection)
        if apply_python_migration(connection, "core.schema.migrations.004_quiet_hours_scoped_claims"):
            applied.append("python:004-quiet-hours-scoped-claims")
        if apply_python_migration(connection, "core.schema.migrations.005_order_production_snapshots"):
            applied.append("python:005-order-production-snapshots")
        if apply_python_migration(connection, "core.schema.migrations.006_print_job_measurements"):
            applied.append("python:006-print-job-measurements")
        if apply_python_migration(connection, "core.schema.migrations.007_attempt_accounting"):
            applied.append("python:007-attempt-accounting")
        if apply_python_migration(connection, "core.schema.migrations.008_profile_revisions"):
            applied.append("python:008-profile-revisions")
        if apply_python_migration(connection, "core.schema.migrations.009_cost_foundation"):
            applied.append("python:009-cost-foundation")
        if apply_python_migration(connection, "core.schema.migrations.010_h2d_nozzle_observations"):
            applied.append("python:010-h2d-nozzle-observations")
        if apply_python_migration(connection, "core.schema.migrations.011_dispatch_claims"):
            applied.append("python:011-dispatch-claims")
        if apply_python_migration(connection, "core.schema.migrations.012_dispatch_receipts"):
            applied.append("python:012-dispatch-receipts")
        if apply_python_migration(connection, "core.schema.migrations.013_observation_received_time"):
            applied.append("python:013-observation-received-time")
        if apply_python_migration(connection, "core.schema.migrations.014_dispatch_senders"):
            applied.append("python:014-dispatch-senders")
        if apply_python_migration(connection, "core.schema.migrations.015_timelapse_retirements"):
            applied.append("python:015-timelapse-retirements")
        if apply_python_migration(connection, "core.schema.migrations.016_timelapse_ownership"):
            applied.append("python:016-timelapse-ownership")
        if apply_python_migration(connection, "core.schema.migrations.017_timelapse_recovery"):
            applied.append("python:017-timelapse-recovery")
        if apply_python_migration(connection, "core.schema.migrations.018_timelapse_unlinks"):
            applied.append("python:018-timelapse-unlinks")
        applied.extend(apply_publication_migration_group(connection))
        if apply_python_migration(connection, "core.schema.migrations.024_audit_actor"):
            applied.append("python:024-audit-actor")
        if apply_python_migration(connection, "core.schema.migrations.025_spool_purchase_evidence"):
            applied.append("python:025-spool-purchase-evidence")
        if (contract is None or contract is PRE027_RESTORE026) and apply_python_migration(connection, "core.schema.migrations.026_global_order_origins"):
            applied.append("python:026-global-order-origins")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.027_power_target_operations"):
            applied.append("python:027-power-target-operations")
        if contract is None:
            for migration_id, module_name in POST027_MIGRATIONS:
                if migration_id in {"python:037-education-memberships", "python:039-measured-filament", "python:048-training-signoff", "python:049-education-classes", "python:050-education-program-reports", "python:051-roster-sync", "python:052-traceability", "python:053-term-retention", "python:054-controlled-parts", "python:055-controlled-history", "python:056-dispatch-recovery-global", "python:057-slot-feed-policy", "python:058-filament-catalogue", "python:059-six-materials", "python:060-print-files-stored-path-index", "python:061-print-filament-evidence", "python:062-ams-humidity-percent", "python:063-mfa-recovery-codes", "python:064-mfa-code-attempts", "python:065-mfa-last-totp-step", "python:066-maintenance-task-targets", "python:067-printer-offline-alert", "python:068-maintenance-intervals", "python:069-alert-send-claims", "python:070-printer-delete-history", "python:071-spool-weight-readings", "python:072-filament-record", "python:073-spoolman-filament-id", "python:074-open-catalogue", "python:075-custom-fields", "python:076-spool-tags", "python:077-label-designs", "python:078-job-not-before-printer-bed-clear", "python:079-slicer-arrival", "python:080-first-layer-done-alert", "python:081-serial-sequences", "python:082-automation-hooks", "python:083-label-subject", "python:084-serial-packing", "python:085-printer-reservations", "python:086-plate-clear-gate", "python:087-alert-external-handoffs", "python:088-printer-api-type-backfill", "python:089-print-attempt-evidence", "python:090-spoolman-delivery", "python:091-timelapse-frame-retirement", "python:092-timelapse-publication-recovery", "python:093-print-started-alert", "python:094-plug-energy-open", "python:095-ams-reported-units", "python:096-power-unsent", "python:097-store-orders", "python:098-power-attested", "python:099-timelapse-archive", "python:100-library-folders", "python:101-ams-drying", "python:102-timelapse-original", "python:103-printer-firmware", "python:104-timelapse-removal", "python:105-pctg", "python:106-printer-availability", "python:107-plug-energy-source", "python:108-system-alert-type", "python:109-printer-pause-log", "python:110-slot-reports", "python:111-traceability-fields", "python:112-filament-corrections", "python:113-plate-plans", "python:114-ams-evidence-v2", "python:115-drop-folders", "python:116-job-name-match", "python:117-restricted-print-names", "python:118-power-circuits", "python:119-printer-connection-issue", "python:120-plug-wake-failed", "python:121-file-print-record", "python:122-library-list-indexes", "python:123-archive-deleted"}:
                    continue
                if apply_python_migration(connection, module_name):
                    applied.append(migration_id)

    if contract is None:
        if apply_dedicated_python_migration(engine, "core.schema.migrations.037_education_memberships"):
            applied.append("python:037-education-memberships")

    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            acquire_schema_writer_lock(connection)
        elif connection.dialect.name == "sqlite" and not connection.connection.driver_connection.in_transaction:
            # 052's validator compares against fixed-name tables and its source is checksummed in
            # the ledger. Outside a write transaction SQLite commits that DDL at once, so a second
            # starter met "table _validate_traceability_records already exists".
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        # 037 rebuilds SQLite tables in its dedicated transaction. Install039's
        # forward references only afterwards: before optional025 adoption its
        # purchase trigger is intentionally unresolved and SQLite cannot rename
        # any table while such a trigger exists.
        if contract is None and apply_python_migration(connection, "core.schema.migrations.039_measured_filament"):
            applied.append("python:039-measured-filament")
        # Training foreign keys require the retained memberships installed by 037.
        if contract is None and apply_python_migration(connection, "core.schema.migrations.048_training_signoff"):
            applied.append("python:048-training-signoff")
        # Classes reference the retained memberships installed by dedicated037.
        if contract is None and apply_python_migration(connection, "core.schema.migrations.049_education_classes"):
            applied.append("python:049-education-classes")
        # D3 references D2 classes and retained037 memberships (including on PG).
        if contract is None and apply_python_migration(connection, "core.schema.migrations.050_education_program_reports"):
            applied.append("python:050-education-program-reports")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.051_roster_sync"):
            applied.append("python:051-roster-sync")
        # Keep the release tail ordered after the dedicated Education migrations.
        if contract is None and apply_python_migration(connection, "core.schema.migrations.052_traceability"):
            applied.append("python:052-traceability")
        # Keep the release tail ordered after Education rebuilds and identity guards.
        for migration_id, module_name in POST027_MIGRATIONS if contract is None else ():
            if migration_id in {"python:053-term-retention", "python:054-controlled-parts", "python:055-controlled-history", "python:056-dispatch-recovery-global", "python:057-slot-feed-policy", "python:058-filament-catalogue", "python:059-six-materials", "python:060-print-files-stored-path-index", "python:061-print-filament-evidence", "python:062-ams-humidity-percent", "python:063-mfa-recovery-codes", "python:064-mfa-code-attempts", "python:065-mfa-last-totp-step", "python:066-maintenance-task-targets", "python:067-printer-offline-alert", "python:068-maintenance-intervals", "python:069-alert-send-claims"} and apply_python_migration(connection, module_name):
                applied.append(migration_id)
    if contract is None and apply_dedicated_python_migration(engine, "core.schema.migrations.070_printer_delete_history"):
        applied.append("python:070-printer-delete-history")

    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            acquire_schema_writer_lock(connection)
        elif connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.071_spool_weight_readings"):
            applied.append("python:071-spool-weight-readings")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.072_filament_record"):
            applied.append("python:072-filament-record")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.073_spoolman_filament_id"):
            applied.append("python:073-spoolman-filament-id")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.074_open_catalogue"):
            applied.append("python:074-open-catalogue")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.075_custom_fields"):
            applied.append("python:075-custom-fields")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.076_spool_tags"):
            applied.append("python:076-spool-tags")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.077_label_designs"):
            applied.append("python:077-label-designs")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.078_job_not_before_printer_bed_clear"):
            applied.append("python:078-job-not-before-printer-bed-clear")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.079_slicer_arrival"):
            applied.append("python:079-slicer-arrival")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.080_first_layer_done_alert"):
            applied.append("python:080-first-layer-done-alert")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.081_serial_sequences"):
            applied.append("python:081-serial-sequences")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.082_automation_hooks"):
            applied.append("python:082-automation-hooks")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.083_label_subject"):
            applied.append("python:083-label-subject")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.084_serial_packing"):
            applied.append("python:084-serial-packing")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.085_printer_reservations"):
            applied.append("python:085-printer-reservations")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.086_plate_clear_gate"):
            applied.append("python:086-plate-clear-gate")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.087_alert_external_handoffs"):
            applied.append("python:087-alert-external-handoffs")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.088_printer_api_type_backfill"):
            applied.append("python:088-printer-api-type-backfill")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.089_print_attempt_evidence"):
            applied.append("python:089-print-attempt-evidence")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.090_spoolman_delivery"):
            applied.append("python:090-spoolman-delivery")
    if contract is None and apply_dedicated_python_migration(engine, "core.schema.migrations.091_timelapse_frame_retirement"):
        applied.append("python:091-timelapse-frame-retirement")
    if contract is None and apply_dedicated_python_migration(engine, "core.schema.migrations.092_timelapse_publication_recovery"):
        applied.append("python:092-timelapse-publication-recovery")

    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            acquire_schema_writer_lock(connection)
        elif connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.093_print_started_alert"):
            applied.append("python:093-print-started-alert")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.094_plug_energy_open"):
            applied.append("python:094-plug-energy-open")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.095_ams_reported_units"):
            applied.append("python:095-ams-reported-units")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.096_power_unsent"):
            applied.append("python:096-power-unsent")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.097_store_orders"):
            applied.append("python:097-store-orders")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.098_power_attested"):
            applied.append("python:098-power-attested")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.099_timelapse_archive"):
            applied.append("python:099-timelapse-archive")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.100_library_folders"):
            applied.append("python:100-library-folders")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.101_ams_drying"):
            applied.append("python:101-ams-drying")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.102_timelapse_original"):
            applied.append("python:102-timelapse-original")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.103_printer_firmware"):
            applied.append("python:103-printer-firmware")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.104_timelapse_removal"):
            applied.append("python:104-timelapse-removal")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.105_pctg"):
            applied.append("python:105-pctg")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.106_printer_availability"):
            applied.append("python:106-printer-availability")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.107_plug_energy_source"):
            applied.append("python:107-plug-energy-source")
        if contract is None and connection.dialect.name == "postgresql":
            # A new enum label must commit before 108 can insert preferences using it.
            from importlib import import_module
            import_module("core.schema.migrations.108_system_alert_type").prepare_enum(connection)

    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            acquire_schema_writer_lock(connection)
        elif connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.108_system_alert_type"):
            applied.append("python:108-system-alert-type")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.109_printer_pause_log"):
            applied.append("python:109-printer-pause-log")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.110_slot_reports"):
            applied.append("python:110-slot-reports")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.111_traceability_fields"):
            applied.append("python:111-traceability-fields")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.112_filament_corrections"):
            applied.append("python:112-filament-corrections")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.113_plate_plans"):
            applied.append("python:113-plate-plans")
    if contract is None and apply_dedicated_python_migration(engine, "core.schema.migrations.114_ams_evidence_v2"):
        applied.append("python:114-ams-evidence-v2")

    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            acquire_schema_writer_lock(connection)
        elif connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.115_drop_folders"):
            applied.append("python:115-drop-folders")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.116_job_name_match"):
            applied.append("python:116-job-name-match")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.117_restricted_print_names"):
            applied.append("python:117-restricted-print-names")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.118_power_circuits"):
            applied.append("python:118-power-circuits")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.119_printer_connection_issue"):
            applied.append("python:119-printer-connection-issue")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.120_plug_wake_failed"):
            applied.append("python:120-plug-wake-failed")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.121_file_print_record"):
            applied.append("python:121-file-print-record")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.122_library_list_indexes"):
            applied.append("python:122-library-list-indexes")
        if contract is None and apply_python_migration(connection, "core.schema.migrations.123_archive_deleted"):
            applied.append("python:123-archive-deleted")
        if _record_orm_baseline(connection):
            applied.append("orm-baseline:1")
        if contract is None:
            from importlib import import_module
            import_module('core.schema.migrations.036_ctec_pilot').retry_spool_index(connection)
            from modules.inventory.slot_material_repair import repair_slot_materials
            repair_slot_materials(connection)
            from modules.inventory.bootstrap.services import backfill_catalogue_materials
            backfill_catalogue_materials(connection)
            from core.schema.job_identity_repair import repair_job_identity
            repair_job_identity(connection)
        validation = validate_schema(connection, _contract=contract)
        fingerprint = schema_fingerprint(connection)
    return {
        "dialect": engine.dialect.name,
        "applied": applied,
        "schema_fingerprint": fingerprint,
        **validation,
    }


def bootstrap_database(engine: Engine, backend_root: Path | None = None) -> dict[str, object]:
    """Ordinary startup always uses the current schema contract."""
    if engine.dialect.name == "postgresql":
        from core.schema.postgres_version import check_postgres_version
        with engine.connect() as connection:
            check_postgres_version(connection)
    result = _bootstrap_database_contract(engine,backend_root)
    from core.filament_evidence_backfill import backfill
    backfill(engine)
    from core.power_target_operations import settle_at_startup
    settle_at_startup(engine)
    engine._odin_power_bootstrapped = True
    return result
