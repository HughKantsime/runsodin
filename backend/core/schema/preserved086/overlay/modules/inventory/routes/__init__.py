"""Inventory routes package — assembles all sub-routers."""

from fastapi import APIRouter
from modules.inventory import change_events  # register transaction listeners
from .spool_ops import router as spool_ops_router
from .spools import router as spools_router
from .filament_slots import router as filament_slots_router
from .drying_logs import router as drying_logs_router
from .filament_library import router as filament_library_router
from .spoolman import router as spoolman_router

from .browse import router as browse_router

router = APIRouter()
from .label_designs import router as labels_router
from .serial_labels import router as serial_labels_router
router.include_router(labels_router)
router.include_router(serial_labels_router)
router.include_router(browse_router)
# spool_ops first: static paths (/spools/export, /spools/labels/batch, etc.)
# must register before parameterized /spools/{spool_id} in spools_router
from .stock import router as stock_router
router.include_router(stock_router)
from .rfid_onboarding import router as rfid_onboarding_router
router.include_router(rfid_onboarding_router)
from .receive_bulk import router as receive_bulk_router
router.include_router(receive_bulk_router)
from .spool_tags import spools_tags_router, tag_scan_router
router.include_router(spools_tags_router)
router.include_router(tag_scan_router)
router.include_router(spool_ops_router)
router.include_router(spools_router)
router.include_router(filament_slots_router)
from .catalogue import router as catalogue_router, slot_router as catalogue_slot_router
router.include_router(catalogue_slot_router)
router.include_router(catalogue_router)
from .open_catalogue import router as open_catalogue_router
router.include_router(open_catalogue_router)
router.include_router(drying_logs_router)
# Phase 2 agent-surface alias for MCP list_filaments tool.
router.include_router(filament_library_router)
router.include_router(spoolman_router)

from .conflicts import router as conflicts_router
router.include_router(conflicts_router)
from .custom_fields import router as custom_fields_router
router.include_router(custom_fields_router)
