"""Gotify credentials, payloads and customer-visible Test results."""
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import text

from core import crypto, itar
from modules.notifications import webhook_payloads
from tests.test_contracts.test_cert_E_notif_wire import wire_app, notif_env, review_db, signed_license
from tests.test_contracts.test_itar_webhook_single_resolution import PUBLIC, Resolver

SERVER = "https://alerts.test"
KEY = "key-one"


def create(client, value):
    return client.post("/webhooks", json={"name": "Print alerts", "webhook_type": "gotify", "url": value})


@pytest.mark.parametrize("address", ["", "ftp://alerts.test", "https://", "https://name@alerts.test",
                                     "https://alerts.test?x", SERVER + "#", SERVER + ":bad", SERVER + "/a b", SERVER + "/a|b", "http://[::1]invalid"])
def test_invalid_address(wire_app, address):
    client, _ = wire_app
    response = create(client, address + "|" + KEY)
    assert response.status_code == 400
    assert response.json()["detail"] == "Enter the Gotify server address, for example https://gotify.example.com"


@pytest.mark.parametrize("suffix", ["", "|", "|bad key", "|a\tb", "|a\nb", "|" + "k" * 257])
def test_invalid_token(wire_app, suffix):
    client, _ = wire_app
    response = create(client, SERVER + suffix)
    assert response.status_code == 400 and response.json()["detail"] == "Enter the Gotify app token"


@pytest.mark.parametrize("size", [1, 256])
def test_token_length_boundaries(wire_app, size):
    assert create(wire_app[0], SERVER + "|" + "x" * size).status_code == 200


def test_encrypted_last_separator_and_patch_rules(wire_app, notif_env, monkeypatch):
    client, _ = wire_app
    address = SERVER + "/alerts/farm/"
    assert create(client, address + "|" + KEY).status_code == 200
    listed = client.get("/webhooks")
    row, = listed.json()
    assert row["destination"] == SERVER and row["has_token"] is True and KEY not in listed.text
    path = f"/webhooks/{row['id']}"

    def stored():
        ciphertext = notif_env.scalar(text("SELECT url FROM webhooks"))
        assert crypto.is_encrypted(ciphertext)
        return crypto.decrypt(ciphertext)

    assert stored() == address + "|" + KEY
    # ITAR's boot audit must receive just the server address too.
    from core import db
    from sqlalchemy.orm import sessionmaker
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(bind=notif_env.get_bind()))
    urls = itar.collect_db_configured_urls()
    assert address in urls and all(KEY not in url for url in urls)
    assert client.patch(path, json={"name": "New name"}).status_code == 200
    assert client.patch(path, json={"url": address}).status_code == 200
    assert client.patch(path, json={"url": "https://ALERTS.test:443/new"}).status_code == 200
    previous = stored()
    assert previous == "https://ALERTS.test:443/new|" + KEY
    for url in ("http://alerts.test/new", "https://new.test", SERVER + ":8443", "https://new.test|"):
        response = client.patch(path, json={"url": url})
        assert response.status_code == 400
        assert response.json()["detail"] == "Enter the app token again when you change the server address."
        assert stored() == previous
    assert client.patch(path, json={"webhook_type": "generic"}).status_code == 400
    assert KEY not in client.get("/webhooks").text
    assert client.patch(path, json={"url": "https://new.test|key-two"}).status_code == 200
    assert stored() == "https://new.test|key-two"
    assert "key-two" not in client.get("/webhooks").text


@pytest.mark.parametrize("severity,priority", [("critical", 8), ("warning", 5), ("error", 5), ("info", 2)])
def test_gotify_payload(monkeypatch, severity, priority):
    post = Mock(return_value=httpx.Response(200))
    monkeypatch.setattr(webhook_payloads, "safe_post", post)
    address = SERVER + "/a|b"
    webhook_payloads.gotify_post(address + "/|" + KEY, "Job", "Stopped", severity, allow_hook_private=True)
    post.assert_called_once_with(address + "/message", json={"title": "Job", "message": "Stopped", "priority": priority},
                                 headers={"X-Gotify-Key": KEY}, timeout=10, allow_hook_private=True)


@pytest.mark.parametrize("status,message", [
    (201, "Test message sent"), (401, "Gotify did not accept the app token."),
    (403, "Gotify did not accept the app token."),
    (404, "No Gotify server answered at this address. Enter the server address only; ODIN adds /message."),
    (302, "The server redirected the request. Enter the final address (for example the https one)."),
    (503, "Gotify answered with an error (HTTP 503)."),
    (httpx.ConnectError, "Could not reach the Gotify server."), (httpx.ReadTimeout, "Could not reach the Gotify server."),
])
def test_test_messages_do_not_expose_remote_body_or_token(wire_app, monkeypatch, caplog, status, message):
    client, _ = wire_app
    assert create(client, SERVER + "|" + KEY).status_code == 200
    row, = client.get("/webhooks").json()
    calls = []
    resolver = Resolver(monkeypatch, (PUBLIC,))

    def reply(transport, request):
        calls.append(request)
        if isinstance(status, type):
            raise status(KEY)
        return httpx.Response(status, text=KEY, headers={"Location": "https://elsewhere.test"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reply)
    response = client.post(f"/webhooks/{row['id']}/test")
    assert response.json() == {"success": status == 201, "message": message}
    request, = calls
    assert request.headers["X-Gotify-Key"] == KEY and str(request.url) == SERVER + "/message"
    assert resolver.calls == ["alerts.test"] and KEY not in response.text and KEY not in caplog.text


def test_org_and_community_refusals(wire_app, signed_license):
    signed_license(tier="education", features=[])
    client, _ = wire_app
    assert client.put("/orgs/1/settings", json={"webhook_type": "gotify"}).status_code == 400
    signed_license(tier="community", features=[])
    assert create(client, SERVER + "|" + KEY).status_code == 403
    assert client.put("/webhooks/network-setting", json={"allow_private": True}).status_code == 403


@pytest.mark.parametrize("kind", [" gotify", "Gotify ", "GOTIFY"])
def test_kind_is_trimmed_before_the_gotify_rules(wire_app, notif_env, kind):
    client, _ = wire_app
    response = client.post("/webhooks", json={"name": "Print alerts", "webhook_type": kind, "url": SERVER + "|" + KEY})
    assert response.status_code == 200
    listed = client.get("/webhooks")
    row, = listed.json()
    assert row["webhook_type"] == "gotify" and row["destination"] == SERVER and KEY not in listed.text
