"""Short-lived, per-worker health checks for RTSP cameras served by go2rtc."""
import asyncio
import socket
from contextvars import Context

import httpx

from core.itar import ItarOutboundBlocked, enforce_host_destination
from core.webhook_utils import DeviceDestinationBlocked, DeviceHostUnresolved, device_connect_ip
from modules.printers.camera_relay import RelaySecretUnavailable
from modules.printers.camera_urls import _url_endpoint
from modules.printers.go2rtc_access import go2rtc_target
from modules.printers.route_utils import mjpeg_stream_name
from modules.printers.routes_camera_snapshot import MAX_FRAME_BYTES

FRAME_TIMEOUT = 4
CACHE_SECONDS = 8
IDLE_SECONDS = 300
MAX_CHECKS = 4
_cache = {}
_pending = {}


async def _frame_state(printer_id):
    """Only a missing picture or a read timeout warrants checking the camera port."""
    reading = False

    async def trace(event, info):
        # The total deadline can fire before httpx's individual timeouts.
        # A slow connection to go2rtc is not a missing camera frame.
        nonlocal reading
        if event.endswith(".receive_response_headers.started"):
            reading = True

    try:
        async with asyncio.timeout(FRAME_TIMEOUT):
            target = await asyncio.to_thread(go2rtc_target)
            async with httpx.AsyncClient(**{**target.client_kwargs, "trust_env": False}) as client:
                async with client.stream("GET", f"{target.url}/api/frame.jpeg",
                                         params={"src": mjpeg_stream_name(printer_id)},
                                         timeout=FRAME_TIMEOUT, follow_redirects=False,
                                         extensions={"trace": trace}) as response:
                    if response.status_code != 200:
                        return "unknown"
                    reading = True
                    size = 0
                    prefix = b""
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_FRAME_BYTES:
                            return "unknown"
                        prefix += chunk[:3 - len(prefix)]
                    if prefix == b"\xff\xd8\xff":
                        return "ok"
    except httpx.ReadTimeout:
        pass
    except TimeoutError:
        if not reading:
            return "unknown"
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, ItarOutboundBlocked, RelaySecretUnavailable):
        return "unknown"
    return None


async def _camera_port(source_url):
    endpoint = _url_endpoint(source_url)
    if not endpoint or not endpoint[1] or endpoint[0] not in ("rtsp", "rtsps"):
        return "unknown"
    _, host, port = endpoint
    try:
        # Leave room for the TCP connect inside the web client's eight-second wait.
        address = await asyncio.wait_for(asyncio.to_thread(device_connect_ip, host, port), 1.5)
        enforce_host_destination(address, scheme="camera")
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setblocking(False)
            await asyncio.wait_for(asyncio.get_running_loop().sock_connect(sock, (address, port)), 2)
        return "no_picture"
    except (DeviceHostUnresolved, OSError):
        return "unreachable"
    except (ItarOutboundBlocked, DeviceDestinationBlocked):
        return "blocked"


def _remember(printer_id, state, valid_until):
    # Keep only the result, without retaining a request context or the source.
    expiry = asyncio.get_running_loop().call_later(
        IDLE_SECONDS, _cache.pop, printer_id, None, context=Context())
    _cache[printer_id] = (state, valid_until, expiry)


async def _run(printer_id, source_url):
    try:
        state = await _frame_state(printer_id)
        if state is None:
            state = await _camera_port(source_url)
        _remember(printer_id, state, asyncio.get_running_loop().time() + CACHE_SECONDS)
        return state
    finally:
        _pending.pop(printer_id, None)


async def check(printer_id, source_url) -> str:
    # Admission runs without yielding on the worker's event loop. A disconnected
    # caller must not cancel the shared check or release its slot prematurely.
    cached = _cache.pop(printer_id, None)
    if cached:
        state, valid_until, expiry = cached
        expiry.cancel()
        if asyncio.get_running_loop().time() < valid_until:
            _remember(printer_id, state, valid_until)
            return state
    task = _pending.get(printer_id)
    if task is None:
        if len(_pending) >= MAX_CHECKS:
            return "unknown"
        task = _pending[printer_id] = asyncio.create_task(_run(printer_id, source_url))
    return await asyncio.shield(task)
