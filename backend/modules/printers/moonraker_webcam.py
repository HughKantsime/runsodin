"""Moonraker webcam selection and URL resolution. No network or database access."""
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

from core.webhook_utils import split_device_host
from modules.printers.camera_urls import _HOST_PORT_RE, valid_discovery_characters

MJPEG_SERVICES = ("mjpegstreamer", "mjpegstreamer-adaptive", "uv4l-mjpeg")


@dataclass(frozen=True)
class WebcamResult:
    stream: str = ""
    snapshot: str = ""
    replaces: str | None = None
    reason: str | None = None


def moonraker_endpoint(configured_host):
    host, port = split_device_host(configured_host)
    return host, port or 80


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
        if parsed.scheme and parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
            port_suffix = f":{parsed.port}" if parsed.port is not None else ""
            return [urlunsplit(parsed._replace(netloc=authority + port_suffix))]
        return [value if parsed.scheme else "http:" + value]

    origins = []
    if port not in (80, 7125, 7130):
        origins.append(f"http://{authority}:{port}")
    origins.extend((f"http://{authority}", f"https://{authority}"))
    return [urljoin(origin + "/", value) for origin in origins]
