"""Authenticated SMTP for alerts, account mail and reports."""
import base64
from contextlib import suppress
import hashlib
import logging
import re
import smtplib
import ssl
import threading
import time

import httpx

from core import crypto, itar, itar_connect

log = logging.getLogger("odin.mail")

MICROSOFT_HOST = "smtp.office365.com"
LOGIN = "https://login.microsoftonline.com"
_GUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
_ATOM = r"[a-zA-Z0-9!#$%&'*+/=?^_`{|}~-]+"
_tokens = {}
_token_lock = threading.Lock()


class MailError(Exception):
    """Only fixed, customer-safe messages may reach the test email response."""


def _validate_microsoft(config):
    if itar.is_itar_mode():
        raise MailError("Microsoft 365 email is unavailable in ITAR mode.")
    tenant = config.get("tenant_id", "")
    if not tenant.isascii() or not (_GUID.fullmatch(tenant) or itar._is_dns_hostname(tenant.lower())):
        raise MailError("Enter the directory ID or domain name for your Microsoft tenant.")
    if not _GUID.fullmatch(config.get("client_id", "")):
        raise MailError("Enter the application ID from Microsoft Entra.")
    local, _, domain = config.get("username", "").partition("@")
    if (len(local) > 64 or not domain.isascii() or not re.fullmatch(rf"{_ATOM}(?:\.{_ATOM})*", local)
            or not itar._is_dns_hostname(domain.lower())):
        raise MailError("Enter the email address of the Microsoft 365 mailbox.")


def prepare_config(config, previous):
    """Normalize a save and keep only the credential for the selected method."""
    microsoft = config["auth"] == "microsoft365"
    same_method = previous.get("auth", "password") == config["auth"]
    if microsoft:
        config.pop("password", None)
        config.pop("encryption", None)
        config.pop("verify_certificate", None)
        config.pop("ca_certificate", None)
        config.update(host=MICROSOFT_HOST, port=587, use_tls=True)
        for field in ("tenant_id", "client_id", "username"):
            config[field] = config[field].strip()
        if config["enabled"]:  # Turning email off never needs complete settings.
            _validate_microsoft(config)
        same_method = same_method and all(config[k] == previous.get(k) for k in ("tenant_id", "client_id"))
        key = "client_secret"
    else:
        for field in ("tenant_id", "client_id", "client_secret"):
            config.pop(field, None)
        key = "password"

    if not config["from_address"].strip():
        config["from_address"] = config["username"]
    if config.get(key):
        if not crypto.is_encrypted(config[key]):  # A restored configuration carries ciphertext.
            config[key] = crypto.encrypt(config[key])
    elif same_method and previous.get(key):
        config[key] = previous[key]
        if not crypto.is_encrypted(config[key]):
            config[key] = crypto.encrypt(config[key])
    elif microsoft and config["enabled"]:
        raise MailError("Enter the client secret for this application.")
    elif not microsoft and not same_method and config["enabled"] and config["username"].strip():
        raise MailError("Enter the SMTP password to switch to password sign-in.")
    # Existing relays can send without a username or password.
    return config


def _microsoft_error(body):
    codes = body.get("error_codes")
    code = str(codes[0]) if isinstance(codes, list) and codes else ""
    if not re.fullmatch("[0-9]{1,10}", code):
        match = re.search(r"\bAADSTS([0-9]{1,10})\b", str(body.get("error_description", "")))
        code = match[1] if match else ""
    messages = {
        "90002": "Check the directory ID because Microsoft could not find the tenant.",
        "700016": "Check the application ID because Microsoft could not find the app.",
        "7000215": "Check that you entered the client secret value from Microsoft Entra.",
        "7000222": "Create a new client secret in Microsoft Entra because this one has expired.",
    }
    if code in ("65001", "65004", "65005", "650057", "70011") or body.get("error") == "consent_required":
        return "Check that the app has SMTP.SendAsApp permission and an administrator has granted consent."
    suffix = f" (AADSTS{code})" if code else ""
    return messages.get(code, f"Microsoft refused the sign-in{suffix}.")


def _token(config):
    # Check even on a cache hit, before any DNS lookup or SMTP connection.
    _validate_microsoft(config)
    tenant, client = config["tenant_id"], config["client_id"]
    secret = crypto.decrypt(config.get("client_secret", ""))
    if not secret:
        raise MailError("Enter the client secret for this application.")
    key = (tenant, client, hashlib.sha256(secret.encode()).digest())
    with _token_lock:
        now = time.monotonic()
        for expired in [k for k, (_, until) in _tokens.items() if until <= now]:
            del _tokens[expired]
        if key in _tokens:
            return key, _tokens[key][0]
        url = f"{LOGIN}/{tenant}/oauth2/v2.0/token"
        try:
            with itar.pin_for_request(url), httpx.Client(
                # Each phase has its own limit: at most 10 s to connect and answer.
                timeout=httpx.Timeout(5, pool=1, write=1, connect=4), follow_redirects=False, trust_env=itar.should_trust_env()
            ) as http:
                response = http.post(url, data={
                    "grant_type": "client_credentials", "client_id": client, "client_secret": secret,
                    "scope": "https://outlook.office365.com/.default",
                })
            body = response.json()
            if not response.is_success:
                raise MailError(_microsoft_error(body))
            token = body["access_token"]
            lifetime = int(body["expires_in"])
            if not isinstance(token, str) or not token or lifetime <= 0:
                raise ValueError
        except httpx.HTTPError:
            raise MailError("Could not connect to Microsoft to sign in.") from None
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            raise MailError("Microsoft did not return a usable sign-in token.") from None
        _tokens[key] = (token, now + lifetime - 300)
        return key, token


def _exchange_login(server, mailbox, key, token):
    credentials = f"user={mailbox}\x01auth=Bearer {token}\x01\x01"
    encoded = base64.b64encode(credentials.encode()).decode("ascii")
    try:
        code, _ = server.docmd("AUTH", "XOAUTH2 " + encoded)
        if code == 235:
            return
    except smtplib.SMTPAuthenticationError as exc:
        code = exc.smtp_code
    with _token_lock:
        if key in _tokens and _tokens[key][0] == token:
            del _tokens[key]
    if code == 535:
        raise MailError("Microsoft accepted the app, but not for this mailbox. Check that SMTP is "
                        "allowed for the mailbox and that the app has access to it.")
    raise MailError("Microsoft refused the mailbox sign-in.")


def open_mail(config, *, timeout=10):
    """Return a signed-in server. The caller owns delivery and shutdown."""
    try:
        return _open_mail(config, timeout)
    except MailError as exc:
        log.warning("Email not sent: %s", exc)  # Fixed text only, see MailError.
        raise


def _certificate_error(code):
    # OpenSSL X509_V_ERR_* codes, independent of the library's error text.
    if code == 10:
        return "The mail server's certificate has expired."
    if code in (62, 64):  # Host name or IP address mismatch
        return "The mail server's certificate is for a different name. Use the name on the certificate as the host."
    if code in (2, 18, 19, 20, 21):  # Missing issuer, self-signed or unverifiable chain
        return ("ODIN does not recognise who issued the mail server's certificate. "
                "Add your certificate authority's certificate, or ask whoever runs the mail server.")
    return "The mail server's certificate could not be checked."


def smtp_encryption(config):
    if config.get("auth") == "microsoft365":
        return "starttls"
    return config.get("encryption", "implicit" if config.get("port") in (465, "465") else "starttls")


def smtp_uses_tls(config):
    # An explicit choice overrides the legacy flag. Port inference alone must not.
    return config.get("encryption") == "implicit" or config.get("use_tls", True)


def verify_mail_certificate(config):
    if config.get("auth") == "microsoft365":
        return True
    # Only legacy STARTTLS retains the old unchecked default.
    implicit = smtp_uses_tls(config) and smtp_encryption(config) == "implicit"
    return config.get("verify_certificate", True if implicit else None)


def _open_mail(config, timeout):
    microsoft = config.get("auth", "password") == "microsoft365"
    if microsoft:
        key, token = _token(config)
        host, port, tls, timeout = MICROSOFT_HOST, 587, True, 10
    else:
        tls = smtp_uses_tls(config)
        host, port = config["host"], config.get("port", 587 if tls else 25)
    implicit = tls and smtp_encryption(config) == "implicit"
    server = context = None
    tls_failure = "Could not start a secure connection to the mail server (TLS)."
    failure = tls_failure
    try:
        options = {"timeout": 30 if timeout is None else timeout}
        if tls and verify_mail_certificate(config):
            context = ssl.create_default_context()
            if not microsoft and config.get("ca_certificate"):
                context.load_verify_locations(cadata=config["ca_certificate"])
        if implicit:
            options["implicit"] = True
            if context is not None:
                options["context"] = context
        failure = "Could not connect to the mail server."
        server = itar_connect.smtp_connection(host, port, **options)
        if tls and not implicit:
            failure = tls_failure
            if context is not None:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
            else:
                server.starttls()
        if microsoft:
            failure = "Microsoft could not complete the mailbox sign-in."
            _exchange_login(server, config["username"], key, token)
        elif config.get("username") and config.get("password"):
            failure = "The mail server refused the username or password."
            server.login(config["username"], crypto.decrypt(config["password"]))
        return server
    except Exception as exc:
        if server is not None:
            with suppress(Exception):
                server.close()
        if isinstance(exc, MailError):
            raise
        if isinstance(exc, ssl.SSLCertVerificationError):
            failure = _certificate_error(getattr(exc, "verify_code", None))
        elif implicit and isinstance(exc, ssl.SSLError):
            failure = tls_failure
        elif implicit and server is None and isinstance(exc, TimeoutError):
            failure = ("Could not reach the mail server, or it did not start a secure connection (TLS). "
                       "Check the port and the encryption mode.")
        raise MailError(failure) from None


def deliver_test(config, message):
    server = open_mail(config)
    try:
        if server.send_message(message):
            raise MailError("The mail server refused the recipient address.")
    except smtplib.SMTPRecipientsRefused:
        raise MailError("The mail server refused the recipient address.") from None
    except smtplib.SMTPSenderRefused:
        if config.get("auth") == "microsoft365":
            raise MailError("The app needs Send As permission for this From address.") from None
        raise MailError("The mail server refused the From address.") from None
    except smtplib.SMTPDataError as exc:
        if config.get("auth") == "microsoft365" and any(
            marker in exc.smtp_error for marker in (b"5.2.252", b"5.7.60", b"SendAsDenied")
        ):
            raise MailError("The app needs Send As permission for this From address.") from None
        raise MailError("The mail server refused the test message.") from None
    finally:
        # QUIT cannot undo the server's acceptance of DATA.
        with suppress(Exception):
            server.quit()
