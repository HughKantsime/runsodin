"""Customer explanations for the complete accounting-reason vocabulary."""
DEFAULT = ('default', 'ODIN could not tell which spool fed this print', 'Settle this print')
# Explicit even for fallback text: the source-census test rejects uncatalogued reasons.
REASONS = frozenset('''ambiguous_legacy_file ambiguous_start_spool archive_graph_changed
archive_ownership_unresolved attempt_already_accounted attempt_linkage_changed attempt_usage_without_archive
controlled_reprint_not_measured rack_feed_unverified single_filament_slot_unverified
conflicting_material_quantities contradictory_start_identity ended_while_unconfirmed external_accounting
first_seen_mid_print foreign_file foreign_job_printer foreign_spool incomplete_mapping invalid_captured_spool
invalid_mapping invalid_material_metadata invalid_material_quantity invalid_measured_quantity invalid_start_snapshot
inventory_shortfall job_usage_unattributed legacy_usage_unattributed material_source_bound_exceeded manual_usage_during_print
measured_material_distribution_unknown missing_explicit_file missing_file missing_material_mapping missing_material_plan
missing_or_invalid_start_snapshot missing_physical_print missing_scheduled_job missing_spool multiple_trays_observed
no_bound_spool non_successful_attempt_quantity_unconfirmed non_successful_material_distribution_unknown nothing_deducted
project_import spool_change_pending spool_identity_changed spool_owner_changed tray_evidence_incomplete
unknown_material_quantity unknown_spool_balance operator_settled operator_settled_no_deduction operator_accepted_existing
operator_accepted_shortfall operator_moved_shortfall missing_price missing_net_weight invalid_price invalid_net_weight'''.split())
CAUSES = dict.fromkeys(REASONS, DEFAULT)
for reasons, text, title, next_step in [
    ('no_bound_spool', 'no_bound_spool', 'No spool was bound to the slot this print used', 'Bind spools on the Printers page; settle this print'),
    ('spool_change_pending', 'spool_change_pending', 'The spool in the slot changed and was not confirmed', 'Confirm the spool on the Printers page; ODIN then deducts by itself'),
    ('unknown_spool_balance', 'unknown_spool_balance', 'The spool has no known balance', 'Weigh the spool, or settle to record the use'),
    ('measured_material_distribution_unknown', 'amounts_disagree', 'The printer reading and sliced amounts disagree', 'Check each slot before settling this print'),
    ('non_successful_attempt_quantity_unconfirmed non_successful_material_distribution_unknown unknown_material_quantity', 'not_finished_no_amount',
     'The print did not finish and the printer reported no amount', 'Settle with the grams used'),
    ('first_seen_mid_print ended_while_unconfirmed', 'not_whole_print', 'ODIN did not see the whole print', 'Settle with the grams used'),
    ('attempt_usage_without_archive job_usage_unattributed legacy_usage_unattributed', 'already_deducted',
     'Filament was already deducted another way', 'Settle: keep the existing deduction'),
    ('manual_usage_during_print', 'manual_use_during_print', 'Someone logged filament use by hand on this spool after the print started', 'Settle this print'),
    ('controlled_reprint_not_measured', 'controlled_reprint', 'Filament use for a controlled reprint needs to be settled by hand', 'Settle this print'),
    ('rack_feed_unverified', 'rack_feed', 'The printer can feed filament from outside the observed tray', 'Settle this print'),
    ('single_filament_slot_unverified', 'single_slot_unverified', 'ODIN could not confirm that this printer had just one filament slot', 'Settle this print'),
    ('inventory_shortfall', 'inventory_shortfall', 'The spool had less filament than the print used', 'Check which roll finished the print, or keep it as recorded'),
    ('archive_ownership_unresolved', 'records_disagree', "The print's job, file or organisation records disagree", 'An administrator must review it'),
]:
    for reason in reasons.split():
        CAUSES[reason] = (text, title, next_step)


def describe(reason, ownership_source=None):
    if reason == 'archive_ownership_unresolved' and ownership_source in ('missing_job_file', 'source_graph_changed'):
        text, title, next_step = 'started_at_printer', 'The print was started at the printer, not from an ODIN job', 'Settle this print'
    else:
        text, title, next_step = CAUSES.get(reason, DEFAULT)
    return dict(code=reason, text=text, title=title, next_step=next_step)
