"""Enforceable inventory of every Education-sensitive execution surface."""

from __future__ import annotations

import re
from pathlib import Path


INVENTORY_REQUIRED_FIELDS = frozenset(
    {
        "surface",
        "callable_or_topic",
        "resource_path",
        "operation",
        "actor_audience",
        "downstream_consumers",
        "focused_test",
        "disposition",
    }
)
ALLOWED_DISPOSITIONS = frozenset({"guarded", "batch2_required", "excluded_internal"})


def _entry(
    surface: str,
    callable_or_topic: str,
    resource_path: str,
    operation: str,
    actor_audience: str,
    downstream_consumers: tuple[str, ...],
    focused_test: str,
    disposition: str,
) -> dict:
    return {
        "surface": surface,
        "callable_or_topic": callable_or_topic,
        "resource_path": resource_path,
        "operation": operation,
        "actor_audience": actor_audience,
        "downstream_consumers": downstream_consumers,
        "focused_test": focused_test,
        "disposition": disposition,
    }


POLICY_INVENTORY = (
    _entry("core.pending_print_ends", "_running", "printer/print", "check for an uncommitted end", "trusted monitor", ("original terminal handler",), "test_print_end_survives_stall.py", "excluded_internal"),
    _entry("reporting.failure_analytics", "build_failure_analytics", "job/printer/model", "read", "analytics route caller; existing job visibility and tenant predicates", ("failure analytics",), "test_analytics_reporting_behavior.py", "guarded"),
    _entry('core.budgets', 'budget_state/admit_budget', 'job', 'aggregate', 'billed organisation or unscoped jobs only', (), 'test_budgets.py', 'guarded'),
    _entry('core.observed_jobs', 'link_ended_print', 'job/print/printer', 'create/link', 'monitor terminal transaction; reserved Education filenames excluded; existing linked jobs untouched', ('job history', 'analytics', 'timeline'), 'test_moonraker_unlinked_job_row.py', 'guarded'),
    _entry("jobs.file_print_record", "records", "job/file/print/archive", "read", "job detail scope, organization, shared printer, controlled parts and Education audience before counting", ("job details", "start and dispatch"), "test_file_print_record.py", "guarded"),
    _entry("jobs.print_failure", "change/_load/_settled", "job/print/archive", "review a completed print or correct a cancelled print; reconcile linked order fulfillment", "jobs.edit and write:jobs; operator/admin; printer and job owner, archive audience, controlled-parts and Education mutation guards; no terminal event delivery", ("Print Log", "archive", "printer history"), "test_mark_print_failed.py", "guarded"),
    _entry('printers.monitors.restart_question', 'initialize/handle/clear_finished', 'print/job/printer', 'read/mutate', 'Bambu startup candidate check and scoped durable decision; receipt and Education exclusions', (), 'test_restart_question_review.py', 'guarded'),
    _entry('notifications.restart_alerts', 'stage/resolve', 'printer/job/alert', 'in-app delivery', 'shared recipient policy; active scoped operators and administrators; caller transaction', (), 'test_restart_ask_operator.py', 'guarded'),
    _entry('core.restart_questions', 'observe/answer/visible', 'print/job/printer', 'read/mutate', 'Bambu unbound physical rows only; receipt and Education rows excluded; scoped operator/admin print confirmation; separate admin-only claim recovery', (), 'test_restart_ask_operator.py', 'guarded'),
    _entry('organizations.routes_education_training', 'router:/education/trainings', 'training/student/audit', "read/mutate", 'licensed Education credentials plus explicit matrix and tenant authority', (), 'test_education_training_http.py', "guarded"),
    _entry('organizations.education_training_service', 'save_training/assess/roster', 'training/student/audit', "read/mutate", 'live center manager or tenant admin; school-wide definitions require tenant admin; quiz self only', (), 'test_education_training.py', "guarded"),
    _entry('organizations.education_training_policy', 'require_submission_training/require_printer_training/job_training_allowed', 'training/student/printer', "read/mutate", 'live scoped student training; teachers/admins bypass own requirements', (), 'test_education_training.py', "guarded"),
    _entry('organizations.education_upload_storage', 'reserve/abort/reconcile upload', 'upload operation/storage', "read/mutate", 'admitted student upload operation', (), 'test_education_submission_upload.py', "guarded"),
    _entry("organizations.education_submission_service", "process_sliced_3mf_submission", "submission/job/model/file", "mutate", "active student grant", ("Education outbox",), "test_education_submission_upload.py", "guarded"),
    _entry('organizations.education_submission_graph', '_commit_submission_graph', 'job/file/model/submission', "read/mutate", 'live student grant and training under center lock; controlled upload aliases refused', (), 'test_education_submission_upload.py', "guarded"),
    _entry('organizations.education_recovery_policy', 'recover/resolve observation', 'job/printer/submission', "read/mutate", 'trusted recovery worker; scoped principal', (), 'test_dispatch_recovery_education_terminal.py', "guarded"),
    _entry('organizations.education_observation_policy', 'claim/classify/terminal observation', 'job/printer/submission', "read/mutate", 'trusted monitor with opaque claim authority', (), 'test_education_monitor_policy.py', "guarded"),
    _entry('organizations.education_dispatch_policy', 'reserve/lock/cancel/confirm dispatch', 'job/printer/submission', "read/mutate", 'trusted dispatch worker', (), 'test_education_dispatch_policy.py', "guarded"),
    _entry("organizations.routes_education_program_reports", "router:/education/program-reports", "class/report", "read/mutate/export", "licensed Education token, matrix and live D2 manager/admin", ("CSV", "PDF"), "test_education_program_reports.py", "guarded"),
    _entry("organizations.education_program_policy", "options/template_allowed/validate_recipients/deactivate_schedules", "school/report/recipient", "read/deliver", "school setting; active school admins or managers of the selected program/class; live platform owner and editor", ("email",), "test_education_program_schedules.py", "guarded"),
    _entry("organizations.education_program_records", "records/mark/approve_hours/export/erase", "class/participant/instructor", "read/mutate", "live D2 manager/admin; GDPR user-scoped", (), "test_education_program_reports.py", "guarded"),
    _entry("organizations.education_program_schedules", "validate_filters/generate_email", "class/program/report", "external-sink", "licensed live platform admin and explicit school scope", ("email",), "test_education_program_schedules.py", "guarded"),
    _entry("organizations.education_program_reports", "build_report", "class/submission/job/archive", "aggregate", "live class manager or tenant admin; explicit school for scheduled system admin", ("CSV", "PDF", "email"), "test_education_program_reports.py", "guarded"),
    _entry("reporting.report_generators", "generic report rendering", "job/report", "read", "existing system report policy", ("email",), "test_report_generator_behavior.py", "batch2_required"),
    _entry("reporting.report_digest", "quiet hours digest", "job/alert/report", "external-sink", "existing recipient and Education suppression policy", ("email", "webhook"), "test_gdpr_erase_deferred_deliveries.py", "guarded"),
    _entry("organizations.routes_education_roster", "D4 roster", "class/identity/roster", "read/mutate", "interactive tenant admin, roster_sync/classes gates, matrix and receipt-bound imports", (), "test_roster_auth.py", "guarded"),
    _entry("organizations.routes_roster_auth", "D4 roster", "class/identity/roster", "read/mutate", "browser-bound OAuth/LTI signatures and imported active tenant identities; existing MFA exchange", (), "test_roster_auth.py", "guarded"),
    _entry("organizations.education_roster_resolution", "D4 identity preview", "class/identity/roster", "read", "explicit account confirmation, grant-only bindings and erasure tombstones", (), "test_roster_review.py", "guarded"),
    _entry("organizations.education_roster_sync", "D4 roster", "class/identity/roster", "read/mutate", "approved preview, dedicated D2 centers, retained membership and transactional school audit", (), "test_roster_sync.py", "guarded"),
    _entry("organizations.education_roster_store", "D4 roster", "class/identity/roster", "read/mutate", "encrypted tenant settings and expiring single-use receipts", (), "test_roster_sync.py", "guarded"),
    _entry("organizations.education_roster_privacy", "D4 roster", "class/identity/roster", "read/mutate", "existing GDPR authority, no license required; scrub cached rosters and tombstone erased subjects", (), "test_roster_sync.py", "guarded"),
    _entry("organizations.routes_education_classes", "D2 routes", "classes/assignments/portfolio", "read/mutate", "classes entitlement, Education token scope and permission matrix plus service roster checks", (), "test_education_classes.py", "guarded"),
    _entry("organizations.education_classes_service", "class_access/assignment_access/save_assignment", "class/assignment/roster", "read/mutate", "live active tenant identity and existing center grants; serialized policy writes", (), "test_education_classes.py", "guarded"),
    _entry("organizations.education_assignment_submissions", "link_submission/validate_assigned_approval/assess", "submission/job/file/assessment", "link/approve/assess", "own pending submission plus live student grant; instructor authority for assessment and existing review service for approval", (), "test_education_classes_edges.py", "guarded"),
    _entry("organizations.education_assessments", "assess", "assessment/revision history", "assess", "live instructor authority and optimistic revision; append history; privacy-only text erasure", (), "test_education_classes_review.py", "guarded"),
    _entry("organizations.education_classes_portfolio", "portfolio/thumbnail", "submission/file/archive/timelapse", "read", "own school submissions or assignment instructor; hash-bound bounded PNG; timelapse routes retain playback authority", (), "test_education_classes_edges.py", "guarded"),
    _entry("organizations.education_classes_privacy", "export_classes/erase_classes", "class/assessment/audit", "export/erase", "existing GDPR route authorizes self/admin export and admin erasure; no license requirement", (), "test_education_classes_edges.py", "guarded"),
    _entry("jobs.traceability_batch", "export_batch", "completed job/file/attempt", "export", "licensed RBAC principal; tenant SQL filter; Education submissions excluded; per-job loader rechecks file aliases", ("jobs.routes.traceability",), "test_traceability_evidence.py", "guarded"),
    _entry("jobs.serials", "order_line_serials/allocation", "order/job/attempt", "read/assign", "owned traceability jobs, licensed completion and tenant-scoped sequences", (), "test_serial_sequences.py", "guarded"),
    _entry("jobs.serial_records", "job_pieces/find_piece/visible_piece_references", "job/attempt/model/product/order", "read", "owned_job and related record visibility for lookup and labels", (), "test_serial_labels.py", "guarded"),
    _entry("jobs.routes.serial_sequences", "sequence rules and serial lookup", "attempt/model/order", "read/mutate", "administrator and owner for setup; traceability job authorization and model access on lookup", (), "test_serial_sequences.py", "guarded"),
    _entry("core.retention_cleanup", "run_retention_cleanup", "job", "delete", "superadmin policy, locked candidates excluding Education submissions", (), "test_retention_protected_jobs_behavior.py", "guarded"),
    _entry("core.traceability", "owned_job/capture/render_record", "job/file/attempt/audit", "read/mutate", "caller-authorized job; locked tenant and Education recheck; protected file aliases refused", ("certificate and JSON export",), "test_traceability.py", "guarded"),
    _entry("core.traceability_fields", "record_fields/enter_values", "job/attempt", "read/mutate", "owned_job applies tenant, Education and controlled-part checks before field access", ("jobs.routes.traceability_fields",), "test_traceability_fields.py", "guarded"),
    _entry("jobs.routes.traceability_fields", "put_values", "job/attempt", "mutate", "licensed inspection permission and locked owned_job check", (), "test_traceability_fields.py", "guarded"),
    _entry("core.traceability_privacy", "export_personal/erase_personal", "user manufacturing records", "export/erase", "existing GDPR self/admin authorization; caller-owned transaction", (), "test_traceability.py", "guarded"),
    _entry("organizations.education_term_retention", "policy/preview/authority", "term/submission/file", "plan retention", "licensed interactive school admin, current tenant and content graph", ("term cleanup",), "test_term_retention.py", "guarded"),
    _entry("organizations.education_term_cleanup", "purge/unlink_upload", "submission/content", "purge content", "locked school admin and exact dry-run content identity; durable intent", ("filesystem",), "test_term_retention.py", "guarded"),
    _entry("organizations.gdpr_erasure", "erase_user_data_sync", "user/account/retained history", "GDPR", "same-school administrator; durable restart identity", ("GDPR erase",), "test_term_retention_review.py", "guarded"),
    _entry("organizations.education_term_privacy", "anonymize/export_term_data", "student/account/term", "GDPR", "school admin; inactive student with no active grants/jobs; existing erasure", ("GDPR export/erase",), "test_term_retention.py", "guarded"),
    _entry("organizations.education_term_files", "prepare_upload/unlink_upload", "owned upload path and inode", "purge bytes", "hash before transaction; revalidate pinned inode under cleanup locks", ("filesystem",), "test_term_retention_review.py", "guarded"),
    _entry("organizations.education_term_media", "media_retirement", "term/timelapse", "retire media", "existing credential-bound sealed media provider", ("media retirement",), "test_term_retention_media.py", "guarded"),
    _entry("organizations.routes_term_retention", "retention routes", "term/submission/user", "administer", "interactive school admin, settings.edit and term_retention entitlement", ("retention services",), "test_term_retention.py", "guarded"),
    _entry("organizations.routes_controlled_parts", "get_mark/mark_file/mark_job", "file/job", "read/mark", "Enterprise entitlement, operator floor, existing organization boundary plus live controlled group membership", ("controlled content",), "test_controlled_parts.py", "guarded"),
    _entry("printers.routes_camera_health", "camera_health/camera_printer", "printer/camera", "read", "viewer with read:printers; active printer, organization/shared and controlled-part checks as for stream; disabled cameras return unknown", ("camera status",), "test_bambu_chamber_camera_contracts.py", "guarded"),
    _entry("printers.routes_camera_snapshot", "camera_snapshot/camera_mjpeg/_mjpeg_check", "printer/camera", "read", "viewer with read:printers; active enabled camera and organization/shared fence; MJPEG rechecks active user, role and camera every 30 seconds", ("camera fallback",), "test_camera_mjpeg.py", "guarded"),
    _entry("printers.routes_timelapse_status", "get_timelapse_status/build_timelapse_status", "printer/timelapse/job", "read capture status", "viewer with read:printers; organization/shared fence and live controlled-part membership as the camera stream route; reads only job status and timelapse counters", ("printer camera view",), "test_timelapse_capture_status.py", "guarded"),
    _entry("printers.mjpeg_relay", "open_mjpeg/claim_stream", "printer/camera", "relay", "internal transport; caller supplies admission and periodic authority checks", ("camera fallback", "OBS overlay"), "test_camera_mjpeg.py", "excluded_internal"),
    _entry("inventory.routes.label_designs", "designs/preview/render", "spool/label design", "read/mutate/print", "own organization or shared designs; only administrators change shared designs; every selected spool requires read access", ("printable spool labels",), "test_label_designs.py", "guarded"),
    _entry("inventory.routes.rfid_onboarding", "rfid_onboarding/merge_rfid_roll/reference_reason", "spool/printer/slot/usage/alert/print snapshot", "read checklist/merge unused RFID roll", "scoped viewer reads; operator with spools.edit and write:spools merges writable same-org stock under assignment locks; any usage, alert or print reference vetoes merge", ("RFID onboarding checklist", "spool assignments"), "test_spool_rfid_identity.py", "guarded"),
    _entry("jobs.ams_mapping", "lock_mapping_edit/checked_changes/detail_view", "job/file/printer/submission", "read or edit AMS mapping", "scoped job caller; generic-job mutation guard, accessible source and printer, serialized pre-dispatch edits", ("jobs.routes.jobs_crud",), "test_schedule_ams_mapping.py", "guarded"),
    _entry("printers.dispatch_background", "stage/claimed/progress/drain", "job/printer/dispatch claim", "stage and observe dispatch", "caller-authorized worker; normal dispatch admission and Education gates retained", ("printers.dispatch",), "test_dispatch_capability_background.py", "guarded"),
    _entry("printers.dispatch_loading", "_load_job/_get_next_scheduled_job/_get_printer_info/next_on_printers", "job/file/printer", "read dispatch inputs and queue order", "trusted dispatch worker; authority checked again under target lock; floor marks only visible jobs on accessible printers", ("printers.dispatch", "jobs.display_facts"), "test_dispatch_orchestration_behavior.py", "guarded"),
    _entry("printers.dispatch_education", "_authorize_education_hardware_action", "job/file/submission", "authorize/reserve/confirm", "trusted dispatch worker through Education policy provider", ("printers.dispatch",), "test_education_dispatch_policy.py", "guarded"),
    _entry("orders.outside_qualification", "qualify_and_bind/print_file", "physical print/job/model/file", "qualification and binding", "admin interactive session; exact tenant; Education physical print and model exclusion", ("qualified recipe", "outside binding"), "test_production_ops.py", "guarded"),
    _entry("jobs.no_start", "record_no_start/no_start_states", "job/start attempt", "record a physical check", "jobs.cancel, organization fence and central Education mutation guard", (), "test_scoped_cancel_no_start.py", "guarded"),
    _entry("jobs.scoped_cancel", "assert_cancel_allowed", "job/physical attempt", "cancel admission", "central Education mutation guard; retained dispatch and observation fences", (), "test_production_ops.py", "guarded"),
    _entry("orders.outside_prints", "bind/evidence/inspect", "physical print/job/recipe/submission", "owner-attested binding and inspection", "production operator; exact printer owner; Education filename, job and recipe model excluded", ("production acceptance", "prepared stock addition"), "test_outside_print_binding.py", "guarded"),
    _entry("jobs.completion_summary", "next_suggestion/build_summary", "job/printer/submission", "read", "job audience; Education scheduler policy and compatibility", ("start-next",), "test_completion_summary.py", "guarded"),
    _entry("jobs.manual_run", "bind_running_print/adopt_at_end", "job/print/printer", "link", "generic job write or current manual start audit; reserved names and claims excluded", ("monitor terminal transaction",), "test_manual_run.py", "guarded"),
    _entry("jobs.completion_materials", "completion_slot_grams", "job/model/file", "read completion quantities", "internal reader; operator completion retains caller tenant and generic-job mutation guards", ("jobs.routes.jobs_lifecycle",), "test_multi_source_ams_accounting.py", "excluded_internal"),
    _entry("printers.start_next", "start/confirm_on_admission", "job/printer/submission", "dispatch", "authorized operator, including on unscoped printers; normal dispatch admission and Education gates", ("dispatch admission",), "test_completion_summary.py", "guarded"),
    _entry("jobs.services", "delete_org_jobs", "organization/job", "delete", "trusted organization deletion after caller Education lifecycle guard", ("timeline cascade",), "test_job_timeline_foundation.py", "excluded_internal"),
    _entry("orders.services", "assert_job_history_deletable", "job/production acceptance", "retention guard", "caller-authorized job deletion; retains inspected business history", ("job deletion",), "test_job_terminal_foundation.py", "excluded_internal"),
    _entry("jobs.queue_creation", "_stage_prospective_queue_job", "job/model/file/upload destination", "stage caller-authorized queue entry", "internal adapter; callers retain tenant and Education authorization; bound files require exact destination", ("queue",), "test_upload_binding_and_plates.py", "excluded_internal"),
    # 2.2.0: the job queries behind the Home Assistant status payload live in integration_floor (routes_integrations reads no job table itself).
    _entry("printers.layer_support", "GET /alert-preferences/first-layer-support (visible_support)",
           "printer", "read layer support", "printer list audience and read scope",
           ("notification settings",), "test_first_layer_done_alert.py", "guarded"),
    _entry("notifications.services", "register_start_alert", "job.started", "subscribe",
           "trusted monitor, delegate to the guarded start handler", ("notifications.print_started",),
           "test_print_started_alert.py", "excluded_internal"),
    _entry("notifications.print_started", "on_job_started", "printer/running print", "read and claim alert",
           "exclude Education starts and use printer and linked job recipient policy", ("notifications.alert_dispatch",),
           "test_print_started_alert.py", "guarded"),
    _entry("notifications.first_layer", "observe", "printer/running print", "read and claim alert",
           "monitor and replay use the printer and linked job recipient policy", ("notifications.alert_dispatch",),
           "test_first_layer_done_alert.py", "guarded"),
    _entry("notifications.offline_alerts", "check", "printer/print record/pause log", "read last contact and print activity, record gaps during active prints", "internal alert checker; group only within one organization and connection type, shared or restricted printers stay single; existing Education channel rules; no job names", ("printer offline alerts", "jobs.routes.presets"), "test_printer_offline_alerts.py", "guarded"),
    _entry("printers.integration_floor", "visible_clauses/queue_totals/day_totals/floor rows/_last_prints/short_spools/paused_prints/running_prints", "printer/job/print/spool slots", "read", "fleet live status uses read:printers for running print telemetry; Home Assistant also requires read:jobs; organization/shared fence; controlled job names and error text redacted; floor queue totals, last-print times and plate-clear time use GET /api/jobs visibility; the separate waiting_reason.ahead counts even hidden scheduled jobs ahead of the caller's waiting job on a readable busy printer and reveals only a number (tests/test_contracts/test_job_waiting_reason.py); spool amounts withheld on a printer reached only because it is shared", ("printers.fleet_status", "printers.routes_integrations", "Home Assistant", "notifications.pause_reminders (Education suppression before delivery)"), "test_home_assistant_print_floor.py", "guarded"),
    _entry("jobs.list_query", "list_job_rows/search_filter/scheduled_jobs_ahead", "job/model/file/printer/order", "read", "GET /api/jobs caller; archived Education submissions, controlled-parts audience and organization predicates are applied before any filter or search term (test_jobs_list_filters.py); exception for ahead on the caller's waiting job on a readable busy printer: count every earlier scheduled job, including other organizations, classmates and controlled parts outside the caller's audience, without disclosing any job details", ("jobs.routes.jobs_crud", "jobs.waiting_reason"), "tests/test_contracts/test_job_waiting_reason.py", "guarded"),
    _entry("reporting.routes.cost_per_print", "router:GET /analytics/cost-per-print and /export/cost-per-print", "completed job/model/product/print attempt", "aggregate/export", "licensed analytics reader (CSV: operator with csv_export); tenant filter, controlled-parts audience and explicit Education submission exclusion before any job is costed; model and product names only when the caller may read them", ("Analytics page", "Models page", "CSV"), "test_cost_per_print.py", "guarded"),
    _entry("jobs.routes.cheapest_start", "router:GET /jobs/{job_id}/cheapest-start", "job", "read", "licensed viewer with job scope, organization and controlled-part checks; price advice only", ("job editor",), "test_cheapest_start.py", "guarded"),
    _entry("jobs.routes.cost", "router:GET /jobs/{job_id}/cost", "job/print attempt/spool usage", "read", "same caller, organization and controlled-parts checks as GET /api/jobs/{job_id}; whoever may read the job may read its cost; amounts only, no file, model or student content", ("job detail", "jobs list row"), "test_cost_actual.py", "guarded"),
    _entry("printers.routes_visit", "next_visit", "printer/job/plate/filament", "read", "visible printers, job audience and suggestion eligibility, scoped stock only", ("visit list",), "test_next_visit.py", "guarded"),
    _entry("printers.plate_clear", "record_plate_clear/select_plate_clear/plate_clear_states/current_plate_confirmations", "job/print record/printer/timeline event", "read plate state/write plate-clear confirmation", "reads batch the writer selection and withhold names through job visibility; caller authorized by the plate-cleared control route; last finished print uses its readable job (organization, controlled-parts audience and archived-submission exclusion) or printer-owned confirmation for an unlinked print; only the time is returned", ("printers.routes_controls",), "test_plate_clear_confirmation.py", "batch2_required"),
    _entry("printers.routes_dispatch_recovery", "inspect_dispatch_recovery/hold_dispatch_recovery/retain_dispatch_recovery/release_dispatch_recovery", "printer/job/submission/monitor claim", "inspect/hold/retain/release", "owner and charged tenant admin; Education provider school/center authority; no Education revocation", ("recovery history",), "test_dispatch_recovery_actions.py", "guarded"),
    _entry("jobs.education_order", "education_order/ordered_waiting/head_refusal", "Education job/printer/dispatch claim", "order/head check", "trusted scheduler/dispatch; authoritative head check under target lock", ("scheduler", "automatic and explicit dispatch"), "test_education_followup_queues.py", "guarded"),
    _entry("organizations.education_queues", "list_queue/reorder_queue", "Education submission/job/printer/grant", "read/reorder", "live tenant admin or active manager; explicit-org platform reads only; target-serialized full-list revision check", ("Education workbench", "dispatch ordering"), "test_education_followup_queues.py", "guarded"),
    _entry("organizations.education_superadmin_restore", "restore_superadmin", "user/membership/grants/credentials", "restore platform admin", "verified interactive platform superadmin; typed target confirmation; no live Education work", (), "test_education_superadmin_restore.py", "guarded"),
    _entry("organizations.education_slice_info", "slice_info", "submission/file/printer/slots", "read verified metadata", "tenant reviewer or explicit-org read-only platform admin; entitled printer", (), "test_ctec_pilot.py", "guarded"),
    _entry("models_library.education_retention", "hide_model/assert_model_deletable", "model/submission", "hide/delete guard", "tenant-authorized model editor", (), "test_ctec_pilot.py", "guarded"),
    _entry("organizations.education_submission_archive", "archive_submission", "submission/job/claim", "soft archive", "tenant admin or active manager; terminal quiescent work", (), "test_ctec_pilot.py", "guarded"),
    _entry("models_library.upload_storage", "fresh actor/duplicate/model namespace helpers", "file/model/user/token", "authorize/serialize upload", "current operator with write:models; canonical Education file audience and exact owner namespace", ("generic print-file upload",), "test_print_file_upload_ownership_behavior.py", "guarded"),
    _entry("models_library.plate_plans", "source/authorize/auto_link", "file/model/printer", "read and link plate plans", "library audience and generic scheduling ownership checks on every file, no active student grants", ("plate plans", "arranged projects"), "test_plate_plans.py", "guarded"),
    _entry("models_library.plate_cache", "facts_for_row/thumbnail_for_row/sweep", "file/derived plate facts and pictures", "read derived data; delete orphaned cache", "callers pass a row already authorized by accessible_preview_file (canonical file audience incl. Education policy); sweep removes only entries no present file refers to", ("print-file plate routes", "Printers page", "hourly maintenance"), "test_plate_cache_routes.py", "guarded"),
    _entry("models_library.file_management", "list/read/delete/schedule generic file", "file/model/job/printer/submission", "read/delete/queue", "current scoped viewer/operator; canonical file audience; persisted Education lifecycle protection", ("generic queue",), "test_print_file_management_audience_behavior.py", "guarded"),
    _entry("archives.materials", "add_materials", "archive/spool/file/job", "read material evidence", "archive audience and scoped spool, file and job evidence", ("archive list, log, detail, compare and CSV",), "test_archive_material.py", "guarded"),
    _entry("models_library.plate_backfill", "start/_run/_fill_gcode", "file/model/job", "cache slice facts and fill missing G-code time, weight, layer height and model build time", "platform admin; excludes Education submission files and upload paths; skips G-code with unfinished jobs", ("Settings System",), "test_plate_backfill.py", "guarded"),
    _entry("models_library.library_search", "model_clause/apply_model_filters/file_clause/completed_file_jobs", "model/file/job/printer", "narrow the library list queries (read only)", "narrows only: callers keep their organization, controlled-audience and Education predicates; files matched only when organization-fenced, canonical file audience and not Education-owned; printed-on needs a visible printer and visible completed job", ("models list", "priced models list", "print-files list"), "test_library_search.py", "guarded"),
    _entry("core.schema.migrations.068_maintenance_intervals", "apply", "printer/job/filament usage", "backfill printer odometers", "startup migration aggregates charges by printer; no user-facing job read", (), "test_post027_migration_068.py", "excluded_internal"),
    _entry("core.schema.migrations.117_restricted_print_names", "apply", "job/print/file", "repair history names", "startup migration removes derived names and audits only the job ID", ("job history",), "test_post027_migration_117.py", "guarded"),
    _entry("core.filament_evidence_backfill", "backfill/_print", "physical print/job/usage/archive", "retain evidence", "database setup only before workers; no stock writes or audience changes; missing or unreadable evidence requires settlement review", (), "test_print_filament_evidence.py", "excluded_internal"),
    _entry("archives.filament_correction", "preview/change", "archive/physical print/job/spools", "correct or undo", "archive and job access, Education exclusion and locked physical print", ("ledger", "audit"), "test_filament_correction_http.py", "guarded"),
    _entry("archives.filament_settlement", "settle", "archive/physical print/manual use/spools", "settle", "archive visibility and no Education marker, including superadmin; locked physical job linkage", ("ledger", "audit", "outbox"), "test_archive_filament_settlement.py", "guarded"),
    _entry("archives.filament_shortfall", "accept_shortfall/shortfall_options/move_shortfall", "archive/physical print/spools", "close review or move missing filament", "archive visibility, organisation spool access and Education exclusion before deduction, including superadmin; locked physical print", ("ledger", "audit"), "test_accept_filament_shortfall.py, test_move_filament_shortfall.py", "guarded"),
    _entry("archives.settlement_data", "preview/queue_rows", "archive/physical print/manual use/spools", "read", "visible spools for previews; settlement requires spool write access; Education settlement refused", (), "test_archive_filament_settlement.py", "guarded"),
    _entry("archives.routes.filament_settlement", "accounting_summary/settlement_queue", "archive/job/file/printer", "read", "same archive visibility and Education audience as archive list", (), "tests/test_contracts/test_settlement_queue.py", "guarded"),
    _entry("archives.attempt_accounting", "capture_attempt_spools/account_archive", "physical attempt/job/file/spool", "capture/account", "trusted archive persistence; fileless printer starts require a single-install, non-Education history link and measured spool evidence", ("spool usage", "filament delivery outbox"), "test_archive_ownership_accounting_boundary.py", "guarded"),
    _entry("archives.ownership", "capture_content_owner/printer_only_attempt", "job/file/model/Education submission", "read ownership", "trusted first-start or explicit superadmin repair", ("immutable archive ownership",), "test_archive_legacy_ownership_behavior.py", "guarded"),
    _entry("archives.legacy_ownership", "resolve_legacy_archive_ownership", "archive/job/file/Education source graph", "bounded ownership repair", "explicit superadmin with write:jobs; caller-owned atomic transaction", ("archive visibility",), "test_archive_legacy_ownership_behavior.py", "guarded"),
    _entry("organizations.routes_education", "router:/education/*", "center/grant/printer", "read/mutate", "current tenant principal", (), "test_education_admin_core.py", "guarded"),
    _entry("organizations.routes_education_submissions", "router:POST /education/submissions", "submission/job/model/file", "mutate", "active student grant", ("Education outbox",), "test_education_submission_upload.py", "guarded"),
    _entry("organizations.routes_education_reviews", "router:GET/POST /education/submissions/*", "submission/job/printer", "read/mutate", "submitter or active manager/tenant admin", ("Education outbox",), "test_education_review_workflow.py", "guarded"),
    _entry("organizations.education_review_service", "approve/reject/list", "submission/job/printer", "read/mutate", "current tenant audience", ("printers.services", "Education outbox"), "test_education_review_workflow.py", "guarded"),
    _entry("printers.filament_check", "evaluate/read_settings", "job/model/file/printer slots/spools", "read; warn or hold at dispatch admission", "runs inside dispatch admission for a job already claimed for this printer; Education submissions follow the same rule; no reader authority of its own", ("dispatch admission", "filament-check route"), "test_filament_check.py", "guarded"),
    _entry("printers.routes_filament_check", "router:GET /jobs/{id}/filament-check", "job/model/file/printer slots/spools", "read", "viewer with read:jobs; the job and printer pass the same organization checks as the job detail", ("dispatch dialog", "printer queue"), "test_filament_check.py", "guarded"),
    _entry("printers.services", "evaluate_submission_compatibility", "print file/printer/slots", "read", "trusted Education review service", (), "test_education_review_workflow.py", "guarded"),
    _entry("organizations.education_policy", "authorize_dispatch/reconcile_dispatch_denial/recovery_authority/recovery_terminal_resolved/recovery_visibility", "submission/job/printer", "dispatch", "trusted dispatch worker", ("printers.dispatch",), "test_education_dispatch_policy.py", "guarded"),
    _entry("organizations.routes_users", "update/delete user and group", "user/group", "lifecycle", "tenant admin/superadmin", (), "test_education_policy_inventory.py", "guarded"),
    _entry("organizations.routes", "delete_org", "organization", "lifecycle", "superadmin", (), "test_education_policy_inventory.py", "guarded"),
    _entry("printers.printer_deletion", "delete_printer", "printer/job/pin/training", "lifecycle", "printer configuration access plus Education history guard", ("notifications.alert_dispatcher",), "test_education_training_round2.py", "guarded"),
    _entry("printers.routes_crud", "update/delete printer", "printer", "lifecycle", "role and printer configuration access; members cannot edit unscoped printers", (), "test_unscoped_printer_configuration.py", "guarded"),
    _entry("core.app.websocket", "websocket_endpoint", "event", "notify", "explicit live user", ("browser websocket",), "test_education_policy_inventory.py", "guarded"),
    _entry("printers.dispatch_admission", "admit", "job/printer/submission/retained claim", "dispatch-admission", "trusted dispatch worker; current scoped resources and exact committed claim", ("adapter-entry receipt",), "test_dispatch_receipt_admission_behavior.py", "guarded"),
    _entry("printers.dispatch", "dispatch_job", "submission/job/printer", "dispatch", "trusted dispatch worker", ("printer adapter",), "test_education_dispatch_policy.py", "guarded"),
    _entry("printers.plug_safety", "busy_printers/status", "printer/job/print job", "read", "power checks across active printers; names restricted to visible printers", ("smart plug",), "test_plug_command_overlap.py", "guarded"),
    _entry("printers.smart_plug", "printer state subscriber", "submission/job/printer", "dispatch", "trusted physical-action worker", ("smart plug",), "test_education_dispatch_policy.py", "batch2_required"),
    _entry("printers.routes_smart_plug", "router:/printers/{id}/plug/*", "printer", "physical-control", "printer configuration access for setup; members can operate unscoped plugs", ("smart plug",), "test_printer_controls_org_scope.py", "batch2_required"),
    _entry("printers.print_objects", "running_print_objects", "print job/job/file", "read", "visible printer; controlled print and accessible file with Education preview policy", (), "test_print_objects_route.py", "guarded"),
    _entry("printers.routes_print_objects", "router:GET print-objects", "print job/job/file", "read", "viewer with read:printers and read:models; controlled and Education file access", (), "test_print_objects_route.py", "guarded"),
    _entry("printers.routes_controls", "plate-clear/control routes including skip objects", "submission/job/printer", "mutate", "authorized operators can operate unscoped printers; waiting job access still required", ("scheduler",), "test_printer_controls_org_scope.py", "batch2_required"),
    _entry("printers.routes_ams_env", "refresh_ams_rfid and AMS drying", "printer/job/print job", "check for an active job or dispatch claim", "printer access required, job existence only, no job details", ("AMS refresh", "AMS drying"), "test_ams_environment_behavior.py", "guarded"),
    _entry("printers.monitors.mqtt_job_lifecycle", "job lifecycle topic", "submission/job/printer", "telemetry-transition", "trusted monitor", ("Education outbox",), "test_education_monitor_policy.py", "guarded"),
    _entry("printers.monitors.mqtt_printer", "printer telemetry topic", "submission/job/printer", "telemetry-transition", "trusted monitor", ("Education outbox",), "test_education_monitor_policy.py", "guarded"),
    _entry("printers.monitors.moonraker_job_tracking", "Moonraker job tracking", "submission/job/printer", "telemetry-transition", "trusted monitor", ("Education outbox",), "test_education_monitor_policy.py", "guarded"),
    _entry("printers.monitors.prusalink_monitor", "PrusaLink state poll", "submission/job/printer", "telemetry-transition", "trusted monitor", ("Education outbox",), "test_education_monitor_policy.py", "guarded"),
    _entry("printers.monitors.octoprint_monitor", "OctoPrint state poll", "submission/job/printer", "telemetry-transition", "trusted monitor", ("Education outbox",), "test_octoprint_monitor.py", "guarded"),
    _entry("printers.monitors.ultimaker_monitor", "Ultimaker state poll", "submission/job/printer", "telemetry-transition", "trusted monitor", ("Education outbox",), "test_ultimaker_monitor.py", "guarded"),
    _entry("printers.monitors.raise3d_monitor", "Raise3D state poll", "submission/job/printer", "telemetry-transition", "trusted monitor", ("Education outbox",), "test_raise3d_monitor.py", "guarded"),
    _entry("printers.monitors.elegoo_monitor", "Elegoo state poll", "submission/job/printer", "telemetry-transition", "trusted monitor", ("Education outbox",), "test_education_monitor_policy.py", "guarded"),
    _entry("jobs.auto_plan", "Planner.tick/fingerprint", "job/printer/booking", "read/schedule", "installation setting and license; delegates all writes and Education checks to the scheduler", ("jobs.scheduler",), "test_scheduler_auto_plan.py", "guarded"),
    _entry("jobs.scheduler", "scheduler tick", "submission/job/printer", "schedule", "trusted scheduler", ("organizations.education_policy", "printers.services"), "test_education_scheduler_policy.py", "guarded"),
    _entry("jobs.occupancy", "booking_conflict/immediate_booking", "job/printer/reservation", "read/lock", "caller authorizes the move or Education transition; planner reads occupied times across tenants", ("jobs.scheduler_planning", "jobs.routes.jobs_lifecycle", "organizations.education_policy", "printers.start_next"), "test_planner_occupancy_paths.py", "guarded"),
    _entry("jobs.scheduler_planning", "SchedulerPlanning.run", "submission/job/printer", "schedule", "trusted scheduler; maintenance and Education policy checks", ("organizations.education_policy", "printers.services"), "test_education_scheduler_policy.py", "guarded"),
    _entry("core.attempt_start_observation", "observe_start", "printer pause log", "record witnessed start", "internal printer, print record, process and time, including Education prints", ("jobs.routes.presets",), "test_pause_log_lane.py", "excluded_internal"),
    _entry("notifications.job_faults", "_notify", "printer pause log and alerts", "record observation and stage alert", "internal printer, process, kind, time and write gaps. Education alert exclusions still apply", ("jobs.routes.presets", "notifications.alert_dispatcher"), "test_pause_log_lane.py", "guarded"),
    _entry("notifications.job_events", "job.* topics", "submission/job/alert", "notify", "trusted notification worker", ("Education outbox",), "test_education_monitor_policy.py", "guarded"),
    _entry("jobs.routes.jobs_bulk_creation", "create_jobs_bulk/create_jobs_batch", "job/model/printer", "create", "Scoped job creation; Education model reference guard and authorized printer targets", (), "test_unscoped_jobs_and_models.py", "guarded"),
    _entry("jobs.routes.jobs_crud", "CRUD", "job", "read/mutate", "Scoped job write; organization members may change an unscoped job only as its recorded submitter; generic Education mutation and model reference guards", (), "test_unscoped_jobs_and_models.py", "guarded"),
    _entry("jobs.routes.jobs_lifecycle", "start/complete/fail/reset/resubmit/link/move", "job/printer", "mutate", "job write access including the unscoped submitter exception and existing Education lifecycle checks", (), "test_unscoped_jobs_and_models.py", "guarded"),
    _entry("jobs.routes.jobs_agent", "cancel/approve/reject", "job", "mutate", "action and agent scope, job write access and generic Education mutation guard", (), "test_unscoped_jobs_and_models.py", "guarded"),
    _entry("jobs.bulk_actions", "apply_bulk_action", "job", "mutate", "per-job write access and generic Education mutation guard", ("jobs.routes.jobs_crud",), "test_unscoped_jobs_and_models.py", "guarded"),
    _entry("models_library.routes.slicer", "receive/queue_upload", "file/model/job/submission", "upload and submit", "slicer-only credential and live upload permission; queue requires jobs.submit, exact file binding and generic model admission; teacher review requires Education license, student cost-center grant, training and quotas", ("model library", "queue", "teacher review"), "test_slicer_receiver.py", "guarded"),
    _entry("models_library.routes.models_crud", "CRUD and stage_model_schedule", "model/file", "read/mutate", "Scoped model and variant writes; unscoped payloads remain available for scheduling under the Education and file audience guards", (), "test_unscoped_jobs_and_models.py", "guarded"),
    _entry("models_library.routes._models_helpers", "_locked_revision_model", "model", "revise", "model write access rechecked under the revision lock", ("models_library.routes.models_crud",), "test_unscoped_jobs_and_models.py", "guarded"),
    _entry("models_library.routes.print_files", "upload/delete/schedule", "file/model/printer", "upload/delete/queue", "scoped deletion and Education file access, with unscoped files and printers available for scheduling", (), "test_unscoped_jobs_and_models.py", "guarded"),
    _entry("models_library.routes.print_file_names", "rename_print_file", "file", "rename", "file write access and generic Education payload guard", (), "test_unscoped_jobs_and_models.py", "guarded"),
    _entry("jobs.bulk_deletion", "delete_bulk_jobs", "job", "delete", "authorized route with Education and retained-history rechecks", ("jobs.routes.jobs_crud",), "test_e3_deletion_paths.py", "guarded"),
    _entry("jobs.state_machine", "transition_job (the only jobs.status writer)", "job", "transition", "callers' own Education guards (generic routes, Education policy predicates)", ("jobs.*", "organizations.education_policy", "printers.monitors", "notifications.job_events"), "test_cert_D_job_state_machine.py", "guarded"),
    _entry("jobs.pinning", "explicit printer pin parse/issue/delete-marking", "job/printer", "read/mark", "trusted callers (job routes, scheduler, printer delete)", ("jobs.scheduler", "printers.printer_deletion"), "test_cert_D_jobsB_scheduler.py", "guarded"),
    _entry("jobs.power_circuits", "load", "job/print/printer", "read", "trusted planning and admission; shared watt totals without job or owner details", ("jobs.scheduler_planning", "printers.dispatch_admission", "printers.routes_power_circuits"), "test_power_circuits.py", "guarded"),
    _entry("jobs.real_print_times", "factors", "print/job/printer", "read", "printer-local duration aggregates only, including Education, without job or user details", ("jobs.scheduler_planning", "printers.routes_crud"), "test_real_print_times.py", "guarded"),
    _entry("jobs.scheduler_materials", "MaterialPlan.load/excludes/bonus/reason", "pending job/file filaments/printer slots", "read", "trusted scheduler; read-only, writes nothing; Education jobs get the same material refusal and stay pending with the approved printer unchanged", ("jobs.scheduler", "jobs.scheduler_planning"), "test_scheduler_material_routing.py", "guarded"),
    _entry("notifications.error_handling", "printer/job error topics", "submission/job/alert", "notify", "trusted notification worker", ("Education outbox",), "test_education_monitor_policy.py", "guarded"),
    _entry("notifications.alert_photos", "allowed/AlertPhoto", "printer/job/detection", "external-sink", "immediate installation webhook after Education suppression; camera, controlled history and ITAR checks", ("webhook",), "test_alert_photo.py", "guarded"),
    _entry("notifications.alert_dispatch", "dispatch_alert", "Education alert", "external-sink", "none for Education", ("email", "push", "webhook"), "test_education_notification_privacy.py", "batch2_required"),
    _entry("notifications.alert_dispatcher", "alert dispatcher worker", "Education alert", "external-sink", "none for Education", ("email", "push", "webhook"), "test_education_notification_privacy.py", "batch2_required"),
    _entry("notifications.alert_policy", "active_resource_duplicate/error_identity", "alert/user/printer/spool", "read repeat state", "internal dedupe helper; caller retains recipient scope and Education delivery policy", ("notifications.alert_dispatch", "notifications.alert_dispatcher"), "test_alert_phone_delivery.py", "excluded_internal"),
    # The outbox only replays job alerts through alert_dispatcher.stage_alert/_deliver_staged_alert
    # (same recipient policy and sinks as the dispatcher entry above).
    _entry("notifications.alert_outbox", "alert outbox dispatch and replay", "Education alert", "external-sink", "none for Education", ("email", "push", "webhook"), "test_education_notification_privacy.py", "batch2_required"),
    _entry("notifications.quiet_hours", "digest collector", "Education alert", "external-sink", "none for Education", ("digest",), "test_education_notification_privacy.py", "batch2_required"),
    _entry("notifications.mqtt_republish", "MQTT republisher", "Education event", "external-sink", "none for Education", ("MQTT",), "test_education_notification_privacy.py", "batch2_required"),
    _entry("push.fanout", "push fanout", "Education alert", "external-sink", "none for Education", ("APNS", "web push"), "test_education_notification_privacy.py", "batch2_required"),
    _entry("core.recipient_policy", "resolve_alert_scope/education_notification_scope", "Education mode/submission/job/printer/spool", "scope recipients/suppress external delivery", "trusted notification delivery; Education mode and Education-owned jobs/active printers suppress delivery", ("push.fanout", "notifications.job_faults"), "test_alert_phone_delivery.py", "guarded"),
    _entry("notifications.automation_hooks", "stage_occurrence", "job/printer", "external-sink", "resolved alert owner; bounded public copy and protected names", ("webhook",), "test_automation_hooks.py", "guarded"),
    _entry("notifications.alert_copy", "humanize/job_names/human_name", "job/file/printer/active print", "read human alert context", "internal copy helper; caller retains recipient scope and Education delivery policy", ("notifications.alert_dispatch", "notifications.alert_dispatcher", "notifications.routes.alerts"), "test_pause_alerts.py", "excluded_internal"),
    _entry("vision.detection_thread", "vision alert emission", "submission/job/alert", "notify", "trusted vision worker", ("Education outbox",), "test_education_notification_privacy.py", "batch2_required"),
    _entry("archives.archive", "archive creation/read", "model/file/archive", "retention", "resource policy audience", ("archive routes",), "test_education_resource_policy.py", "batch2_required"),
    _entry("archives.routes.tags", "tag routes", "model/file/archive", "read/mutate", "resource policy audience; bulk tag changes skip visible unscoped archives for organization members", (), "test_unscoped_stock_orders_archives.py", "batch2_required"),
    _entry("reporting.report_runner", "scheduled report delivery", "job/file/report", "external-sink", "none for Education", ("email",), "test_education_notification_privacy.py", "batch2_required"),
    _entry("orders.batch_production", "recipe qualification and inspected production receipt", "job/model/physical-attempt", "read/local-mutate", "exact tenant plus generic model admission and explicit Education submission exclusion", (), "test_batch_acceptance.py", "guarded"),
    _entry("orders.replenishment", "listing/full_view (print-next list)", "job/model/recipe", "read counts", "products.assortment_preview and Pro; exact charged tenant; ad-hoc and unrelated owner work ignored; all controlled audiences required for production evidence; no admin bypass", ("print-next list", "Home Assistant print_next_count"), "test_replenishment_list.py", "guarded"),
    _entry("orders.replenishment_evidence", "scan/Ownership", "job/model/file/recipe", "validate planning evidence", "exact owner on every reference; strict retained definitions; malformed or foreign evidence blocks all planning; deletable sources block their typed outputs behind the farm-wide audience gate", ("print-next list", "held queue"), "test_replenishment_availability.py", "guarded"),
    _entry("orders.replenishment_queue", "queue/plate_source", "job/model/file/recipe", "stage held queue entries", "products.assortment_preview plus jobs.create; exact tenant model and printer; generic model admission and explicit Education submission-file exclusion; staged through the shared queue-creation boundary", ("queue",), "test_replenishment_list.py", "guarded"),
    _entry("orders.operations", "jobs/readiness", "job/model/file", "read readiness", "interactive tenant operator; exact charged tenant and explicit Education submission exclusion; generic file/model admission remains caller policy", ("operations preparation UI",), "test_operations_preparation.py", "batch2_required"),
    _entry("archives.routes.archives_crud", "archive read/edit/reprint", "job/model/file/archive", "read/mutate", "archive audience and scoped material evidence; members may reprint visible unscoped archives but cannot edit or delete them", (), "test_unscoped_stock_orders_archives.py", "batch2_required"),
    _entry("orders.routes.orders_crud", "order routes", "job/model/order", "read/mutate", "central Education resource-policy audience; organization members can reference but cannot edit or delete unscoped orders", (), "test_unscoped_stock_orders_archives.py", "batch2_required"),
    _entry("orders.routes.orders_owed", "get_owed/queue_owed", "job/model/order", "read/create", "order and model audience checks; replacement jobs use the schedule route's prospective resource policy", (), "test_order_owed.py", "batch2_required"),
    _entry("orders.routes.products", "product routes", "job/model/product", "read/mutate", "central Education resource-policy audience; organization members can reference but cannot edit or delete unscoped products", (), "test_unscoped_stock_orders_archives.py", "batch2_required"),
    _entry("inventory.demand_alerts", "_active_scopes", "job/stock", "discover active organizations", "scope ids only; planner applies tenant and controlled-job filters", ("shortage alerts",), "test_demand_alerts.py", "guarded"),
    _entry("inventory.demand", "job_demand", "job/model/stock", "read projected grams", "spool reader; tenant, archived Education and controlled-job predicates", ("spools demand",), "test_filament_demand.py", "guarded"),
    _entry("orders.owed", "component_counts/queue_plan", "job/model/order-item", "read counts", "order access, immutable production bindings and model audience", (), "test_order_owed.py", "guarded"),
    _entry("orders.production", "immutable order production reconciliation", "job/model/order-item", "mutate", "caller Education lifecycle guard plus immutable generic-production bindings", (), "test_order_fulfillment_behavior.py", "batch2_required"),
    *(
        _entry(
            surface,
            surface,
            "job/model/file/archive/report/alert",
            "read/mutate",
            "central Education resource-policy audience",
            (),
            "test_education_resource_policy.py",
            "batch2_required",
        )
        for surface in (
            "archives.timelapse_capture",
            "jobs.routes.presets",
            "jobs.scheduler_routes",
            "models_library.routes.pricing",
            "models_library.services",
            "notifications.routes.alerts",
            "organizations.routes_sessions",
            "reporting.analytics_window",
            "reporting.education_usage",
            "reporting.routes.analytics",
            "reporting.routes.exports",
            "reporting.routes.reports",
            "system.routes_admin",
            "system.routes_config",
            "system.routes_handoff",
        )
    ),
    _entry("system.routes_maintenance", "maintenance logs/status/create/delete", "printer/service history", "read/mutate", "visible printer for service logging; organization members cannot delete logs on unscoped printers", (), "test_unscoped_stock_orders_archives.py", "guarded"),
    _entry("notifications.channels", "channel send methods", "Education alert", "external-sink", "none for Education", ("email", "webhook"), "test_education_notification_privacy.py", "batch2_required"),
    _entry("notifications.event_dispatcher", "event dispatch worker", "Education event", "external-sink", "none for Education", ("notification channels",), "test_education_notification_privacy.py", "batch2_required"),
    _entry("notifications.routes.webhooks", "webhook routes/worker", "Education event", "external-sink", "none for Education", ("webhook",), "test_education_notification_privacy.py", "batch2_required"),
    _entry("archives.order_measured_costs", "read_order_measured_costs", "order/attempt/file", "private-read", "verified financial reader, parent locks, graph and content visibility", ("private measured cost response",), "test_measured_filament.py", "guarded"),
    _entry("archives.first_start_valuation", "freeze_unit_valuation", "attempt/job/file/material", "capture", "sealed admitted StartPlan and material fence", ("attempt accounting",), "test_first_start_callback_order_ownership.py", "guarded"),
    _entry("archives.timelapse_archive", "recordings", "job/print/file/recording", "copy to archive", "only known, private captures without Education links, active edits, attention or controlled retention", ("archive folder",), "test_timelapse_archive.py", "guarded"),
    _entry("archives.timelapse_encode", "EncodeJournal", "job/printer/media lifetime", "encode/publication", "current capture graph and guarded recorded namespace", ("media worker", "media reads"), "test_timelapse_encoder_publication.py", "guarded"),
    _entry("archives.timelapse_frame_capture", "capture frame", "job/printer/file/media lifetime", "capture", "fenced capture owner and camera graph", ("FrameJournal",), "test_timelapse_capture_ownership.py", "guarded"),
    _entry("archives.timelapse_frame_namespace", "bind_or_open_namespace", "media lifetime/ownership anchor", "namespace", "caller transaction and exact media guard", ("frame capture", "encode"), "test_timelapse_frame_namespace.py", "guarded"),
    _entry("archives.timelapse_retry", "retryable_videos/retry_video", "job/recording", "retry video", "visible recording and matched terminal job; edit authority for admission", ("capture sweep",), "test_timelapse_retry_video.py", "guarded"),
    _entry("archives.timelapse_recovery", "recover_publications", "job/media lifetime", "recovery", "background sweep; reads only whether the recording's own job is still running, and returns nothing to a user", ("capture loop",), "test_timelapse_undeletable_states.py", "guarded"),
    _entry("archives.valuation_content_visibility", "assert_content_visible", "model/file/path/submission", "private-read", "caller bound reader and fenced content closure", ("private valuation response",), "test_private_attempt_valuation_route.py", "guarded"),
    _entry("archives.valuation_financial_graph", "prove_financial_graph", "attempt/job/order/economic identity", "private-read", "caller reader and locked financial parents; supplies no reader authority", ("private valuation response",), "test_private_attempt_valuation_route.py", "guarded"),
    _entry("jobs.recent_terminal", "recent terminal projection", "job/file/submission/thumbnail", "read", "token scope and tenant/content policy audience", ("dashboard",), "test_recent_terminal_jobs.py", "guarded"),
    _entry("printers.moonraker_controls", "Moonraker command confirmation", "printer/print job/job", "read active print identity", "authorized printer control or monitor; alerts use scoped delivery", ("printer controls",), "test_moonraker_controls.py", "guarded"),
    _entry("printers.routes_plate_thumbnail", "router:GET /printers/{id}/current-plate-thumbnail", "printer/print job/job/file/submission", "read derived plate image", "viewer with read:printers and read:models; organization/shared printer fence; controlled print audience; canonical file audience (accessible_preview_file incl. Education policy); cache-only, no mutation", ("Printers page",), "test_plate_cache_routes.py", "guarded"),
    _entry("organizations.education_ams_payload_authority", "capture_payload_graph/lock_and_recheck_payload_graph", "submission/job/model/file/upload operation", "approve-payload", "current reviewer and exact committed upload graph", ("AMS approval",), "test_education_ams_payload_authority.py", "guarded"),
)

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
_SENSITIVE_SQL = re.compile(
    r"(?:FROM|JOIN|UPDATE|INTO|DELETE\s+FROM)\s+"
    r"(?:jobs|models|print_files|archives|alerts)\b|"
    r"db\.query\((?:Job|Model|PrintFile|Archive|Alert)\)",
    re.IGNORECASE,
)
_EXPLICIT_SURFACE_PATHS = (
    "modules/orders/routes/orders_owed.py",  # Delegates replacement job creation to the schedule helper.
    "modules/models_library/routes/slicer.py",  # Delegates queue and Education writes.
    "modules/inventory/routes/label_designs.py",
    "modules/printers/routes_print_objects.py",
    "core/filament_evidence_backfill.py",
    "core/schema/migrations/068_maintenance_intervals.py",
    "core/schema/migrations/117_restricted_print_names.py",
    "modules/archives/timelapse_archive.py",  # Includes job policies via shared visibility SQL.
    "modules/archives/filament_settlement.py",
    "modules/archives/filament_shortfall.py",
    "modules/archives/filament_correction.py",
    "modules/archives/settlement_data.py",
    "modules/archives/routes/filament_settlement.py",
    "modules/organizations/education_submission_service.py",
    'modules/organizations/routes_education_training.py',
    'modules/organizations/education_training_service.py',
    'modules/organizations/education_training_policy.py',
    'modules/organizations/education_upload_storage.py',
    'modules/organizations/education_submission_graph.py',
    'modules/organizations/education_recovery_policy.py',
    'modules/organizations/education_observation_policy.py',
    'modules/organizations/education_dispatch_policy.py',
    "modules/reporting/report_digest.py",
    "modules/organizations/routes_education_program_reports.py",
    "modules/organizations/education_program_policy.py",
    "modules/organizations/education_program_records.py",
    "modules/organizations/education_program_schedules.py",
    "core/retention_cleanup.py",
    "core/traceability.py",
    "core/traceability_privacy.py",
    "core/traceability_fields.py",
    "modules/jobs/routes/traceability_fields.py",
    "modules/organizations/routes_term_retention.py",
    "modules/organizations/education_term_media.py",
    "modules/organizations/education_term_files.py",
    "modules/printers/routes_camera_health.py",
    "modules/printers/routes_camera_snapshot.py",
    "modules/printers/mjpeg_relay.py",
    "core/app.py",
    "core/recipient_policy.py",
    "core/restart_questions.py",
    "modules/printers/monitors/restart_question.py",
    "modules/organizations/routes_education.py",
    "modules/organizations/routes_education_classes.py",
    "modules/organizations/routes_education_roster.py",
    "modules/organizations/routes_roster_auth.py",
    "modules/organizations/education_roster_sync.py",
    "modules/organizations/education_roster_resolution.py",
    "modules/organizations/education_roster_store.py",
    "modules/organizations/education_roster_privacy.py",
    "modules/organizations/education_classes_service.py",
    "modules/organizations/education_assessments.py",
    "modules/organizations/education_classes_privacy.py",
    "modules/organizations/routes_education_submissions.py",
    "modules/organizations/routes_education_reviews.py",
    "modules/organizations/routes_users.py",
    "modules/organizations/routes.py",
    "modules/printers/routes_crud.py",
    "modules/printers/routes_dispatch_recovery.py",
    "modules/printers/routes_smart_plug.py",
    "modules/system/routes_maintenance.py",
    "modules/printers/monitors/prusalink_monitor.py",
    "modules/printers/monitors/octoprint_monitor.py",
    "modules/printers/monitors/ultimaker_monitor.py",
    "modules/printers/monitors/raise3d_monitor.py",
    "modules/printers/monitors/elegoo_monitor.py",
    "modules/archives/routes/tags.py",
    "modules/notifications/channels.py",
    # Job status now flows through jobs.state_machine; these workers remain surfaces.
    "modules/jobs/scoped_cancel.py",
    "core/budgets.py",
    "core/observed_jobs.py",
    "core/pending_print_ends.py",
    "core/attempt_start_observation.py",
    "modules/notifications/job_faults.py",
    "modules/notifications/job_events.py",
    "modules/notifications/first_layer.py",
    "modules/notifications/print_started.py",
    "modules/printers/layer_support.py",
    "modules/notifications/error_handling.py",
    "modules/notifications/event_dispatcher.py",
    "modules/notifications/routes/webhooks.py",
    "modules/notifications/alert_dispatch.py",
    "modules/notifications/alert_dispatcher.py",
    "modules/notifications/quiet_hours.py",
    "modules/notifications/offline_alerts.py",
    "modules/notifications/mqtt_republish.py",
    "modules/push/fanout.py",
    "modules/vision/detection_thread.py",
    "modules/reporting/report_runner.py",
)


def _surface_for_path(path: Path, backend_root: Path) -> str:
    parts = list(path.relative_to(backend_root).with_suffix("").parts)
    if parts and parts[0] == "modules":
        parts = parts[1:]
    surface = ".".join(parts)
    return "core.app.websocket" if surface == "core.app" else surface


def discover_execution_surfaces(backend_root: Path | None = None) -> set[str]:
    """Discover current sensitive SQL readers/mutators and registered sinks."""
    root = backend_root or _BACKEND_ROOT
    discovered: set[str] = set()
    modules_root = root / "modules"
    if modules_root.is_dir():
        for path in modules_root.rglob("*.py"):
            if path.resolve() == Path(__file__).resolve():
                continue
            source = path.read_text(encoding="utf-8")
            if _SENSITIVE_SQL.search(source) or "bus.subscribe(" in source:
                discovered.add(_surface_for_path(path, root))
    for relative in _EXPLICIT_SURFACE_PATHS:
        path = root / relative
        if path.is_file():
            discovered.add(_surface_for_path(path, root))
    return discovered


REGISTERED_EXECUTION_SURFACES = frozenset(discover_execution_surfaces())


def validate_policy_inventory(discovered_surfaces: set[str] | None = None) -> None:
    discovered = set(discovered_surfaces or REGISTERED_EXECUTION_SURFACES)
    inventoried: set[str] = set()
    for entry in POLICY_INVENTORY:
        if set(entry) != INVENTORY_REQUIRED_FIELDS:
            raise RuntimeError(f"Incomplete Education policy inventory entry: {entry!r}")
        if entry["surface"] in inventoried:
            raise RuntimeError(f"Duplicate Education policy surface: {entry['surface']}")
        if entry["disposition"] not in ALLOWED_DISPOSITIONS:
            raise RuntimeError(f"Invalid Education policy disposition: {entry!r}")
        if not entry["callable_or_topic"] or not entry["resource_path"]:
            raise RuntimeError(f"Unroutable Education policy entry: {entry!r}")
        if not entry["actor_audience"] or not entry["focused_test"]:
            raise RuntimeError(f"Untested Education policy entry: {entry!r}")
        inventoried.add(entry["surface"])
    if inventoried != discovered:
        missing = sorted(discovered - inventoried)
        stale = sorted(inventoried - discovered)
        raise RuntimeError(
            f"Education policy inventory drift: missing={missing!r} stale={stale!r}"
        )


validate_policy_inventory()
