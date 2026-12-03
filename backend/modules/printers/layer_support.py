"""Layer telemetry available from each printer protocol."""
from sqlalchemy import case

from core.rbac import get_org_scope, should_filter_org
from modules.printers.models import Printer
from modules.printers.support_levels import normalize


LAYER_SUPPORT = {
    "bambu": "yes",
    "elegoo": "yes",
    "elegoo_cc2": "yes",
    "anycubic_lan": "yes",
    "moonraker": "slicer",
    "prusalink": "no",
    "octoprint": "no",
    "ultimaker": "no",
}


def visible_support(db, actor):
    # Older configured Bambu printers can have a null protocol (MQTT monitor's load_printers).
    legacy_bambu = Printer.api_type.is_(None) & Printer.api_host.is_not(None) & (Printer.api_key != "")
    protocol = case((legacy_bambu, "bambu"), else_=Printer.api_type).label("api_type")
    query = db.query(Printer.id, Printer.name, Printer.model, protocol)
    org = get_org_scope(actor)
    if should_filter_org(actor, org):
        query = query.filter((Printer.org_id == org) | Printer.org_id.is_(None) | Printer.shared.is_(True))
    rows = []
    for printer in query.order_by(Printer.display_order, Printer.id):
        kind = normalize(printer.api_type)
        support = LAYER_SUPPORT.get(kind, "no")
        # Captured S1 LAN prints held curr_layer at zero with Bambu Studio files.
        if kind == "anycubic_lan" and (printer.model or "").strip().casefold() in ("kobra s1", "anycubic kobra s1"):
            support = "slicer"
        rows.append({"id": printer.id, "name": printer.name, "support": support})
    return rows
