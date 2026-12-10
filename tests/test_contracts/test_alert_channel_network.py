"""Installation alert receivers use the hook address rule only when explicitly enabled."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import text

from core import webhook_utils
from modules.notifications import alert_dispatcher, channels, deferred_deliveries
from modules.notifications.routes import automation, webhooks
from modules.reporting import report_runner
from tests.test_contracts.test_api_token_delegation_behavior import token_client
from tests.test_contracts.test_cert_E_notif_wire import wire_app, notif_env, review_db, signed_license
from tests.test_contracts.test_itar_webhook_single_resolution import PRIVATE, PUBLIC, Resolver

SETTING = "/webhooks/network-setting"
REFUSED = ("ODIN could not send to this address. It is on a private network "
           "(allow that under Webhooks if the server is yours) or the name could not be found.")


def enable(client, enabled=True):
    response = client.put(SETTING, json={"allow_private": enabled})
    assert response.status_code == 200 and response.json() == {"allow_private": enabled}


def create(client, kind, address):
    return client.post("/webhooks", json={"webhook_type": kind, "url": address + ("|app-key" if kind == "gotify" else "")})


@pytest.fixture
def posts(monkeypatch):
    captured = []

    def record(transport, request):
        # Inspect the actual pin inside the httpx transport without opening a socket.
        pin = webhook_utils._dns_pin_state.get()
        captured.append((request, pin["ips"] if pin else []))
        return httpx.Response(200)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", record)
    return captured


def test_setting_authorization_independence_and_audit(wire_app, notif_env):
    client, user = wire_app
    client.app.include_router(automation.router)
    other = "/automation/settings"
    for path in (SETTING, other):
        assert client.get(path).json() == {"allow_private": False}
    enable(client)
    enable(client)
    assert client.get(other).json() == {"allow_private": False}
    assert client.put(other, json={"allow_private": True}).status_code == 200
    enable(client, False)
    assert client.get(other).json() == {"allow_private": True}
    assert client.put(other, json={"allow_private": False}).status_code == 200
    assert client.put(other, json={"allow_private": True}).status_code == 200
    assert client.get(SETTING).json() == {"allow_private": False}
    user["group_id"] = 1
    assert client.get(SETTING).status_code == client.put(SETTING, json={"allow_private": True}).status_code == 403
    user.update(group_id=None, _token_scopes=["read"])
    assert client.put(SETTING, json={"allow_private": True}).status_code == 403
    assert notif_env.scalar(text("SELECT count(*) FROM audit_logs WHERE action='webhooks.private_network_changed'")) == 2


def test_registered_setting_refuses_a_read_only_platform_token(token_client, notif_env):
    from modules.notifications import register

    client, issue = token_client
    register(client.app, Mock())
    notif_env.execute(text("UPDATE users SET group_id=NULL WHERE id=3"))
    notif_env.commit()
    key = issue(["read"])["X-API-Key"]
    for prefix, headers in [("/api", {"X-API-Key": key}), ("/api/v1", {"Authorization": "Bearer " + key})]:
        path = prefix + SETTING
        assert client.get(path, headers=headers).json() == {"allow_private": False}
        assert client.put(path, headers=headers, json={"allow_private": True}).status_code == 403
        assert client.get(path, headers=headers).json() == {"allow_private": False}


@pytest.mark.parametrize("kind", ["gotify", "ntfy", "generic"])
@pytest.mark.parametrize("host", [PRIVATE, "alerts.test"])
def test_all_installation_senders_and_revocation(wire_app, notif_env, posts, monkeypatch, kind, host):
    client, _ = wire_app
    url = "https://" + host + "/alerts"
    if host == PRIVATE:
        assert create(client, kind, url).status_code == 400
    resolver = Resolver(monkeypatch, (PRIVATE,))
    enable(client)
    assert create(client, kind, url).status_code == 200 and not resolver.calls
    row, = client.get("/webhooks").json()
    test_url = f"/webhooks/{row['id']}/test"
    inline = SimpleNamespace(Thread=lambda target, daemon: Mock(start=target))
    monkeypatch.setattr(channels, "threading", inline)
    monkeypatch.setattr(webhooks, "threading", inline)
    alert = {"alert_type": "print_failed", "title": "Print failed", "severity": "critical"}
    for allowed in [True, False]:
        if not allowed:
            enable(client, False)
        result = client.post(test_url).json()
        assert result["success"] is allowed
        if not allowed:
            assert result["message"] == REFUSED
        channels.send_webhook("print_failed", "Print failed", "Stopped", "error")
        webhooks._dispatch_to_webhooks(notif_env, "print_failed", "Print failed", "Stopped", "error")
        deferred_deliveries.record_suppressed(notif_env, org_id=None, scope="system", recipients={}, **alert)
        notif_env.commit()
        report_runner.process_quiet_hours_digest(notif_env)
        assert notif_env.scalar(text("SELECT count(*) FROM quiet_hours_deferred_deliveries WHERE state='failed'")) == int(not allowed)
        assert len(posts) == 4
    assert all(ips == [PRIVATE] for _, ips in posts)
    if kind == "gotify":
        assert all(str(req.url) == url + "/message" and req.headers["X-Gotify-Key"] == "app-key" for req, _ in posts)
        assert [json.loads(req.content)["priority"] for req, _ in posts] == [2, 5, 5, 8]
    if host != PRIVATE:
        assert resolver.calls == [host] * 8
    assert client.get("/webhooks").json() == [row]


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "[fd00:ec2::254]", "10.0.0.8:5432", "10.0.0.2:8000"])
def test_blocked_addresses_on_save_and_send(wire_app, posts, monkeypatch, host):
    client, _ = wire_app
    enable(client)
    monkeypatch.setattr(webhook_utils, "configured_service_ports", lambda: {5432})
    monkeypatch.setattr(webhook_utils, "own_interface_addresses", lambda: {"10.0.0.2"})
    address, _, port = host.rpartition(":") if "]" not in host and ":" in host else (host.strip("[]"), "", "")
    Resolver(monkeypatch, (address,))
    assert create(client, "gotify", "http://" + host).status_code == 400
    assert create(client, "gotify", "http://alerts.test" + (":" + port if port else "")).status_code == 200
    row, = client.get("/webhooks").json()
    assert client.post(f"/webhooks/{row['id']}/test").json() == {"success": False, "message": REFUSED}
    assert not posts


@pytest.mark.parametrize("answers,allowed", [([PUBLIC, PRIVATE], True), ([PRIVATE, "127.0.0.1"], False)])
def test_mixed_dns_answers(wire_app, posts, monkeypatch, answers, allowed):
    client, _ = wire_app
    resolver = Resolver(monkeypatch, answers)
    enable(client)
    assert create(client, "ntfy", "https://alerts.test/topic").status_code == 200
    row, = client.get("/webhooks").json()
    assert client.post(f"/webhooks/{row['id']}/test").json()["success"] is allowed
    assert [ips for _, ips in posts] == ([answers] if allowed else [])
    assert resolver.calls == ["alerts.test"]


@pytest.mark.parametrize("kind", ["discord", "slack", "telegram", "whatsapp", "pushover", "unlisted"])
def test_other_kinds_cannot_use_the_switch(wire_app, posts, monkeypatch, kind):
    client, _ = wire_app
    enable(client)
    assert create(client, kind, "http://" + PRIVATE).status_code == 400
    if kind in ("discord", "slack", "unlisted"):
        Resolver(monkeypatch, (PRIVATE,))
        assert create(client, kind, "https://alerts.test").status_code == 200
        row, = client.get("/webhooks").json()
        assert not client.post(f"/webhooks/{row['id']}/test").json()["success"]
    assert not posts


def test_org_webhook_cannot_use_the_switch(wire_app, posts, monkeypatch, signed_license):
    signed_license(tier="education", features=[])
    client, user = wire_app
    enable(client)
    user["group_id"] = 1
    assert client.put("/orgs/1/settings", json={"webhook_type": "generic", "webhook_url": "http://" + PRIVATE}).status_code == 400
    Resolver(monkeypatch, (PRIVATE,))
    monkeypatch.setattr(alert_dispatcher, "threading", SimpleNamespace(Thread=lambda target, daemon: Mock(start=target)))
    failed = Mock()
    alert_dispatcher._send_org_webhook("http://alerts.test", "generic", "print_failed", "Job", "Stopped", "error",
                                       on_failure=failed)
    failed.assert_called_once()
    assert not report_runner._deliver_digest_webhook("http://alerts.test", "generic", [], "school", datetime.now(timezone.utc))
    assert not posts


@pytest.mark.parametrize("enabled", [False, True])
def test_gotify_uses_itar_local_only_rule(wire_app, posts, monkeypatch, enabled):
    client, _ = wire_app
    monkeypatch.setenv("ODIN_ITAR_MODE", "1")
    enable(client, enabled)
    assert create(client, "gotify", "http://" + PUBLIC).status_code == 400
    assert create(client, "gotify", "http://" + PRIVATE).status_code == 200
    assert create(client, "gotify", "https://alerts.test").status_code == 200
    Resolver(monkeypatch, (PUBLIC,))
    for row in client.get("/webhooks").json():
        assert client.post(f"/webhooks/{row['id']}/test").json()["success"] is (PRIVATE in row["destination"])
    assert len(posts) == 1


@pytest.mark.parametrize("kind,stored,host", [
    ("telegram", "123:abc|42", "api.telegram.org"),
    ("pushover", "usr|app", "api.pushover.net"),
    ("whatsapp", "1|123456|xx", "graph.facebook.com"),
])
def test_provider_credentials_still_go_to_fixed_hosts(wire_app, posts, kind, stored, host):
    client, _ = wire_app
    enable(client)
    assert create(client, kind, stored).status_code == 200
    row, = client.get("/webhooks").json()
    assert client.post(f"/webhooks/{row['id']}/test").json()["success"]
    (request, ips), = posts
    assert request.url.host == host and ips == []


def test_unreadable_setting_means_public_only_and_never_raises():
    from sqlalchemy import create_engine
    from modules.notifications.alert_channel_network import live_allow_private
    # An engine without system_config: the read fails, the answer is the default.
    assert live_allow_private("generic", create_engine("sqlite://")) is False
