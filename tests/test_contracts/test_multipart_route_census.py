"""Every declared upload on each API mount must pass admission before parsing."""
import asyncio
import tempfile

import httpx

import pytest
from fastapi import APIRouter, File, UploadFile, params
from fastapi.routing import APIRoute
from starlette import formparsers

from core.multipart_bounds import BoundedMultiPartParser, BoundedUploadRoute, UPLOAD_LIMITS
from core.print_upload_limits import MULTIPART_FRAMING_BYTES
from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers, token_client
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_slicer_receiver import production_client

RAW_UPLOADS = ("/api/education/submissions", "/slicer/api/files/local")


def test_every_declared_upload_is_bounded_on_both_mounts(production_client):
    paths = []
    for route in production_client.app.routes:
        if not isinstance(route, APIRoute):
            continue
        if not any(isinstance(field.field_info, params.Form) for field in route._flat_dependant.body_params):
            continue
        # The OAuth password exchange authenticates credentials carried in the form.
        if route.path in ("/api/auth/login", "/api/v1/auth/login"):
            assert not route.dependant.body_params
            assert route.body_field.field_info.media_type == "application/x-www-form-urlencoded"
            continue
        assert isinstance(route, BoundedUploadRoute), route.path
        paths.append(route.path)
    assert sorted(paths) == sorted(prefix + path for prefix in ("/api", "/api/v1") for path in UPLOAD_LIMITS)


def test_missing_policy_refuses_registration():
    router = APIRouter(route_class=BoundedUploadRoute)
    with pytest.raises(ValueError, match="/unregistered"):
        @router.post("/unregistered")
        async def example(file: UploadFile = File(...)):
            pass


def guarded_client(client, monkeypatch, *, unread=False):
    """Trap entry to a declared handler and, for prechecks, receipt of any body."""
    from fastapi.testclient import TestClient

    async def forbidden(*args, **kwargs):
        pytest.fail("Reached upload handler before admission")

    for route in client.app.routes:
        if isinstance(route, BoundedUploadRoute) and route.dependant.body_params:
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
    paths = ["/api" + path.replace("{model_id}", "1") for path in UPLOAD_LIMITS]
    for path in [*paths, *RAW_UPLOADS]:
        response = client.post(path, headers=headers, files={"file": ("sample", b"x")})
        assert response.status_code == 401, path


def test_declared_limit_checked_before_receive(production_client, monkeypatch):
    client = guarded_client(production_client, monkeypatch, unread=True)
    for template, (limit, _) in UPLOAD_LIMITS.items():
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
            for template, (_, disk) in UPLOAD_LIMITS.items():
                monkeypatch.setitem(UPLOAD_LIMITS, template, (128, disk))
                response = await client.post("/api" + template.replace("{model_id}", "1"),
                                             headers=headers, content=chunks())
                assert response.status_code == 413, (template, response.text)
                assert len(spools) == 1 and spools.pop().closed
    asyncio.run(run())


@pytest.mark.parametrize("kind", ["line", "part", "request"])
def test_header_budget_rejects_before_handler(production_client, monkeypatch, spools, kind):
    client = guarded_client(production_client, monkeypatch)
    # File first also exercises cleanup when a later part crosses the bound.
    fields = [("file", ("sample", b"x"))]
    if kind == "line":
        fields.append(("field", (None, "x", None, {"X-Note": "a" * (9 * 1024)})))
    elif kind == "part":
        headers = {f"X-Note-{i}": "a" * 3072 for i in range(3)}
        fields.append(("field", (None, "x", None, headers)))
    else:
        fields.extend(("field", (None, "x", None, {"X-Note": "a" * 3500})) for _ in range(20))
    for template in UPLOAD_LIMITS:
        response = client.post("/api" + template.replace("{model_id}", "1"), headers=interactive_headers(),
                               files=fields)
        assert response.status_code == 400, template
        assert response.json()["detail"] == "The upload could not be read.", template
        assert len(spools) == 1 and spools.pop().closed


def test_upload_routes_preserve_read_only_token_refusal(production_client, token_client, monkeypatch):
    client = guarded_client(production_client, monkeypatch)
    headers = token_client[1](["read"])
    for prefix in ("/api", "/api/v1"):
        for path in UPLOAD_LIMITS:
            response = client.post(prefix + path.replace("{model_id}", "1"), headers=headers,
                                   files={"file": ("sample", b"x")})
            assert response.status_code == 403, path
