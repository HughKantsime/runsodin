"""Printer selection shared by startup checks and monitor inventories."""
from typing import NamedTuple


class Monitor(NamedTuple):
    name: str
    brand: str
    where: str
    exists: str  # complete statement for the start-up check
    rows: str    # complete statement for the monitor's own inventory


def _monitor(name, brand, kind, columns):
    # Whole statements are built here from constants only, so no caller
    # assembles SQL text at the point of execution.
    where = "api_type='" + kind + "' AND api_host IS NOT NULL AND is_active IS TRUE"
    return Monitor(name, brand, where,
                   "SELECT 1 FROM printers WHERE " + where + " LIMIT 1",
                   "SELECT " + columns + " FROM printers WHERE " + where)


PRUSALINK = _monitor("prusalink_monitor", "PrusaLink", "prusalink", "id, name, api_host, api_key")
OCTOPRINT = _monitor("octoprint_monitor", "OctoPrint", "octoprint", "id, name, api_host, api_key")
ULTIMAKER = _monitor("ultimaker_monitor", "Ultimaker", "ultimaker", "id, name, api_host")
RAISE3D = _monitor("raise3d_monitor", "Raise3D", "raise3d", "id, name, api_host, api_key")
ELEGOO_CC2 = _monitor("elegoo_cc2_monitor", "Elegoo CC2", "elegoo_cc2", "id,api_host,api_key")
ELEGOO = _monitor("elegoo_monitor", "Elegoo", "elegoo", "id, name, api_host, api_key")
ANYCUBIC_LAN = _monitor("anycubic_lan_monitor", "Anycubic LAN", "anycubic_lan", "id,name,api_host")


def printer_inventories(read, shutdown, log, *, initial=None):
    """Yield the last successful list each cycle so monitors can still check thread health.

    Supply an empty initial inventory to retry even a failed first read.
    """
    import sqlite3
    from sqlalchemy.exc import DBAPIError

    inventory = initial
    failed = False
    while True:
        try:
            inventory = read()
        except (DBAPIError, sqlite3.OperationalError) as exc:
            if inventory is None:
                raise
            if not failed:
                log.warning("Could not read the printer list from the database (%s). "
                            "Keeping current connections.", type(exc).__name__)
                failed = True
        else:
            if failed:
                log.info("The printer list is available again.")
                failed = False
        yield inventory
        if shutdown.wait(10):
            return
