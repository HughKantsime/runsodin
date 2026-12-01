# Maintenance intervals

In **Maintenance → Task Templates**, add or edit a task. Enter any combination of print hours, calendar days, completed prints, and grams of filament. For a 1 kg interval, enter 1000 grams. Choose the printers or models the task applies to.

Each printer tracks the task separately. At 80% of any interval the task is due soon. At 100% it is overdue. The status and alert show which interval is furthest along. Both compare and display whole grams and tenths of a print hour, rounding halves up. The smallest displayed intervals are 1 g and 0.1 h. Log service for that task to start its intervals again.

Print count follows the printer’s completed-print counter. Filament counts the grams charged to that printer, including usage recorded for failed or cancelled prints. A corrected or reversed charge updates the total for its original use date. Moving a charge between printers counts it on the printer it belongs to now. Spool adjustments without a printer are excluded.

A task with no service history uses the printer’s lifetime totals. Older service records have no print-count or filament reading. For those tasks, counting starts the next time you log service. Hours and days continue from the existing service record. If a hard-deleted spool had usage after a backdated service, the filament reading for that service is unknown. Logging a current service starts a new reading.
