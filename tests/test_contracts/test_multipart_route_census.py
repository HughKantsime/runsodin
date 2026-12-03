"""Every declared upload on each API mount must pass admission before parsing."""
import ast
import asyncio
import tempfile
from pathlib import Path
from urllib.parse import urlencode

import httpx

import pytest
from fastapi import APIRouter, FastAPI, File, Form, UploadFile, params
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette import formparsers
from starlette.datastructures import Headers
from starlette.routing import Mount, Router

from core.multipart_bounds import BoundedMultiPartParser, BoundedUploadRoute, MultipartHeadersTooLarge, UPLOAD_LIMITS
from core.print_upload_limits import MULTIPART_FRAMING_BYTES
from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers, token_client
from tests.test_contracts.test_education_review_workflow import review_db

RAW_UPLOADS = {
    # Education checks the principal before its durable parser reserves or stages bytes.
    "modules/organizations/routes_education_submissions.py": (
        "_DurableMultipartParser", ("/api/education/submissions", "/api/v1/education/submissions"),
    ),
}


@pytest.fixture
def production_client(review_db, tmp_path, monkeypatch):
    from sqlalchemy.orm import Session
    from core.app import create_app
    from core.config import settings
    from core.rate_limit import limiter

    monkeypatch.setattr("core.db.SessionLocal", lambda: Session(review_db.get_bind()))
    monkeypatch.setattr(settings, "trusted_hosts", "*")
    monkeypatch.setattr(settings, "api_key", None)
    monkeypatch.setenv("PRINT_FILE_STORAGE_ROOT", str(tmp_path / "library"))
    monkeypatch.setenv("MODEL_REVISION_STORAGE_ROOT", str(tmp_path / "revisions"))
    limiter._storage.reset()
    return TestClient(create_app())


def form_routes(routes, prefix=""):
    for route in routes:
        if isinstance(route, Mount):
            yield from form_routes(route.routes, prefix + route.path)
        elif isinstance(route, APIRoute) and any(
            isinstance(field.field_info, params.Form) for field in route._flat_dependant.body_params
        ):
            yield prefix + route.path, route


def check_declared_routes(routes):
    found = []
    for path, route in form_routes(routes):
        assert isinstance(route, BoundedUploadRoute), path
        found.extend((method, path) for method in route.methods)
    assert sorted(found) == sorted(
        (method, prefix + path) for prefix in ("/api", "/api/v1") for method, path in UPLOAD_LIMITS
    )


def test_every_declared_upload_is_bounded_on_both_mounts(production_client):
    check_declared_routes(production_client.app.routes)
    assert {key for key, (_, _, auth) in UPLOAD_LIMITS.items() if not auth} == {("POST", "/auth/login")}


def test_census_finds_unbounded_route_inside_nested_mounts():
    router = APIRouter()

    @router.post("/example")
    async def example(file: UploadFile = File(...)):
        pass

    root = Router(routes=[Mount("/nested", routes=[Mount("/child", app=router)])])
    with pytest.raises(AssertionError, match="/nested/child/example"):
        check_declared_routes(root.routes)


def parser_sites(sources):
    """Find raw form/parser references and calls to parser subclasses across modules."""
    raw_parsers = {"MultiPartParser", "FormParser"}
    subclasses, calls, sites = [], [], set()
    for path, source in sources:
        tree = ast.parse(source, filename=path)
        aliases = {alias.asname: alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                   for alias in node.names if alias.asname}

        def name(node):
            if isinstance(node, ast.alias):
                return node.name.rsplit(".", 1)[-1]
            if isinstance(node, ast.Attribute):
                return node.attr
            if isinstance(node, ast.Name):
                return aliases.get(node.id, node.id)

        for node in ast.walk(tree):
            symbol = name(node)
            if symbol in raw_parsers:
                sites.add((path, symbol))
            elif isinstance(node, ast.Attribute) and node.attr == "form":
                sites.add((path, ".form"))
            elif isinstance(node, ast.ClassDef):
                subclasses.extend((path, node.name, name(base)) for base in node.bases)
            elif isinstance(node, ast.Call):
                symbol = name(node.func)
                if (symbol == "getattr" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
                        and node.args[1].value == "form"):
                    sites.add((path, ".form"))
                elif symbol:
                    calls.append((path, symbol))

    parsers = raw_parsers.copy()
    while descendants := {cls for _, cls, base in subclasses if base in parsers} - parsers:
        parsers.update(descendants)
    sites.update((path, f"{cls}({base})") for path, cls, base in subclasses if base in parsers)
    sites.update((path, symbol) for path, symbol in calls if symbol in parsers)
    return sites


def test_backend_form_reads_use_bounded_parser():
    backend = Path(__file__).resolve().parents[2] / "backend"
    sources = ((str(path.relative_to(backend)), path.read_text()) for path in backend.rglob("*.py")
               if not path.relative_to(backend).as_posix().startswith("core/schema/preserved"))
    actual = {(path, symbol) for path, symbol in parser_sites(sources) if path != "core/multipart_bounds.py"}
    assert actual == {(path, site) for path, (parser, _) in RAW_UPLOADS.items()
                      for site in (parser, f"{parser}(BoundedMultiPartParser)")}


def test_source_census_detects_raw_reads_and_indirect_parser_calls():
    sources = [
        ("parser.py", "from starlette.formparsers import MultiPartParser as Base\nclass Custom(Base): pass"),
        ("handler.py", "from parser import Custom as Parent\nclass Child(Parent): pass\n"
                       "def upload(request):\n    request.form()\n    Child()"),
        ("other.py", "from handler import Child as Reader\nReader()"),
    ]
    assert parser_sites(sources) == {
        ("parser.py", "MultiPartParser"), ("parser.py", "Custom(MultiPartParser)"),
        ("handler.py", "Child(Custom)"),
        ("handler.py", "Child"), ("handler.py", ".form"), ("other.py", "Child"),
    }


@pytest.mark.parametrize("source,expected", [
    ("Parser = MultiPartParser", "MultiPartParser"),
    ('reader = getattr(request, "form")', ".form"),
    ("from starlette.formparsers import FormParser as Reader", "FormParser"),
])
def test_source_census_detects_parser_references(source, expected):
    assert parser_sites([("example.py", source)]) == {("example.py", expected)}


@pytest.mark.parametrize("path,methods", [
    ("/unregistered", ["POST"]), ("/prints", ["PUT"]), ("/prints", ["POST", "PUT"]),
])
def test_missing_policy_refuses_registration(path, methods):
    router = APIRouter(route_class=BoundedUploadRoute)
    with pytest.raises(ValueError, match=path):
        @router.api_route(path, methods=methods)
        async def example(file: UploadFile = File(...)):
            pass


def test_anonymous_route_uses_whole_body_limit(monkeypatch):
    path = "/anonymous-example"
    router = APIRouter(route_class=BoundedUploadRoute)

    async def example(value: str = Form("")):
        return value

    limit = 64 * 1024
    monkeypatch.setitem(UPLOAD_LIMITS, ("POST", path), (limit, False, False))
    router.post(path)(example)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    headers = {"Content-Type": "application/octet-stream"}
    assert client.post(path, content=bytes(limit), headers=headers).status_code == 200
    for length in (str(limit + 1), "1"):
        response = client.post(path, content=bytes(limit + 1), headers={**headers, "Content-Length": length})
        assert response.status_code == 413

    monkeypatch.setitem(UPLOAD_LIMITS, ("POST", path), (limit + 1, False, False))
    with pytest.raises(ValueError, match=path):
        router.post(path)(example)


def guarded_client(client, monkeypatch, *, unread=False):
    """Trap entry to a declared handler and, for prechecks, receipt of any body."""
    async def forbidden(*args, **kwargs):
        pytest.fail("Reached upload handler before admission")

    for _, route in form_routes(client.app.routes):
        monkeypatch.setattr(route.dependant, "call", forbidden)

    async def app(scope, receive, send):
        if unread:
            async def receive():
                pytest.fail("Read request body before admission")
        await client.app(scope, receive, send)

    return TestClient(app)


@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "odin_nonexistent"}])
def test_no_credentials_never_read_or_open_spool(production_client, education_license, monkeypatch,
                                                configured, headers):
    from core.config import settings
    monkeypatch.setattr(settings, "api_key", "fixture-perimeter" if configured else None)
    def forbidden(*args, **kwargs):
        pytest.fail("Started a multipart parser or opened an upload spool")
    monkeypatch.setattr(BoundedMultiPartParser, "parse", forbidden)
    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", forbidden)
    client = guarded_client(production_client, monkeypatch, unread=True)
    paths = ["/api" + path.replace("{model_id}", "1")
             for (_, path), (_, _, authenticate) in UPLOAD_LIMITS.items() if authenticate]
    for path in paths + [path for _, mounts in RAW_UPLOADS.values() for path in mounts]:
        response = client.post(path, headers=headers, files={"file": ("sample", b"x")})
        assert response.status_code == 401, path


def test_declared_limit_checked_before_receive(production_client, monkeypatch):
    client = guarded_client(production_client, monkeypatch, unread=True)
    for (_, template), (limit, _, _) in UPLOAD_LIMITS.items():
        path = "/api/v1" + template.replace("{model_id}", "1")
        for length, expected in [("invalid", 400), (str(limit + MULTIPART_FRAMING_BYTES + 1), 413)]:
            response = client.post(path, headers={**interactive_headers(), "Content-Length": length},
                                   files={"file": ("sample", b"x")})
            assert response.status_code == expected, (path, response.text)


@pytest.fixture
def spools(monkeypatch):
    opened = []
    def spool(**kwargs):
        file = tempfile.SpooledTemporaryFile(**kwargs)
        opened.append(file)
        return file
    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", spool)
    return opened


@pytest.mark.parametrize("length", [None, "1"])
def test_streamed_budget_closes_partial_spool(production_client, monkeypatch, spools, length):
    from core import multipart_bounds
    app = guarded_client(production_client, monkeypatch).app
    monkeypatch.setattr(multipart_bounds, "MULTIPART_FRAMING_BYTES", 128)
    async def chunks():
        yield b'--bound\r\nContent-Disposition: form-data; name="file"; filename="sample"\r\n\r\nx'
        yield bytes(256)
        pytest.fail("Read past the first over-budget message")

    async def run():
        headers = {**interactive_headers(), "content-type": "multipart/form-data; boundary=bound"}
        if length is not None:
            headers["content-length"] = length
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            for (method, template), (_, disk, authenticate) in UPLOAD_LIMITS.items():
                if not authenticate:  # Login has a whole-body budget and no upload spool.
                    continue
                monkeypatch.setitem(UPLOAD_LIMITS, (method, template), (128, disk, authenticate))
                response = await client.post("/api" + template.replace("{model_id}", "1"),
                                             headers=headers, content=chunks())
                assert response.status_code == 413, (template, response.text)
                assert len(spools) == 1 and spools.pop().closed
    asyncio.run(run())


@pytest.mark.parametrize("kind", ["line", "count", "part", "request"])
def test_header_budget_rejects_before_handler(production_client, monkeypatch, spools, kind):
    client = guarded_client(production_client, monkeypatch)
    # File first also exercises cleanup when a later part crosses the bound.
    fields = [("file", ("sample", b"x"))]
    if kind == "line":
        fields.append(("field", (None, "x", None, {"X-Note": "a" * (9 * 1024)})))
    elif kind == "count":
        fields.append(("field", (None, "x", None, {f"X-{i}": "v" for i in range(8)})))
    elif kind == "part":
        headers = {f"X-Note-{i}": "a" * 3072 for i in range(3)}
        fields.append(("field", (None, "x", None, headers)))
    else:
        fields.extend(("field", (None, "x", None, {"X-Note": "a" * 3500})) for _ in range(20))
    for _, template in UPLOAD_LIMITS:
        response = client.post("/api" + template.replace("{model_id}", "1"), headers=interactive_headers(),
                               files=fields)
        if template == "/auth/login" and kind == "request":
            assert response.status_code == 413 and not spools  # The whole-body cap is smaller.
            continue
        assert response.status_code == 400, template
        assert response.json()["detail"] == "The upload could not be read.", template
        assert len(spools) == 1 and spools.pop().closed


@pytest.mark.parametrize("completed_parts", [0, 8], ids=["per-part", "per-request"])
def test_header_overrun_is_refused_before_appending(completed_parts):
    async def empty_stream():
        yield b""

    parser = BoundedMultiPartParser(Headers(), empty_stream())
    header_size = 8 * 1024
    for _ in range(completed_parts):
        parser.on_part_begin()
        parser.on_header_value(bytes(header_size), 0, header_size)
        parser.on_header_end()
    parser.on_part_begin()
    current_size = 0 if completed_parts else header_size
    parser.on_header_value(bytes(current_size), 0, current_size)
    with pytest.raises(MultipartHeadersTooLarge):
        parser.on_header_value(b"x", 0, 1)
    assert len(parser._current_partial_header_value) == parser.part_header_bytes == current_size
    assert parser.total_header_bytes == completed_parts * header_size + current_size


def test_upload_routes_preserve_read_only_token_refusal(production_client, token_client, monkeypatch):
    client = guarded_client(production_client, monkeypatch)
    headers = token_client[1](["read"])
    for prefix in ("/api", "/api/v1"):
        for (_, path), (_, _, authenticate) in UPLOAD_LIMITS.items():
            if not authenticate:
                continue
            response = client.post(prefix + path.replace("{model_id}", "1"), headers=headers,
                                   files={"file": ("sample", b"x")})
            assert response.status_code == 403, path


@pytest.mark.parametrize("length", ["declared", "missing", "short"])
def test_login_refuses_oversized_file_before_spooling(production_client, monkeypatch, length):
    def forbidden(*args, **kwargs):
        pytest.fail("Opened a spool for an oversized login")

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", forbidden)
    app = guarded_client(production_client, monkeypatch, unread=length == "declared").app
    prefix = b'--b\r\nContent-Disposition: form-data; name="file"; filename="sample"\r\n\r\n'
    end = b'\r\n--b--\r\n'
    file_size = 10 * 1024 * 1024

    async def body():
        yield prefix
        chunk = bytes(64 * 1024)
        for _ in range(file_size // len(chunk)):
            yield chunk
        yield end

    async def run():
        headers = {"content-type": "multipart/form-data; boundary=b"}
        if length != "missing":
            headers["content-length"] = str(len(prefix) + file_size + len(end)) if length == "declared" else "1"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            for mount in ("/api", "/api/v1"):
                response = await client.post(mount + "/auth/login", content=body(), headers=headers)
                assert response.status_code == 413
                assert response.json()["detail"] == "Request body is too large."

    asyncio.run(run())


@pytest.mark.parametrize("content_type", ["application/x-www-form-urlencoded", "application/octet-stream"])
def test_login_whole_body_limit(production_client, monkeypatch, content_type):
    client = guarded_client(production_client, monkeypatch)
    for mount in ("/api", "/api/v1"):
        for size in (64 * 1024 + 1, 65 * 1024 + MULTIPART_FRAMING_BYTES):
            for length in (str(size), "1"):
                response = client.post(mount + "/auth/login", content=b"x" * size,
                                       headers={"Content-Type": content_type, "Content-Length": length})
                assert response.status_code == 413
                assert response.json()["detail"] == "Request body is too large."


@pytest.mark.parametrize("multipart", [False, True])
def test_anonymous_login_accepts_both_forms(production_client, review_db, multipart):
    from sqlalchemy import text
    from core.auth import hash_password

    credentials = {"username": "student", "password": "test-login-password"}
    review_db.execute(text("UPDATE users SET password_hash=:digest WHERE username='student'"),
                      {"digest": hash_password(credentials["password"])})
    review_db.commit()
    for mount in ("/api", "/api/v1"):
        production_client.cookies.clear()
        if multipart:
            body = {"files": {key: (None, value) for key, value in credentials.items()}}
        else:
            # Exactly 64 KiB including framing remains valid.
            data = urlencode(credentials) + "&padding="
            body = {"content": data.ljust(64 * 1024, "x"),
                    "headers": {"Content-Type": "application/x-www-form-urlencoded"}}
        response = production_client.post(mount + "/auth/login", **body)
        assert response.status_code == 200
        assert response.json()["token_type"] == "bearer"
        assert response.cookies["session"] == response.json()["access_token"]
