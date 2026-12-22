"""Printer selection shared by startup checks and monitor inventories."""
from typing import NamedTuple


class Monitor(NamedTuple):
    name: str
    brand: str
    where: str


_ACTIVE = " AND api_host IS NOT NULL AND is_active IS TRUE"
PRUSALINK = Monitor("prusalink_monitor", "PrusaLink", "api_type='prusalink'" + _ACTIVE)
OCTOPRINT = Monitor("octoprint_monitor", "OctoPrint", "api_type='octoprint'" + _ACTIVE)
ULTIMAKER = Monitor("ultimaker_monitor", "Ultimaker", "api_type='ultimaker'" + _ACTIVE)
ELEGOO_CC2 = Monitor("elegoo_cc2_monitor", "Elegoo CC2", "api_type='elegoo_cc2'" + _ACTIVE)
ELEGOO = Monitor("elegoo_monitor", "Elegoo", "api_type='elegoo'" + _ACTIVE)
ANYCUBIC_LAN = Monitor("anycubic_lan_monitor", "Anycubic LAN", "api_type='anycubic_lan'" + _ACTIVE)
