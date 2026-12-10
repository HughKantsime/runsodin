"""Shared webhook destination validation and display helpers."""

import re
from urllib.parse import urlsplit

from fastapi import HTTPException

import core.crypto as crypto
from core.webhook_utils import _validate_webhook_url

UNREADABLE_DESTINATION = "(stored value unreadable)"

# Fixed-provider channels store credentials, not URLs (the API host is
# hardcoded in the dispatcher), in the documented pipe-separated formats.
CREDENTIAL_FORMATS = {
    "telegram": (
        re.compile(r"^[A-Za-z0-9:_-]+\|(-?\d+|@[A-Za-z0-9_]{4,})$"),
        "Telegram credentials must be bot_token|chat_id",
    ),
    "whatsapp": (
        re.compile(r"^\d+\|\+?\d{6,15}\|[^|\s]+$"),
        "WhatsApp credentials must be phone_number_id|recipient_phone|access_token",
    ),
    "pushover": (
        re.compile(r"^[A-Za-z0-9_-]+\|[A-Za-z0-9_-]+$"),
        "Pushover credentials must be user_key|api_token",
    ),
}

GOTIFY_ADDRESS = "Enter the Gotify server address, for example https://gotify.example.com"
GOTIFY_TOKEN = "Enter the Gotify app token"


def decrypt_webhook_url(url: str) -> str:
    """Decrypt a webhook URL, returning the plaintext. Migration-safe: returns
    the value unchanged if it is not Fernet-encrypted (pre-v1.3.66 rows)."""
    if not url:
        return url
    try:
        return crypto.decrypt(url)
    except Exception:
        return url


def gotify_origin(address):
    try:
        parts = urlsplit(address)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or any(c in address for c in ("?", "#", "\\", "|"))
                or not re.fullmatch(r"(?:\[[^]\[]+\]|[^:\[\]]+)(?::[0-9]+)?", parts.netloc)
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in address) or parts.port == 0):
            raise ValueError
        return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise HTTPException(400, GOTIFY_ADDRESS) from None


def gotify_destination(value, previous=None):
    if not isinstance(value, str) or not value:
        raise HTTPException(400, GOTIFY_ADDRESS)
    old_address, _, old_token = (previous or "").rpartition("|")
    if value == old_address or "|" not in value:
        address, token = value, ""
    else:
        address, token = value.rsplit("|", 1)
    origin = gotify_origin(address)
    if not token and old_token:
        if origin != gotify_origin(old_address):
            raise HTTPException(400, "Enter the app token again when you change the server address.")
        token = old_token
    if not re.fullmatch(r"[^\s|]{1,256}", token) or any(ord(c) < 32 or ord(c) == 127 for c in token):
        raise HTTPException(400, GOTIFY_TOKEN)
    return f"{address}|{token}"


def validate_webhook_destination(
    url: str,
    webhook_type: str,
    allow_private=False,
    *,
    validate_url=_validate_webhook_url,
) -> None:
    """URL types get SSRF validation; fixed-provider types get credential-format validation."""
    kind = (webhook_type or "").strip().lower()
    fmt = CREDENTIAL_FORMATS.get(kind)
    if fmt is None:
        if not isinstance(url, str):
            raise HTTPException(status_code=400, detail="Invalid webhook URL")
        address = url.rsplit("|", 1)[0] if kind == "gotify" else url
        if allow_private or kind == "gotify":
            validate_url(address, allow_hook_private=allow_private)
        else:
            validate_url(address)
        return
    pattern, message = fmt
    if not isinstance(url, str) or not pattern.fullmatch(url.strip()):
        raise HTTPException(status_code=400, detail=message)


def display_webhook_destination(kind, stored):
    """Return only the displayable part of a stored destination, including legacy plaintext."""
    value = decrypt_webhook_url(stored)
    if not isinstance(value, str) or not value:
        return None
    kind = (kind or "").strip().lower()
    if kind in CREDENTIAL_FORMATS:
        value = value.strip()
        if not CREDENTIAL_FORMATS[kind][0].fullmatch(value):
            return None
        if kind == "pushover":
            return "Pushover"
        recipient = value.split("|")[1]
        label = "Telegram chat" if kind == "telegram" else "WhatsApp"
        return f"{label} …{recipient[-4:]}"

    try:
        if kind == "gotify":
            value = gotify_destination(value).rsplit("|", 1)[0]
        if "\\" in value or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
            return None
        parts = urlsplit(value)
        # Rebuild from the hostname. The raw authority can include a user and password.
        authority = parts.netloc.rsplit("@", 1)[-1]
        # Internationalised host names are allowed; anything that could carry a path, query or user is not.
        if parts.scheme not in ("http", "https") or not re.fullmatch(
                r"(?:\[[0-9a-fA-F:.]+\]|[^\s/?#@\[\]:\\|<>\"'{}^`%]+)(?::[0-9]+)?", authority):
            return None
        port = parts.port
        host = parts.hostname
        if authority.startswith("["):
            host = f"[{host}]"
        elif kind != "gotify" and not re.fullmatch(r"[0-9.]+", host) and host.count(".") >= 2:
            # A random subdomain can itself be the credential (hosted trigger services): show the
            # parent domain only.
            host = "…." + host.split(".", 1)[1]
        suffix = f":{port}" if kind == "gotify" and port is not None else ""
        return f"{parts.scheme}://{host}{suffix}"
    except (ValueError, HTTPException):
        return None
