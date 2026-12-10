"""Inventory move interface available to standalone telemetry daemons.

The composition root is lazy because daemons don't construct the API registry.
All implementations leave locks, transaction ownership, and commit to callers.
"""
from typing import Protocol


class InventoryMoves(Protocol):
    def observe_empty_slots(self, connection, printer_id, numbers): ...
    def observe_slots(self, db, printer_id, observations, incoming_ids, current_user, *, trays=None, h3c=False): ...
    def observed_departures(self, conn, printer_id, observations, incoming_ids, *, trays=None, h3c=False): ...
    def lock_slot_graph(self, db, slot_id=None, spool_id=None, *, printer_id=None, for_consumption=False): ...
    def break_seal(self, conn, spool_id): ...


def inventory_moves() -> InventoryMoves:
    from modules.inventory.slot_assignments import TelemetryInventoryMoves
    return TelemetryInventoryMoves()
