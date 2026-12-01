"""Manual camera addresses through printer CRUD and the pinned camera relay."""
import logging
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
