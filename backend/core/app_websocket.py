"""WebSocket audience enforcement and bounded event delivery."""
import asyncio
import json
import logging
import threading
from fastapi import WebSocket
from sqlalchemy import text
log = logging.getLogger("odin.api")

class ConnectionManager:
    """Manages authenticated WebSockets and scopes tenant/user events."""

    def __init__(self):
        self.active: list[tuple[WebSocket, dict]] = []
        self._readers = {}
        self._policy_lock = threading.Lock()
        self._heartbeat_task = None

    async def connect(self, ws: WebSocket, principal: dict):
        await ws.accept()
        principal["_license_allowed"] = True  # caller completed fresh admission
        self.active.append((ws, principal))
        if self._heartbeat_task is None or self._heartbeat_task.done():
            self._heartbeat_task = asyncio.create_task(self._license_heartbeat())

    def disconnect(self, ws: WebSocket):
        self.active = [(active_ws, principal) for active_ws, principal in self.active if active_ws is not ws]

        reader = self._readers.pop(ws, None)
        if reader is not None:
            reader.cancel()

    async def close(self, ws, code, reason):
        self.disconnect(ws)
        try:
            await asyncio.wait_for(ws.close(code=code, reason=reason), timeout=1)
        except Exception:
            pass

    async def receive_messages(self, ws):
        def active():
            return any(sock is ws for sock, _ in self.active)

        async def receive():
            while active():
                try:
                    async with asyncio.timeout(30):
                        data = await ws.receive_text()
                except TimeoutError:
                    if active():
                        await ws.send_json({"type": "ping"})
                    continue
                if not active():
                    return
                if data == "ping":
                    await ws.send_text("pong")
                    continue
                try:
                    request = json.loads(data)
                except (json.JSONDecodeError, TypeError):
                    continue
                if request == {"type": "subscribe", "channels": ["events"]}:
                    await ws.send_json({"type": "subscribed", "channels": ["events"]})

        reader = self._readers[ws] = asyncio.create_task(receive())
        try:
            await reader
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling() or ws in self._readers:
                raise
        finally:
            self._readers.pop(ws, None)

    def policy_snapshot(self, *, cached=False):
        from core.license_lock import enabled, snapshot
        if not enabled():
            return None
        from core.db import SessionLocal
        with self._policy_lock:
            with SessionLocal() as db:
                # snapshot's cache is keyed by durable revision and entitlement
                # signature/deadline. One read per cycle detects other workers.
                return snapshot(db)

    def principal_allowed(self, principal, *, cached=False):
        from core.license_lock import user_allowed
        try:
            policy = self.policy_snapshot(cached=cached)
            allowed = policy is None or user_allowed(policy, principal.get('id'))
            principal['_license_allowed'] = allowed
            return allowed
        except Exception as exc:
            from core.license_lock import LicenseLockError
            if isinstance(exc, LicenseLockError):
                raise
            raise LicenseLockError('license_policy_unavailable', status=503) from None

    async def _license_heartbeat(self):
        while self.active:
            await asyncio.sleep(1)
            await self.heartbeat_cycle()

    async def heartbeat_cycle(self):
        """Share one revision-checked snapshot across the whole socket audience."""
        audience = list(self.active)
        if not audience:
            return
        displays = [(ws, p) for ws, p in audience if p.get("_auth_kind") == "display"]
        if displays:
            from core.display_session import expired_sockets
            try:
                expired = await asyncio.to_thread(expired_sockets, displays)
            except Exception:
                expired = [ws for ws, _ in displays]
            await asyncio.gather(*(self.close(ws, 4001, "Display link expired") for ws in expired))
            audience = [(ws, p) for ws, p in audience if ws not in expired]
        from core.license_lock import user_allowed
        try:
            policy = await asyncio.to_thread(self.policy_snapshot)
        except Exception:
            # An outage is not a new lock decision. Preserve each admitted
            # principal's last decision until the next successful cycle.
            log.warning('WebSocket license policy temporarily unavailable; retaining individual decisions')
            return
        denied = []
        for ws, principal in audience:
            allowed = policy is None or user_allowed(policy, principal.get('id'))
            principal['_license_allowed'] = allowed
            if not allowed:
                denied.append(ws)
        await asyncio.gather(*(self.close(ws, 4403, 'license_user_locked') for ws in denied))

    @staticmethod
    def _can_receive(principal: dict, user_ids: set[int] | None, org_id: int | None, shared: bool) -> bool:
        if principal.get("_auth_kind") == "display" and user_ids is not None:
            return False
        if user_ids is not None:
            return principal.get("id") in user_ids
        if shared or org_id is None:
            return True
        return (
            principal.get("role") == "admin" and principal.get("group_id") is None
        ) or principal.get("group_id") == org_id

    @classmethod
    def _timeline_connections(cls, connections, printer_id, job_org_id):
        """A Timeline slot also requires access to its active printer and page."""
        from core.db import SessionLocal
        from core.rbac import _is_platform_superadmin
        from core.rbac_policy import page_roles

        try:
            with SessionLocal() as db:
                printer = db.execute(text(
                    "SELECT org_id, shared = :enabled AS shared FROM printers WHERE id=:id AND is_active = :enabled"
                ), {"id": printer_id, "enabled": True}).first()
                if printer is None:
                    # A returned job can outlive its active printer. broadcast
                    # still checks the job's own audience on every connection.
                    return connections if job_org_id is not None else []
                roles = page_roles(db, "timeline")
        except Exception:
            log.exception("Unable to resolve Timeline audience")
            return []
        return [(ws, p) for ws, p in connections if _is_platform_superadmin(p)
                or (p.get("role") in roles and cls._can_receive(p, None, printer.org_id, printer.shared))]

    @staticmethod
    def _printer_scope(message: dict, *, active_only=False) -> tuple[int | None, bool]:
        printer_id = message.get("data", {}).get("printer_id")
        if printer_id is None:
            return None, False
        try:
            from core.db import SessionLocal

            with SessionLocal() as db:
                row = db.execute(
                    text("SELECT org_id, shared, is_active FROM printers WHERE id = :id"),
                    {"id": printer_id},
                ).fetchone()
            if not row or (active_only and not row.is_active):
                return -1, False
            return row[0], bool(row[1])
        except Exception:
            log.exception("Unable to resolve WebSocket printer audience")
            return -1, False

    @staticmethod
    def _education_snapshots(user_ids) -> dict:
        try:
            from core.db import SessionLocal
            from modules.organizations.education_access import capability_snapshot_id

            snapshots = {}
            with SessionLocal() as db:
                for user_id in user_ids:
                    row = db.execute(text(
                        "SELECT id, username, role, group_id, is_active FROM users "
                        "WHERE id=:id AND is_active IS TRUE"
                    ), {"id": user_id}).mappings().first()
                    if row:
                        snapshots[user_id] = capability_snapshot_id(db, dict(row))
            return snapshots
        except Exception:
            # Fail closed for the entire Education broadcast, even for users
            # whose snapshots were read before the shared lookup failed.
            log.exception("Unable to re-authorize Education WebSocket audience")
            return {}

    async def broadcast(self, message: dict) -> int:
        """Deliver an event only to its explicit user or tenant audience."""
        audience = message.get("_audience", {})
        if not isinstance(audience, dict):
            return 0
        raw_user_ids = audience.get("user_ids")
        user_ids = set(raw_user_ids) if raw_user_ids is not None else None
        org_id = audience.get("org_id")
        shared = bool(audience.get("shared"))
        if user_ids is None and org_id is None and message.get("data", {}).get("printer_id") is not None:
            org_id, shared = await asyncio.to_thread(self._printer_scope, message)
        public_message = {key: value for key, value in message.items() if key != "_audience"}
        dead = []
        delivered = 0
        connections = list(self.active)
        if any(p.get("_auth_kind") == "display" for _, p in connections):
            # A wall screen never inherits personal or staff event audiences.
            printer_id = (message.get("data") or {}).get("printer_id")
            telemetry = message.get("type") in ("printer_telemetry", "printer_status", "printer.state_changed",
                                                 "printer.connected", "printer.disconnected")
            target = None
            if telemetry and printer_id is not None and user_ids is None:
                target = await asyncio.to_thread(self._printer_scope, message, active_only=True)
            connections = [(ws, p) for ws, p in connections if p.get("_auth_kind") != "display"
                           or (target and self._can_receive(p, None, *target))]
        if message.get("type") == "job_schedule_changed" and audience.get("printer_id") is not None:
            connections = await asyncio.to_thread(self._timeline_connections, connections, audience["printer_id"], org_id)
        from core.controlled_events import audience_messages
        from core.license_lock import enabled
        license_enabled = enabled()  # env read once per broadcast; never cache it longer, the rollout flag can change
        principals = [p for _, p in connections]
        education_ids = None
        if message.get("education_internal") or (message.get("data") or {}).get("education_internal"):
            education_ids = dict.fromkeys(
                p.get("id") for p in principals
                if (not license_enabled or p.get("_license_allowed") is True)
                and self._can_receive(p, user_ids, org_id, shared)
            )

        def resolve_messages():
            messages = audience_messages(principals, public_message)
            snapshots = self._education_snapshots(education_ids) if education_ids else {}
            return messages, snapshots

        messages, snapshots = await asyncio.to_thread(resolve_messages)
        for (ws, principal), controlled_message in zip(connections, messages):
            # Recheck the heartbeat's decision here, since it can change while
            # resolving the audience or sending to earlier sockets.
            allowed = principal.get('_license_allowed')
            if allowed is not True and license_enabled:
                dead.append((ws, 4403 if allowed is False else 1013,
                             'license_user_locked' if allowed is False else 'license_policy_unavailable'))
                continue
            if not self._can_receive(principal, user_ids, org_id, shared):
                continue
            if education_ids is not None:
                identifier = principal.get("id")
                if identifier not in snapshots or snapshots[identifier] != principal.get("_capability_snapshot_id"):
                    continue
            if controlled_message is None:
                continue
            try:
                await asyncio.wait_for(ws.send_json(controlled_message), timeout=1)
                delivered += 1
            except Exception:
                dead.append((ws, 1011, "delivery_failed"))
        await asyncio.gather(*(self.close(*entry) for entry in dead))
        return delivered


ws_manager = ConnectionManager()


async def _ws_broadcaster(last_id=None):
    """Own independently scheduled TTL cleanup and bounded event delivery."""
    cleanup = asyncio.create_task(_ws_event_cleanup())
    try:
        await _ws_delivery(last_id)
    finally:
        cleanup.cancel()
        from contextlib import suppress
        with suppress(asyncio.CancelledError):
            await cleanup


async def _ws_event_cleanup():
    from core.ws_hub import cleanup_events, _CLEANUP_INTERVAL
    while True:
        await asyncio.to_thread(cleanup_events)
        await asyncio.sleep(_CLEANUP_INTERVAL)


async def _ws_delivery(last_id=None):
    """Drain bounded batches off-loop; expire events even without listeners."""
    from core.ws_hub import read_events_since, current_event_id

    if last_id is None:
        last_id = await asyncio.to_thread(current_event_id)
    while True:
        if not ws_manager.active:
            # Idle events are not a replay queue for future connections.
            last_id = await asyncio.to_thread(current_event_id)
            await asyncio.sleep(1)
            continue
        events, newest_id = await asyncio.to_thread(read_events_since, last_id)
        for evt in events:
            await ws_manager.broadcast(evt)
            await asyncio.sleep(0)
        advanced = newest_id != last_id
        last_id = newest_id
        await asyncio.sleep(0 if advanced else 1)
