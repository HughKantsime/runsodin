"""Bambu port-6000 JPEG protocol and process-local, latest-frame fan-out."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
import logging
import socket
import ssl
import struct
from time import monotonic

from fastapi.responses import StreamingResponse

from core import printer_camera_health
from core.itar import ItarOutboundBlocked, enforce_host_destination
from core.webhook_utils import DeviceDestinationBlocked, DeviceHostUnresolved, device_connect_ip
from modules.printers.printer_models import BAMBU_CHAMBER_CAMERA_MODELS, bambu_model_name

log = logging.getLogger("odin.camera_relay")
PORT = 6000
MAX_FRAME_BYTES = 4 * 1024 * 1024
CONNECT_TIMEOUT = 5
HANDSHAKE_TIMEOUT = 5
# Three seconds: the mark must be stored before the web first asks, 9 s after a view opens
# (the relay takes 3 to 4.5 s to connect). A late first frame still records ok.
FIRST_FRAME_WAIT = 3
READ_TIMEOUT = 15
FRAME_TIMEOUT = 30
IDLE_GRACE = 5
MAX_BACKOFF = 8
SOURCE = "bambu-chamber://auto"
BOUNDARY = "odin-chamber"


@dataclass(frozen=True)
class ChamberSource:
    host: str = field(repr=False)
    access_code: str = field(repr=False)


def chamber_source(printer):
    """Derived only; a configured camera always takes precedence."""
    from core import crypto
    if (printer.camera_url or printer.api_type != "bambu"
            or bambu_model_name(printer.model) not in BAMBU_CHAMBER_CAMERA_MODELS
            or not printer.api_host or not printer.api_key):
        return None
    try:
        serial, code = crypto.decrypt(printer.api_key).split("|")
        if serial and code and len(code.encode()) <= 32 and "\0" not in code:
            return ChamberSource(printer.api_host, code)
    except Exception:
        pass
    return None


def drop_unchanged_marker(update_data, printer):
    """The auto chamber marker from GET sent back unchanged on update: nothing to store."""
    if update_data.get("camera_url") == SOURCE and chamber_source(printer):
        del update_data["camera_url"]


class InvalidFrame(ValueError):
    pass


class _Attempt:
    def __init__(self, record):
        self.record = record
        self.connected = False
        self.timer = None

    def mark_connected(self):
        self.connected = True
        self.timer = asyncio.get_running_loop().call_later(FIRST_FRAME_WAIT, self.record, "no_picture")

    def cancel_timer(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def failure(self, exc):
        if isinstance(exc, DeviceHostUnresolved):
            return "unreachable"
        if isinstance(exc, (ItarOutboundBlocked, DeviceDestinationBlocked)):
            return "blocked"
        return "no_picture" if self.connected or isinstance(exc, InvalidFrame) else "unreachable"


async def frames(source, attempt=None):
    """Connect to the policy-approved literal, authenticate, then yield bounded JPEGs."""
    address = await asyncio.wait_for(
        asyncio.to_thread(device_connect_ip, source.host, PORT), CONNECT_TIMEOUT)
    # ITAR mode: never connect, or send the access code, outside the local network.
    enforce_host_destination(address, scheme="camera")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # printer certificates are self-signed
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    sock = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM)
    sock.setblocking(False)
    writer = None
    try:
        await asyncio.wait_for(asyncio.get_running_loop().sock_connect(sock, (address, PORT)), CONNECT_TIMEOUT)
        reader, writer = await asyncio.wait_for(asyncio.open_connection(
            sock=sock, ssl=context, server_hostname="", ssl_handshake_timeout=HANDSHAKE_TIMEOUT),
            HANDSHAKE_TIMEOUT)
        if attempt is not None:
            attempt.mark_connected()
        writer.write(struct.pack("<IIII", 0x40, 0x3000, 0, 0)
                     + b"bblp".ljust(32, b"\0") + source.access_code.encode().ljust(32, b"\0"))
        await asyncio.wait_for(writer.drain(), READ_TIMEOUT)
        while True:
            # One deadline covers header and payload, including a peer that trickles bytes.
            async with asyncio.timeout(READ_TIMEOUT):
                header = await reader.readexactly(16)
                length = struct.unpack_from("<I", header)[0]
                if not 0 < length <= MAX_FRAME_BYTES:
                    raise InvalidFrame("invalid_length")
                payload = await reader.readexactly(length)
                if not payload.startswith(b"\xff\xd8"):
                    raise InvalidFrame("invalid_jpeg")
            yield payload
    finally:
        if writer is not None:
            writer.close()
            # Do not let a silent TLS peer hold the printer's connection slot open.
            writer.transport.abort()
        sock.close()


class _Hub:
    def __init__(self, printer_id, source):
        self.printer_id = printer_id
        self.source = source
        self.condition = asyncio.Condition()
        self.latest = None
        self.sequence = 0
        self.users = 0
        self.stopped = False
        self.expiry = None
        self.last_state = None
        self.last_write = 0
        self.pending_state = None
        self.writer = None
        self.task = asyncio.create_task(self._run())

    def _record(self, state):
        self.pending_state = state
        if self.writer is None or self.writer.done():
            self.writer = asyncio.create_task(self._write_health())

    async def _write_health(self):
        while self.pending_state is not None:
            state, self.pending_state = self.pending_state, None
            now = monotonic()
            if state == self.last_state and now - self.last_write <= 30:
                continue
            self.last_state, self.last_write = state, now
            try:
                await asyncio.to_thread(printer_camera_health.save, self.printer_id, state)
            except Exception:
                log.warning("Could not save camera health")

    async def _run(self):
        backoff = 1
        try:
            while True:
                attempt = _Attempt(self._record)
                stream = frames(self.source, attempt)
                first = True
                try:
                    async for frame in stream:
                        if first:
                            attempt.cancel_timer()
                            first = False
                            self._record("ok")
                        async with self.condition:
                            self.latest = frame
                            self.sequence += 1
                            self.condition.notify_all()
                        backoff = 1
                    failure = "no_picture"
                except Exception as exc:
                    failure = attempt.failure(exc)
                    log.warning("Chamber camera printer %s: %s", self.printer_id, type(exc).__name__)
                finally:
                    attempt.cancel_timer()
                    await stream.aclose()
                    async with self.condition:
                        self.latest = None
                self._record(failure)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF)
        finally:
            async with self.condition:
                self.stopped = True
                self.condition.notify_all()

    async def next_frame(self, sequence):
        async with asyncio.timeout(FRAME_TIMEOUT):
            async with self.condition:
                await self.condition.wait_for(lambda: self.stopped or (
                    self.latest is not None and self.sequence != sequence))
                if self.stopped:
                    raise EOFError
                return self.sequence, self.latest

    async def close(self):
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task
        if self.writer is not None:
            self.writer.cancel()
            with suppress(asyncio.CancelledError):
                await self.writer


class ChamberCameraHub:
    """One hub per printer; replacement and expiry wait for the old socket to close."""
    def __init__(self):
        self.hubs = {}
        self.lock = asyncio.Lock()

    async def acquire(self, printer_id, source):
        async with self.lock:
            hub = self.hubs.get(printer_id)
            if hub and hub.expiry:
                hub.expiry.cancel()
                hub.expiry = None
            if hub and hub.source != source:
                await hub.close()
                hub = None
            if hub is None:
                hub = self.hubs[printer_id] = _Hub(printer_id, source)
            hub.users += 1
            return hub

    async def release(self, hub):
        async with self.lock:
            hub.users -= 1
            if hub.users == 0 and self.hubs.get(hub.printer_id) is hub:
                hub.expiry = asyncio.create_task(self._expire(hub))

    async def _expire(self, hub):
        await asyncio.sleep(IDLE_GRACE)
        async with self.lock:
            if hub.users == 0 and self.hubs.get(hub.printer_id) is hub:
                await hub.close()
                del self.hubs[hub.printer_id]

    async def multipart(self, printer_id, source):
        hub = await self.acquire(printer_id, source)
        sequence = 0
        try:
            while True:
                sequence, frame = await hub.next_frame(sequence)
                yield (f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                       f"Content-Length: {len(frame)}\r\n\r\n").encode() + frame + b"\r\n"
        except (TimeoutError, EOFError):
            return
        finally:
            await asyncio.shield(self.release(hub))


chamber_hub = ChamberCameraHub()


class ChamberCameraResponse(StreamingResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # A disconnect during ASGI send can leave the generator suspended at yield.
            await asyncio.shield(self.body_iterator.aclose())
