"""SMTP certificate settings and real TLS over an in-process socket pair."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import smtplib
import socket
import ssl
from unittest.mock import Mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
import pytest

from core import itar_connect, mail_transport as mail
from core.models import AuditLog, SystemConfig
from tests.test_contracts.test_microsoft365_mail import (  # noqa: F401
    M365, PASSWORD, admin_api, notif_env, peers, review_db, signed_license,
)

PEM = serialization.Encoding.PEM
HOST = "mail.example.test"
ISSUER = ("ODIN does not recognise who issued the mail server's certificate. "
          "Add your certificate authority's certificate, or ask whoever runs the mail server.")
NAME = "The mail server's certificate is for a different name. Use the name on the certificate as the host."


@pytest.fixture
def authority():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Test mail CA")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=7))
            .not_valid_after(now + timedelta(days=7))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    return key, cert


def server_context(authority, expired, tmp_path):
    issuer_key, issuer = authority
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().issuer_name(issuer.subject).public_key(key.public_key())
            .subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)]))
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=2))
            .not_valid_after(now + timedelta(days=-1 if expired else 1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
            .sign(issuer_key, hashes.SHA256()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # load_cert_chain requires a path. Discard the generated test identity immediately.
    identity = tmp_path / "server.pem"
    identity.write_bytes(cert.public_bytes(PEM) + key.private_bytes(
        PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    try:
        context.load_cert_chain(identity)
    finally:
        identity.unlink()
    return context


@pytest.mark.parametrize("encryption", ["starttls", "implicit"])
@pytest.mark.parametrize("host,trust,expired,reason", [
    (HOST, True, False, None),
    (HOST, False, False, ISSUER),
    ("other.example.test", True, False, NAME),
    (HOST, True, True, "The mail server's certificate has expired."),
])
def test_pinned_tls_checks_configured_name(authority, tmp_path, monkeypatch, host, trust, expired, reason, encryption):
    context = server_context(authority, expired, tmp_path)
    names, connections = [], []
    context.set_servername_callback(lambda sock, name, ctx: names.append(name))
    client, peer = socket.socketpair()
    client.settimeout(5)
    peer.settimeout(5)

    def connect(addresses, *args):
        connections.append(addresses)
        return client

    monkeypatch.setenv("ODIN_ITAR_MODE", "1")
    monkeypatch.setattr(socket, "getfqdn", lambda: "client.example.test")
    monkeypatch.setattr(itar_connect, "local_network_addresses", lambda *args: ["10.0.0.3"])
    monkeypatch.setattr(itar_connect, "_connect_to_one", connect)

    def serve():
        if encryption == "starttls":
            with peer.makefile("rwb", buffering=0) as stream:
                stream.write(b"220 ready\r\n")
                assert stream.readline().lower().startswith(b"ehlo ")
                stream.write(b"250-test\r\n250 STARTTLS\r\n")
                assert stream.readline().lower() == b"starttls\r\n"
                stream.write(b"220 start\r\n")
        try:
            secure = context.wrap_socket(peer, server_side=True)
        except ssl.SSLError:
            assert reason
            return
        with secure, secure.makefile("rwb", buffering=0) as stream:
            if encryption == "implicit":
                stream.write(b"220 ready\r\n")
                return
            assert stream.readline().lower().startswith(b"ehlo ")
            stream.write(b"250 ok\r\n")

    config = dict(host=host, encryption=encryption, verify_certificate=True,
                  ca_certificate=authority[1].public_bytes(PEM).decode() if trust else "")
    with client, peer, ThreadPoolExecutor(1) as pool:
        task = pool.submit(serve)
        if reason:
            with pytest.raises(mail.MailError) as error:
                mail.open_mail(config)
            assert str(error.value) == reason
        else:
            mail.open_mail(config).close()
        task.result(timeout=6)
    assert names == [host] and connections == [["10.0.0.3"]]


def test_other_verification_codes():
    assert mail._certificate_error(64) == NAME
    assert all(mail._certificate_error(code) == ISSUER for code in (2, 18, 19, 20, 21))
    assert mail._certificate_error(23) == "The mail server's certificate could not be checked."


@pytest.mark.parametrize("settings,implicit", [
    ({"port": 465}, True),
    ({"port": 2465, "encryption": "implicit"}, True),
    ({"port": 465, "encryption": "starttls"}, False),
])
def test_smtp_encryption(monkeypatch, authority, settings, implicit):
    monkeypatch.delenv("ODIN_ITAR_MODE", raising=False)
    plain, secure = Mock(), Mock()
    monkeypatch.setattr(smtplib, "SMTP", plain)
    monkeypatch.setattr(smtplib, "SMTP_SSL", secure)
    pem = authority[1].public_bytes(PEM).decode()
    server = mail.open_mail(dict(settings, host=HOST, verify_certificate=True, ca_certificate=pem), timeout=7)
    if implicit:
        plain.assert_not_called()
        context = secure.call_args.kwargs["context"]
        secure.assert_called_once_with(HOST, settings["port"], timeout=7, context=context)
        server.starttls.assert_not_called()
    else:
        secure.assert_not_called()
        plain.assert_called_once_with(HOST, settings["port"], timeout=7)
        context = server.starttls.call_args.kwargs["context"]
        server.starttls.assert_called_once_with(context=context)
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert authority[1].public_bytes(serialization.Encoding.DER) in context.get_ca_certs(binary_form=True)


def test_legacy_465_and_explicit_opt_out(monkeypatch):
    monkeypatch.delenv("ODIN_ITAR_MODE", raising=False)
    plain, secure = Mock(), Mock()
    monkeypatch.setattr(smtplib, "SMTP", plain)
    monkeypatch.setattr(smtplib, "SMTP_SSL", secure)
    mail.open_mail(dict(host=HOST, port=465))
    assert secure.call_args.kwargs["context"].check_hostname
    mail.open_mail(dict(host=HOST, port=465, verify_certificate=False))
    secure.assert_called_with(HOST, 465, timeout=10)
    mail.open_mail(dict(host=HOST, port=465, use_tls=False))
    plain.assert_called_once_with(HOST, 465, timeout=10)
    plain.return_value.starttls.assert_not_called()


def test_stored_implicit_always_signs_in_over_tls(monkeypatch):
    monkeypatch.delenv("ODIN_ITAR_MODE", raising=False)
    plain, secure = Mock(), Mock()
    monkeypatch.setattr(smtplib, "SMTP", plain)
    monkeypatch.setattr(smtplib, "SMTP_SSL", secure)
    mail.open_mail(dict(PASSWORD, port=2465, encryption="implicit", use_tls=False))
    plain.assert_not_called()
    plain.return_value.login.assert_not_called()
    assert secure.call_args.kwargs["context"].check_hostname
    secure.return_value.login.assert_called_once()


def test_implicit_normalizes_tls_on_save_and_read(admin_api, notif_env):
    body = dict(host=HOST, port=2465, encryption="implicit", use_tls=False)
    notif_env.add(SystemConfig(key="smtp_config", value=body))
    notif_env.commit()
    shown = admin_api.get("/smtp-config").json()
    assert shown["use_tls"] and shown["verify_certificate"]
    assert admin_api.put("/smtp-config", json=body).status_code == 200
    notif_env.expire_all()
    assert notif_env.get(SystemConfig, "smtp_config").value["use_tls"] is True


def test_old_client_port_change_does_not_store_a_certificate_choice(admin_api, notif_env):
    notif_env.add(SystemConfig(key="smtp_config", value=dict(host=HOST, port=465)))
    notif_env.commit()
    for port, expected in [(587, None), (465, True), (587, None)]:
        assert admin_api.put("/smtp-config", json=dict(host=HOST, port=port)).status_code == 200
        notif_env.expire_all()
        assert "verify_certificate" not in notif_env.get(SystemConfig, "smtp_config").value
        shown = admin_api.get("/smtp-config").json()
        assert shown["verify_certificate"] is expected
        assert shown.get("verify_certificate_inferred", False) is (port == 465)
    assert admin_api.put("/smtp-config", json=dict(host=HOST, port=465, verify_certificate=True)).status_code == 200
    assert "verify_certificate_inferred" not in admin_api.get("/smtp-config").json()


def test_encryption_round_trip_and_older_client(admin_api, notif_env):
    assert admin_api.get("/smtp-config").json()["encryption"] == "starttls"
    notif_env.add(SystemConfig(key="smtp_config", value={"host": HOST, "port": 465}))
    notif_env.commit()
    shown = admin_api.get("/smtp-config").json()
    assert shown["encryption"] == "implicit" and shown["verify_certificate"] is True
    for mode in ("starttls", "implicit"):
        body = dict(host=HOST, port=465 if mode == "starttls" else 2465)
        assert admin_api.put("/smtp-config", json=dict(body, encryption=mode)).status_code == 200
        assert admin_api.put("/smtp-config", json=body).status_code == 200
        shown = admin_api.get("/smtp-config").json()
        assert shown["encryption"] == mode
        assert shown["verify_certificate"] is (True if mode == "implicit" else None)
    assert admin_api.put("/smtp-config", json={"host": HOST, "encryption": "none"}).status_code == 422
    assert admin_api.get("/smtp-config").json()["encryption"] == "implicit"


def test_smtp_get_distinguishes_stored_encryption_from_port_defaults(admin_api, notif_env):
    assert not admin_api.get("/smtp-config").json().get("encryption_stored", False)
    notif_env.add(SystemConfig(key="smtp_config", value=dict(host=HOST, port=465)))
    notif_env.commit()
    legacy = admin_api.get("/smtp-config").json()
    assert legacy["encryption"] == "implicit" and not legacy.get("encryption_stored", False)
    for mode, port in [("implicit", 2525), ("starttls", 587)]:
        assert admin_api.put("/smtp-config", json=dict(host=HOST, port=port, encryption=mode)).status_code == 200
        shown = admin_api.get("/smtp-config").json()
        assert shown["encryption"] == mode and shown["encryption_stored"] is True


def test_smtp_get_declares_and_returns_inferred_verification(admin_api, notif_env):
    notif_env.add(SystemConfig(key="smtp_config", value=dict(host=HOST, port=465)))
    notif_env.commit()
    shown = admin_api.get("/smtp-config").json()
    assert shown["verify_certificate"] is True and shown["verify_certificate_inferred"] is True
    schema = admin_api.get("/openapi.json").json()
    response = schema["paths"]["/smtp-config"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    model = schema["components"]["schemas"][response["$ref"].split("/")[-1]]
    assert "verify_certificate_inferred" in model["properties"]


@pytest.mark.parametrize("failure,expected", [
    (ssl.SSLError, "Could not start a secure connection to the mail server (TLS)."),
    (TimeoutError, "Could not reach the mail server, or it did not start a secure connection (TLS). "
                   "Check the port and the encryption mode."),
])
def test_implicit_test_email_refuses_failed_handshake(admin_api, monkeypatch, failure, expected):
    monkeypatch.delenv("ODIN_ITAR_MODE", raising=False)
    plain, secure = Mock(), Mock(side_effect=failure("raw TLS error"))
    monkeypatch.setattr(smtplib, "SMTP", plain)
    monkeypatch.setattr(smtplib, "SMTP_SSL", secure)
    body = dict(enabled=True, host=HOST, port=2465, encryption="implicit")
    assert admin_api.put("/smtp-config", json=body).status_code == 200
    response = admin_api.post("/alerts/test-email")
    assert response.status_code == 502
    assert response.json()["detail"] == expected
    plain.assert_not_called()
    secure.assert_called_once()
    secure.side_effect = None
    secure.return_value.send_message.return_value = {}
    assert admin_api.post("/alerts/test-email").status_code == 200
    secure.return_value.send_message.assert_called_once()
    secure.return_value.starttls.assert_not_called()


def test_mail_tls_errors_match_web_translations(admin_api, monkeypatch):
    monkeypatch.setattr(itar_connect, "smtp_connection", Mock(side_effect=[ssl.SSLError(), TimeoutError()]))
    with pytest.raises(mail.MailError) as error:
        mail.open_mail(dict(host=HOST, encryption="implicit"))
    with pytest.raises(mail.MailError) as timeout:
        mail.open_mail(dict(host=HOST, encryption="implicit"))
    invalid = admin_api.put("/smtp-config", json={"ca_certificate": "invalid"})
    assert invalid.status_code == 400
    messages = {
        "notify.smtp_tls_failed": str(error.value),
        "notify.smtp_implicit_timeout": str(timeout.value),
        "notify.smtp_certificate_expired": mail._certificate_error(10),
        "notify.smtp_certificate_name": mail._certificate_error(62),
        "notify.smtp_certificate_issuer": mail._certificate_error(18),
        "notify.smtp_certificate_failed": mail._certificate_error(None),
        "notify.smtp_certificate_pem": invalid.json()["detail"],
    }
    locales = Path(__file__).resolve().parents[2] / "frontend/src/i18n"
    english = json.loads((locales / "en.json").read_text())
    assert {key: english.get(key) for key in messages} == messages
    for locale in ("de", "es", "it", "ja"):
        translated = json.loads((locales / f"{locale}.json").read_text())
        assert all(translated[key] for key in messages)


def test_save_without_encryption_follows_port_until_a_mode_is_selected(admin_api):
    for port, expected in [(465, "implicit"), (587, "starttls")]:
        assert admin_api.put("/smtp-config", json={"host": HOST, "port": port}).status_code == 200
        assert admin_api.get("/smtp-config").json()["encryption"] == expected


@pytest.mark.parametrize("verify", [None, True, False])
def test_old_client_keeps_settings_across_host_change(admin_api, notif_env, authority, verify):
    pem = authority[1].public_bytes(PEM).decode()
    original = {"host": HOST}
    if verify is not None:
        original.update(verify_certificate=verify, ca_certificate=pem)
    notif_env.add(SystemConfig(key="smtp_config", value=original))
    notif_env.commit()
    assert admin_api.get("/smtp-config").json()["verify_certificate"] is verify
    assert admin_api.put("/smtp-config", json=PASSWORD).status_code == 200
    notif_env.expire_all()
    stored = notif_env.get(SystemConfig, "smtp_config").value
    assert stored["host"] == PASSWORD["host"]
    for field in ("verify_certificate", "ca_certificate"):
        assert (field in stored) == (field in original)
        assert stored.get(field) == original.get(field)
    audit = notif_env.query(AuditLog).filter_by(action="smtp_config_updated").one().details
    assert audit["verify_certificate"] is verify and audit["ca_certificate_set"] == (verify is not None)
    assert "CERTIFICATE" not in json.dumps(audit)


def test_defaults_clear_and_method_switch(admin_api, authority, peers):
    pem = authority[1].public_bytes(PEM).decode()

    def check(verify, ca):
        response = admin_api.get("/smtp-config").json()
        assert response["verify_certificate"] is verify and response["ca_certificate"] == ca

    check(True, "")
    assert admin_api.put("/smtp-config", json=dict(PASSWORD, ca_certificate=pem)).status_code == 200
    check(True, pem)
    assert admin_api.put("/smtp-config", json=dict(PASSWORD, ca_certificate="")).status_code == 200
    check(True, "")
    overrides = dict(verify_certificate=False, ca_certificate=pem)
    assert admin_api.put("/smtp-config", json={**PASSWORD, **overrides}).status_code == 200
    check(False, pem)
    assert admin_api.put("/smtp-config", json={**M365, **overrides}).status_code == 200
    check(True, "")
    mail.open_mail(dict(M365, verify_certificate=False, ca_certificate=pem))
    context = peers.events[1][1]["context"]
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert authority[1].public_bytes(serialization.Encoding.DER) not in context.get_ca_certs(binary_form=True)
    assert admin_api.put("/smtp-config", json=dict(PASSWORD, auth="password")).status_code == 200
    check(True, "")


def test_invalid_pem_and_mixed_private_key_never_echoed(admin_api, notif_env, authority, caplog):
    pem = authority[1].public_bytes(PEM).decode()
    private = authority[0].private_bytes(
        PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    marker = private.splitlines()[1]
    for bad in (marker, [marker], private, pem + private, private + pem, pem.ljust(65537), pem.replace("\n", "\n\u00a0", 2),
                "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"):
        response = admin_api.put("/smtp-config", json=dict(PASSWORD, ca_certificate=bad))
        assert response.status_code == 400
        assert response.json() == {"detail": "The certificate must be in PEM format."}
    assert marker not in caplog.text and "PRIVATE KEY" not in caplog.text
    assert notif_env.get(SystemConfig, "smtp_config") is None
    assert admin_api.put("/smtp-config", json=dict(PASSWORD, ca_certificate=pem.ljust(65536))).status_code == 200


def test_notes_from_openssl_are_dropped_and_long_spaces_stay_fast(admin_api, authority):
    import time
    pem = authority[1].public_bytes(PEM).decode()
    notes = "Bag Attributes: <No Attributes>\nsubject=CN = Farm CA\n"
    assert admin_api.put("/smtp-config", json=dict(PASSWORD, ca_certificate=notes + pem + notes + pem)).status_code == 200
    assert admin_api.get("/smtp-config").json()["ca_certificate"] == pem + pem
    started = time.monotonic()
    admin_api.put("/smtp-config", json=dict(PASSWORD, ca_certificate=pem + " " * 60000 + "!"))
    assert time.monotonic() - started < 2
