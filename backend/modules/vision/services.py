"""Service-layer entry points other modules may import (the sanctioned cross-module boundary)."""


def observe_printer_detection(monitor, raw, status):
    """The printer's own camera reports (docs/bambu-hms.md): see printer_native.observe. Never raises."""
    from modules.vision.printer_native import observe
    return observe(monitor, raw, status)


def alert_jpeg(printer_id, detection_path=None):
    """Read a detection still from its printer directory, or take one when missing."""
    import asyncio
    from modules.vision.printer_native import MAX_SNAPSHOT_BYTES, live_jpeg
    if detection_path:
        from modules.vision.training_service import snapshot
        if detection_path.split("/")[:-1] != [str(printer_id)]:
            return None
        try:
            data, *_ = snapshot(printer_id, detection_path, max_bytes=MAX_SNAPSHOT_BYTES)
            return data
        except FileNotFoundError:
            pass
    return asyncio.run(live_jpeg(printer_id))
