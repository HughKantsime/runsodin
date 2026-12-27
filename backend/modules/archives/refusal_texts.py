"""English fallbacks and stable translation keys for archive filament actions."""
from core import filament_ledger as ledger
from core.interfaces.filament_ownership import EXTERNALLY_MANAGED_DETAIL
from core.rbac import unscoped_write_detail

TEMPLATES = {
    'imported': 'Imported history has no print to settle.',
    'education': 'This print belongs to an Education submission. Its filament is not settled here.',
    'unreadable_start': "This print's start records cannot be read. An administrator must review them before its filament can be settled.",
    'missing_print': 'This archive has no physical print record. An administrator must review it before its filament can be settled.',
    'records_disagree': "This print's job, file or organisation records disagree. An administrator must review it before its filament can be settled.",
    'hidden_usage': "Part of this print's filament is on a spool you cannot see. Someone with access to it must settle this print.",
    'not_unresolved': "This print's filament is already settled. Nothing was changed.",
    'reconciliation_required': 'The spool had less filament than this print used. Open the print and choose Another roll took over or Keep as recorded.',
    'invalid_settlement': 'Check the spool and manual-use selections. Grams must be numbers greater than zero and at most 10000; each selection must be unique and within the allowed limit.',
    'already_deducted': "Filament for this print was already deducted. Choose 'Keep the existing deduction' to close it.",
    'deduction_evidence': "Filament for this print was already deducted ({grams} g, {used_at}). Choose 'Keep the existing deduction' to close it.",
    'no_existing': 'No existing deduction was found. Name a spool or choose a reason for no deduction.',
    'unknown_manual_usage': 'A selected manual-use row is no longer available for this print. Reload the print and review its manual use again.',
    'manual_usage_unreviewed': "Manual use was recorded against this job. Say for each row whether it was this print's filament.",
    'remove_entries': 'Remove the spool entries to choose no further deduction, or choose Deduct filament.',
    'choose_spool': 'Name at least one spool, or choose a reason for no deduction',
    'confirm_balances': 'Only confirm balances for the spools used by this print',
    'inaccessible_spool': 'This spool is not available for this print. Choose a spool in the same organisation that you can access.',
    'manual_total': 'Name the spool and total grams for every manual use counted for this print',
    'manual_usage_exceeds': 'The manual use you counted already took more from spool {spool_id} than this print used. Untick a row or correct the grams.',
    'unknown_print_time': "Spool {spool_id}: The print time is unknown, so ODIN cannot tell whether its balance already includes this use. Choose 'No further deduction', or confirm you want to deduct anyway.",
    'unknown_balance_time': "Spool {spool_id}: The balance time cannot be read, so ODIN cannot tell whether its balance already includes this use. Choose 'No further deduction', or confirm you want to deduct anyway.",
    'spool_added': "Spool {spool_id}: This spool was added after this print ended. Choose 'No further deduction', or confirm you want to deduct anyway.",
    'balance_set_after_print': "Spool {spool_id}: Its balance was set during or after this print and may already include this use. Choose 'No further deduction', or confirm you want to deduct anyway.",
    'linkage_changed': 'The job linked to this print changed. Refresh and try again.',
    'busy': 'Filament records are busy. Refresh and try again.',
    'print_changed': 'The print changed. Reload it and try again.',
    'not_flagged': 'This print is not waiting for a spool balance review. Nothing was changed.',
    'unreadable_usage': 'The recorded filament use could not be read.',
    'no_shortfall': 'This spool has no shortfall recorded for this print.',
    'spool_unavailable': 'Choose another spool.',
    'spool_in_print': 'This spool already has filament recorded for this print.',
    'corrected': 'Undo the correction on this print first.',
    'no_deduction': 'The deduction recorded for this spool could not be found.',
    'unknown_balance': 'Weigh this spool first, then try again.',
    'invalid_correction': 'Choose each spool once, enter zero or a positive number of grams and add a note of up to 1000 characters.',
    'shortfall': 'This spool ran out during the print, so ODIN does not know how much it really gave.',
    'settle_first': 'Nothing was taken from a spool for this print yet. Settle its filament first.',
    'recorded_only': 'Only prints with recorded filament use can be corrected.',
    'printer_changed': 'The printer on this record has changed.',
    'delivered': 'The delivered record for this job is locked.',
    'spool_not_found': 'Spool not found.',
    'no_automatic': 'There is no automatic deduction for this spool on this print.',
    'nothing_deducted': 'No filament was deducted from this spool.',
    'unused_spool': 'Choose a spool that was used for this print.',
    'correction_changed': 'The correction changed. Reload this print and try again.',
    'manual_floor': "{grams} g of this print's use was entered by hand on the spool and cannot be lowered here.",
    # Shared ledger, ownership, job and order checks retain their own English errors.
    'duplicate_usage': ledger.DUPLICATE_USAGE,
    'missing_usage': ledger.MISSING_USAGE,
    'claimed_usage': ledger.CLAIMED_USAGE,
    'backfill_claimed': ledger.BACKFILL_CLAIMED,
    'missing_spool': ledger.MISSING_SPOOL,
    'invalid_balance': ledger.INVALID_BALANCE,
    'standing': ledger.STANDING,
    'lower_only': ledger.LOWER_ONLY,
    'unavailable': ledger.UNAVAILABLE,
    'spoolman': ledger.SPOOLMAN,
    'deduction_only': ledger.DEDUCTION_ONLY,
    'undo_stock': ledger.UNDO_STOCK,
    'no_correction': ledger.NO_CORRECTION,
    'deduction_changed': ledger.DEDUCTION_CHANGED,
    'balance_unchanged': 'The correction left the balance unchanged.',
    'balance_unknown': 'The spool balance is unknown.',
    'newer_balance': 'A newer balance was kept.',
    'balance_updated': 'The spool balance was updated.',
    'external': EXTERNALLY_MANAGED_DETAIL,
    'archive_not_found': 'Archive not found',
    'print_not_found': 'Print not found',
    'education_workflow': 'This print must be managed through its Education workflow.',
    'education_job': 'This job belongs to Education. Use the Education workflow; an unresolved printer command must be reconciled before further action.',
    'education_unavailable': 'Education policy unavailable',
    'finish_print': 'Finish this print before correcting its filament.',
    'missing_archive': 'This print has no archive yet. Try again after its archive is recorded.',
    'archive_disagrees': 'The print and its archive disagree. Resolve their history before making a correction.',
    'print_confirmation': 'Resolve the open print confirmation on this printer first.',
    'printer_start': 'Resolve the pending print start on this printer first.',
    'job_start': 'Resolve the pending print start for this job first.',
    'finish_job': 'Finish or resolve the linked job before correcting this print.',
    'print_linkage': 'The print linkage changed. Reload before correcting this print.',
    'order_missing': 'Production order no longer exists',
    'order_unavailable': 'Order production service unavailable',
    'unscoped_job': unscoped_write_detail('job'),
}
_BY_MESSAGE = {message: key for key, message in TEMPLATES.items() if '{' not in message}


def sentence(text, **params):
    return dict(text=text, params=params, message=TEMPLATES[text].format(**params))


def shared_sentence(message):
    """Map shared errors at this boundary, preserving unknown provider messages."""
    if isinstance(message, dict):
        return message
    key = _BY_MESSAGE.get(message) if isinstance(message, str) else None
    return sentence(key) if key else dict(message=message)


def fields(name, detail):
    result = {name: detail['message'] if detail else None}
    if detail and detail.get('text'):
        result[name + '_text'] = detail['text']
        result[name + '_params'] = detail['params']
    return result
