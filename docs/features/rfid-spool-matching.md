# Matching Bambu rolls to inventory

When a printer first reads a Bambu tag, ODIN checks sealed shelf stock for the same product line, material and colour. A printer that measures remaining filament can use a matching sealed record when it reports **90% or more**. A lower or unavailable reading creates an opened spool and leaves the sealed stock on the shelf.

On the web, the spool card, spool details and **Opened Bambu rolls** checklist show possible matches by spool number. If the rolls are separate, leave their records as they are.

- **This is the sealed roll** moves the tag, current slot and measured balance to the selected sealed record. If the records have different starting weights, ODIN applies the measured percentage to the selected spool’s starting weight. Without a measurement, the selected spool keeps its balance.
- **Not the sealed roll** restores the original shelf record, including its seal and storage location. The tag and its latest measurement stay with a new opened spool. This is available for new automatic matches before the spool has usage or a captured print.
- **Merge into spool** moves the tag onto the selected older opened record and keeps its history. An empty record becomes active again when the opened roll is loaded. A roll retired after a zero-percent reading stays empty after merging. ODIN leaves same-colour opened rolls separate until you choose to merge them.

Both merge actions archive the new duplicate. The two spools must belong to the same organization and still be eligible. ODIN refuses to archive a duplicate that already has recorded usage, a captured print, purchase evidence, a Spoolman link or other inventory history. Removing a newly identified roll from its slot for storage still lets you confirm its suggested match. Corrections require spool editing permission and appear in the audit history.

When a printer reports grams remaining for an identified roll, the slot and spool show the count and its age. The printer counts the filament it feeds, including prints started outside ODIN. A scale reading requires weighing the roll separately.

ODIN flags a difference on the card when the counts differ by more than 25 g **and** more than 5% of the nominal roll weight. If the printer omits the nominal weight, ODIN uses the spool’s starting weight for this comparison. Inventory, low-stock alerts and reorder totals continue to use ODIN’s balance.
