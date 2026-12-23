"""Moonraker endpoints, webcam selection and URL resolution."""
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

from core.webhook_utils import DeviceDestinationBlocked, split_device_host
from modules.printers.camera_urls import _HOST_PORT_RE, valid_discovery_characters

MJPEG_SERVICES = ("mjpegstreamer", "mjpegstreamer-adaptive", "uv4l-mjpeg")


@dataclass(frozen=True)
class WebcamResult:
    stream: str = ""
    snapshot: str = ""
    replaces: str | None = None
    reason: str | None = None
    answering_ip: str | None = None
    refused_host: str | None = None
    pickup_reason: str | None = None


def moonraker_endpoint(configured_host):
    try:
        host, port = split_device_host(configured_host)
    except DeviceDestinationBlocked:
        # Legacy monitor rows split the final port with int(), defaulting to 80.
        raw = (configured_host or "").strip()
        prefix, separator, suffix = raw.rpartition(":")
        # A single trailing slash made the legacy port nonnumeric (e.g. :7125/ -> 80).
        authority = raw.removesuffix("/")
        if (not separator or any(ch in authority for ch in "/?#@\\")
                or (":" in prefix and not prefix.endswith("]"))):
            raise
        host, _ = split_device_host(prefix.strip())
        try:
            port = int(suffix)
        except ValueError:
            port = 80
    return host, 80 if port is None else port


def moonraker_for_printer(printer):
    """Build a command adapter, or refuse an invalid stored address without sending."""
    from core.crypto import decrypt
    from modules.printers.adapters.moonraker import MoonrakerPrinter

    try:
        host, port = moonraker_endpoint(printer.api_host)
    except DeviceDestinationBlocked:
        return None
    key = decrypt(printer.api_key) if printer.api_key else ""
    return MoonrakerPrinter(host, port=port, api_key=key, model=printer.model, machine_type=printer.machine_type)


def choose_webcam(entries):
    fallback = None
    for cam in entries:
        if not isinstance(cam, dict) or cam.get("enabled") is False:
            continue
        if cam.get("service") in MJPEG_SERVICES:
            return cam
        if fallback is None and "service" not in cam:
            fallback = cam
    return fallback


def webcam_candidates(value, host, port):
    if not value:
        return []
    # urlsplit/urljoin can discard control characters and empty fragments.
    if not valid_discovery_characters(value):
        raise ValueError("Invalid webcam address")
    parsed = urlsplit(value)
    authority = host if ":" not in host or host.startswith("[") else f"[{host}]"
    if parsed.scheme or value.startswith("//"):
        if (parsed.scheme not in {"", "http", "https", "rtsp", "rtsps"} or not parsed.hostname
                or not _HOST_PORT_RE.fullmatch(parsed.netloc) or parsed.port == 0):
            raise ValueError("Invalid webcam address")
        if parsed.hostname.removesuffix(".") in {"localhost", "127.0.0.1", "::1"}:
            port_suffix = f":{parsed.port}" if parsed.port is not None else ""
            return [urlunsplit(parsed._replace(scheme=parsed.scheme or "http", netloc=authority + port_suffix))]
        return [value if parsed.scheme else "http:" + value]

    origins = []
    if port not in (80, 7125, 7130):
        origins.append(f"http://{authority}:{port}")
    origins.extend((f"http://{authority}", f"https://{authority}"))
    return [urljoin(origin + "/", value) for origin in origins]
