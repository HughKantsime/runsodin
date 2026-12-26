"""Relay health with a synthetic HTTP transport and a camera socket double."""
import asyncio
import threading
from contextlib import closing
from hashlib import blake2b
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest
from sqlalchemy import text

from core.itar import ItarOutboundBlocked
from core.webhook_utils import DeviceDestinationBlocked, DeviceHostUnresolved
from tests.test_contracts.test_cert_A_harness import bearer, cert_client, fernet_env  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401

SOURCE = "rtsp://viewer:synthetic@camera.test/live"
JPEG = b"\xff\xd8\xfffixture"


def fake_relay(monkeypatch, reply):
    from modules.printers import relay_camera_health as relay
    monkeypatch.setattr(relay, "_cache", {})
    monkeypatch.setattr(relay, "_pending", {})
    monkeypatch.setattr(relay, "go2rtc_target", lambda: SimpleNamespace(
        url="http://relay.test", client_kwargs={"headers": {"Host": "relay"}, "trust_env": True}))
    real = httpx.AsyncClient

    def client(**kwargs):
        assert kwargs == {"headers": {"Host": "relay"}, "trust_env": False}
        return real(transport=httpx.MockTransport(reply), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return relay


@pytest.mark.parametrize("answer,problem,expected", [
    (JPEG, None, "ok"),
    (b"", None, "no_picture"),
    (b"not a picture", None, "no_picture"),
    (b"", ConnectionRefusedError(), "unreachable"),
    (b"", TimeoutError(), "unreachable"),
    (httpx.ReadTimeout("slow"), None, "no_picture"),
    (httpx.ConnectError("offline"), None, "unknown"),
    (httpx.ConnectTimeout("offline"), None, "unknown"),
    (404, None, "unknown"),
    (302, None, "unknown"),
    (b"", DeviceHostUnresolved("unresolved"), "unreachable"),
    (b"", DeviceDestinationBlocked("denied"), "blocked"),
    (b"", ItarOutboundBlocked("denied"), "blocked"),
])
def test_relay_and_guarded_dial(monkeypatch, answer, problem, expected, caplog):
    def reply(request):
        assert request.method == "GET"
        assert str(request.url) == "http://relay.test/api/frame.jpeg?src=printer_9_mjpeg"
        assert request.extensions["timeout"]["read"] == 4
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            return httpx.Response(answer, headers={"Location": "/wrong"})
        return httpx.Response(200, content=answer)

    relay = fake_relay(monkeypatch, reply)
    address = "192.0.2.13"
    resolve = Mock(return_value=address)
    enforce = Mock()
    if isinstance(problem, DeviceDestinationBlocked):
        resolve.side_effect = problem
    elif isinstance(problem, ItarOutboundBlocked):
        enforce.side_effect = problem
    monkeypatch.setattr(relay, "device_connect_ip", resolve)
    monkeypatch.setattr(relay, "enforce_host_destination", enforce)
    sock = Mock(spec=["setblocking", "close"])
    monkeypatch.setattr(relay, "socket", SimpleNamespace(
        socket=lambda *args: closing(sock), AF_INET=2, SOCK_STREAM=1))

    async def run():
        async def connect(raw, endpoint):
            assert raw is sock and endpoint == (address, 554)
            enforce.assert_called_once_with(address, scheme="camera")
            if problem:
                raise problem

        monkeypatch.setattr(asyncio.get_running_loop(), "sock_connect", connect)
        assert await relay.check(9, SOURCE) == expected

    asyncio.run(run())
    if expected in ("ok", "unknown"):
        resolve.assert_not_called()
    else:
        resolve.assert_called_once_with("camera.test", 554)
    if expected == "no_picture" or isinstance(problem, OSError):
        assert sock.method_calls == [call.setblocking(False), call.close()]
    else:
        assert not sock.method_calls
    assert "camera.test" not in caplog.text and "synthetic" not in caplog.text


@pytest.mark.parametrize("reading", [False, True])
def test_total_deadline_distinguishes_connect_from_waiting_for_frame(monkeypatch, reading):
    async def stall(request):
        if reading:
            await request.extensions["trace"]("http11.receive_response_headers.started", {})
        await asyncio.Event().wait()

    relay = fake_relay(monkeypatch, stall)
    monkeypatch.setattr(relay, "FRAME_TIMEOUT", 0.2)
    resolve = Mock(side_effect=DeviceHostUnresolved("unresolved"))
    monkeypatch.setattr(relay, "device_connect_ip", resolve)
    state = asyncio.run(relay.check(9, "rtsps://camera.test/live"))
    if reading:
        resolve.assert_called_once_with("camera.test", 322)
        assert state == "unreachable"
    else:
        resolve.assert_not_called()
        assert state == "unknown"


def test_oversize_response_is_not_a_picture(monkeypatch):
    relay = fake_relay(monkeypatch, lambda request: httpx.Response(200, content=JPEG))
    monkeypatch.setattr(relay, "MAX_FRAME_BYTES", len(JPEG) - 1)
    monkeypatch.setattr(relay, "device_connect_ip", lambda *args: pytest.fail("oversize relay response"))
    assert asyncio.run(relay.check(9, SOURCE)) == "unknown"


def test_cache_lifetime_and_idle_removal(monkeypatch):
    reply = Mock(side_effect=lambda request: httpx.Response(200, content=JPEG))
    relay = fake_relay(monkeypatch, reply)

    async def run():
        loop = asyncio.get_running_loop()
        clock, elapsed = loop.time, 0
        monkeypatch.setattr(loop, "time", lambda: clock() + elapsed)
        assert await relay.check(9, SOURCE) == "ok"
        elapsed += 7
        assert await relay.check(9, SOURCE) == "ok"
        assert reply.call_count == 1
        elapsed += 1
        assert await relay.check(9, SOURCE) == "ok"
        assert reply.call_count == 2
        elapsed += 300
        await asyncio.sleep(0.001)  # Let the worker evict it without another request.
        assert not relay._cache

    # The patched clock only drives the standard loop's timers: a test that started uvicorn earlier
    # in this process leaves uvloop as the default, whose timers ignore loop.time.
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(run())


def test_changed_source_bypasses_cached_result(monkeypatch):
    relay = fake_relay(monkeypatch, None)
    frame = AsyncMock(side_effect=["ok", "unknown"])
    monkeypatch.setattr(relay, "_frame_state", frame)
    changed = SOURCE + "/other"

    async def run():
        assert await relay.check(9, SOURCE) == "ok"
        assert await relay.check(9, changed) == "unknown"
        assert await relay.check(9, SOURCE) == "ok"
        assert frame.await_count == 2
        assert set(relay._cache) == {(9, blake2b(url.encode(), digest_size=8).digest())
                                    for url in (SOURCE, changed)}

    asyncio.run(run())


def test_changed_source_does_not_wait_for_pending_check(monkeypatch):
    relay = fake_relay(monkeypatch, None)
    started, release = asyncio.Event(), asyncio.Event()

    async def frame(printer_id):
        if started.is_set():
            return "ok"
        started.set()
        await release.wait()
        return "unknown"

    monkeypatch.setattr(relay, "_frame_state", frame)

    async def run():
        first = asyncio.create_task(relay.check(9, SOURCE))
        try:
            await asyncio.wait_for(started.wait(), 2)
            assert await asyncio.wait_for(relay.check(9, SOURCE + "/other"), 0.5) == "ok"
            assert not first.done()
        finally:
            release.set()
        assert await first == "unknown"

    asyncio.run(run())


def test_timed_out_lookups_hold_slots_until_threads_finish(monkeypatch):
    relay = fake_relay(monkeypatch, None)
    monkeypatch.setattr(relay, "_frame_state", AsyncMock(return_value=None))
    gates = {f"camera{i}.test": threading.Event() for i in range(4)}
    calls = []

    def resolve(host, port):
        calls.append(host)
        if host in gates:
            assert gates[host].wait(5)
        raise DeviceHostUnresolved("unresolved")

    monkeypatch.setattr(relay, "device_connect_ip", resolve)

    async def run():
        try:
            checks = [relay.check(i, f"rtsp://{host}/live") for i, host in enumerate(gates)]
            assert await asyncio.gather(*checks) == ["unreachable"] * 4
            assert not relay._pending
            assert sorted(calls) == sorted(gates)
            assert await asyncio.wait_for(relay.check(4, SOURCE), 0.5) == "unknown"
            assert len(calls) == 4

            gates["camera0.test"].set()
            async with asyncio.timeout(2):
                while (state := await relay._camera_port(SOURCE)) == "unknown":
                    await asyncio.sleep(0.001)
            assert state == "unreachable"
            assert calls[4:] == ["camera.test"]
        finally:
            for gate in gates.values():
                gate.set()

    asyncio.run(run())


def test_camera_deadlines():
    from modules.printers import relay_camera_health as relay
    assert relay.FRAME_TIMEOUT == 4
    assert relay.LOOKUP_TIMEOUT == 1
    assert relay.CONNECT_TIMEOUT == 1.5
    assert relay.FRAME_TIMEOUT + relay.LOOKUP_TIMEOUT + relay.CONNECT_TIMEOUT < 7


def test_one_check_per_printer_source_and_four_per_worker(monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def reply(request):
        calls.append(request.url.params["src"])
        if len(calls) == 4:
            started.set()
        await release.wait()
        return httpx.Response(200, content=JPEG)

    relay = fake_relay(monkeypatch, reply)

    async def run():
        checks = [asyncio.create_task(relay.check(i, SOURCE)) for i in range(4)]
        await asyncio.wait_for(started.wait(), 2)
        duplicate = asyncio.create_task(relay.check(1, SOURCE))
        assert await asyncio.wait_for(relay.check(4, SOURCE), 0.5) == "unknown"
        checks[1].cancel()
        with pytest.raises(asyncio.CancelledError):
            await checks[1]
        release.set()
        checks[1] = duplicate
        assert await asyncio.gather(*checks) == ["ok"] * 4
        assert len(calls) == 4
        assert await relay.check(4, SOURCE) == "ok"
        assert len(calls) == 5

    asyncio.run(run())


def test_health_route(cert_client, review_db, monkeypatch):
    from core.crypto import encrypt
    from modules.printers import relay_camera_health, routes_camera_health as route
    cert_client.app.include_router(route.router)
    sessions = []
    lookup = route.camera_printer

    def observe_session(db, *args, **kwargs):
        sessions.append(db)
        return lookup(db, *args, **kwargs)

    async def no_picture(printer_id, source):
        assert not sessions[-1].in_transaction()
        return "no_picture"

    monkeypatch.setattr(route, "camera_printer", observe_session)
    check = AsyncMock(side_effect=no_picture)
    monkeypatch.setattr(relay_camera_health, "check", check)
    review_db.execute(text("UPDATE printers SET api_type='bambu',model='X1C',api_host='192.0.2.7',"
                           "api_key=:key,camera_url=NULL,camera_enabled=1,is_active=1 WHERE id=9"),
                      {"key": encrypt("SYNTHETIC|test-code")})
    review_db.commit()

    def get():
        response = cert_client.get("/cameras/9/health", headers=cert_client.roles["viewer"])
        assert response.status_code == 200
        for part in ("192.0.2.", "camera.test", "test-code", "synthetic", "rtsp"):
            assert part not in response.text
        return response.json()

    assert get() == {"state": "no_picture", "hint": "liveview"}
    check.assert_awaited_once_with(9, "rtsps://bblp:test-code@192.0.2.7:322/streaming/live/1")
    check.side_effect = None
    check.return_value = "unreachable"
    assert get() == {"state": "unreachable"}
    check.return_value = "no_picture"
    for kind in ("moonraker", "bambu"):
        review_db.execute(text("UPDATE printers SET api_type=:kind,camera_url=:url WHERE id=9"),
                          {"kind": kind, "url": encrypt(SOURCE)})
        review_db.commit()
        check.reset_mock()
        assert get() == {"state": "no_picture"}
        check.assert_awaited_once_with(9, SOURCE)

    check.reset_mock()
    foreign = cert_client.get("/cameras/9/health", headers=bearer("foreign", "admin", group_id=2))
    assert foreign.status_code == 404
    for change in ["camera_enabled=0", "camera_enabled=1,api_type='moonraker',camera_url='http://192.0.2.9/pic'",
                   "camera_url=NULL"]:
        review_db.execute(text(f"UPDATE printers SET {change} WHERE id=9"))
        review_db.commit()
        assert get() == {"state": "unknown"}
    review_db.execute(text("UPDATE printers SET api_type='bambu',model='P1S' WHERE id=9"))
    review_db.commit()
    monkeypatch.setattr(route.printer_camera_health, "read", lambda *args: "no_picture")
    assert get() == {"state": "no_picture", "hint": "access_code"}
    check.assert_not_awaited()
