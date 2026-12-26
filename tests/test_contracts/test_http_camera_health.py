"""HTTP camera relay and saved health, with no camera or relay sockets."""
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from http.client import RemoteDisconnected
import socket
import threading
from unittest.mock import AsyncMock, Mock, call

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from urllib3.exceptions import MaxRetryError, NameResolutionError, NewConnectionError, ProtocolError, ReadTimeoutError

from core import printer_camera_health as health, webhook_utils
from core.webhook_utils import DeviceDestinationBlocked, DeviceHostUnresolved
from modules.printers import camera_relay, relay_camera_health, routes_camera_health
from tests.test_contracts.test_cert_A_harness import bearer, cert_client, fernet_env, review_db  # noqa: F401

URL = "http://camera.test/stream"
JPEG = b"\xff\xd8\xffsynthetic\xff\xd9"
MULTIPART = "multipart/x-mixed-replace; boundary=frame"


@pytest.fixture
def relay(monkeypatch):
    assert health.flush_http(2)
    fetch, save = Mock(), Mock()
    monkeypatch.setattr(webhook_utils, "device_request", fetch)
    monkeypatch.setattr(health, "save", save)
    monkeypatch.setattr(health, "_http_writes", OrderedDict(), raising=False)
    monkeypatch.setattr(camera_relay, "relay_token", lambda pid: "fixture")
    monkeypatch.setattr(camera_relay, "_stored_http_camera_url", lambda pid: URL)
    app = FastAPI()
    app.include_router(camera_relay.router)
    with TestClient(app, client=("127.0.0.1", 1234)) as client:
        def get(pid=9):
            return client.get(f"/internal/camera-source/{pid}/fixture", follow_redirects=False)

        yield get, fetch, save
        assert health.flush_http(2)


def upstream(status=200, content_type="image/jpeg", chunks=(JPEG,)):
    def body(size):
        for chunk in chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    return Mock(status_code=status, headers={"Content-Type": content_type, "Location": URL},
                iter_content=body)


def assert_refused(response):
    assert response.status_code == 502
    assert response.content == b'{"detail":"Bad Gateway"}'
    assert dict(response.headers) == {"content-length": str(len(response.content)),
                                      "content-type": "application/json"}


def assert_stream(response, content_type, body):
    assert response.status_code == 200
    assert response.content == body
    assert dict(response.headers) == {"cache-control": "no-store", "x-content-type-options": "nosniff",
                                      "content-type": content_type}


@pytest.mark.parametrize("error,state", [
    (DeviceDestinationBlocked(), "blocked"),
    (DeviceHostUnresolved(), "unreachable"),
    (requests.ConnectionError(), "no_picture"),
    (requests.ConnectTimeout(), "unreachable"),
    (requests.ReadTimeout(), "no_picture"),
    (requests.ConnectionError(MaxRetryError(None, URL, NewConnectionError(None, "refused"))), "unreachable"),
    (requests.ConnectionError(NameResolutionError("camera.test", None, socket.gaierror())), "unreachable"),
    (requests.ConnectionError(ProtocolError("Connection aborted.", RemoteDisconnected())), "no_picture"),
    (requests.exceptions.SSLError(), "no_picture"),
    (requests.ConnectTimeout(response=upstream(504)), "no_picture"),
    (requests.TooManyRedirects(response=upstream(302)), "no_picture"),
], ids=["blocked", "dns", "connection", "connect-timeout", "header-timeout", "refused", "resolution",
        "disconnected", "tls", "timeout-with-response", "redirect"])
def test_fetch_error(relay, error, state):
    get, fetch, save = relay
    fetch.side_effect = error
    assert_refused(get())
    assert health.flush_http(2)
    save.assert_called_once_with(9, state)


def test_stalled_redirect_body(relay):
    get, fetch, save = relay
    response = requests.Response()
    response.status_code = 302
    response.headers["Location"] = URL
    response.raw = Mock()
    response.raw.stream.side_effect = ReadTimeoutError(None, URL, "stalled")
    with requests.Session() as session, pytest.raises(requests.ConnectionError) as error:
        session.max_redirects = 0
        next(session.resolve_redirects(response, requests.Request("GET", URL).prepare(), yield_requests=True))
    assert error.value.response is None
    fetch.side_effect = error.value
    assert_refused(get())
    assert health.flush_http(2)
    save.assert_called_once_with(9, "no_picture")


def test_slow_save_does_not_delay_response(relay):
    get, fetch, save = relay
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def slow_save(pid, state):
        started.set()
        release.wait(3)
        finished.set()

    save.side_effect = slow_save
    fetch.return_value = upstream()
    try:
        assert_stream(get(), "image/jpeg", JPEG)
        assert started.wait(2) and not finished.is_set()
        assert not health.flush_http(0)
    finally:
        release.set()
    assert health.flush_http(2) and finished.is_set()
    save.assert_called_once_with(9, "ok")


@pytest.mark.parametrize("fail_first", [False, True])
def test_one_daemon_saves_in_order_after_each_attempt(relay, fail_first):
    _, _, save = relay
    writers = []
    saved = []

    def write(pid, state):
        writers.append(threading.current_thread())
        if fail_first and state == "no_picture":
            raise RuntimeError("unavailable")
        saved.append(state)

    save.side_effect = write
    health.record_http(9, "no_picture")
    health.record_http(9, "ok")
    assert health.flush_http(2)
    assert save.call_args_list == [call(9, "no_picture"), call(9, "ok")]
    assert saved == (["ok"] if fail_first else ["no_picture", "ok"])
    assert writers[0] is writers[1] and writers[0].daemon


@pytest.mark.parametrize("answer", [
    upstream(404), upstream(401), upstream(302), upstream(500),
    upstream(content_type="text/html"), upstream(chunks=[b"not a JPEG"]),
    upstream(chunks=[b"\xff", requests.ConnectionError()]),
    upstream(chunks=[requests.ReadTimeout()]),
], ids=["404", "401", "302", "500", "html", "invalid-jpeg", "read-error", "read-timeout"])
def test_unusable_answer(relay, answer):
    get, fetch, save = relay
    fetch.return_value = answer
    assert_refused(get())
    answer.close.assert_called_once_with()
    assert health.flush_http(2)
    save.assert_called_once_with(9, "no_picture")


@pytest.mark.parametrize("content_type,first", [
    ("image/jpeg", JPEG),
    (MULTIPART, b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + JPEG * 32),
], ids=["jpeg", "multipart"])
def test_good_picture_recorded_before_forwarding_only(relay, content_type, first):
    get, fetch, save = relay
    answer = fetch.return_value = upstream(content_type=content_type, chunks=[first, JPEG, requests.ReadTimeout()])
    original = answer.iter_content

    def chunks(size):
        stream = original(size)
        yield next(stream)
        assert health.flush_http(2)
        save.assert_called_once_with(9, "ok")
        yield from stream

    answer.iter_content = chunks
    assert_stream(get(), content_type, first + JPEG)
    assert health.flush_http(2)
    save.assert_called_once_with(9, "ok")
    answer.close.assert_called_once_with()


@pytest.mark.parametrize("failure", [None, RuntimeError("unavailable")])
def test_throttle_per_printer_even_if_save_fails(relay, monkeypatch, failure):
    get, fetch, save = relay
    clock = Mock(return_value=100)
    monkeypatch.setattr(health, "monotonic", clock, raising=False)
    fetch.side_effect = lambda *args, **kwargs: upstream()
    save.side_effect = failure
    assert_stream(get(), "image/jpeg", JPEG)
    clock.return_value += 29
    assert_stream(get(), "image/jpeg", JPEG)
    assert_stream(get(10), "image/jpeg", JPEG)
    assert health.flush_http(2)
    assert save.call_args_list == [call(9, "ok"), call(10, "ok")]
    clock.return_value += 1
    assert_stream(get(), "image/jpeg", JPEG)
    fetch.side_effect = None
    fetch.return_value = upstream(401)
    assert_refused(get())
    fetch.return_value = upstream()
    assert_stream(get(), "image/jpeg", JPEG)
    assert health.flush_http(2)
    assert save.call_args_list == [call(9, "ok"), call(10, "ok"), call(9, "ok"),
                                   call(9, "no_picture"), call(9, "ok")]


def test_only_http_fetches_recorded_by_relay(relay, monkeypatch):
    from modules.printers import bambu_chamber_camera as chamber

    async def multipart(pid, source):
        yield JPEG

    get, fetch, save = relay
    monkeypatch.setattr(camera_relay, "_stored_http_camera_url", lambda pid: None if pid == 9 else URL)
    monkeypatch.setattr(camera_relay, "_stored_chamber_camera", lambda pid: object())
    monkeypatch.setattr(chamber.chamber_hub, "multipart", multipart)
    assert_stream(get(), f"multipart/x-mixed-replace; boundary={chamber.BOUNDARY}", JPEG)
    fetch.assert_not_called()
    assert health.flush_http(2)
    save.assert_not_called()
    fetch.return_value = upstream()
    assert_stream(get(10), "image/jpeg", JPEG)
    assert health.flush_http(2)
    save.assert_called_once_with(10, "ok")


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_saved_health_is_private_and_expires(cert_client, review_db, monkeypatch, scheme):
    from core.crypto import encrypt
    from core.models import SystemConfig

    cert_client.app.include_router(routes_camera_health.router)
    check = AsyncMock()
    monkeypatch.setattr(relay_camera_health, "check", check)
    review_db.execute(text("UPDATE printers SET api_type='moonraker',camera_enabled=1,camera_url=:url WHERE id=9"),
                      {"url": encrypt(f"{scheme}://camera.test/stream")})
    now = datetime.now(timezone.utc)
    row = SystemConfig(key=health.cache_key(9), value={"state": "no_picture", "at": now.isoformat()})
    review_db.add(row)
    review_db.commit()

    def get(headers, status=200):
        response = cert_client.get("/cameras/9/health", headers=headers)
        assert response.status_code == status
        assert "camera.test" not in response.text
        check.assert_not_called()
        return response.json()

    viewer = cert_client.roles["viewer"]
    assert get(viewer) == {"state": "no_picture"}
    get(bearer("foreign", "admin", group_id=2), 404)
    row.value = {"state": "no_picture", "at": (now - timedelta(seconds=61)).isoformat()}
    review_db.commit()
    assert get(viewer) == {"state": "unknown"}
