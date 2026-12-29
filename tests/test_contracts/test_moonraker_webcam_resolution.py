"""Moonraker list to camera storage, with owned DNS, HTTP and SQLite fixtures."""
import io
import json
import time
from types import SimpleNamespace

import anyio
import httpcore
from contextlib import contextmanager

import pytest
from sqlalchemy import text

from core import crypto
from modules.printers.adapters import moonraker
from modules.printers.moonraker_webcam import MJPEG_SERVICES, choose_webcam, moonraker_endpoint, webcam_candidates
from tests.test_contracts.test_camera_discovery_claim_acceptance import captured_config
from tests.test_contracts.test_camera_discovery_persistence_behavior import discovery_store, offline_store
from tests.test_contracts.test_cert_A_destination_policy import resolver
from tests.test_contracts.test_cert_A_harness import cert_app, cert_client, fernet_env, review_db


@pytest.mark.parametrize("entered", ["h", "h:7125", "h:7130", "h:8080", "h:80", "192.0.2.7", "klipper.lan", "[fd12::1]:7125"])
@pytest.mark.parametrize("listed", ["/webcam/?action=stream", "webcam/?action=stream", "../webcam/?action=stream",
                                    "absolute", "https://other:8443/stream?q=x", "//h/x", "http://localhost:8081/x",
                                    "https://127.0.0.1/x", "rtsp://[::1]:554/x?q=x", "", "rtsps://h:322/live"])
def test_resolution(entered, listed):
    host, port = moonraker_endpoint(entered)
    authority = f"[{host}]" if ":" in host else host
    if listed == "absolute":
        listed = f"http://{authority}:7125/cam?quality=1"
    if "webcam/" in listed:
        origins = ([f"http://{authority}:8080"] if port == 8080 else []) + [f"http://{authority}", f"https://{authority}"]
        expected = [origin + "/webcam/?action=stream" for origin in origins]
    elif listed == "//h/x":
        expected = ["http://h/x"]
    else:
        expected = [listed.replace("localhost", authority).replace("127.0.0.1", authority).replace("[::1]", authority)] if listed else []
    assert webcam_candidates(listed, host, port) == expected


@pytest.mark.parametrize("service", MJPEG_SERVICES)
def test_choice(service):
    fallback = {"stream_url": "fallback"}
    target = {"service": service}
    assert choose_webcam([{"enabled": False}, {"service": "webrtc-go2rtc"}, fallback, target]) is target
    assert choose_webcam([{"enabled": False}, fallback]) is fallback
    assert choose_webcam([{"service": "iframe"}, {"service": "hlsstream"}]) is None


@pytest.fixture
def transport(monkeypatch):
    state = {"webcams": [{"stream_url": "/webcam/?action=stream"}], "answers": [], "calls": [],
             "closed": [], "connections": [], "sni": []}

    @contextmanager
    def open_list(request, *, timeout):
        from urllib.parse import urlsplit
        parsed = urlsplit(request.full_url)
        assert parsed.path == "/server/webcams/list"
        if "list_authority" in state:
            assert parsed.netloc == state["list_authority"]
        if "expected_key" in state:
            assert request.get_header("X-api-key") == state["expected_key"]
        if state["webcams"] is None:
            raise OSError
        peer = state.get("peer", parsed.hostname)
        response = io.BytesIO(json.dumps({"result": {"webcams": state["webcams"]}}).encode())
        if peer:
            response.fp = SimpleNamespace(raw=SimpleNamespace(_sock=SimpleNamespace(getpeername=lambda: (peer, 7125))))
        yield response

    async def connect(backend, host, port, **kwargs):
        state["connections"].append((host, port))
        answer = state["answers"].pop(0)
        scheme = "http"
        class Stream(httpcore.AsyncMockStream):
            async def write(self, buffer, timeout=None):
                if buffer:
                    first, authority, *_ = buffer.decode().split("\r\n")
                    assert first.startswith("GET ") and authority.lower().startswith("host: ")
                    assert "x-api-key" not in buffer.decode().lower()
                    state["calls"].append(scheme + "://" + authority[6:] + first.split()[1])
            async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
                nonlocal scheme
                scheme = "https"
                state["sni"].append(server_hostname)
                return self
            async def read(self, max_bytes, timeout=None):
                if isinstance(answer, Exception):
                    raise answer
                if answer == "slow":
                    await anyio.sleep(0.4)
                return await super().read(max_bytes, timeout)
            async def aclose(self):
                if not isinstance(answer, Exception):
                    state["closed"].append(host)
                await super().aclose()
        if answer == "slow":
            return Stream([b"HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nX-Slow: ", *([b"x"] * 8), b"\r\n\r\n"])
        if isinstance(answer, Exception):
            return Stream([])
        return Stream([f"HTTP/1.1 {answer[0]} Camera\r\nContent-Type: {answer[1]}\r\n\r\n".encode()])
    monkeypatch.setattr(moonraker, "urlopen", open_list)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    return state


OK = (200, "multipart/x-mixed-replace; boundary=frame")


@pytest.mark.parametrize("answers, expected", [
    ([(404, ""), OK], "http://192.0.2.7"),
    ([(302, "image/jpeg"), (200, "text/html"), TimeoutError()], None),
    ([TimeoutError(), (302, ""), (200, "image/jpeg")], "https://192.0.2.7"),
])
def test_bounded_probe(transport, answers, expected):
    transport["answers"] = list(answers)
    printer = moonraker.MoonrakerPrinter("192.0.2.7", 8080, "fixture-key")
    result = printer._discover_webcam()
    assert result.stream == (expected + "/webcam/?action=stream" if expected else "")
    assert result.reason == (None if expected else "no_answer")
    assert len(transport["calls"]) == len(answers) <= 3
    assert len(transport["closed"]) == sum(not isinstance(x, Exception) for x in answers)


@pytest.mark.parametrize("stored, answers, changed", [
    ("http://192.168.50.20:7125/webcam/?action=stream", [OK], True),
    ("http://192.168.50.20/typed", [OK], False),
    ("http://192.168.50.20:7125/webcam/?action=stream", [(404, ""), (404, "")], False),
    (None, [(404, ""), (404, "")], False),
])
def test_automatic_repair(discovery_store, transport, stored, answers, changed):
    from modules.printers.monitors.moonraker_monitor import MoonrakerMonitor
    db, configs = discovery_store
    old = crypto.encrypt(stored)
    with db.get_bind().begin() as conn:
        conn.execute(text("UPDATE printers SET api_host='192.168.50.20:7125', camera_url=:old WHERE id=199"), {"old": old})
    monitor = MoonrakerMonitor(199, "Test", "192.168.50.20", 7125)
    transport["answers"] = list(answers)
    monitor.printer._discover_webcam()
    monitor._discover_and_save_camera()
    new = db.execute(text("SELECT camera_url FROM printers WHERE id=199")).scalar_one()
    if changed:
        assert crypto.is_encrypted(new) and crypto.decrypt(new) == "http://192.168.50.20/webcam/?action=stream"
    else:
        assert new == old
    assert bool(configs) == changed


@pytest.fixture
def route(cert_app, review_db, monkeypatch):
    from modules.printers import routes_discovery
    cert_app.app.include_router(routes_discovery.router)
    syncs = []
    monkeypatch.setattr(routes_discovery, "sync_go2rtc_config", lambda db: syncs.append(True))
    review_db.execute(text("UPDATE printers SET camera_url=:old,camera_enabled=0,api_host='klipper.test:7125' WHERE id=302"),
                      {"old": crypto.encrypt("http://192.0.2.21/typed")})
    review_db.commit()
    from core.rate_limit import limiter
    limiter.reset()
    yield cert_app, syncs
    limiter.reset()


@pytest.mark.parametrize("cams, reason", [
    (None, "printer_unreachable"), ([], "no_webcam_listed"),
    ([{"service": "webrtc-camerastreamer", "stream_url": "/x"}], "no_mjpeg_webcam"),
    ([{"stream_url": "http://192.0.2.22/x"}], "not_same_host"),
    ([{"stream_url": "http://169.254.169.254/x"}], "blocked_by_policy"),
    ([{"stream_url": "http://klipper.test:1984/x"}], "blocked_by_policy"),
    ([{"stream_url": "/not-serving"}], "no_answer"),
    ([{"stream_url": "http://192.0.2.21/live?token=synthetic"}], None),
    ([{"stream_url": "rtsp://192.0.2.21/live"}], None),
])
def test_route_result(route, review_db, transport, resolver, monkeypatch, cams, reason):
    client, syncs = route
    resolver["klipper.test"] = ["192.0.2.20", "192.0.2.21"]
    transport["peer"] = "192.0.2.21"
    monkeypatch.setenv("ODIN_HOST_IP", "192.0.2.21")
    transport["webcams"] = cams
    transport["answers"] = [TimeoutError(), (200, "text/html")] if reason == "no_answer" else [OK]
    before = review_db.execute(text("SELECT camera_url FROM printers WHERE id=302")).scalar_one()
    response = client.post("/printers/302/camera/rediscover", headers=client.roles["operator"])
    assert response.status_code == 200
    body = response.json()
    assert body["found"] == (reason is None) and body["reason"] == reason
    stored, enabled = review_db.execute(text("SELECT camera_url,camera_enabled FROM printers WHERE id=302")).one()
    assert bool(enabled) == body["camera_enabled"] == (reason is None)
    assert bool(syncs) == (reason is None)
    if reason:
        assert stored == before and body["camera_url"] is None
        if reason != "no_answer":
            assert transport["calls"] == []
    else:
        url = cams[0]["stream_url"]
        assert crypto.is_encrypted(stored) and crypto.decrypt(stored) == url
        assert body["camera_url"] == url.replace("synthetic", "***")
        assert transport["calls"] == ([url] if url.startswith("http:") else [])
    audit = review_db.execute(text("SELECT details FROM audit_logs WHERE action='printer.camera_rediscovered'")).scalar_one()
    assert json.loads(audit) == {"_writer": "system", "reason": reason or "found"}


def test_route_permissions(route, review_db, transport):
    client, syncs = route
    path = "/printers/302/camera/rediscover"
    assert client.post(path, headers=client.roles["viewer"]).status_code == 403
    assert client.post("/printers/301/camera/rediscover", headers=client.roles["operator"]).status_code == 400
    review_db.execute(text("UPDATE printers SET org_id=2,shared=1 WHERE id=302"))
    review_db.commit()
    assert client.post(path, headers=client.roles["operator"]).status_code == 404
    assert not syncs and not transport["calls"]


def test_dns_alias_probes_answering_address_and_stores_listed_name(discovery_store, transport, resolver):
    from modules.printers.monitors.moonraker_monitor import MoonrakerMonitor
    db, _ = discovery_store
    with db.get_bind().begin() as conn:
        conn.execute(text("UPDATE printers SET api_host='klipper.test' WHERE id=199"))
    resolver["klipper.test"] = ["192.0.2.19", "192.0.2.20"]
    resolver["camera.test"] = ["192.0.2.21", "192.0.2.20"]
    transport["peer"] = "192.0.2.20"
    transport["webcams"] = [{"stream_url": "https://camera.test:8080/video?q=1"}]
    transport["answers"] = [OK]
    monitor = MoonrakerMonitor(199, "Test", "klipper.test")
    monitor.printer._discover_webcam()
    monitor._discover_and_save_camera()
    expected = "https://camera.test:8080/video?q=1"
    assert transport["connections"] == [("192.0.2.20", 8080)]
    assert transport["sni"] == ["camera.test"]
    assert transport["calls"] == [expected]
    stored = db.execute(text("SELECT camera_url FROM printers WHERE id=199")).scalar_one()
    assert crypto.decrypt(stored) == expected


def test_repair_does_not_overwrite_a_concurrent_camera_edit(discovery_store, monkeypatch):
    from modules.notifications.printer_health import discover_camera
    db, configs = discovery_store
    legacy = "http://192.168.50.20:7125/webcam"
    replacement = "http://192.168.50.20/webcam"
    typed = crypto.encrypt("rtsp://192.168.50.21/manual")
    def store(value):
        with db.get_bind().begin() as conn:
            conn.execute(text("UPDATE printers SET camera_url=:url WHERE id=199"), {"url": value})
    store(crypto.encrypt(legacy))
    encrypt = crypto.encrypt
    def edit_during_lookup(value):
        store(typed)
        return encrypt(value)
    monkeypatch.setattr(crypto, "encrypt", edit_during_lookup)
    discover_camera(199, replacement, replaces=legacy)
    assert db.execute(text("SELECT camera_url FROM printers WHERE id=199")).scalar_one() == typed
    assert not configs


def test_reconnect_retries_without_a_stale_stream(transport):
    printer = moonraker.MoonrakerPrinter("192.0.2.7", 7125)
    transport["webcams"] = [{"stream_url": "video", "snapshot_url": "/still"}]
    transport["answers"] = [OK, TimeoutError(), TimeoutError(), OK]
    assert printer._discover_webcam().stream == "http://192.0.2.7/video"
    assert printer._discover_webcam().reason == "no_answer"
    assert printer.get_webcam_urls() == {"stream_url": "", "snapshot_url": "http://192.0.2.7/still"}
    assert printer._discover_webcam().stream == "http://192.0.2.7/video"


@pytest.mark.parametrize("listed", ["//localhost:8080/x", "//LOCALHOST:8080/x",
                                   "http://localhost.:8080/x", "//[::1]:8080/x"])
def test_loopback_authority_uses_the_printer(listed):
    assert webcam_candidates(listed, "printer.test", 7125) == ["http://printer.test:8080/x"]


@pytest.mark.parametrize("authority, expected", [(" h:legacy ", ("h", 80)), ("h:0", ("h", 0)),
                                                ("h: 7125", ("h", 7125)),
                                                ("printer.local:7125/", ("printer.local", 80))])
def test_legacy_monitor_endpoint(authority, expected):
    from modules.printers.monitors.moonraker_monitor import _endpoint
    assert _endpoint(authority) == expected


@pytest.mark.parametrize("key", [None, "legacy-fixture"])
def test_keyless_and_legacy_printers_return_a_reason(route, review_db, transport, key):
    client, _ = route
    review_db.execute(text("UPDATE printers SET api_key=:key WHERE id=302"), {"key": key})
    review_db.commit()
    transport.update(webcams=[], expected_key=key)
    response = client.post("/printers/302/camera/rediscover", headers=client.roles["operator"])
    assert response.status_code == 200
    assert response.json()["reason"] == "no_webcam_listed"


def test_rediscover_rate_limit(route, transport):
    from slowapi import _rate_limit_exceeded_handler
    from slowapi.errors import RateLimitExceeded
    from core.rate_limit import limiter
    client, _ = route
    client.app.state.limiter = limiter
    client.app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    limiter.reset()
    transport["webcams"] = []
    try:
        statuses = [client.post("/printers/302/camera/rediscover", headers=client.roles["operator"]).status_code
                    for _ in range(11)]
        assert statuses == [200] * 10 + [429]
    finally:
        limiter.reset()


def test_discovery_stores_the_validated_scheme(discovery_store):
    from modules.notifications.printer_health import discover_camera
    db, _ = discovery_store
    discover_camera(199, "HTTP://192.168.50.20/video")
    stored = db.execute(text("SELECT camera_url FROM printers WHERE id=199")).scalar_one()
    assert crypto.is_encrypted(stored)
    assert crypto.decrypt(stored) == "http://192.168.50.20/video"


@pytest.mark.parametrize("peer,listed", [("192.0.2.19", "192.0.2.20"), (None, "klipper.test")])
def test_only_the_printer_that_answered_can_be_probed(transport, resolver, peer, listed):
    resolver["klipper.test"] = ["192.0.2.19", "192.0.2.20"]
    transport.update(peer=peer, webcams=[{"stream_url": f"http://{listed}/webcam"}], answers=[OK])
    result = moonraker.MoonrakerPrinter("klipper.test").discover_webcam()
    assert result.reason == "not_same_host" and not result.stream
    assert transport["connections"] == []


@pytest.mark.parametrize("peer, resolved", [
    ("::ffff:192.0.2.20", "192.0.2.20"),
    ("192.0.2.20", "::ffff:c000:214"),
    ("fd12::20%en0", "fd12:0:0:0:0:0:0:20"),
    ("fd12::20", "fd12::20%en0"),
])
def test_equivalent_peer_addresses_probe_the_original_peer(transport, resolver, peer, resolved):
    resolver["camera.test"] = [resolved]
    url = "http://camera.test/live"
    transport.update(peer=peer, webcams=[{"stream_url": url}], answers=[OK])
    result = moonraker.MoonrakerPrinter("192.0.2.7").discover_webcam()
    assert result.stream == url
    assert transport["connections"] == [(peer, 80)]


def test_slow_headers_close_at_total_deadline(transport):
    transport.update(webcams=[{"stream_url": "http://192.0.2.7/slow"}], answers=["slow"])
    start = time.monotonic()
    result = moonraker.MoonrakerPrinter("192.0.2.7").discover_webcam()
    assert result.reason == "no_answer" and not result.stream
    assert 2.9 <= time.monotonic() - start < 3.6
    assert transport["closed"] == ["192.0.2.7"]


def test_same_name_dials_only_the_list_peer(transport, resolver):
    resolver["klipper.test"] = ["192.0.2.19", "192.0.2.20"]
    transport.update(peer="192.0.2.20", webcams=[{"stream_url": "http://klipper.test/video"}], answers=[OK])
    result = moonraker.MoonrakerPrinter("klipper.test").discover_webcam()
    assert result.stream == "http://klipper.test/video"
    assert transport["connections"] == [("192.0.2.20", 80)]


def test_rediscover_uses_legacy_monitor_endpoint(route, review_db, transport):
    client, _ = route
    review_db.execute(text("UPDATE printers SET api_host='192.0.2.7:legacy' WHERE id=302"))
    review_db.commit()
    transport.update(webcams=[], list_authority="192.0.2.7")
    response = client.post("/printers/302/camera/rediscover", headers=client.roles["operator"])
    assert response.status_code == 200 and response.json()["reason"] == "no_webcam_listed"
