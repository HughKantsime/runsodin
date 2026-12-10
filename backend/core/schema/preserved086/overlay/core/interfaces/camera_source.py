"""Effective camera classification for API modules and standalone daemons."""
from types import SimpleNamespace


def camera_source(printer) -> str | None:
    from modules.printers.route_utils import get_camera_url
    get = printer.get if hasattr(printer, "get") else lambda key: getattr(printer, key, None)
    stored = get("camera_url")
    url = get_camera_url(SimpleNamespace(
        id=get("id"), camera_url=stored, api_type=get("api_type"), api_key=get("api_key"),
        api_host=get("api_host"), model=get("model")))
    if not url:
        return None
    return "configured" if stored else "auto"
