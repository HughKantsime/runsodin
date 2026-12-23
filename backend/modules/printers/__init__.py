MODULE_ID = "printers"
MODULE_VERSION = "1.0.0"
MODULE_DESCRIPTION = "Printer communication, adapters, monitors, and fleet management"

ROUTES = [
    "printers.routes_start_next",
    "printers.routes_visit",
    "printers.routes_reservations",
    "printers.routes",           # aggregator
    "printers.camera_routes",
    "printers.routes_camera_snapshot",
    "printers.routes_timelapse_status",
    "printers.routes_crud",
    "printers.routes_status",
    "printers.routes_controls",
    "printers.routes_ams",
    "printers.routes_bambu",
    "printers.routes_ams_env",
    "printers.routes_smart_plug",
    "printers.routes_nozzle",
    "printers.routes_filament_slots",
    "printers.routes_plate_thumbnail",
    "printers.routes_print_objects",
]

TABLES = [
    "printers",
    "printer_reservations",
    "filament_slots",
    "nozzle_lifecycle",
    "printer_telemetry",
    "hms_error_history",
    "ams_telemetry",
    "ams_read_generations",
    "ams_current_reads",
    "ams_report_packets",
    "ams_report_trays",
]

PUBLISHES = [
    "printer.state_changed",
    "printer.connected",
    "printer.disconnected",
    "printer.error",
    "printer.hms_code",
]

SUBSCRIBES = [
    "job.completed",
    "job.failed",
]

IMPLEMENTS = ["PrinterStateProvider", "PrinterBindingProvider"]

REQUIRES = ["NotificationDispatcher", "OrgSettingsProvider", "EducationPolicyProvider", "TimelapseMediaProvider"]

DAEMONS = [
    "printers.monitors.mqtt_monitor",
    "printers.monitors.moonraker_monitor",
    "printers.monitors.prusalink_monitor",
    "printers.monitors.octoprint_monitor",
    "printers.monitors.ultimaker_monitor",
    "printers.monitors.raise3d_monitor",
    "printers.monitors.elegoo_cc2_monitor",
    "printers.monitors.elegoo_monitor",
    "printers.monitors.anycubic_lan_monitor",
]


def register(app, registry) -> None:
    """Register the printers module: routes and PrinterStateProvider."""
    import modules.printers as _self
    from modules.printers import routes, camera_routes, routes_camera_snapshot, routes_timelapse_status

    for router in (routes.router, camera_routes.router, routes_camera_snapshot.router, routes_timelapse_status.router):
        app.include_router(router, prefix="/api")
        app.include_router(router, prefix="/api/v1")
    # Loopback-only pinned relay for HTTP cameras (go2rtc/ffmpeg -> ODIN -> camera).
    from modules.printers import camera_relay
    app.include_router(camera_relay.router)

    registry.register_provider("PrinterStateProvider", _self)
    from modules.printers.binding import PrinterBindingService
    registry.register_provider("PrinterBindingProvider", PrinterBindingService())
    # Filament ownership boundary used by inventory writers without importing
    # this module's read-only display adapter.
    from modules.printers import ledger_display
    ledger_display.register_providers(registry)


def register_subscribers(bus) -> None:
    """Register all printers module event subscribers."""
    from modules.printers import smart_plug
    smart_plug.register_subscribers(bus)
    smart_plug.sweep_open_energy()
