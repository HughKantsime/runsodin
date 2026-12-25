"""D253: a fresh install must support LAN sign-in and protect HTTPS cookies."""
from pathlib import Path

import pyotp
import pytest
import yaml
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import text

from core.config import Settings, settings as app_settings
from core.remote_access import TrustedProxySchemeMiddleware, session_cookie_secure
from modules.organizations import routes_auth, routes_mfa_enrollment, routes_oidc, routes_roster_auth
from tests.test_contracts import test_session_issuance_behavior as issuance
from tests.test_contracts.test_education_oidc_identity import _seed_oidc_config
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_mfa_recovery_codes import make_app
from tests.test_contracts.test_password_reset_behavior import reset_client
from tests.test_contracts.test_remote_proxy_identity import forwarded_scope
from tests.test_contracts.test_roster_sync import enable, setup

ROOT = Path(__file__).resolve().parents[2]
FORWARDED = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.10"}


def configured(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("COOKIE_SECURE", raising=False)
    else:
        monkeypatch.setenv("COOKIE_SECURE", value)
    return Settings(_env_file=None)


def test_cookie_secure_environment(monkeypatch):
    for value, expected in [(None, None), ("", None), ("true", True), ("false", False),
                            ("1", True), ("0", False)]:
        assert configured(monkeypatch, value).cookie_secure is expected


def test_cookie_secure_matrix(monkeypatch):
    forwarded = forwarded_scope([(k.lower().encode(), v.encode()) for k, v in FORWARDED.items()])
    for value in (None, "true", "false"):
        settings = configured(monkeypatch, value)
        for scope, expected in [({"scheme": "http"}, value == "true"), ({"scheme": "https"}, True),
                                (forwarded, True)]:
            request = Request({"type": "http", "path": "/", "headers": [],
                               "server": ("odin.example.test", 8000), **scope})
            assert session_cookie_secure(request, settings) is expected


@pytest.mark.parametrize("headers,secure", [
    ([], False),
    ([(b"x-forwarded-proto", b"https")], True),
    ([(b"x-forwarded-proto", b"https, http")], True),
    ([(b"x-forwarded-proto", b"http")], False),
    ([(b"x-forwarded-proto", b"http, https")], False),
    ([(b"x-forwarded-proto", b" HtTpS "), (b"x-forwarded-proto", b"http")], True),
    ([(b"x-forwarded-proto", b"http"), (b"x-forwarded-proto", b"https")], False),
    ([(b"origin", b"https://odin.example.test")], True),
    ([(b"origin", b"http://odin.example.test")], False),
    ([(b"x-forwarded-proto", b"http"), (b"origin", b"HTTPS://odin.example.test")], True),
])
def test_cookie_secure_hints_from_untrusted_peer(monkeypatch, headers, secure):
    scope = forwarded_scope(headers, peer="192.0.2.1")
    request = Request({**scope, "path": "/", "server": ("odin.example.test", 8000)})
    for value, expected in [(None, secure), ("false", False), ("true", True)]:
        assert session_cookie_secure(request, configured(monkeypatch, value)) is expected
        assert request.url.scheme == "http"
        assert request.client.host == "192.0.2.1"


def test_auto_login_behind_https_proxy_sets_secure_cookie(reset_client, monkeypatch):
    monkeypatch.setattr(routes_auth, "_settings", configured(monkeypatch, None))
    client, _, password = reset_client
    login = client.post("http://odin.example.test/auth/login", headers={"X-Forwarded-Proto": "https"},
                        data={"username": "student", "password": password})
    assert login.status_code == 200
    assert {c.name: c.secure for c in login.cookies.jar} == {"session": True}


def test_auto_login_cookie_round_trip_and_logout(reset_client, monkeypatch):
    monkeypatch.setattr(routes_auth, "_settings", configured(monkeypatch, None))
    client, _, password = reset_client
    for scheme in ("http", "https"):
        origin = f"{scheme}://odin.example.test"
        login = client.post(origin + "/auth/login", data={"username": "student", "password": password})
        assert login.status_code == 200
        assert {c.name: c.secure for c in login.cookies.jar} == {"session": scheme == "https"}
        assert client.get(origin + "/auth/me").status_code == 200
        # The same name and path must expire even when the original cookie lacked Secure.
        logout = client.post("https://odin.example.test/auth/logout")
        assert logout.status_code == 200
        assert "; Secure" in logout.headers["set-cookie"]
        assert "session" not in client.cookies


@pytest.mark.parametrize("transport", ["http", "https", "proxy"])
@pytest.mark.parametrize("value", ["", "true", "false"])
def test_oidc_binding_and_mfa_enrollment(review_db, monkeypatch, pro_license, transport, value):
    from modules.organizations import oidc_handler

    class Handler:
        async def get_authorization_url(self):
            return "https://idp.example.test/authorize", "test-state"

    settings = configured(monkeypatch, value)
    monkeypatch.setattr(routes_oidc, "_settings", settings)
    monkeypatch.setattr(routes_mfa_enrollment, "settings", settings)
    monkeypatch.setattr(oidc_handler, "create_handler_from_config", lambda config, redirect: Handler())
    _seed_oidc_config(review_db)
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES('require_mfa','true')"))
    review_db.commit()
    app = make_app(review_db.get_bind(), monkeypatch)
    app.include_router(routes_oidc.router, prefix="/api")
    app.include_router(routes_mfa_enrollment.router)
    app.add_middleware(TrustedProxySchemeMiddleware, trusted="127.0.0.1")

    scheme = "https" if transport == "https" else "http"
    client = TestClient(app, base_url=f"{scheme}://odin.example.test", client=("127.0.0.1", 1234),
                        headers=FORWARDED if transport == "proxy" else {})
    expected = transport != "http" or value == "true"
    binding = client.get("/api/auth/oidc/login", follow_redirects=False)
    assert binding.status_code == 302
    assert {c.name: c.secure for c in binding.cookies.jar} == {routes_oidc.OIDC_BINDING_COOKIE: expected}
    # Redeem a local code using the browser's actual binding, including HTTP -> HTTPS.
    monkeypatch.setattr(issuance, "OIDC_BINDING", routes_oidc.oidc_state_binding("test-state"))
    exchange = client.post("https://odin.example.test/api/auth/oidc/exchange",
                           json={"code": issuance.seed_code(review_db)})
    assert exchange.status_code == 200
    assert routes_oidc.OIDC_BINDING_COOKIE not in client.cookies
    assert "; Secure" in exchange.headers["set-cookie"]
    headers = {"Authorization": "Bearer " + exchange.json()["access_token"]}
    start = client.post("/auth/mfa/enrollment/setup", headers=headers)
    assert start.status_code == 200
    code = pyotp.TOTP(start.json()["secret"]).now()
    confirm = client.post("/auth/mfa/enrollment/confirm", headers=headers, json={"code": code})
    assert confirm.status_code == 200
    assert {c.name: c.secure for c in confirm.cookies.jar} == {"session": expected}


def test_classroom_binding_on_http(setup, monkeypatch):
    db, _, _ = setup
    connection = enable(setup)
    request = Request({"type": "http", "scheme": "http", "path": "/", "headers": [],
                       "server": ("odin.example.test", 8000)})
    for value in (None, "true", "false"):
        monkeypatch.setattr(app_settings, "cookie_secure", configured(monkeypatch, value).cookie_secure)
        response = routes_roster_auth.begin(db, connection, request)
        secure = "; Secure" in response.headers["set-cookie"]
        assert secure is (value == "true")


@pytest.mark.parametrize("path", ["install/docker-compose.yml", "docker-compose.yml"])
def test_compose_defaults_to_auto(path):
    environment = yaml.safe_load((ROOT / path).read_text())["services"]["odin"]["environment"]
    assert [item for item in environment if item.startswith("COOKIE_SECURE=")] == [
        "COOKIE_SECURE=${COOKIE_SECURE:-}"
    ]
