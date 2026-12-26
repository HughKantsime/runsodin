"""Short-lived, per-worker health checks for RTSP cameras served by go2rtc."""
import asyncio
import socket
from contextvars import Context, copy_context
from hashlib import blake2b

import httpx

from core.itar import ItarOutboundBlocked, enforce_host_destination
from core.webhook_utils import DeviceDestinationBlocked, DeviceHostUnresolved, device_connect_ip
from modules.printers.camera_relay import RelaySecretUnavailable
from modules.printers.camera_urls import _url_endpoint
from modules.printers.go2rtc_access import go2rtc_target
from modules.printers.route_utils import mjpeg_stream_name
from modules.printers.routes_camera_snapshot import MAX_FRAME_BYTES

FRAME_TIMEOUT = 4
LOOKUP_TIMEOUT = 1
CONNECT_TIMEOUT = 1.5
CACHE_SECONDS = 8
IDLE_SECONDS = 300
MAX_CHECKS = 4
_cache = {}
_pending = {}
_lookups = set()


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


def _lookup_finished(future):
    _lookups.discard(future)
    if not future.cancelled():
        future.exception()  # Retrieve failures even if the caller timed out.


async def _camera_port(source_url):
    if len(_lookups) >= MAX_CHECKS:
        return "unknown"
    endpoint = _url_endpoint(source_url)
    if not endpoint or not endpoint[1] or endpoint[0] not in ("rtsp", "rtsps"):
        return "unknown"
    _, host, port = endpoint
    try:
        # A deadline stops the wait, but the resolver thread still occupies a slot.
        loop = asyncio.get_running_loop()
        lookup = loop.run_in_executor(None, copy_context().run, device_connect_ip, host, port)
        _lookups.add(lookup)
        lookup.add_done_callback(_lookup_finished, context=Context())
        address = await asyncio.wait_for(asyncio.shield(lookup), LOOKUP_TIMEOUT)
        enforce_host_destination(address, scheme="camera")
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setblocking(False)
            await asyncio.wait_for(loop.sock_connect(sock, (address, port)), CONNECT_TIMEOUT)
        return "no_picture"
    except (DeviceHostUnresolved, OSError):
        return "unreachable"
    except (ItarOutboundBlocked, DeviceDestinationBlocked):
        return "blocked"


def _remember(key, state, valid_until):
    # Keep only the result, without retaining a request context or the source.
    expiry = asyncio.get_running_loop().call_later(
        IDLE_SECONDS, _cache.pop, key, None, context=Context())
    _cache[key] = (state, valid_until, expiry)


async def _run(key, source_url):
    try:
        state = await _frame_state(key[0])
        if state is None:
            state = await _camera_port(source_url)
        _remember(key, state, asyncio.get_running_loop().time() + CACHE_SECONDS)
        return state
    finally:
        _pending.pop(key, None)


async def check(printer_id, source_url) -> str:
    # Admission runs without yielding on the worker's event loop. A disconnected
    # caller must not cancel the shared check or release its slot prematurely.
    key = (printer_id, blake2b(source_url.encode(), digest_size=8).digest())
    cached = _cache.pop(key, None)
    if cached:
        state, valid_until, expiry = cached
        expiry.cancel()
        if asyncio.get_running_loop().time() < valid_until:
            _remember(key, state, valid_until)
            return state
    task = _pending.get(key)
    if task is None:
        if len(_pending) >= MAX_CHECKS:
            return "unknown"
        task = _pending[key] = asyncio.create_task(_run(key, source_url))
    return await asyncio.shield(task)
