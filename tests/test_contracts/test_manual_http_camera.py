"""Manual camera addresses through printer CRUD and the pinned camera relay."""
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
    updated = "https://192.0.2.81/webcam/?action=snapshot"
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


@pytest.mark.parametrize("redirect", [True, False], ids=["blocked-redirect", "single-jpeg"])
def test_manual_http_camera_relay_response(cert_app, review_db, configs, monkeypatch, redirect):
    from modules.printers import camera_relay
    url = "http://192.0.2.80/webcam/?action=stream"
    assert cert_app.patch("/printers/302", headers=cert_app.roles["operator"],
                          json={"camera_url": url}).status_code == 200
    bind_engine(monkeypatch, review_db.get_bind())
    calls = []

    jpeg = b"\xff\xd8\xff\xe0synthetic-frame\xff\xd9"

    def send(session, request, **kwargs):
        calls.append((request.url, kwargs["allow_redirects"], session.trust_env))
        response = requests.Response()
        if redirect:
            response.status_code = 302
            response.headers["Location"] = "http://127.0.0.1/"
            response.raw = BytesIO()
        else:
            response.status_code = 200
            response.headers["Content-Type"] = "image/jpeg"
            response.raw = BytesIO(jpeg)
        return response

    monkeypatch.setattr(requests.Session, "send", send)
    app = FastAPI()
    app.include_router(camera_relay.router)
    path = urlsplit(camera_relay.relay_url(302)).path
    response = TestClient(app, client=("127.0.0.1", 1234)).get(path, follow_redirects=False)
    if redirect:
        assert response.status_code == 502 and "location" not in response.headers
    else:
        assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
        assert response.content == jpeg
    assert calls == [(url, False, False)]
