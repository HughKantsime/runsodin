"""SQL projections for a physical print and its current or retired printer (pj, p)."""
PRINTER_NAME = "COALESCE(p.name, COALESCE(pj.printer_name, 'Printer') || ' (deleted)')"

# A missing live printer is never evidence of public visibility.
PRINTER_VISIBLE = """(
    (p.id IS NOT NULL AND (p.org_id = :org OR p.org_id IS NULL OR p.shared IS TRUE))
    OR (pj.printer_id IS NULL AND (pj.deleted_printer_org_id = :org OR pj.deleted_printer_public IS TRUE))
)"""
