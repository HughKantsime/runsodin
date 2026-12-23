"""Queue short HTTP work without holding up the queue for long responses."""
import asyncio
import os

from starlette.routing import get_route_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class InFlightConfigurationError(ValueError):
    """An invalid request limit or lease prevents startup."""


def in_flight_settings() -> tuple[int | None, float]:
    raw_limit = os.getenv("ODIN_API_IN_FLIGHT") or "4"
    raw_lease = os.getenv("ODIN_API_IN_FLIGHT_LEASE_SECONDS") or "2"
    try:
        limit = None if raw_limit.lower() == "off" else int(raw_limit)
        if limit is not None and ("_" in raw_limit or not 1 <= limit <= 64):
            raise ValueError
    except ValueError:
        raise InFlightConfigurationError("ODIN_API_IN_FLIGHT must be an integer from 1 to 64 or 'off'") from None
    try:
        lease = float(raw_lease)
        if "_" in raw_lease or not 0.5 <= lease <= 30:
            raise ValueError
    except ValueError:
        raise InFlightConfigurationError("ODIN_API_IN_FLIGHT_LEASE_SECONDS must be a number from 0.5 to 30") from None
    return limit, lease


class InFlightLimitMiddleware:
    def __init__(self, app: ASGIApp, *, limit: int, lease_seconds: float, receive_grace_seconds: float = 0.1):
        self.app = app
        self.limit = limit
        self.lease_seconds = lease_seconds
        self.receive_grace_seconds = receive_grace_seconds
        self._slots = None
        self.in_flight = self.waiting = self.peak_waiting = 0
        self.lease_expiries = self.streaming_releases = self.idle_releases = 0

    def snapshot(self) -> dict[str, int | float]:
        return {
            "worker_pid": os.getpid(),
            "limit": self.limit,
            "lease_seconds": self.lease_seconds,
            "in_flight": self.in_flight,
            "waiting": self.waiting,
            "peak_waiting": self.peak_waiting,
            "lease_expiries": self.lease_expiries,
            "streaming_releases": self.streaming_releases,
            "idle_releases": self.idle_releases,
        }

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or get_route_path(scope) in ("/health", "/health/ready"):
            return await self.app(scope, receive, send)

        loop = asyncio.get_running_loop()
        if self._slots is None:
            self._slots = asyncio.Semaphore(self.limit)
        queued = self._slots.locked()
        if queued:
            self.waiting += 1
            self.peak_waiting = max(self.peak_waiting, self.waiting)
        try:
            # Leave receive untouched while waiting. Reading ahead would consume
            # uploads before the body budget and authentication checks run.
            await self._slots.acquire()
        finally:
            if queued:
                self.waiting -= 1
        self.in_flight += 1
        released = False

        def release(*, expired=False, streaming=False, idle=False):
            nonlocal released
            if released:
                return
            released = True
            timer.cancel()
            self.in_flight -= 1
            if expired:
                self.lease_expiries += 1
            if streaming:
                self.streaming_releases += 1
            if idle:
                self.idle_releases += 1
            self._slots.release()

        async def observe_receive() -> Message:
            if released:
                return await receive()
            # Overlapping reads must not cancel each other's grace timers.
            idle_timer = loop.call_later(self.receive_grace_seconds, lambda: release(idle=True))
            try:
                return await receive()
            finally:
                idle_timer.cancel()

        sized = False

        async def observe_send(message: Message) -> None:
            nonlocal sized
            if message["type"] == "http.response.start":
                sized = any(name.lower() == b"content-length" for name, _ in message.get("headers", ()))
            elif message["type"] == "http.response.body" and message.get("more_body") and not sized:
                release(streaming=True)
            await send(message)

        timer = loop.call_later(self.lease_seconds, lambda: release(expired=True))
        try:
            scope["odin.private.in_flight"] = self.snapshot
            await self.app(scope, observe_receive, observe_send)
        finally:
            release()
