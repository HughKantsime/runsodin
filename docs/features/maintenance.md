# Maintenance intervals

In **Maintenance → Task Templates**, add or edit a task. Enter any combination of print hours, calendar days, completed prints, and grams of filament. For a 1 kg interval, enter 1000 grams. Choose the printers or models the task applies to.

Each printer tracks the task separately. At 80% of any interval the task is due soon. At 100% it is overdue. The status and alert show which interval is furthest along. Both compare and display whole grams and tenths of a print hour, rounding halves up. The smallest displayed intervals are 1 g and 0.1 h. Log service for that task to start its intervals again.

Print count follows the printer’s completed-print counter. Filament counts the grams charged to that printer, including usage recorded for failed or cancelled prints. A corrected or reversed charge updates the total for its original use date. Moving a charge between printers counts it on the printer it belongs to now. Spool adjustments without a printer are excluded.

A task with no service history uses the printer’s lifetime totals. Older service records without a print or filament reading show **Unknown** for that interval. Hours and days still use the existing service record.

For a backdated service, **prints since service** shows **Unknown** if the retained print history cannot account for the lifetime count or a counted print has no known date. **Filament since service** shows **Unknown** if a deleted spool had usage after the service, or if an attributed use has no recorded time. Logging service for the task without a date uses the printer’s current readings and sets a fresh baseline for both intervals.

Open **Maintenance history** on a printer’s page to see its five most recent service entries, then choose **All maintenance history** to open **Maintenance → History** for that printer.
History shows up to 200 recent entries, and operators and admins can choose **Export CSV** to download every entry that matches the selected printer and dates.
