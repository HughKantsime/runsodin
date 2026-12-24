# Filament inventory

## When a print took too much off a spool

Use [Correct filament used in Print Archive](print-archive.md) to lower the amount charged to a finished print. If ODIN recorded 40 g and the print used 12 g, enter 12 g. ODIN puts 28 g back on the spool and updates the print’s material cost. The original use stays on the same line in spool history with the corrected amount.

A new weight takes priority. If you weighed or edited the spool after the deduction, or a printer reading replaced its balance, ODIN keeps that newer balance. An unknown balance stays unknown. A later print’s use still counts.

**Undo** takes back only the grams that the correction returned. It keeps any newer weight. If too little filament remains, ODIN leaves the whole correction in place.

Use **Use filament** on the spool to record extra use. For a spool linked to Spoolman, manage stock there. Archived, merged and deleted spools cannot be corrected from the print.
