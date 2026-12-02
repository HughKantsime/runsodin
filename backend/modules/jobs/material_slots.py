"""Lock current tray bindings before manual completion accounting."""
from core.interfaces.inventory_moves import inventory_moves
from modules.printers.models import FilamentSlot


def locked_printer_slots(db, printer_id):
    inventory_moves().lock_slot_graph(db, printer_id=printer_id, for_consumption=True)
    return db.query(FilamentSlot).filter(
        FilamentSlot.printer_id == printer_id).populate_existing().all()
