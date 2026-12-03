"""B198: a request body is budgeted before the application reads it."""
import asyncio
import json

import pytest

from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401
from tests.test_contracts.test_multipart_route_census import production_client  # noqa: F401

CHUNK = 64 * 1024
OVERSIZED = 32 * 1024 * 1024


def drive(app, method, path, total, *, declare_length=True, headers=(), max_read=None):
    """Send `total` bytes in 64 KiB chunks; return (status, bytes the app pulled from the connection)."""
    pulled = 0
    sent = 0
    status = []

    async def receive():
        nonlocal pulled, sent
        if sent >= total:
            return {"type": "http.disconnect"}
        size = min(CHUNK, total - sent)
        if max_read is not None and pulled + size > max_read:
            pytest.fail("Request exceeded the expected read budget")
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
    headers = () if declare_length else [(b"transfer-encoding", b"chunked")]
    status, pulled = drive(production_client.app, "POST", path, OVERSIZED,
                           declare_length=declare_length, headers=headers, max_read=1024**2 + CHUNK)
    assert pulled <= 1024 * 1024 + CHUNK, (status, pulled)
    assert status == 413 or (status == 401 and pulled == 0)
    if path == "/api/jobs" and api_key and not declare_length:
        assert (status, pulled) == (401, 0)


def observe(app, method, path, total, *, declared=True, headers=()):
    """Keep the response messages as well as the original driver's read count."""
    messages = []

    async def capture(scope, receive, send):
        async def record(message):
            messages.append(message)
            await send(message)
        await app(scope, receive, record)

    status, pulled = drive(capture, method, path, total, declare_length=declared, headers=headers)
    return status, pulled, messages


async def consume(scope, receive, send):
    from starlette.requests import Request
    from starlette.responses import Response

    size = 0
    async for chunk in Request(scope, receive).stream():
        size += len(chunk)
    await Response(str(size))(scope, receive, send)


@pytest.mark.parametrize("declared,headers", [
    (True, ()), (False, ()), (False, ((b"content-length", b"2"),)),
    (False, ((b"transfer-encoding", b"chunked"),)),
])
def test_default_boundary(declared, headers):
    from core.request_body_budget import RequestBodyBudgetMiddleware
    size = 1024**2
    delivered = 0
    completed = []

    async def downstream(scope, receive, send):
        async def counted():
            nonlocal delivered
            message = await receive()
            delivered += len(message.get("body", b""))
            return message
        await consume(scope, counted, send)
        completed.append(True)

    app = RequestBodyBudgetMiddleware(downstream)
    status, pulled, messages = observe(app, "PATCH", "/api/example", size, declared=declared, headers=headers)
    assert (status, pulled, messages[-1]["body"]) == (200, size, str(size).encode())
    delivered = 0
    status, pulled, messages = observe(app, "PATCH", "/api/example", size + 1, declared=declared, headers=headers)
    assert (status, pulled, delivered) == (413, 0 if declared else size + 1, 0 if declared else size)
    assert completed == [True]
    assert messages[-1]["body"] == b'{"detail":"Request body is too large. The limit for this request is 1 MiB."}'


@pytest.mark.parametrize("method,path,limit", [
    ("POST", "/consumables/purchases/email/preview", 4 * 1024**2),
    ("POST", "/consumables/purchases/preview", 2 * 1024**2),
    ("POST", "/education/cost-centers/1/trainings", 2 * 1024**2),
    ("POST", "/education/roster/school/import", 4 * 1024**2),
    ("POST", "/education/roster/school/preview", 4 * 1024**2),
    ("POST", "/filaments/import-bambu", 1024**2 + 65536),
    ("POST", "/profiles", 4 * 1024**2),
    ("PUT", "/profiles/42", 4 * 1024**2),
    ("POST", "/profiles/42/apply", 4 * 1024**2),
    ("POST", "/profiles/42/revisions", 4 * 1024**2),
    ("POST", "/spools/receive/bulk", 6 * 1024**2),
    ("PUT", "/education/trainings/00000000-0000-4000-8000-000000000001", 2 * 1024**2),
])
def test_exception_boundaries(method, path, limit):
    from core.request_body_budget import RequestBodyBudgetMiddleware
    app = RequestBodyBudgetMiddleware(consume)
    for declared in (False, True):
        path_at_mount = "/api/v1" + path
        assert drive(app, method, path_at_mount, limit, declare_length=declared) == (200, limit)
        status, pulled, messages = observe(app, method, path_at_mount, limit + 1, declared=declared)
        assert (status, pulled) == (413, 0 if declared else limit + 1)
        assert json.loads(messages[-1]["body"]) == {
            "detail": f"Request body is too large. The limit for this request is {limit // 1024**2} MiB."
        }


@pytest.mark.parametrize("values", [(b"-1",), (b"+1",), (b"2.0",), (b"",), (b" 1",),
                                    (b"\xff",), (b"2", b"2"), (b"2, 2",)])
def test_invalid_length(values):
    from core.request_body_budget import RequestBodyBudgetMiddleware
    fields = [(b"content-length", value) for value in values]
    status, pulled, messages = observe(RequestBodyBudgetMiddleware(consume), "GET", "/test", 2,
                                       declared=False, headers=fields)
    assert (status, pulled, messages[-1]["body"]) == (400, 0, b'{"detail":"Invalid Content-Length"}')


def test_long_decimal_lengths():
    from core.request_body_budget import RequestBodyBudgetMiddleware
    app = RequestBodyBudgetMiddleware(consume)
    for value, expected in [(b"0" * 5000 + b"2", (200, 2)), (b"9" * 5000, (413, 0))]:
        assert drive(app, "GET", "/", 2, declare_length=False, headers=[(b"content-length", value)]) == expected


def test_stream_crossing_after_response_start_aborts():
    from core.request_body_budget import RequestBodyBudgetMiddleware
    from starlette.requests import ClientDisconnect

    messages = []

    async def started(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await consume(scope, receive, send)

    async def capture(scope, receive, send):
        async def record(message):
            messages.append(message)
            await send(message)
        await RequestBodyBudgetMiddleware(started)(scope, receive, record)

    with pytest.raises(ClientDisconnect):
        drive(capture, "POST", "/api/jobs", 1024**2 + 1, declare_length=False)
    assert [message["type"] for message in messages] == ["http.response.start"]


@pytest.mark.parametrize("total,headers", [
    (0, ()), (1024**2 + 1, [(b"transfer-encoding", b"chunked")]),
])
def test_auth_challenge_does_not_pull_body(total, headers):
    from starlette.responses import Response
    from core.request_body_budget import RequestBodyBudgetMiddleware

    app = RequestBodyBudgetMiddleware(Response(status_code=401))
    async def unread(scope, receive, send):
        async def forbidden_receive():
            pytest.fail("A 401 must not call receive")
        await app(scope, forbidden_receive, send)

    assert drive(unread, "POST", "/api/jobs", total, declare_length=False, headers=headers) == (401, 0)


@pytest.mark.parametrize("ip_denial,expected", [(None, 401), (403, 403), (503, 503)])
def test_security_headers_cover_perimeter_refusals(production_client, monkeypatch, ip_denial, expected):
    monkeypatch.setattr("core.config.settings.api_key", "perimeter-key")
    monkeypatch.setattr("core.app._ip_allowlist_denial", lambda db, ip: ip_denial)
    response = production_client.get("/api/jobs")
    assert response.status_code == expected
    assert "max-age=" in response.headers["strict-transport-security"]
    assert "default-src" in response.headers["content-security-policy"]


def test_early_refusals_keep_headers(production_client, monkeypatch):
    from starlette.middleware.cors import CORSMiddleware
    cors = next(m for m in production_client.app.user_middleware if m.cls is CORSMiddleware)
    origin = "https://customer.example"
    monkeypatch.setitem(cors.kwargs, "allow_origins", [origin])
    for value, expected in [("bad", 400), (str(1024**2 + 1), 413)]:
        response = production_client.post("/api/jobs", headers={"Origin": origin, "Content-Length": value})
        assert response.status_code == expected
        assert response.headers["access-control-allow-origin"] == origin
        assert response.headers["x-content-type-options"] == "nosniff"


def test_idempotency_refusals(production_client):
    # The profile route admits more than the idempotency buffer.
    for header, expected in [({"Content-Length": str(1024**2 + 1)}, 413),
                             ({"Transfer-Encoding": "chunked"}, 411)]:
        headers = {"Idempotency-Key": "budget-test", "Content-Type": "application/json", **header}
        response = production_client.post("/api/profiles", headers=headers, content=iter([b"{}"]))
        assert response.status_code == expected
        assert response.json()["error"]["code"] == "idempotency_unsupported"


def test_default_budget_precedes_idempotency(production_client):
    response = production_client.post("/api/jobs", headers={
        "Idempotency-Key": "budget-test", "Content-Length": str(1024**2 + 1),
    })
    assert response.status_code == 413
    assert response.json() == {"detail": "Request body is too large. The limit for this request is 1 MiB."}


@pytest.mark.parametrize("serve_spa,expected_status", [(False, 307), (True, 405)])
def test_trailing_slash_keeps_route_budget(request, monkeypatch, tmp_path, serve_spa, expected_status):
    from core import app as factory
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers

    # Build the real router in each layout, independent of the checkout's web build.
    core = tmp_path / "backend" / "core"
    core.mkdir(parents=True)
    if serve_spa:
        (tmp_path / "frontend" / "dist" / "assets").mkdir(parents=True)
    monkeypatch.setattr(factory, "__file__", str(core / "app.py"))
    production_client = request.getfixturevalue("production_client")
    headers = {**interactive_headers(), "Content-Length": str(20 * 1024**2)}
    upload = production_client.post("/api/print-files/upload/", headers=headers, follow_redirects=False)
    assert upload.status_code == expected_status
    if expected_status == 307:
        assert upload.headers["location"].endswith("/api/print-files/upload")
    default = production_client.post("/api/jobs/", headers=headers, follow_redirects=False)
    assert default.status_code == 413


def test_bambu_catalogue_keeps_own_size_detail(production_client, review_db):
    from modules.inventory.catalogue import MAX_BYTES
    from sqlalchemy import text
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers

    review_db.execute(text("UPDATE users SET group_id=NULL WHERE id=3"))
    review_db.commit()
    response = production_client.post("/api/filaments/import-bambu", content=b" " * (MAX_BYTES + 1),
                                      headers={**interactive_headers(), "Content-Type": "application/json"})
    assert response.status_code == 413
    assert response.json()["detail"] == "Choose a catalogue file smaller than 1 MB."


def test_exception_after_limit_logs_only_type(caplog):
    from core.request_body_budget import RequestBodyBudgetMiddleware
    from starlette.requests import ClientDisconnect

    async def downstream(scope, receive, send):
        try:
            await consume(scope, receive, send)
        except ClientDisconnect:
            raise RuntimeError("downstream message with private content")

    status, _, _ = observe(RequestBodyBudgetMiddleware(downstream), "POST", "/api/jobs",
                           1024**2 + 1, declared=False)
    assert status == 413
    assert len(caplog.records) == 1
    record = caplog.records[0]
    assert record.levelname == "WARNING" and "RuntimeError" in record.getMessage()
    assert record.exc_info is None and "private content" not in record.getMessage()


def test_print_upload_keeps_own_budget(production_client, review_db):
    from pathlib import Path
    from sqlalchemy import text
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers
    content = b"; layer comment\n".ljust(64, b" ") * (20 * 1024**2 // 64)
    response = production_client.post("/api/print-files/upload", headers=interactive_headers(),
                                      files={"file": ("sample.gcode", content)})
    assert response.status_code == 200, response.text
    stored_path = review_db.execute(text("SELECT stored_path FROM print_files WHERE id=:id"),
                                    {"id": response.json()["id"]}).scalar_one()
    assert Path(stored_path).stat().st_size == len(content) == 20 * 1024**2


@pytest.mark.parametrize("path", ["/ws", "/api/v1/ws"])
def test_websocket_still_exchanges_frames(production_client, path):
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers
    token = production_client.post("/api/auth/ws-token", headers=interactive_headers())
    assert token.status_code == 200
    with production_client.websocket_connect(path + "?token=" + token.json()["token"]) as ws:
        ws.send_text("ping")
        assert ws.receive_text() == "pong"


def test_roster_confirmation_at_account_limit(production_client, education_license, monkeypatch):
    from modules.organizations import education_roster_sync
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers

    accounts = [{"subject": str(i).zfill(255), "user_id": i, "mode": "grant_only", "decision": "confirm"}
                for i in range(1, 10001)]

    def apply(db, principal, connection_id, token, confirmations):
        assert confirmations == accounts
        return {"class_id": "sample-class"}

    monkeypatch.setattr(education_roster_sync, "apply", apply)
    response = production_client.post("/api/v1/education/roster/school/import", headers=interactive_headers(),
                                      json={"preview_token": "a" * 64, "account_confirmations": accounts})
    assert response.status_code == 200, response.text
    assert response.json() == {"class_id": "sample-class"}


def test_bulk_receive_at_row_and_note_limits(production_client):
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers
    label = "🧵" * 100
    row = {"brand": label, "product_line": label, "material": "PLA-MATTE", "color_name": label,
           "color_hex": "#FFFFFF", "quantity": 5, "initial_weight_g": 99999.99999999999,
           "spool_weight_g": 9999.999999999998, "storage_location": label, "sealed": False,
           "vendor": label, "note": "🧵" * 2000}
    payload = json.dumps({"import_id": "r" * 100, "rows": [row] * 200}, ensure_ascii=True).encode()
    assert 5 * 1024**2 < len(payload) <= 6 * 1024**2
    response = production_client.post("/api/spools/receive/bulk", content=payload,
                                      headers={**interactive_headers(), "Content-Type": "application/json"})
    assert response.status_code == 200, response.text[:300]
    assert len(response.json()["spools"]) == 1000


def test_model_create_with_large_thumbnail(production_client):
    import base64
    from io import BytesIO
    from PIL import Image, PngImagePlugin
    from core.thumbnail_check import MAX_THUMBNAIL_BYTES, thumbnail_kind
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers

    def png(padding):
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("Comment", "x" * padding)
        data = BytesIO()
        Image.new("RGB", (1, 1)).save(data, format="PNG", pnginfo=metadata)
        return data.getvalue()

    image = png(MAX_THUMBNAIL_BYTES - len(png(0)))
    assert len(image) == MAX_THUMBNAIL_BYTES and thumbnail_kind(image) == "png"
    thumbnail = base64.b64encode(image).decode("ascii")
    response = production_client.post("/api/models", headers=interactive_headers(),
                                      json={"name": "Sample part", "thumbnail_b64": thumbnail})
    assert response.status_code == 201, response.text[:300]
    assert response.json()["thumbnail_b64"] == thumbnail


@pytest.mark.parametrize("suffix,field,characters", [
    ("email/preview", "email_text", 300000), ("preview", "csv_text", 100000),
])
def test_purchase_preview_admits_schema_maximum(production_client, education_license, monkeypatch,
                                                suffix, field, characters):
    from modules.orders import material_email, material_purchases
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers

    # Measure admission separately from the parsers' requirements on the decoded text.
    monkeypatch.setattr(material_email, "preview", lambda text: len(text))
    monkeypatch.setattr(material_purchases, "preview_csv", lambda db, user, data: len(data.csv_text))
    payload = json.dumps({field: "🧵" * characters}, ensure_ascii=True)
    response = production_client.post("/api/consumables/purchases/" + suffix, content=payload,
                                      headers={**interactive_headers(), "Content-Type": "application/json"})
    assert response.status_code == 200 and response.json() == characters


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/education/cost-centers/1/trainings"),
    ("PUT", "/api/education/trainings/00000000-0000-4000-8000-000000000001"),
])
def test_training_admits_full_quiz(production_client, education_license, monkeypatch, method, path):
    from modules.organizations import education_training_service
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers

    question = {"prompt": "🧵" * 500, "choices": [chr(0x10000 + i) * 300 for i in range(8)], "correct": 7}
    body = {"command_id": "00000000-0000-4000-8000-000000000002", "name": "🧵" * 160,
            "description": "🧵" * 4000, "scope_kind": "model", "scope_value": "🧵" * 160,
            "quiz": [question] * 30}
    if method == "PUT":
        body.update(revision=1, edit_version=1)
    monkeypatch.setattr(education_training_service, "save_training", lambda db, principal, body, **kw: len(body.quiz))
    payload = json.dumps(body, ensure_ascii=True)
    assert len(payload) > 1024**2
    response = production_client.request(method, path, content=payload,
                                         headers={**interactive_headers(), "Content-Type": "application/json"})
    assert response.status_code == 200 and response.json() == 30


def test_email_preview_at_maximum_size(production_client, education_license):
    from email.message import EmailMessage
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers
    from tests.test_contracts.test_material_email import body

    mail = EmailMessage()
    mail["From"] = "auto-confirm@amazon.com"
    mail["Subject"] = "Ordered: synthetic hardware"
    mail.set_content(body())
    mail.add_alternative("<p>Order details</p>", subtype="html")
    # A MIME epilogue is part of the raw mail but outside the one plain-text part.
    raw = mail.as_string().ljust(300000, "x")
    assert len(raw.encode()) == 300000
    response = production_client.post("/api/consumables/purchases/email/preview", headers=interactive_headers(),
                                      json={"email_text": raw})
    assert response.status_code == 200, response.text[:300]
    assert response.json()["candidates"][0]["ordered_quantity"] == 2


def test_log_event_stream_delivers_a_frame(production_client, monkeypatch, review_db):
    from unittest.mock import mock_open
    from sqlalchemy import text
    from modules.system import routes_admin
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers

    review_db.execute(text("UPDATE users SET group_id=NULL WHERE id=3"))
    review_db.commit()
    monkeypatch.setitem(routes_admin._LOG_FILES, "backend", __file__)
    monkeypatch.setattr(routes_admin, "open", mock_open(read_data="sample event\n"), raising=False)
    headers = [(k.lower().encode(), v.encode()) for k, v in interactive_headers().items()]
    scope = {"type": "http", "method": "GET", "http_version": "1.1", "scheme": "http",
             "path": "/api/admin/logs/stream", "query_string": b"", "root_path": "",
             "headers": [(b"host", b"testserver"), *headers], "client": ("198.51.100.1", 5000),
             "server": ("testserver", 80), "asgi": {"version": "3.0", "spec_version": "2.3"}}

    async def run():
        disconnected = asyncio.Event()

        async def receive():
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                assert message["status"] == 200
                assert dict(message["headers"])[b"content-type"].startswith(b"text/event-stream")
            elif message.get("body"):
                assert b'data: "sample event' in message["body"]
                disconnected.set()

        await asyncio.wait_for(production_client.app(scope, receive, send), timeout=5)
        assert disconnected.is_set()

    asyncio.run(run())


def test_upload_routes_keep_their_refusals(production_client, education_license):
    # Forward even malformed headers to the upload admission layer. Its response
    # and read count must match the same request without a length header.
    from core.multipart_bounds import UPLOAD_LIMITS

    paths = [prefix + path.replace("{model_id}", "1") for prefix in ("/api", "/api/v1")
             for (_, path), (_, _, authenticate) in UPLOAD_LIMITS.items() if authenticate]
    paths.extend(("/api/education/submissions", "/api/v1/education/submissions"))
    for path in paths:
        normal = observe(production_client.app, "POST", path, 20 * 1024**2, declared=False)
        invalid = observe(production_client.app, "POST", path, 20 * 1024**2, declared=False,
                          headers=[(b"content-length", b"invalid")])
        assert normal[:2] == invalid[:2] == (401, 0), path
        assert [m.get("body") for m in normal[2]] == [m.get("body") for m in invalid[2]], path
