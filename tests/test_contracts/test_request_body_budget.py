"""B198: a request body is budgeted before the application reads it."""
import asyncio

import pytest

from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401
from tests.test_contracts.test_slicer_receiver import production_client  # noqa: F401

CHUNK = 64 * 1024
OVERSIZED = 32 * 1024 * 1024


def drive(app, method, path, total, *, declare_length=True, headers=()):
    """Send `total` bytes in 64 KiB chunks; return (status, bytes the app pulled from the connection)."""
    pulled = 0
    sent = 0
    status = []

    async def receive():
        nonlocal pulled, sent
        if sent >= total:
            return {"type": "http.disconnect"}
        size = min(CHUNK, total - sent)
        sent += size
        pulled += size
        return {"type": "http.request", "body": b" " * size, "more_body": sent < total}

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])

    raw_headers = [(b"host", b"testserver"), (b"content-type", b"application/json"), *headers]
    if declare_length:
        raw_headers.append((b"content-length", str(total).encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "headers": raw_headers, "client": ("198.51.100.1", 5000), "server": ("testserver", 80),
    }
    asyncio.run(app(scope, receive, send))
    return status[0], pulled


@pytest.mark.parametrize("path", ["/api/auth/classroom/1/exchange", "/api/jobs"])
@pytest.mark.parametrize("api_key", [None, "perimeter-key"])
@pytest.mark.parametrize("declare_length", [True, False])
def test_anonymous_oversized_json_body_is_not_read(production_client, monkeypatch, path, api_key, declare_length):
    from core.config import settings
    monkeypatch.setattr(settings, "api_key", api_key)
    status, pulled = drive(production_client.app, "POST", path, OVERSIZED, declare_length=declare_length)
    assert pulled <= 1024 * 1024 + CHUNK, (status, pulled)
    assert status == 413
