MODULE_ID = "inventory"
MODULE_VERSION = "1.0.0"
MODULE_DESCRIPTION = "Spool and filament inventory, consumables, and drying logs"

ROUTES = [
    "inventory.routes",
]

TABLES = [
    "spools",
    "filament_library",
    "spool_usage",
    "drying_logs",
    "consumables",
    "product_consumables",
    "consumable_usage",
]

PUBLISHES = [
    "inventory.spool_created",
    "inventory.spool_updated",
    "inventory.spool_deleted",
    "inventory.filament_created",
    "inventory.filament_updated",
    "inventory.filament_deleted",
    "inventory.spool_low",
    "inventory.spool_empty",
    "inventory.consumable_low",
]

SUBSCRIBES = []

IMPLEMENTS = ["RfidIdentityProvider"]

REQUIRES = []

DAEMONS = []


def register(app, registry) -> None:
    """Register the inventory module routes."""
    from modules.inventory import routes, rfid_identity
    from core.interfaces.rfid_identity import INTERFACE_NAME

    registry.register_provider(INTERFACE_NAME, rfid_identity)

    app.include_router(routes.router, prefix="/api")
    app.include_router(routes.router, prefix="/api/v1")
