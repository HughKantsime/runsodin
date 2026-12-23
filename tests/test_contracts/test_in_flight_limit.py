"""One event loop drives both the ASGI client and the request queue."""
import asyncio
import os
import threading

import httpx
import pytest
from fastapi import FastAPI
from starlette.responses import PlainTextResponse, StreamingResponse

from core.middleware.in_flight_limit import InFlightConfigurationError, InFlightLimitMiddleware
from tests.test_contracts.test_controlled_parts import database


@pytest.fixture
def anyio_backend():
    return "asyncio"


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def ready(scope, receive, send):
    await PlainTextResponse("ready", status_code=201, headers={"X-Test": "yes"})(scope, receive, send)


@pytest.mark.anyio
@pytest.mark.parametrize("sync", [False, True])
async def test_handlers_queue_in_order_and_only_root_health_checks_bypass(sync):
    app = FastAPI()
    entered = asyncio.Event()
    finish = threading.Event() if sync else asyncio.Event()
    loop = asyncio.get_running_loop()
    order = []

    @app.get("/sync")
    def sync_handler():
        loop.call_soon_threadsafe(entered.set)
        assert finish.wait(2)

    @app.get("/async")
    async def async_handler():
        entered.set()
        await finish.wait()

    @app.get("/{path:path}")
    async def record(path: str):
        order.append(path)
        return path

    gate = InFlightLimitMiddleware(app, limit=1, lease_seconds=5)
    async with client(gate) as http, asyncio.timeout(2):
        first = asyncio.create_task(http.get("/sync" if sync else "/async"))
        try:
            await entered.wait()
            assert gate.in_flight == 1 and gate.peak_waiting == 0
            paths = ["one", "api/health", "health/other", "two"]
            queued = [asyncio.create_task(http.get("/" + path)) for path in paths]
            for path in ("health", "health/ready"):
                assert (await http.get("/" + path)).json() == path
            await asyncio.sleep(0)
            assert gate.waiting == gate.peak_waiting == len(paths)
            assert order == ["health", "health/ready"]
        finally:
            finish.set()
        await asyncio.gather(first, *queued)
        assert order[2:] == paths
        assert gate.in_flight == gate.waiting == 0


@pytest.mark.anyio
async def test_cancel_waiting_and_running_and_handler_error():
    entered = asyncio.Event()

    async def app(scope, receive, send):
        if scope["path"] == "/hold":
            entered.set()
            await asyncio.Event().wait()
        if scope["path"] == "/error":
            raise RuntimeError("handler failed")
        await ready(scope, receive, send)

    gate = InFlightLimitMiddleware(app, limit=1, lease_seconds=5)
    async with client(gate) as http, asyncio.timeout(2):
        running = asyncio.create_task(http.get("/hold"))
        await entered.wait()
        waiting = asyncio.create_task(http.get("/cancel"))
        next_up = asyncio.create_task(http.get("/error"))
        await asyncio.sleep(0)
        assert gate.waiting == 2
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert gate.waiting == gate.in_flight == 1
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        with pytest.raises(RuntimeError, match="handler failed"):
            await next_up
        response = await http.get("/")
        assert (response.status_code, response.text, response.headers["X-Test"]) == (201, "ready", "yes")
        assert gate.in_flight == gate.waiting == 0


@pytest.mark.anyio
@pytest.mark.parametrize("queued", [False, True])
async def test_disconnect_before_or_after_admission(queued):
    unblock = asyncio.Event()
    disconnected = asyncio.Event()
    finish = asyncio.Event()
    events = asyncio.Queue()

    async def app(scope, receive, send):
        if scope["path"] == "/hold":
            await unblock.wait()
        if scope["path"] == "/upload":
            assert (await receive())["type"] == "http.disconnect"
            disconnected.set()
            await finish.wait()
            return
        await ready(scope, receive, send)

    gate = InFlightLimitMiddleware(app, limit=1, lease_seconds=5)
    async with client(gate) as http, asyncio.timeout(2):
        if queued:
            holder = asyncio.create_task(http.get("/hold"))
        upload = asyncio.create_task(gate({"type": "http", "path": "/upload"}, events.get, None))
        await asyncio.sleep(0)
        assert gate.in_flight == 1 and gate.waiting == int(queued)
        events.put_nowait({"type": "http.disconnect"})
        if queued:
            unblock.set()
            await holder
        await disconnected.wait()
        waiting = asyncio.create_task(http.get("/"))
        await asyncio.sleep(0)
        assert gate.in_flight == gate.waiting == 1 and not waiting.done()
        finish.set()
        await upload
        assert (await waiting).text == "ready"
        assert gate.idle_releases == 0
        assert gate.in_flight == gate.waiting == 0


@pytest.mark.anyio
@pytest.mark.parametrize("stalled", [False, True])
async def test_only_a_body_wait_past_the_grace_frees_the_slot(stalled):
    grace = 0.02
    reading = asyncio.Event()
    deliver = asyncio.Event()
    received = asyncio.Event()
    finish = asyncio.Event()

    async def body():
        reading.set()
        await deliver.wait()
        yield b"data"

    async def app(scope, receive, send):
        if scope["path"] == "/upload":
            assert (await receive())["body"] == b"data"
            received.set()
            await finish.wait()
        await ready(scope, receive, send)

    gate = InFlightLimitMiddleware(app, limit=1, lease_seconds=5, receive_grace_seconds=grace)
    async with client(gate) as http, asyncio.timeout(1):
        upload = asyncio.create_task(http.post("/upload", content=body()))
        await reading.wait()
        waiting = asyncio.create_task(http.get("/"))
        await asyncio.sleep(0)
        assert gate.in_flight == gate.waiting == 1
        if stalled:
            assert (await waiting).text == "ready"
            assert not received.is_set() and not upload.done()
            assert gate.in_flight == gate.waiting == 0
            deliver.set()
        else:
            deliver.set()
            await received.wait()
            await asyncio.sleep(2 * grace)
            assert gate.in_flight == gate.waiting == 1 and not waiting.done()
        finish.set()
        assert (await upload).text == "ready"
        assert (await waiting).text == "ready"
        assert gate.snapshot()["idle_releases"] == int(stalled)
        assert gate.in_flight == gate.waiting == gate.lease_expiries == 0


@pytest.mark.anyio
async def test_stalled_uploads_let_live_requests_through_before_the_lease():
    grace = 0.02
    events = asyncio.Queue()

    async def app(scope, receive, send):
        if scope["path"] == "/upload":
            await receive()
        else:
            await ready(scope, receive, send)

    gate = InFlightLimitMiddleware(app, limit=2, lease_seconds=5, receive_grace_seconds=grace)
    async with client(gate) as http, asyncio.TaskGroup() as group:
        uploads = [group.create_task(gate({"type": "http", "path": "/upload"}, events.get, None))
                   for _ in range(10)]
        await asyncio.sleep(0)
        assert gate.in_flight == 2 and gate.waiting == 8
        assert (await asyncio.wait_for(http.get("/"), 12 * grace)).text == "ready"
        assert gate.idle_releases >= 9 and gate.lease_expiries == 0
        assert all(not upload.done() for upload in uploads)
        for upload in uploads:
            upload.cancel()
    assert gate.in_flight == gate.waiting == 0


@pytest.mark.anyio
async def test_finishing_one_receive_does_not_cancel_an_overlapping_read_timer():
    events = asyncio.Queue()
    reading = asyncio.Event()

    async def app(scope, receive, send):
        if scope["path"] == "/upload":
            async with asyncio.TaskGroup() as group:
                first = group.create_task(receive())
                group.create_task(receive())
                reading.set()
                await first
        else:
            await ready(scope, receive, send)

    gate = InFlightLimitMiddleware(app, limit=1, lease_seconds=5, receive_grace_seconds=0.02)
    async with client(gate) as http, asyncio.timeout(1):
        upload = asyncio.create_task(gate({"type": "http", "path": "/upload"}, events.get, None))
        await reading.wait()
        events.put_nowait({"type": "http.request", "more_body": True})
        assert (await http.get("/")).text == "ready"
        assert not upload.done() and gate.idle_releases == 1
        events.put_nowait({"type": "http.request"})
        await upload
        assert gate.in_flight == gate.waiting == 0


@pytest.mark.anyio
@pytest.mark.parametrize("fails,idle_first", [(False, False), (True, False), (False, True)])
async def test_stream_releases_once_even_on_failure_or_idle_receive(fails, idle_first):
    started = asyncio.Event()
    start_sending = asyncio.Event()
    chunk_sent = asyncio.Event()
    finish = asyncio.Event()

    async def chunks():
        started.set()
        if idle_first:
            await start_sending.wait()
        yield b"first"
        chunk_sent.set()
        await finish.wait()
        if fails:
            raise RuntimeError("stream failed")
        yield b"last"

    async def app(scope, receive, send):
        if scope["path"] == "/stream":
            await StreamingResponse(chunks())(scope, receive, send)
        else:
            await ready(scope, receive, send)

    gate = InFlightLimitMiddleware(app, limit=1, lease_seconds=5, receive_grace_seconds=0.02)
    async with client(gate) as http, asyncio.timeout(2):
        stream = asyncio.create_task(http.get("/stream"))
        if idle_first:
            await started.wait()
            assert (await http.get("/")).text == "ready"
            assert gate.idle_releases == 1
            start_sending.set()
        await chunk_sent.wait()
        assert gate.streaming_releases == int(not idle_first) and gate.in_flight == 0
        assert (await http.get("/")).text == "ready"
        assert not stream.done()
        finish.set()
        if fails:
            with pytest.raises(RuntimeError, match="stream failed"):
                await stream
        else:
            assert (await stream).content == b"firstlast"
        assert gate.streaming_releases + gate.idle_releases == 1
        assert gate.in_flight == gate.lease_expiries == 0


@pytest.mark.anyio
async def test_sized_response_sent_in_pieces_keeps_its_slot_to_the_end():
    # Starlette's HTTP middleware re-sends every ordinary response in pieces marked more_body.
    # A response with a Content-Length is not a stream: it keeps its slot until it is complete.
    first_piece_sent = asyncio.Event()
    finish = asyncio.Event()

    async def app(scope, receive, send):
        if scope["path"] != "/sized":
            return await ready(scope, receive, send)
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"Content-Length", b"9"), (b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"first", "more_body": True})
        first_piece_sent.set()
        await finish.wait()
        await send({"type": "http.response.body", "body": b"last", "more_body": False})

    gate = InFlightLimitMiddleware(app, limit=1, lease_seconds=5)
    async with client(gate) as http, asyncio.timeout(2):
        sized = asyncio.create_task(http.get("/sized"))
        await first_piece_sent.wait()
        assert gate.streaming_releases == 0 and gate.in_flight == 1
        waiting = asyncio.create_task(http.get("/"))
        await asyncio.sleep(0.05)
        assert not waiting.done() and gate.waiting == 1
        finish.set()
        assert (await sized).content == b"firstlast"
        assert (await waiting).text == "ready"
        assert gate.streaming_releases == gate.in_flight == gate.lease_expiries == 0


@pytest.mark.anyio
async def test_leases_let_short_work_through_and_late_finishes_do_not_add_slots():
    finish = asyncio.Event()
    entered = []

    async def app(scope, receive, send):
        assert 1 <= gate.in_flight <= 2
        if scope["path"] == "/slow":
            entered.append(gate.lease_expiries)
            await finish.wait()
        await ready(scope, receive, send)

    gate = InFlightLimitMiddleware(app, limit=2, lease_seconds=0.05)
    async with client(gate) as http, asyncio.timeout(1):
        slow = [asyncio.create_task(http.get("/slow")) for _ in range(4)]
        await asyncio.sleep(0)
        assert gate.waiting == gate.in_flight == 2
        assert (await asyncio.wait_for(http.get("/fast"), 0.4)).text == "ready"
        assert len(entered) == 4 and entered[:2] == [0, 0] and min(entered[2:]) >= 1
        assert gate.lease_expiries >= 3 and all(not task.done() for task in slow)
        finish.set()
        await asyncio.gather(*slow)
        assert gate.in_flight == gate.waiting == 0
        finish.clear()
        again = [asyncio.create_task(http.get("/slow")) for _ in range(3)]
        await asyncio.sleep(0)
        assert gate.in_flight == 2 and gate.waiting == 1
        finish.set()
        await asyncio.gather(*again)
        assert gate.in_flight == gate.waiting == 0


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["websocket", "lifespan"])
async def test_non_http_passes_straight_through(kind):
    scope = {"type": kind}
    seen = []

    async def app(received, receive, send):
        seen.append(received)
        assert gate.in_flight == 0

    gate = InFlightLimitMiddleware(app, limit=1, lease_seconds=5)
    await gate(scope, None, None)
    assert seen == [scope]


@pytest.mark.parametrize("limit,lease,expected", [
    (None, None, (4, 2)), ("", "", (4, 2)), ("1", "0.5", (1, 0.5)),
    ("64", "30", (64, 30)), ("off", "2", None),
])
def test_factory_settings(monkeypatch, limit, lease, expected):
    from core.app import create_app

    for name, value in (("ODIN_API_IN_FLIGHT", limit), ("ODIN_API_IN_FLIGHT_LEASE_SECONDS", lease)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    app = create_app()
    try:
        monkeypatch.setenv("ODIN_API_IN_FLIGHT", "bad")
        stack = app.build_middleware_stack()
        if expected is None:
            assert all(m.cls is not InFlightLimitMiddleware for m in app.user_middleware)
        else:
            assert isinstance(stack.app, InFlightLimitMiddleware)
            assert (stack.app.limit, stack.app.lease_seconds) == expected
    finally:
        app.state.branding_assets.close()


@pytest.mark.parametrize("limit,lease", [
    ("0", ""), ("65", ""), ("1.5", ""), ("bad", ""),
    ("", "0.49"), ("", "31"), ("", "nan"), ("", "inf"), ("off", "bad"),
])
def test_bad_settings_stop_app_creation(monkeypatch, limit, lease):
    from core.app import create_app

    monkeypatch.setenv("ODIN_API_IN_FLIGHT", limit)
    monkeypatch.setenv("ODIN_API_IN_FLIGHT_LEASE_SECONDS", lease)
    name = "ODIN_API_IN_FLIGHT_LEASE_SECONDS" if lease else "ODIN_API_IN_FLIGHT"
    with pytest.raises(InFlightConfigurationError, match=name):
        create_app()


@pytest.mark.anyio
async def test_admin_diagnostics_show_a_snapshot_on_both_routes(database, monkeypatch):
    from core.dependencies import get_current_user
    from modules.system import diagnostics

    app = FastAPI()
    app.include_router(diagnostics.router)
    user = {"role": "viewer", "group_id": 1}
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[diagnostics.get_db] = lambda: database
    for name in ("_system_info", "_printer_stats", "_supervisor_status", "_database_info",
                 "_license_tier", "_spoolman_link_conflicts"):
        monkeypatch.setattr(diagnostics, name, lambda *args: {})
    gate = InFlightLimitMiddleware(app, limit=1, lease_seconds=5)
    async with client(gate) as http:
        for request in (http.get, http.post):
            user["role"] = "viewer"
            assert (await request("/system/diagnostics")).status_code == 403
            user["role"] = "admin"
            response = await request("/system/diagnostics")
            assert response.json()["api_in_flight"] == {
                "worker_pid": os.getpid(), "limit": 1, "lease_seconds": 5,
                "in_flight": 1, "waiting": 0, "peak_waiting": 0,
                "lease_expiries": 0, "streaming_releases": 0, "idle_releases": 0,
            }
            assert gate.in_flight == 0
