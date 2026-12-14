"""Outcomes for the non-idempotent Spoolman usage call and its read-only preflight."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import math
import ssl
from typing import NamedTuple
from urllib.parse import urlsplit

from requests import exceptions as errors
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

from core.spoolman_client import SpoolmanURLRefused, check_spoolman_url_shape, spoolman_request


def spoolman_server_id(base):
    """Identify the effective destination without DNS or retaining the URL."""
    try:
        url = urlsplit(check_spoolman_url_shape(base))
    except SpoolmanURLRefused:
        return None
    port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    return sha256(f"{url.scheme}://[{url.hostname}]:{port}{url.path}".encode()).hexdigest()


class DeliveryStopped(Exception):
    """Shutdown began before the HTTP call."""


class Outcome(NamedTuple):
    state: str
    reason: str | None = None
    retry_after: int = 0


def _caused_by(error, kinds):
    # requests wraps urllib3 exceptions in args, and MaxRetryError has a reason.
    pending = [error]
    seen = set()
    while pending:
        item = pending.pop()
        if isinstance(item, kinds):
            return True
        if isinstance(item, BaseException) and id(item) not in seen:
            seen.add(id(item))
            pending.extend((item.__cause__, getattr(item, "reason", None), *item.args))
    return False


def classify_delivery(*, status=None, error=None, entered=True, reading=False, retry_after=0):
    """Only evidence of a refusal or a request that never left permits a retry."""
    if isinstance(error, DeliveryStopped):
        return Outcome("pending", "not_sent: stopped")
    if isinstance(error, SpoolmanURLRefused) or (not entered and isinstance(error, OSError)):
        return Outcome("pending", "not_sent: destination")
    if isinstance(error, errors.ConnectTimeout) or (
        isinstance(error, errors.ConnectionError) and
        _caused_by(error, (NewConnectionError, ConnectTimeoutError))
    ):
        return Outcome("pending", "not_sent: no connection")
    # A certificate verification error proves the handshake failed. Other TLS
    # errors can also occur while reading the answer to an already applied PUT.
    if isinstance(error, errors.SSLError) and _caused_by(error, ssl.SSLCertVerificationError):
        return Outcome("pending", "not_sent: tls")
    if status is not None:
        if 200 <= status < 300:
            return Outcome("sent")
        if status == 404:
            return Outcome("failed", "spool missing in Spoolman")
        if status == 429:
            return Outcome("pending", "not_sent: busy", min(3600, max(0, retry_after)))
        if 300 <= status < 500:
            return Outcome("failed", f"refused: HTTP {status}")
    if reading:
        return Outcome("pending", "not_sent: could not read Spoolman weight")
    return Outcome("outcome_unknown", f"HTTP {status}" if status else "Spoolman did not confirm delivery")


def _retry_after(value):
    if not value:
        return 0
    try:
        return int(value)
    except ValueError:
        try:
            return math.ceil((parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 0


def usage_request(base, remote, *, grams=None, stop_event=None, still_claimed=None):
    """Return (outcome, used weight). GET and PUT must use the same configured base."""
    reading = grams is None
    entered = False

    def before_request():
        nonlocal entered
        if still_claimed is not None and not still_claimed():
            raise SpoolmanURLRefused("Delivery no longer claimed")
        if stop_event is not None and stop_event.is_set():
            raise DeliveryStopped()
        entered = True

    if remote <= 0:
        return Outcome("failed", "Invalid Spoolman spool number"), None
    path = f"/api/v1/spool/{remote}"
    try:
        response = spoolman_request(
            "GET" if reading else "PUT", path if reading else path + "/use",
            url=base, timeout=5, before_request=before_request,
            **({} if reading else {"json": {"use_weight": grams}}),
        )
        status = response.status_code
        outcome = classify_delivery(status=status, reading=reading,
                                    retry_after=_retry_after(response.headers.get("Retry-After")) if status == 429 else 0)
        if reading and outcome.state == "sent":
            weight = response.json()["used_weight"]
            if type(weight) not in (int, float) or not math.isfinite(weight) or weight < 0:
                raise ValueError("Invalid used weight")
            return outcome, weight
        return outcome, None
    except Exception as error:
        return classify_delivery(error=error, entered=entered, reading=reading), None


# Shared by the claim and the operator screen. Duplicate upstream links from
# older versions also have to wait for one another.
EARLIER_DELIVERY = """EXISTS (SELECT 1 FROM filament_delivery_outbox earlier
    WHERE (earlier.spoolman_spool_id=d.spoolman_spool_id OR
           (earlier.spool_id=d.spool_id AND earlier.spool_birth_nonce=d.spool_birth_nonce))
      AND earlier.grams_used<>0 AND earlier.state IN ('pending','in_flight','failed','outcome_unknown')
      AND (COALESCE(earlier.created_at,'1970-01-01'),earlier.id)
        < (COALESCE(d.created_at,'1970-01-01'),d.id))"""
