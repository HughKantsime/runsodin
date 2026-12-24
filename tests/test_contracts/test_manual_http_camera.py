"""Manual camera addresses through printer CRUD and the pinned camera relay."""
import logging
import socket
from io import BytesIO
from urllib.parse import urlsplit

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from tests.test_contracts.test_cert_A_harness import (
    bind_engine, cert_app, cert_client, fernet_env, review_db,
)
from tests.test_contracts.test_cert_A_destination_policy import resolver
from modules.printers.support_levels import SUPPORT_TABLE


@pytest.fixture
def configs(monkeypatch, tmp_path):
    from modules.printers import route_utils
    monkeypatch.setenv("ODIN_CAMERA_RELAY_SECRET_FILE", str(tmp_path / "relay-secret"))
    monkeypatch.setenv("ODIN_HOST_IP", "192.0.2.200")
    written = []
    monkeypatch.setattr(route_utils, "_go2rtc_restart_with_lock", lambda config, **kwargs: written.append(config))
    return written


@pytest.mark.parametrize("scheme", ["rtsp", "rtsps", "http", "https"])
def test_lists_keep_named_cameras_during_dns_outage(cert_app, review_db, configs, resolver, monkeypatch, scheme):
    from core import webhook_utils
    from modules.printers import camera_routes, route_utils, routes_integrations, routes_overlay, routes_timelapse_status
    from modules.vision.routes import detections

    for router in (camera_routes.router, routes_integrations.router, routes_overlay.router,
                   routes_timelapse_status.router, detections.router):
        cert_app.app.include_router(router)
    host = "shop-camera.test"
    url = f"{scheme}://{host}/live"
    review_db.execute(text("UPDATE printers SET camera_enabled=1 WHERE id=301"))
    review_db.execute(text("UPDATE printers SET camera_url=:url, camera_enabled=1, timelapse_enabled=1 WHERE id=302"),
                      {"url": url})
    review_db.commit()
    resolver[host] = ["192.0.2.80"]
    route_utils.sync_go2rtc_config(review_db)
    streams = configs[-1]["streams"]
    assert {"printer_301", "printer_302", "printer_302_mjpeg"} <= streams.keys()
    if scheme in ("rtsp", "rtsps"):
        assert streams["printer_302"] == f"{scheme}://192.0.2.80/live"

    calls = []

    def unavailable(name, *args, **kwargs):
        calls.append(name)
        raise socket.gaierror("synthetic DNS outage")

    working_resolver = webhook_utils._real_getaddrinfo
    monkeypatch.setattr(webhook_utils, "_real_getaddrinfo", unavailable)
    headers = cert_app.roles["admin"]
    printers = cert_app.get("/printers", headers=headers)
    assert printers.status_code == 200
    row = next(row for row in printers.json() if row["id"] == 302)
    assert row["camera_source"] == "configured" and row["camera_url"] == url
    assert calls == []
    cameras = cert_app.get("/cameras", headers=headers)
    assert cameras.status_code == 200
    assert {row["id"] for row in cameras.json() if row["has_camera"]} == {301, 302}
    assert host in calls
    assert len(configs) == 2
    assert not configs[-1]["streams"]
    calls.clear()
    assert cert_app.get("/cameras/302/stream", headers=headers).json()["stream_name"] == "printer_302"
    assert cert_app.get("/overlay/302").json()["camera_url"] == "/api/overlay/302/camera"
    status = cert_app.get("/printers/302/timelapse-status", headers=headers).json()
    assert status["enabled"] and status["last_error"] != routes_timelapse_status.MSG_NO_CAMERA
    health = cert_app.get("/integrations/home-assistant/status", headers=headers).json()
    assert any(p["id"] == 302 and p["camera_available"] for p in health["printers"])
    vision = cert_app.get("/vision/printers", headers=headers).json()
    assert {"printer_id": 302, "camera_source": "configured"} in vision
    assert calls == []
    monkeypatch.setattr(webhook_utils, "_real_getaddrinfo", working_resolver)
    assert cert_app.get("/cameras", headers=headers).status_code == 200
    assert configs[-1]["streams"] == streams


def test_camera_list_survives_sync_error(cert_app, review_db, monkeypatch, caplog):
    from modules.printers import camera_routes

    def fail_sync(db):
        raise RuntimeError("synthetic sync failure")

    cert_app.app.include_router(camera_routes.router)
    review_db.execute(text("UPDATE printers SET camera_enabled=1 WHERE id=301"))
    review_db.commit()
    monkeypatch.setattr(camera_routes, "sync_go2rtc_config", fail_sync)
    with caplog.at_level(logging.WARNING, logger="odin.api"):
        response = cert_app.get("/cameras", headers=cert_app.roles["admin"])
    assert response.status_code == 200
    assert {row["id"] for row in response.json()} == {301}
    assert sum(record.name == "odin.api" and record.levelno == logging.WARNING
               and "go2rtc" in record.getMessage() for record in caplog.records) == 1


def test_read_literal_camera_policy_without_network(configs, monkeypatch):
    from core import webhook_utils
    from modules.printers.camera_urls import usable_stored_camera_url

    monkeypatch.setenv("ODIN_GO2RTC_API_URL", "http://192.0.2.45:1984")
    monkeypatch.setenv("ODIN_GO2RTC_PORT", "554")
    monkeypatch.setattr(webhook_utils, "_real_getaddrinfo", lambda *a, **kw: pytest.fail("unexpected DNS"))
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("unexpected socket"))
    for host, allowed in (("192.0.2.80:1984", True), ("192.0.2.200:1984", False),
                          ("192.0.2.45:8554", False), ("192.0.2.200", False),
                          ("127.1", False), ("[fe80::1]", False), ("bad host", False)):
        url = f"rtsp://{host}/live"
        assert usable_stored_camera_url(302, "moonraker", url) == (url if allowed else None)


def test_manual_camera_create_and_edit_feed_the_same_relay(cert_client, review_db, configs):
    from core import crypto
    from modules.printers.camera_relay import relay_url

    url = "http://192.0.2.80:8080/webcam/?action=stream"
    response = cert_client.post("/printers", headers=cert_client.roles["admin"], json={
        "name": "Camera contract", "api_type": "octoprint", "api_host": "192.0.2.40", "camera_url": url,
    })
    assert response.status_code == 201
    pid = response.json()["id"]

    def check_source(expected):
        stored = review_db.execute(text("SELECT camera_url FROM printers WHERE id=:id"), {"id": pid}).scalar_one()
        assert crypto.is_encrypted(stored) and crypto.decrypt(stored) == expected
        streams = configs[-1]["streams"]
        assert streams[f"printer_{pid}"] == streams[f"printer_{pid}_mjpeg"] == relay_url(pid)
        assert expected not in str(streams)

    check_source(url)
    updated = "https://192.0.2.81/webcam/?action=stream"
    response = cert_client.patch(f"/printers/{pid}", headers=cert_client.roles["operator"],
                                 json={"camera_url": updated})
    assert response.status_code == 200
    assert response.json()["camera_url"] == updated and response.json()["camera_source"] == "configured"
    check_source(updated)


@pytest.mark.parametrize("url,detail", [
    *[(f"http://{host}/stream", "Camera URL points to a blocked host") for host in
      ("127.0.0.1", "[::1]", "169.254.1.2", "169.254.169.254", "192.0.2.200:1984")],
    *[("http://192.0.2.80/stream" + ch, "Remove spaces, control characters and special characters from the HTTP camera address.")
      for ch in (" ", "\n", "\t", "\x00", "\x7f", ";", "&x=2", "|", "$", "`", "\\", "#", "#settings")],
    ("https://user:fixture-password@192.0.2.80/stream", "Remove the username and password from the HTTP camera address."),
    ("http://192.0.2.80:70000/stream", "Camera URL is malformed"),
])
def test_invalid_http_camera_is_refused(cert_app, configs, url, detail, caplog):
    response = cert_app.patch("/printers/302", headers=cert_app.roles["operator"], json={"camera_url": url})
    assert response.status_code == 400 and response.json()["detail"] == detail
    assert "fixture-password" not in response.text + caplog.text
    assert not configs


def test_http_query_credentials_stay_masked_on_save_and_edit(cert_app, review_db, configs):
    from core import crypto
    path = "/printers/302"
    headers = cert_app.roles["operator"]
    url = "https://192.0.2.80/stream?token=camera-fixture"
    masked = "https://192.0.2.80/stream?token=***"
    response = cert_app.patch(path, headers=headers, json={"camera_url": url})
    assert response.status_code == 200 and response.json()["camera_url"] == masked
    assert "camera-fixture" not in response.text
    assert cert_app.get(path, headers=headers).json()["camera_url"] == masked
    assert cert_app.patch(path, headers=headers, json={"camera_url": masked + " "}).status_code == 400
    assert cert_app.patch(path, headers=headers, json={"camera_url": masked}).status_code == 200
    stored = review_db.execute(text("SELECT camera_url FROM printers WHERE id=302")).scalar_one()
    assert crypto.is_encrypted(stored) and crypto.decrypt(stored) == url


def test_camera_rules_follow_the_selected_printer_type(cert_app, configs):
    url = "https://192.0.2.80/webcam/"
    headers = cert_app.roles["admin"]
    new_bambu = {"name": "Separate camera", "api_type": "bambu", "camera_url": url}
    assert cert_app.post("/printers", headers=headers, json=new_bambu).status_code == 400
    path = "/printers/301"  # Bambu
    assert cert_app.patch(path, headers=headers, json={"camera_url": url}).status_code == 400
    assert cert_app.patch(path, headers=headers, json={"api_type": None, "camera_url": url}).status_code == 200
    assert cert_app.patch(path, headers=headers, json={"api_type": "bambu"}).status_code == 400
    assert cert_app.patch(path, headers=headers, json={"api_type": "bambu", "camera_url": url}).status_code == 400
    assert cert_app.patch(path, headers=headers, json={"api_type": "bambu", "camera_url": None}).status_code == 200


def test_bulk_action_cannot_replace_printer_connection(cert_app, review_db, configs):
    result = cert_app.post("/printers/bulk-update", headers=cert_app.roles["admin"], json={
        "action": "add_tag", "tag": "tested", "printer_ids": [301],
        "api_type": "moonraker", "camera_url": "http://192.0.2.80/stream",
    })
    assert result.status_code == 200
    assert review_db.execute(text("SELECT api_type, camera_url FROM printers WHERE id=301")).one() == ("bambu", None)
    assert not configs


def test_camera_edit_recognizes_legacy_bambu_type(cert_app, review_db, configs):
    review_db.execute(text("UPDATE printers SET api_type=' Bambu ' WHERE id=301"))
    review_db.commit()
    response = cert_app.patch("/printers/301", headers=cert_app.roles["operator"],
                              json={"camera_url": "http://192.0.2.80/stream"})
    assert response.status_code == 400
    assert not configs


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_masked_http_token_is_bound_to_its_resource(cert_app, review_db, configs, monkeypatch, caplog, scheme):
    path = "/printers/302"
    headers = cert_app.roles["operator"]
    origin = f"{scheme}://192.0.2.80"
    response = cert_app.patch(path, headers=headers, json={"camera_url": origin + "/stream?token=camera-fixture"})
    assert response.status_code == 200
    query = text("SELECT camera_url FROM printers WHERE id=302")
    stored = review_db.execute(query).scalar_one()
    configs.clear()
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(requests.Session, "send", lambda *a, **kw: pytest.fail("unexpected camera request"))
    other_scheme = "http" if scheme == "https" else "https"
    for resource in (f"{scheme}://192.0.2.99/stream", f"{other_scheme}://192.0.2.80/stream",
                     origin + ":8443/stream", origin + "/other", origin + "/stream?route=other"):
        response = cert_app.patch(path, headers=headers, json={"camera_url": resource + "?token=***"})
        assert response.status_code == 400, resource
        assert "camera-fixture" not in response.text + caplog.text
        assert review_db.execute(query).scalar_one() == stored
        assert not configs


@pytest.mark.parametrize("kind", [None, *sorted(SUPPORT_TABLE.keys() - {"bambu"})])
def test_non_bambu_camera_destination_policy(cert_app, review_db, configs, resolver, monkeypatch, kind):
    from core.ports import CONTAINER_API_PORT
    from modules.printers import camera_relay

    headers = cert_app.roles["admin"]
    create = {"name": "Destination policy", "api_type": kind}
    if kind == "elegoo_cc2":
        create["api_key"] = "fixture-serial|fixture-code"
    if kind == "raise3d":
        # A Raise3D printer cannot be saved without its address and access password.
        create.update(api_host="192.0.2.50", api_key="sample")
    created = cert_app.post("/printers", headers=headers, json=create)
    assert created.status_code == 201
    pid = created.json()["id"]
    path = f"/printers/{pid}"
    monkeypatch.setenv("ODIN_GO2RTC_PORT", "21984")
    monkeypatch.setenv("ODIN_WEBRTC_PORT", "28555")
    resolver["localhost"] = ["127.0.0.1"]
    for host in ("127.0.0.1", "localhost", "[::1]", "2130706433", "0", "0x7f.1", "127.1",
                 "169.254.169.254", "[fe80::1]",
                 *(f"192.0.2.200:{port}" for port in (CONTAINER_API_PORT, 1984, 8554, 8555, 21984, 28555))):
        camera = {"camera_url": f"http://{host}/stream"}
        for response in (cert_app.post("/printers", headers=headers, json={**create, **camera, "name": "Refused"}),
                         cert_app.patch(path, headers=headers, json=camera)):
            assert response.status_code == 400
            assert response.json()["detail"] == "Camera URL points to a blocked host"
    assert not configs

    resolver["camera.test"] = ["192.0.2.80"]
    response = cert_app.patch(path, headers=headers, json={"camera_url": "http://camera.test/stream"})
    assert response.status_code == 200
    resolver["camera.test"] = ["127.0.0.1"]
    bind_engine(monkeypatch, review_db.get_bind())
    monkeypatch.setattr(requests.Session, "send", lambda *a, **kw: pytest.fail("unexpected camera request"))
    relay = FastAPI()
    relay.include_router(camera_relay.router)
    response = TestClient(relay, client=("127.0.0.1", 1234)).get(urlsplit(camera_relay.relay_url(pid)).path)
    assert response.status_code == 502


@pytest.mark.parametrize("configured", [True, False])
@pytest.mark.parametrize("empty", [None, ""])
def test_clear_manual_http_camera(cert_app, review_db, configs, configured, empty):
    headers = cert_app.roles["operator"]
    path = "/printers/302"
    if configured:
        assert cert_app.patch(path, headers=headers, json={"camera_url": "http://192.0.2.80/stream"}).status_code == 200
    before = cert_app.get(path, headers=headers).json()["camera_enabled"]
    configs.clear()
    response = cert_app.patch(path, headers=headers, json={"camera_url": empty})
    assert response.status_code == 200
    assert not response.json()["camera_url"]
    assert response.json()["camera_enabled"] is (before and not configured)
    assert not review_db.execute(text("SELECT camera_url FROM printers WHERE id=302")).scalar_one()
    assert len(configs) == int(configured)


@pytest.mark.parametrize("kind", ["bambu", "moonraker", None])
def test_rename_with_unchanged_type_preserves_connection(cert_client, review_db, configs, kind):
    headers = cert_client.roles["admin"]
    connection = {"api_type": kind, "api_host": "192.0.2.40", "api_key": "fixture|code",
                  "camera_url": ("rtsp" if kind == "bambu" else "http") + "://192.0.2.80/stream?token=fixture"}
    response = cert_client.post("/printers", headers=headers, json={"name": "Camera printer", **connection})
    assert response.status_code == 201
    pid = response.json()["id"]
    query = text("SELECT api_key, api_host, camera_url, camera_enabled, api_type FROM printers WHERE id=:id")
    before = review_db.execute(query, {"id": pid}).one()
    configs.clear()
    response = cert_client.patch(f"/printers/{pid}", headers=headers, json={"name": "Renamed", "api_type": kind})
    assert response.status_code == 200 and response.json()["name"] == "Renamed"
    assert review_db.execute(query, {"id": pid}).one() == before
    assert not configs


@pytest.mark.parametrize("upstream", ["blocked-redirect", "single-jpeg", "multipart"])
def test_manual_http_camera_relay_response(cert_app, review_db, configs, monkeypatch, upstream):
    from modules.printers import camera_relay
    url = "http://192.0.2.80/webcam/?action=stream"
    assert cert_app.patch("/printers/302", headers=cert_app.roles["operator"],
                          json={"camera_url": url}).status_code == 200
    bind_engine(monkeypatch, review_db.get_bind())
    calls = []

    jpeg = b"\xff\xd8\xff\xe0synthetic-frame\xff\xd9"
    content_type = "image/jpeg"
    body = jpeg
    if upstream == "multipart":
        from PIL import Image
        content_type = "multipart/x-mixed-replace; boundary=frame"
        frames = []
        for color in ("red", "green", "blue"):
            buf = BytesIO()
            Image.new("RGB", (2, 2), color).save(buf, format="JPEG")
            frames.append(buf.getvalue())
        body = b"".join(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                        for frame in frames) + b"--frame--\r\n"
        monkeypatch.setattr(camera_relay, "_CHUNK", 256)

    def send(session, request, **kwargs):
        calls.append((request.url, kwargs["allow_redirects"], session.trust_env))
        response = requests.Response()
        if upstream == "blocked-redirect":
            response.status_code = 302
            response.headers["Location"] = "http://127.0.0.1/"
            response.raw = BytesIO()
        else:
            response.status_code = 200
            response.headers["Content-Type"] = content_type
            response.raw = BytesIO(body)
        return response

    monkeypatch.setattr(requests.Session, "send", send)
    app = FastAPI()
    app.include_router(camera_relay.router)
    path = urlsplit(camera_relay.relay_url(302)).path
    response = TestClient(app, client=("127.0.0.1", 1234)).get(path, follow_redirects=False)
    if upstream == "blocked-redirect":
        assert response.status_code == 502 and "location" not in response.headers
    else:
        assert response.status_code == 200 and response.headers["content-type"] == content_type
        assert response.content == body
    assert calls == [(url, False, False)]


def _check_named_frame_readers(streams, monkeypatch):
    """Exercise a running Vigil thread and timelapse reader against the generated stream map."""
    import httpx
    from PIL import Image
    from modules.archives.timelapse_frame_capture import _frame_request
    from modules.printers.go2rtc_access import go2rtc_target
    from modules.vision.detection_thread import PrinterVisionThread

    jpeg = BytesIO()
    Image.new("RGB", (2, 2)).save(jpeg, "JPEG")
    target = go2rtc_target().url
    calls = []

    def frame(request):
        calls.append(str(request.url))
        if request.url.params["src"] in streams:
            return httpx.Response(200, content=jpeg.getvalue())
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(frame)) as go2rtc:
        monkeypatch.setattr(httpx, "get", go2rtc.get)
        for pid, available in ((301, False), (302, True)):
            reader = PrinterVisionThread(pid, "Test printer", None, {}, None, None)
            assert (reader._capture_frame() is not None) is available
            with _frame_request(go2rtc, target, pid) as response:
                assert response.status_code == (200 if available else 404)
    assert calls == [f"{target}/api/frame.jpeg?src=printer_{pid}" for pid in (301, 301, 302, 302)]


@pytest.mark.parametrize("kind,url", [
    ("bambu", "http://192.0.2.80/camera"),
    (" BaMbU ", "https://192.0.2.80/camera"),
    ("moonraker", "http://127.0.0.1/camera"),
    ("moonraker", "https://192.0.2.200:1984/camera"),
    ("moonraker", "rtsp://169.254.1.2/camera"),
    ("moonraker", "rtsps://169.254.169.254/camera"),
    ("moonraker", None),
])
def test_restored_camera_consumers(cert_app, review_db, configs, monkeypatch, caplog, kind, url):
    from cryptography.fernet import Fernet
    from core import webhook_utils
    from modules.printers import camera_relay, camera_routes, routes_camera_snapshot, routes_overlay, route_utils
    from modules.printers import routes_integrations, routes_timelapse_status
    from modules.printers import camera_urls
    from modules.vision.monitor import VisionMonitorDaemon
    from modules.vision import printer_native
    from modules.vision.routes import detections
    from tests.test_contracts.test_cert_B_camera_fixes import _mint

    bind_engine(monkeypatch, review_db.get_bind())
    monkeypatch.setattr(printer_native, "engine", review_db.get_bind())
    monkeypatch.setattr(camera_urls, "_warned_camera_ids", {})
    if url is None:
        url = Fernet(Fernet.generate_key()).encrypt(b"https://192.0.2.80/camera").decode()
    healthy = "http://192.0.2.81/camera"
    review_db.execute(text("UPDATE printers SET api_type=:kind, camera_url=:url, camera_enabled=1, "
                           "timelapse_enabled=1 WHERE id=301"), {"kind": kind, "url": url})
    review_db.execute(text("UPDATE printers SET camera_url=:url, camera_enabled=1 WHERE id=302"), {"url": healthy})
    review_db.commit()
    for router in (camera_routes.router, routes_camera_snapshot.router, routes_overlay.router,
                   routes_integrations.router, routes_timelapse_status.router, detections.router):
        cert_app.app.include_router(router)
    headers = cert_app.roles["admin"]

    route_utils.sync_go2rtc_config_raw()
    streams = configs[-1]["streams"]
    assert {"printer_301", "printer_301_mjpeg"}.isdisjoint(streams.keys())
    assert streams["printer_302"] == streams["printer_302_mjpeg"] == camera_relay.relay_url(302)
    _check_named_frame_readers(streams, monkeypatch)
    cameras = cert_app.get("/cameras", headers=headers).json()
    camera_ids = {p["id"] for p in cameras}
    assert 302 in camera_ids and 301 not in camera_ids
    assert cert_app.get("/cameras/302/stream", headers=headers).status_code == 200
    for path in ("stream", "snapshot", "mjpeg"):
        assert cert_app.get(f"/cameras/301/{path}", headers=headers).status_code == 404
    assert cert_app.post("/cameras/301/webrtc", headers=headers, content="offer").status_code == 404
    assert cert_app.get("/overlay/301").json()["camera_url"] is None
    params = {"token": _mint(review_db, 6, "restored-camera-test")}
    for path in ("camera", "snapshot"):
        response = cert_app.get(f"/overlay/301/{path}", params=params)
        assert response.status_code == 404 and response.json()["detail"] == "Camera not found"

    status = cert_app.get("/printers/301/timelapse-status", headers=headers)
    assert status.json()["last_error"] == routes_timelapse_status.MSG_NO_CAMERA
    health = cert_app.get("/integrations/home-assistant/status", headers=headers)
    availability = {row["id"]: row["camera_available"] for row in health.json()["printers"]}
    assert not availability[301] and availability[302]

    vision = cert_app.get("/vision/printers", headers=headers)
    vision_ids = {row["printer_id"] for row in vision.json()}
    assert 302 in vision_ids and 301 not in vision_ids
    rows = review_db.execute(text("SELECT * FROM printers WHERE id IN (301,302) ORDER BY id")).mappings()
    assert [VisionMonitorDaemon._has_effective_camera(row) for row in rows] == [False, True]
    monkeypatch.setattr(printer_native, "_snapshot_bytes", lambda *a: pytest.fail("unexpected native snapshot"))
    assert printer_native._snapshot(301, "spaghetti") is None

    def fetch(method, address, **kwargs):
        assert address == healthy
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "image/jpeg"
        response.raw = BytesIO(b"\xff\xd8synthetic-frame")
        return response

    monkeypatch.setattr(webhook_utils, "device_request", fetch)
    relay = FastAPI()
    relay.include_router(camera_relay.router)
    client = TestClient(relay, client=("127.0.0.1", 1234))
    assert client.get(urlsplit(camera_relay.relay_url(301)).path).status_code == 502
    assert client.get(urlsplit(camera_relay.relay_url(302)).path).content == b"\xff\xd8synthetic-frame"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "301" in r.getMessage()]
    assert len(warnings) == 1
    assert all(url not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("kind,stored", [
    (" BaMbU ", "https://192.0.2.80/camera"),
    ("moonraker", "rtsp://127.0.0.1/camera"),
    ("moonraker", "gAAAAA" + "x" * 64),
])
def test_unrelated_edit_preserves_unusable_camera(cert_app, review_db, configs, kind, stored):
    headers = cert_app.roles["admin"]
    review_db.execute(text("UPDATE printers SET api_type=:kind, camera_url=:url, camera_enabled=1 WHERE id=301"),
                      {"kind": kind, "url": stored})
    review_db.commit()
    listed = cert_app.get("/printers", headers=headers)
    assert listed.status_code == 200
    before = next(row for row in listed.json() if row["id"] == 301)
    edited = cert_app.patch("/printers/301", headers=headers, json={"name": "Renamed", "api_type": kind})
    assert edited.status_code == 200
    for row in (before, edited.json()):
        assert row["camera_source"] is None and row["camera_url"] is None
    assert review_db.execute(text("SELECT name, camera_url FROM printers WHERE id=301")).one() == ("Renamed", stored)
    assert not configs


def test_switching_to_bambu_still_requires_clearing_an_unusable_http_camera(cert_app, review_db, configs):
    review_db.execute(text("UPDATE printers SET camera_url='http://127.0.0.1/stream' WHERE id=302"))
    review_db.commit()
    response = cert_app.patch("/printers/302", headers=cert_app.roles["admin"], json={"api_type": "bambu"})
    assert response.status_code == 400
    assert not configs
