"""Live-tree twins of the bundle-only qualified-source tests' current-schema assertions.

test_pre026_restore_contract.py and test_historical026_profile_extension.py run against
the preserved029 bundle. These assertions check the same facts on the live tree, so
the current schema keeps independent coverage in-process.
"""
from core.schema.audit_integrity_version import MODULE as AUDIT_MIGRATION_MODULE, MIGRATION_ID as AUDIT_MIGRATION_ID
import json

import pytest

from core.schema.pre026_restore_contract import INVENTORY, INVENTORY026
from modules.system import postgres_backup_service as backup
from modules.system.postgres_canonical_executables import canonical_functions, canonical_triggers


def _toc(tables):
    return "\n".join(f"{i+1}; 1 1 TABLE public {table} postgres" for i, table in enumerate(sorted(tables)))


def test_live_toc_accepts_the_current_tables_and_refuses_historical_inventories():
    current = backup.canonical_tables()
    assert backup.validate_archive_toc(_toc(current), allow_unresolved_structure=True)["table_count"] == len(current)
    for historical in (INVENTORY["tables"], INVENTORY026["tables"]):
        with pytest.raises(backup.BackupValidationError):
            backup.validate_archive_toc(_toc(historical))


def test_live_current_trigger_union_uses_table_name_keys_and_native_power_shape():
    from core import power_target_operation_schema as power
    triggers = canonical_triggers()
    assert all(type(key) is tuple and len(key) == 2 for key in triggers)
    for name, definition in power.pg_triggers().items():
        expected = definition.replace("INSERT OR UPDATE OR DELETE", "INSERT OR DELETE OR UPDATE").replace("EXECUTE FUNCTION public.", "EXECUTE FUNCTION ")
        assert triggers[(power.TABLE, name)] == (expected, power.FUNCTION, "public", "O")


def test_live_executable_counts():
    # Update together with the migration that adds a PostgreSQL function or trigger.
    functions, triggers = canonical_functions(), canonical_triggers()
    assert (len(functions), len(triggers)) == (43, 66)
    assert "power_target_operation_guard" in functions and "spool_purchase_evidence_guard" in functions
    assert all(value[6] == "" for value in functions.values())


# Raw tables (and their exact columns) each registered post-027 migration adds. A new
# migration must extend this map; the test below fails until it does.
POST027_RAW_TABLES = {
    "python:056-dispatch-recovery-global": {
        "dispatch_recovery_global_history": frozenset("id created_at audit_id actor_id actor_identity printer_id job_id attempt_handle snapshot_handle decision reason_category facts".split()),
    },
    AUDIT_MIGRATION_ID: {
        "audit_siem_gaps": frozenset("gap_id first_id last_id skipped closed".split()),
        "audit_redactions": frozenset("row_id record_id evidence".split()),
        "audit_retention_checkpoints": frozenset("first_seq evidence".split()),
        "audit_chain_state": frozenset("id genesis head_hash head_seq siem_until".split()),
        "audit_siem_destinations": frozenset("id name kind endpoint secret enabled tls last_error last_success ca_bundle next_attempt failures lease_until lease_token".split()),
        "audit_siem_outbox": frozenset("destination_id audit_id attempts next_attempt lease_until lease_token".split()),
        "audit_integrity_status": frozenset("id checked_at result".split()),
    },
    "python:048-training-signoff": {
        "education_trainings": frozenset("id org_id cost_center_id school_wide name description scope_kind scope_value quiz_json pass_mark instructor_required expiry_days active revision edit_version created_by created_at".split()),
        "education_training_records": frozenset("training_id org_id user_id training_revision quiz_attempts failed_attempts cooldown_until quiz_score quiz_passed_at instructor_id instructor_at completed_at expires_at revoked_at".split()),
    },
    "python:050-education-program-reports": {
        "education_program_marks": frozenset("class_id org_id user_id participant concentrator marked_by revision updated_at".split()),
        "education_instructor_hours": frozenset("id class_id org_id instructor_id activity_date hours approved_by revision updated_at".split()),
    },
    "python:051-roster-sync": {
        "education_roster_connections": frozenset("id org_id provider enabled revision config_encrypted tokens_encrypted created_by connected_by".split()),
        "education_roster_courses": frozenset("connection_id org_id course_id class_id".split()),
        "education_roster_identities": frozenset("connection_id org_id subject user_id".split()),
        "education_roster_grant_links": frozenset("connection_id org_id subject user_id".split()),
        "education_roster_tombstones": frozenset("connection_id subject_hash".split()),
        "education_roster_receipts": frozenset("id connection_id actor_id kind payload_encrypted expires_at".split()),
    },
    "python:049-education-classes": {
        "education_assessment_revisions": frozenset("id submission_id org_id revision reviewed_by old_grade new_grade old_feedback new_feedback old_learning_status new_learning_status created_at".split()),
        "education_classes": frozenset("id org_id cost_center_id title term state revision created_by created_at".split()),
        "education_assignments": frozenset("id org_id class_id title brief due_at max_print_seconds max_material_grams allowed_materials submission_quota auto_print_seconds auto_material_grams auto_printer_ids authorized_by state revision created_at".split()),
        "education_assignment_submissions": frozenset("submission_id org_id assignment_id feedback grade learning_status reviewed_by revision first_approved_at attached_at updated_at".split()),
    },

    "python:052-traceability": {
        "traceability_records": frozenset("job_id attempt snapshot snapshot_sha256 captured_at inspection_result inspection_notes inspected_by inspected_at delivered_by delivered_at".split()),
        "traceability_policies": frozenset("owner_id org_id target_kind target_key required".split()),
    },
    "python:053-term-retention": {
        "education_erasure_pending": frozenset("user_id identifiers_json".split()),
        "education_term_policies": frozenset("id org_id cost_center_id name starts_at ends_at files_days timelapses_days thumbnails_days portfolio_days created_by created_at".split()),
        "education_term_cleanup": frozenset("term_id submission_id kind state updated_at".split()),
    },
    "python:055-controlled-history": {
        "job_id_high_water": frozenset("singleton high_water".split()),
        "controlled_job_tombstones": frozenset("job_id audience_id label printer_tag retention_days marked_at created_at audit_max_id rule_index purge_previewed_at retention_initial_days retention_changes".split()),
        "controlled_retention_clocks": frozenset("resource_type resource_id marked_at initial_days changes released_at".split()),
    },
    "python:054-controlled-parts": {
        "controlled_audiences": frozenset({"id", "name", "created_by"}),
        "controlled_audience_members": frozenset({"audience_id", "user_id"}),
        "controlled_files": frozenset("file_id label audience_id printer_tag retention_days reason changed_by marked_at purge_previewed_at".split()),
        "controlled_jobs": frozenset("job_id label audience_id printer_tag retention_days reason changed_by marked_at purge_previewed_at".split()),
    },
    "python:046-tray-identity": {
        "tray_confirmations": frozenset("state_id slot_id decision spool_id previous_spool_id".split()),
    },
    # These migrations add ORM columns only, without introducing raw tables.
    "python:041-inventory-color": {},
    "python:042-dispatch-capability": {},
    "python:043-recipe-configuration": {},
    "python:044-spool-tray-uuid": {},
    # Extends the native alert enum without adding raw tables.
    "python:045-pause-cancel-alerts": {},
    # Adds ORM columns only: filament_slots.do_not_feed, do_not_feed_note, printers.ace_status.
    "python:057-slot-feed-policy": {},
    # Catalogue columns/index, native filament enum values, and a print-file index.
    "python:058-filament-catalogue": {},
    "python:059-six-materials": {},
    "python:060-print-files-stored-path-index": {},
    "python:061-print-filament-evidence": {
        "print_filament_evidence": frozenset("id print_job_id print_birth_nonce kind claim source usage_id spool_id grams used_at reason recorded_at".split()),
    },
    "python:065-mfa-last-totp-step": {},  # Adds a column to existing users.
    "python:067-printer-offline-alert": {},  # Adds a PostgreSQL enum label.
    "python:071-spool-weight-readings": {
        "spool_weight_readings": frozenset("id spool_id kind printer_id grams recorded_at".split()),
    },
    # 072 adds filament_library columns: density_g_cm3, diameter_mm, net_weight_g,
    # empty_spool_weight_g, nozzle_temp_min_c, nozzle_temp_max_c, bed_temp_min_c,
    # bed_temp_max_c, chamber_temp_c, drying_temp_c, drying_hours, article_number,
    # finish, pattern, translucent, glow, multi_color_hexes, multi_color_direction.
    "python:072-filament-record": {},
    "python:073-spoolman-filament-id": {},  # Adds filament_library.spoolman_filament_id.
    "python:074-open-catalogue": {},  # Adds filament_library.external_id.
    "python:075-custom-fields": {},  # Adds custom_field_definitions (ORM) and custom_fields on spools & filament_library.
    "python:076-spool-tags": {},  # Adds spool_tags (ORM).
    "python:077-label-designs": {},  # Adds label_designs (ORM).
    "python:078-job-not-before-printer-bed-clear": {},  # ORM columns.
    "python:079-slicer-arrival": {},  # Destination columns on api_tokens.
    "python:081-serial-sequences": {},  # Both tables are ORM-managed.
    "python:082-automation-hooks": {},  # Both tables are ORM-managed.
    "python:083-label-subject": {},  # Column on an ORM-managed table.
    "python:085-printer-reservations": {},  # ORM-managed table.
    "python:086-plate-clear-gate": {},  # ORM-managed printer column.
    "python:087-alert-external-handoffs": {},  # ORM-managed table.
    "python:088-printer-api-type-backfill": {},  # Data-only printer type backfill.
    "python:089-print-attempt-evidence": {
        "print_attempt_evidence": frozenset("id print_job_id print_birth_nonce kind slot payload recorded_at".split()),
    },
    "python:090-spoolman-delivery": {
        "filament_delivery_outbox": frozenset("id print_job_id spool_id spoolman_spool_id grams_used state attempt_started_at outcome_reason created_at updated_at usage_id attempts next_attempt_at legacy legacy_hold upstream_used_before spool_birth_nonce server_id orphan_resend".split()),
    },
    "python:091-timelapse-frame-retirement": {},  # Existing namespace table.
    "python:092-timelapse-publication-recovery": {
        "timelapse_leftovers": frozenset("id timelapse_id version_nonce relative_path byte_count reason state actor_id created_at".split()),
    },
    "python:093-print-started-alert": {},  # Enum label only.
    "python:094-plug-energy-open": {
        "plug_energy_open": frozenset("printer_id print_job_id plug_fingerprint meter_epoch start_kwh started_at end_claimed_at end_kwh".split()),
    },
    "python:095-ams-reported-units": {},  # ORM-managed printer column.
    "python:096-power-unsent": {},  # Only the power operation guard changes.
    "python:097-store-orders": {
        "store_order_lines": frozenset("id owner channel external_order_id external_line_id order_name ordered_at fulfilment_status shipping_method variant_id sku title quantity state order_id created_at".split()),
        "store_sync_state": frozenset("owner channel last_attempt_at last_success_at last_error_code failures next_attempt_at".split()),
    },
    "python:099-timelapse-archive": {
        "timelapse_archive_copies": frozenset("nonce timelapse_id digest byte_count relative_name temporary_name phase reason attempts next_attempt_at created_at updated_at verified_at".split()),
    },
    "python:098-power-attested": {
        "power_operation_observations": frozenset("operation_nonce host_boot_id first_seen_boottime_ns".split()),
    },
    "python:101-ams-drying": {},
    "python:102-timelapse-original": {},
    "python:103-printer-firmware": {
        "printer_firmware": frozenset("printer_id first_seen_at version last_seen_at new_version".split()),
    },
    "python:104-timelapse-removal": {
        "timelapse_removal_confirmations": frozenset("id root_device root_inode live_inode live_uid live_gid live_mode locks_inode actor_id confirmed_at superseded_at pending".split()),
    },
    "python:105-pctg": {},  # Enum label only.
    "python:110-slot-reports": {},  # Columns on the ORM-managed filament_slots table.
    "python:111-traceability-fields": {
        "traceability_field_definitions": frozenset("owner_id org_id field_key label kind choices required position retired".split()),
        "traceability_field_values": frozenset("job_id attempt owner_id field_key label kind value entered_by entered_at".split()),
        "traceability_certificate_layouts": frozenset("owner_id org_id sections".split()),
    },
    "python:112-filament-corrections": {
        "filament_corrections": frozenset("id archive_id print_job_id print_birth_nonce usage_id recorded_usage_id spool_id grams_recorded grams_corrected balance_changed note corrected_by_user_id corrected_at undone_at undone_by_user_id original_consumption original_total".split()),
    },
    "python:113-plate-plans": {
        "plate_plans": frozenset("id org_id name printer_id printer_model bed_x_mm bed_y_mm spacing_mm margin_mm items_json layout_json revision created_by_user_id created_at updated_at".split()),
    },
    "python:114-ams-evidence-v2": {},  # Widens the existing tray check.
    "python:115-drop-folders": {},  # Two columns on api_tokens.
    "python:116-job-name-match": {},  # One column on jobs.
    "python:120-plug-wake-failed": {},  # One column on printers.
    "python:121-file-print-record": {},  # Indexes only.
    "python:122-library-list-indexes": {},  # Indexes only.
    "python:123-archive-deleted": {},  # One column on print_jobs.
    "python:119-printer-connection-issue": {},  # Two columns on printers.
    "python:118-power-circuits": {
        "power_circuits": frozenset("id name limit_watts created_at updated_at updated_by".split()),
        "power_circuit_printers": frozenset("printer_id circuit_id print_watts".split()),
    },
    "python:117-restricted-print-names": {},  # Data repair only.
    "python:109-printer-pause-log": {
        "printer_pause_log": frozenset("id printer_id kind occurred_at gap_before print_job_id process".split()),
    },
    "python:108-system-alert-type": {},  # Enum label and data on existing tables.
    "python:107-plug-energy-source": {
        "plug_energy_reading": frozenset("printer_id source broker total_kwh power_w meter_epoch observed_at".split()),
    },
    "python:106-printer-availability": {
        "printer_availability": frozenset("printer_id enabled runs_past_end weekly updated_at updated_by".split()),
    },
    "python:100-library-folders": {
        "library_folders": frozenset("id name relpath org_id excludes created_at updated_at".split()),
        "library_folder_files": frozenset("id folder_id relpath print_file_id size mtime_ns added_at".split()),
    },
    "python:084-serial-packing": {},  # Columns on an ORM-managed table.
    "python:080-first-layer-done-alert": {},  # Enum label only.
    "python:070-printer-delete-history": {},  # Columns on existing raw tables.
    "python:069-alert-send-claims": {},  # The claims table belongs to the shared ORM inventory.
    "python:068-maintenance-intervals": {},  # Adds columns and odometer triggers on existing tables.
    "python:066-maintenance-task-targets": {},  # Adds columns to maintenance_tasks.
    "python:064-mfa-code-attempts": {
        "mfa_code_attempts": frozenset("user_id failure_times".split()),
    },
    "python:063-mfa-recovery-codes": {
        "mfa_recovery_codes": frozenset("id user_id code_salt code_hash created_at used_at".split()),
    },
    "python:062-ams-humidity-percent": {},  # Adds a column to existing ams_telemetry.
    "python:040-job-foundation": {
        "job_summary_outbox": frozenset("print_attempt_uid attempt_birth job_id printer_id org_id outcome observed_at delivery_state".split()),
        "stock_snapshots": frozenset("owner_scope owner_key variation location quantity calculated_at read_at".split()),
        "job_timeline_events": frozenset("id job_id print_attempt_uid printer_id org_id kind code detail actor_user_id actor_token_id occurred_at recorded_at".split()),
        "timeline_writer_state": frozenset("process_id started_at clean_shutdown last_drained_at drop_epoch error_epoch printer_ids epoch_history".split()),
    },
    "python:039-measured-filament": {
        "terminal_filament_measurements": frozenset("observation_id attempt_uid attempt_birth owner_scope owner_key order_uid item_uid allocation_key outcome measurement_basis measured_grams reported_value reconciliation_reason snapshot_json created_at".split()),
        "filament_cost_events": frozenset("event_id observation_id revision expected_revision audit_reason spool_uid purchase_evidence_nonce currency amount_decimal reason calculation_version created_at".split()),
    },
    "python:038-dispatch-recovery": {
        "dispatch_recovery_history": frozenset("id created_at audit_id actor_id actor_identity owner_org_id charged_org_id printer_id job_id attempt_handle snapshot_handle decision reason_category facts".split()),
    },
    "python:037-education-memberships": {
        "education_memberships": frozenset("user_id org_id retained_at ended_at".split()),
    },
    "python:032-quiet-hours-deferred-deliveries": {
        "quiet_hours_deferred_deliveries": frozenset(
            "id user_id org_id scope_key channel alert_type severity title message printer_id job_id spool_id state "
            "outcome_reason created_at delivered_at".split()),
    },
    "python:033-timelapse-capture-tenancy": {
        "timelapse_capture_tenancy": frozenset("operation_id captured_single_tenant created_at".split()),
    },
    "python:034-alert-outbox": {
        "alert_outbox": frozenset("id job_id alert_kind actor_user_id attempts created_at".split()),
    },
    "python:035-production-acceptance": {
        "production_recipes": frozenset("id owner definition".split()),
        "production_acceptances": frozenset("id owner job_uid claim_token recipe_id request_hash definition".split()),
        "production_stock_additions": frozenset("id owner receipt_id destination request_body state attempts".split()),
    },
    "python:036-ctec-pilot": {
        "inventory_repairs": frozenset("event_id spool_id actor_id action before_json after_json created_at".split()),
    },
}


def test_live_inventory_is_preserved027_plus_exactly_the_registered_post027_tables():
    from core.schema.bootstrap import POST027_MIGRATIONS, RAW_REQUIRED_COLUMNS, RAW_REQUIRED_TABLES
    from tests.test_contracts.test_prepriced_restore_contract import _preserved027_inventory
    accepted = _preserved027_inventory()
    assert set(POST027_RAW_TABLES) == {migration_id for migration_id, _ in POST027_MIGRATIONS}
    added = {table: columns for tables in POST027_RAW_TABLES.values() for table, columns in tables.items()}
    assert sorted(RAW_REQUIRED_TABLES) == sorted(set(accepted["raw_tables"]) | set(added))
    live_columns = {table: sorted(columns) for table, columns in RAW_REQUIRED_COLUMNS.items()}
    expected_columns = {**accepted["raw_columns"], **{table: sorted(columns) for table, columns in added.items()}}
    expected_columns["audit_logs"] = sorted(set(expected_columns["audit_logs"]) | {"prev_hash", "row_hash", "chain_seq", "hash_salt"})
    expected_columns["ams_telemetry"] = sorted([*expected_columns["ams_telemetry"], "humidity_percent",
                                                "dry_status", "dry_minutes_left", "dry_target_temp", "dry_filament"])
    expected_columns["users"] = sorted([*expected_columns["users"], "mfa_last_totp_step"])
    expected_columns["printers"] = ["plug_energy_source"]
    expected_columns["spool_usage"] = ["charged_printer_id"]
    expected_columns["print_archives"] = sorted([*expected_columns["print_archives"], "deleted_printer_name"])
    expected_columns["print_jobs"] = sorted([*expected_columns["print_jobs"], "completed_counted_at", "printer_name",
                                              "deleted_printer_org_id", "deleted_printer_public", "legacy_tray_id_cutoff", "archive_deleted_at"])
    expected_columns["api_tokens"] = sorted([*expected_columns["api_tokens"], "arrival", "printer_id", "cost_center_id", "drop_folder", "drop_hold"])
    expected_columns["timelapse_frame_namespaces"] = sorted([*expected_columns["timelapse_frame_namespaces"], "retiring_reason"])
    expected_columns["timelapse_publications"] = sorted([*expected_columns["timelapse_publications"], "abandoned_at", "abandoned_reason"])
    expected_columns["power_target_operations"] = sorted([*expected_columns["power_target_operations"],
                                                         "attested_at", "attested_by", "attested_by_name"])
    expected_columns["timelapse_archive_copies"] = sorted([*expected_columns["timelapse_archive_copies"], "original", "original_changed_at"])
    assert live_columns == expected_columns
    # Registered migrations add exactly their source-owned functions and triggers.
    import importlib
    retained=importlib.import_module('core.schema.migrations.037_education_memberships')
    recovery=importlib.import_module('core.schema.migrations.038_dispatch_recovery')
    global_recovery=importlib.import_module('core.schema.migrations.056_dispatch_recovery_global')
    added_functions = {**retained.pg_functions(), **recovery.pg_functions(), **global_recovery.pg_functions()}
    added_triggers = {**retained.pg_triggers(), **recovery.pg_triggers(), **global_recovery.pg_triggers()}
    packing=importlib.import_module('core.schema.migrations.084_serial_packing')
    added_functions.update(packing.pg_functions())
    added_triggers.update(packing.pg_triggers())
    functions=canonical_functions();triggers=canonical_triggers()
    measured=importlib.import_module('core.schema.migrations.039_measured_filament')
    added_functions.update(measured.pg_functions())
    added_triggers.update(measured.pg_triggers())
    timeline=importlib.import_module("core.schema.migrations.040_job_foundation")
    added_functions.update(timeline.pg_functions())
    added_triggers.update(timeline.pg_triggers())
    integrity=importlib.import_module(AUDIT_MIGRATION_MODULE)
    added_functions.update(integrity.pg_functions())
    added_triggers.update(integrity.pg_triggers())
    for key, ddl in integrity.pg_triggers().items():
        assert triggers[key] == (ddl, key[1], 'public', 'O')
    classes=importlib.import_module('core.schema.migrations.049_education_classes')
    added_functions.update(classes.pg_functions())
    added_triggers.update(classes.pg_triggers())
    evidence = importlib.import_module('core.schema.migrations.061_print_filament_evidence')
    added_functions.update(evidence.pg_functions())
    attempt_evidence = importlib.import_module('core.schema.migrations.089_print_attempt_evidence')
    evidence_triggers = evidence.pg_triggers() | attempt_evidence.pg_triggers()
    added_triggers.update(evidence_triggers)
    for key, ddl in evidence_triggers.items():
        assert triggers[key] == (ddl, 'odin_print_filament_evidence_immutable', 'public', 'O')
    intervals = importlib.import_module('core.schema.migrations.068_maintenance_intervals')
    history = importlib.import_module('core.schema.migrations.070_printer_delete_history')
    for table, function, body, definitions in (
        ('print_jobs', history.PG_FUNCTION, history.PG_BODY, history.triggers('postgresql')),
        ('spool_usage', intervals.FUNCTION, intervals.PG_BODY, intervals.triggers('postgresql')),
        ('print_jobs', intervals.PRINT_FUNCTION, intervals.PRINT_BODY, intervals.print_triggers('postgresql')),
    ):
        added_functions[function] = body
        assert functions[function][0] == body
        for name, ddl in definitions.items():
            added_triggers[table, name] = ddl
            assert triggers[table, name] == (ddl, function, 'public', 'O')
    from core import timelapse_publication_recovery as current
    for name, body in current.pg_functions().items():
        assert functions[name][0] == body
        if name in accepted["functions"]:
            accepted["functions"][name][0] = body
        else:
            added_functions[name] = body
            table = name.removesuffix('_membership_guard')
            ddl = current.pg_triggers()[name].replace('EXECUTE FUNCTION public.', 'EXECUTE FUNCTION ')
            assert triggers[table, name] == (ddl, name, 'public', 'O')
            added_triggers[table, name] = ddl
    assert set(functions)-set(accepted['functions']) == set(added_functions)
    # 098 replaces only the body, retaining the exact 027 function attributes.
    power = importlib.import_module('core.schema.migrations.098_power_attested')
    expected = dict(accepted["functions"])
    assert expected[power.FUNCTION][0] == power.schema.pg_functions()[power.FUNCTION]
    expected[power.FUNCTION] = [power.pg_functions()[power.FUNCTION], *expected[power.FUNCTION][1:]]
    assert json.loads(json.dumps({k:v for k,v in functions.items() if k not in added_functions})) == expected
    assert json.loads(json.dumps([[list(k), list(v)] for k, v in sorted(triggers.items()) if k not in added_triggers])) == accepted["triggers"]
    for key,ddl in retained.pg_triggers().items():assert triggers[key] == (ddl,key[1],'public','O')

    for key,ddl in recovery.pg_triggers().items():assert triggers[key] == (ddl,'odin_recovery_immutable','public','O')
