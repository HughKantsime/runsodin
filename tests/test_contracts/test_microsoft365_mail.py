"""Mail settings, sign-in and acceptance. No external accounts or mail servers."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
import smtplib
import ssl
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs
import zipfile

import httpx
import pytest
from sqlalchemy.orm import Session

from core import crypto, itar, itar_connect, mail_transport as mail
from core.models import AuditLog, SystemConfig
from tests.test_contracts.test_cert_E_notif_channels import (  # noqa: F401
    admin_api, notif_env, review_db, signed_license,
)
from tests.test_contracts.test_cert_E_notif_postgres import pg_engine  # noqa: F401

APP = "11111111-2222-3333-4444-555555555555"
OTHER = "bbbbbbbb-aaaa-1111-2222-333333333333"
M365 = dict(enabled=True, auth="microsoft365", tenant_id="company.example", client_id=APP,
            client_secret="synth-app", username="alerts@example.test", from_address="",
            host="untrusted.example", port=25, use_tls=False)
PASSWORD = dict(enabled=True, host="relay.example", username="alerts@example.test",
                password="synth-relay", from_address="alerts@example.test")
TOKEN = "synth-token"
RAW = "synthetic-private-server-response"
MAILBOX_ERROR = ("Microsoft accepted the app, but not for this mailbox. Check that SMTP is "
                 "allowed for the mailbox and that the app has access to it.")


@pytest.fixture
def peers(monkeypatch):
    monkeypatch.delenv("ODIN_ITAR_MODE", raising=False)
    monkeypatch.setenv("ENCRYPTION_KEY", crypto.generate_key())
    monkeypatch.setattr(mail, "_tokens", {})
    state = SimpleNamespace(requests=[], connections=[], sent=[], events=[], code=235,
                            response=None, failure="", worker=False, accepted=threading.Event())

    def token(request):
        state.requests.append(request)
        if state.response is not None:
            return state.response
        return httpx.Response(200, json={"access_token": TOKEN, "expires_in": 3600})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(token), **kw))

    class Server:
        def __init__(self, host, port, **kwargs):
            state.connections.append((host, port, kwargs))
            if state.failure == "connect":
                raise OSError(RAW)

        def ehlo(self):
            state.events.append("ehlo")
            return 250, b"ok"

        def starttls(self, **kw):
            state.events.append(("tls", kw))
            if state.failure == "tls":
                raise ssl.SSLError(RAW)
            if state.failure == "certificate":
                error = ssl.SSLCertVerificationError(RAW)
                error.verify_code = 18
                raise error

        def docmd(self, verb, args):
            scheme, data = args.split()
            state.events.append((verb, scheme, base64.b64decode(data)))
            return state.code, RAW.encode()

        def login(self, username, password):
            state.events.append(("login", username, password))
            if state.failure == "login":
                raise smtplib.SMTPAuthenticationError(535, RAW.encode())

        def send_message(self, msg, **kwargs):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                state.worker = True
            if state.failure == "sender":
                raise smtplib.SMTPSenderRefused(550, RAW.encode(), "sender")
            if state.failure == "data":
                raise smtplib.SMTPDataError(554, b"5.2.252 " + RAW.encode())
            if state.failure == "recipient":
                raise smtplib.SMTPRecipientsRefused({RAW: (550, RAW.encode())})
            if state.failure == "refused":
                return {RAW: (550, RAW.encode())}
            state.sent.append(msg)
            state.accepted.set()
            return {}

        def quit(self):
            if state.failure == "quit":
                raise OSError(RAW)

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(itar_connect, "smtp_connection", Server)
    return state


def test_exchange_protocol_cache_refresh_and_refusal(peers, monkeypatch):
    clock = SimpleNamespace(now=100)
    monkeypatch.setattr(mail, "time", SimpleNamespace(monotonic=lambda: clock.now))
    mail.open_mail(M365)
    request, = peers.requests
    assert request.method == "POST"
    assert str(request.url) == "https://login.microsoftonline.com/company.example/oauth2/v2.0/token"
    assert set(request.extensions["timeout"].values()) == {1, 4, 5}
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(request.content.decode()) == {
        "grant_type": ["client_credentials"], "client_id": [APP], "client_secret": [M365["client_secret"]],
        "scope": ["https://outlook.office365.com/.default"],
    }
    assert peers.connections == [("smtp.office365.com", 587, {"timeout": 10})]
    first, (tls, options), second, auth = peers.events
    assert (first, tls, second) == ("ehlo", "tls", "ehlo")
    assert options["context"].verify_mode == ssl.CERT_REQUIRED and options["context"].check_hostname
    assert auth == ("AUTH", "XOAUTH2", f"user=alerts@example.test\x01auth=Bearer {TOKEN}\x01\x01".encode())
    clock.now += 3299
    mail.open_mail(M365)
    assert len(peers.requests) == 1
    clock.now += 1
    mail.open_mail(M365)
    assert len(peers.requests) == 2
    peers.code = 535
    with pytest.raises(mail.MailError, match="not for this mailbox"):
        mail.open_mail(M365)
    assert len(peers.requests) == 2 and len(peers.connections) == 4
    peers.code = 235
    for config in [M365, dict(M365, tenant_id=OTHER), dict(M365, client_id=OTHER), dict(M365, client_secret="changed")]:
        mail.open_mail(config)
    assert len(peers.requests) == 6


def test_concurrent_requests_share_token(peers):
    start = threading.Barrier(2)

    def connect():
        start.wait(timeout=5)
        mail.open_mail(M365)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(connect) for _ in range(2)]
        for future in futures:
            future.result(timeout=10)
    assert len(peers.connections) == 2 and len(peers.requests) == 1


def test_token_no_redirect(peers):
    peers.response = httpx.Response(307, headers={"Location": "https://other.example/"}, json={})
    with pytest.raises(mail.MailError):
        mail.open_mail(M365)
    assert len(peers.requests) == 1 and not peers.connections


def test_invalid_settings_never_reach_token_url(admin_api, peers):
    for field, value in [("tenant_id", "x/../y"), ("tenant_id", "evil.com/"), ("tenant_id", "a.example?x"),
                         ("tenant_id", "common"), ("client_id", "bad"), ("username", "invalid"),
                         ("username", "a@b.test\x01auth=Bearer"), ("username", "a@b.test,c@d.test")]:
        bad = {**M365, field: value}
        assert admin_api.put("/smtp-config", json=bad).status_code == 400
        with pytest.raises(mail.MailError):
            mail.open_mail(bad)
    assert not peers.requests and not peers.connections


def test_save_ignores_connection_overrides_and_never_echoes_bad_credentials(admin_api, peers):
    incoming = dict(M365, tenant_id=OTHER, host=None, port="invalid", use_tls=None, encryption="implicit")
    assert admin_api.put("/smtp-config", json=incoming).status_code == 200
    shown = admin_api.get("/smtp-config").json()
    assert (shown["host"], shown["port"], shown["use_tls"]) == ("smtp.office365.com", 587, True)
    assert shown["encryption"] == "starttls"
    for key in ("client_secret", "password"):
        result = admin_api.put("/smtp-config", json={**M365, key: [RAW]})
        assert result.status_code == 400 and RAW not in result.text
    assert not peers.requests and not peers.connections


def test_switching_and_turning_off(admin_api, notif_env, peers):
    def stored():
        with Session(notif_env.get_bind()) as db:
            return db.get(SystemConfig, "smtp_config").value

    put = lambda **body: admin_api.put("/smtp-config", json=body).status_code
    relay = dict(auth="password", enabled=True, host="relay.example", from_address="odin@farm.test")
    assert put(**M365) == 200
    secret = stored()["client_secret"]
    assert put(enabled=False) == 400 and stored()["client_secret"] == secret
    assert put(**dict(M365, enabled=False, client_secret="")) == 200 and stored()["client_secret"] == secret
    assert put(**relay, username="odin") == 400
    assert put(**relay) == 200 and "client_secret" not in stored()
    # Half-filled Microsoft settings can be saved switched off, never switched on.
    assert put(auth="microsoft365", enabled=False) == 200
    assert put(auth="microsoft365", enabled=True) == 400
    assert put(**M365) == 200
    restored = stored()
    assert put(**restored) == 200 and stored()["client_secret"] == restored["client_secret"]
    assert not peers.requests and not peers.connections


def test_reason_is_logged_without_secrets(peers, caplog):
    peers.response = httpx.Response(401, json={"error_codes": [7000222], "error_description": RAW})
    with pytest.raises(mail.MailError):
        mail.open_mail(M365)
    assert "has expired" in caplog.text
    assert all(value not in caplog.text for value in (RAW, M365["client_secret"], M365["username"]))


def test_legacy_password_defaults_and_anonymous_relay(peers):
    mail.open_mail(dict(PASSWORD, use_tls=False, verify_certificate=True))
    mail.open_mail({"host": "relay.example"})
    assert peers.connections == [("relay.example", 25, {"timeout": 10}), ("relay.example", 587, {"timeout": 10})]
    assert peers.events == [("login", PASSWORD["username"], PASSWORD["password"]), ("tls", {})]


def check_settings(client, db, peers):
    def stored():
        db.expire_all()
        return db.get(SystemConfig, "smtp_config").value

    assert client.put("/smtp-config", json=PASSWORD).status_code == 200
    password = stored()["password"]
    assert crypto.decrypt(password) == PASSWORD["password"] != password
    assert client.put("/smtp-config", json=dict(PASSWORD, password="")).status_code == 200
    assert stored()["password"] == password
    blank = dict(M365, client_secret="")
    assert client.put("/smtp-config", json=blank).status_code == 400
    assert client.put("/smtp-config", json=dict(M365, password="unused")).status_code == 200
    saved = stored()
    secret = saved["client_secret"]
    assert crypto.decrypt(secret) == M365["client_secret"] != secret and "password" not in saved
    shown = client.get("/smtp-config").json()
    assert shown == dict(enabled=True, auth="microsoft365", tenant_id=M365["tenant_id"], client_id=APP,
                         username=M365["username"], from_address=M365["username"], password_set=False,
                         encryption="starttls", verify_certificate=True, ca_certificate="",
                         client_secret_set=True, host="smtp.office365.com", port=587, use_tls=True, base_url="")
    assert client.put("/smtp-config", json=blank).status_code == 200
    assert stored()["client_secret"] == secret
    for changed in (dict(tenant_id=OTHER), dict(client_id=OTHER)):
        assert client.put("/smtp-config", json={**blank, **changed}).status_code == 400
    assert client.put("/smtp-config", json=dict(PASSWORD, auth="password", password="")).status_code == 400
    result = client.post("/alerts/test-email")
    assert result.status_code == 200 and result.json()["status"] == "ok"
    assert peers.worker and peers.accepted.is_set() and "accepted" in result.json()["message"]
    assert peers.sent[0]["To"] == "admin@example.test"
    assert client.put("/smtp-config", json=dict(PASSWORD, auth="password")).status_code == 200
    assert "client_secret" not in stored() and "tenant_id" not in stored()
    assert client.post("/alerts/test-email").status_code == 200
    assert peers.events[-1] == ("login", PASSWORD["username"], PASSWORD["password"])
    rows = db.query(AuditLog).filter_by(action="smtp_config_updated").all()
    assert {r.details["auth"] for r in rows} == {"password", "microsoft365"}
    audit = json.dumps([r.details for r in rows])
    assert all(value not in audit for value in (secret, password, TOKEN, M365["client_secret"], PASSWORD["password"]))


def test_sqlite_settings(admin_api, notif_env, peers, caplog):
    check_settings(admin_api, notif_env, peers)
    assert all(s not in caplog.text for s in (TOKEN, M365["client_secret"], PASSWORD["password"]))


def test_postgres_settings(pg_engine, pro_license, peers):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.notifications.routes import alerts

    def session():
        with Session(pg_engine) as db:
            yield db

    app = FastAPI()
    app.include_router(alerts.router)
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = lambda: {
        "id": 3, "role": "admin", "group_id": None, "email": "admin@example.test"}
    with TestClient(app) as client, Session(pg_engine) as db:
        check_settings(client, db, peers)


def test_diagnostics_and_itar(admin_api, notif_env, peers, monkeypatch):
    from core import db
    from modules.system import diagnostics, routes_admin
    monkeypatch.setattr(db, "SessionLocal", lambda: Session(notif_env.get_bind()))
    monkeypatch.setattr(diagnostics, "_read_tail", lambda *args: [])
    assert admin_api.put("/smtp-config", json=M365).status_code == 200
    bundle = routes_admin.download_support_bundle({"role": "admin", "id": 3}, notif_env)

    async def read_zip():
        return b"".join([chunk async for chunk in bundle.body_iterator])

    with zipfile.ZipFile(io.BytesIO(asyncio.run(read_zip()))) as archive:
        assert json.loads(archive.read("settings_safe.json"))["smtp_config"] == "[REDACTED]"
        assert all(M365["client_secret"].encode() not in archive.read(n) for n in archive.namelist())
    assert {"https://login.microsoftonline.com", "smtp://smtp.office365.com:587"} <= set(itar.collect_db_configured_urls())
    assert admin_api.put("/smtp-config", json=dict(M365, enabled=False)).status_code == 200
    assert mail.LOGIN not in itar.collect_db_configured_urls()
    monkeypatch.setenv("ODIN_ITAR_MODE", "1")
    assert admin_api.put("/smtp-config", json=M365).status_code == 400
    with pytest.raises(mail.MailError, match="ITAR"):
        mail.open_mail(M365)
    assert not peers.requests and not peers.connections


@pytest.mark.parametrize("settings", [
    PASSWORD, dict(PASSWORD, verify_certificate=True), dict(PASSWORD, verify_certificate=False),
    dict(M365, verify_certificate=False), dict(PASSWORD, encryption="implicit", port=2465),
], ids=["legacy", "checked", "unchecked", "microsoft365", "implicit"])
def test_all_five_senders(admin_api, notif_env, peers, settings):
    from modules.notifications import channels, alert_dispatcher
    from modules.organizations import routes_users, routes_auth
    from modules.reporting import report_runner
    if settings is PASSWORD:
        notif_env.add(SystemConfig(key="smtp_config", value=dict(PASSWORD, password=crypto.encrypt(PASSWORD["password"]))))
        notif_env.commit()
    else:
        assert admin_api.put("/smtp-config", json=settings).status_code == 200
    for sender in (routes_users, routes_auth):
        assert sender._send_odin_email(notif_env, "admin@example.test", "Subject", "Body")
    assert report_runner.send_report_email(report_runner.get_smtp_config(notif_env), "admin@example.test", "Subject", "Body")
    assert channels.send_email(3, "print_complete", "Subject", "Body")
    peers.accepted.clear()
    alert_dispatcher._deliver_email(notif_env, 3, "Subject", "Body", "info")
    assert peers.accepted.wait(timeout=5) and len(peers.sent) == 5
    assert all(msg["From"] == settings["username"] for msg in peers.sent)
    if settings.get("auth") != "microsoft365":
        assert not peers.requests
        login = ("login", settings["username"], settings["password"])
        if settings.get("encryption") == "implicit":
            assert peers.events == [login] * 5
            assert len(peers.connections) == 5
            for i, (host, port, options) in enumerate(peers.connections):
                assert (host, port) == ("relay.example", 2465)
                assert options["implicit"] and options["context"].check_hostname
                assert options.get("timeout") == (None if i == 2 else 10)
            return
        if settings.get("verify_certificate"):
            assert len(peers.events) == 20
            for i in range(0, 20, 4):
                before, (tls, options), after, signed_in = peers.events[i:i+4]
                assert (before, tls, after, signed_in) == ("ehlo", "tls", "ehlo", login)
                assert options["context"].check_hostname and options["context"].verify_mode == ssl.CERT_REQUIRED
        else:
            assert peers.events == [("tls", {}), login] * 5
        assert peers.connections == [("relay.example", 587, {} if i == 2 else {"timeout": 10}) for i in range(5)]
    else:
        assert len(peers.requests) == 1
        assert len([ev for ev in peers.events if ev[0] == "AUTH"]) == 5


def test_verification_failure_stops_before_auth_and_delivery(admin_api, peers, caplog):
    assert admin_api.put("/smtp-config", json=PASSWORD).status_code == 200
    peers.failure = "certificate"
    response = admin_api.post("/alerts/test-email")
    assert response.status_code == 502 and "does not recognise" in response.json()["detail"]
    assert RAW not in response.text + caplog.text
    assert len(peers.connections) == 1 and not peers.sent
    assert [event[0] if isinstance(event, tuple) else event for event in peers.events] == ["ehlo", "tls"]


def test_sign_in_errors(admin_api, peers, caplog):
    assert admin_api.put("/smtp-config", json=M365).status_code == 200
    for code, match in [(90002, "tenant"), (700016, "application ID"), (7000215, "secret value"),
                        (7000222, "expired"), (65001, "consent"), (88888, "(AADSTS88888)"), ("malformed", "refused")]:
        peers.response = httpx.Response(400, json={"error_description": f"AADSTS{code}: {RAW} {TOKEN}"})
        result = admin_api.post("/alerts/test-email")
        assert result.status_code == 502 and match in result.json()["detail"]
        assert RAW not in result.text and TOKEN not in result.text and M365["client_secret"] not in result.text
    peers.response = httpx.Response(400, json={"error_codes": [7000215], "error_description": RAW})
    assert "secret value" in admin_api.post("/alerts/test-email").json()["detail"]
    assert not peers.connections and RAW not in caplog.text and TOKEN not in caplog.text


@pytest.mark.parametrize("settings", [PASSWORD, M365], ids=["password", "microsoft365"])
def test_smtp_errors_and_acceptance(admin_api, peers, settings, caplog):
    assert admin_api.put("/smtp-config", json=settings).status_code == 200
    microsoft = settings is M365
    failures = {"connect": "connect", "tls": "TLS", "sender": "Send As" if microsoft else "From address",
                "recipient": "recipient", "refused": "recipient"}
    if microsoft:
        failures.update(data="Send As", exchange=MAILBOX_ERROR)
    else:
        failures.update(login="username or password")
    for peers.failure, match in failures.items():
        peers.code = 535 if peers.failure == "exchange" else 235
        result = admin_api.post("/alerts/test-email")
        assert result.status_code == 502 and match in result.json()["detail"]
        assert all(s not in result.text + caplog.text for s in (RAW, TOKEN, M365["client_secret"], PASSWORD["password"]))
    peers.code, peers.failure = 235, "quit"
    assert admin_api.post("/alerts/test-email").status_code == 200
    assert peers.worker and len(peers.sent) == 1
