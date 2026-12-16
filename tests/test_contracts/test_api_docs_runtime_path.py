"""Offline API viewer, including the advertised /api/docs entry point."""
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401
from tests.test_contracts.test_slicer_receiver import production_client  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
ALIASES = ("/api/docs", "/api/redoc", "/api/v1/redoc")
EXTERNAL = re.compile(r"(?:https?:)?//", re.I)


@pytest.mark.parametrize("root", ["", "/farm"])
def test_advertised_api_docs_path_serves_swagger_ui(production_client, tmp_path, root):
    # The web build test checks the actual vendor files. Exercise the real
    # mount and initializer even on a backend-only checkout.
    dist = tmp_path / "frontend" / "dist"
    assets = dist / "assets" / "api-docs"
    assets.mkdir()
    for name in ("swagger-ui-bundle.js", "swagger-ui.css"):
        (assets / name).touch()
    (assets / "init.js").write_bytes((ROOT / "frontend" / "api-docs-init.js").read_bytes())
    (dist / "favicon.svg").touch()
    client = TestClient(production_client.app, root_path=root)
    for path in ALIASES:
        first = client.get(root + path, follow_redirects=False)
        assert first.status_code in (307, 308)
        assert first.headers["location"] == root + "/api/v1/docs"

    assert client.head(root + "/api/v1/docs").status_code == 200
    assert client.head(root + "/api/v1/redoc", follow_redirects=False).status_code == 307
    page = client.get(root + "/api/docs")
    assert page.status_code == 200
    assert not EXTERNAL.search(page.text)
    assert 'id="swagger-ui"' in page.text
    assert f'data-spec-url="{root}/openapi.json"' in page.text
    assert re.findall(r'<script src="([^"]+)"></script>', page.text) == [
        root + "/assets/api-docs/swagger-ui-bundle.js", root + "/assets/api-docs/init.js",
    ]
    assert page.text.count("<script") == 2
    assert f'href="{root}/assets/api-docs/swagger-ui.css"' in page.text
    assert f'href="{root}/favicon.svg"' in page.text
    for url in re.findall(r'(?:src|href)="([^"]+)"', page.text):
        assert client.get(url).status_code == 200
    init = client.get(root + "/assets/api-docs/init.js").text
    assert not EXTERNAL.search(init)
    assert "validatorUrl: null" in init and "persistAuthorization: false" in init
    spec = client.get(root + "/openapi.json")
    assert spec.status_code == 200
    schema = spec.json()
    assert schema["info"]["title"]
    assert "get" in schema["paths"]["/api/v1/health"]
    assert "/api/v1/docs" not in schema["paths"]
    if root:
        assert schema["servers"][0]["url"] == root


def test_perimeter_key_gates_docs_and_schema(production_client, monkeypatch):
    from core.config import settings

    monkeypatch.setattr(settings, "api_key", "docs-perimeter-key-only")
    for path in (*ALIASES, "/api/v1/docs", "/openapi.json"):
        assert production_client.get(path, follow_redirects=False).status_code == 401
        assert production_client.get(path, headers={"X-API-Key": settings.api_key}).status_code == 200


def test_missing_web_build_links_to_schema(production_client):
    client = TestClient(production_client.app, root_path="/farm")
    page = client.get("/farm/api/v1/docs")
    assert page.status_code == 200
    assert "web build" in page.text and 'href="/farm/openapi.json"' in page.text
    assert "<script" not in page.text and not EXTERNAL.search(page.text)


@pytest.mark.skipif(os.getenv("ODIN_BROWSER_RENDER") != "1", reason="Requires Chromium and a web build")
def test_offline_swagger_try_it_out(tmp_path):
    """Run after npm run build with ODIN_BROWSER_RENDER=1."""
    from playwright.sync_api import expect, sync_playwright
    from tests.test_contracts.test_cert_F_00_live import LiveOdin

    assert (ROOT / "frontend/dist/assets/api-docs/init.js").is_file()
    with LiveOdin(tmp_path, env={"SPOOLMAN_URL": ""}, license_tier=None) as odin, sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(service_workers="block")
        errors = []

        def local_only(route):
            if route.request.url.startswith(odin.url + "/"):
                return route.continue_()
            errors.append(route.request.url)
            route.abort()

        page.route("**/*", local_only)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.goto(odin.url + "/api/v1/docs")
        # Swagger virtualizes long lists, so filter before locating an offscreen operation.
        expect(page.locator(".opblock").first).to_be_visible(timeout=60000)
        # /health itself is hidden from OpenAPI. This is the documented handler.
        path = "/api/v1/health"
        page.get_by_placeholder("Filter by tag or path").fill(path)
        operation = page.locator(f'.opblock-get:has([data-path="{path}"])')
        expect(operation).to_be_visible(timeout=60000)
        operation.locator(".opblock-summary-control").click()
        operation.get_by_role("button", name="Try it out").click()
        with page.expect_response(odin.url + path) as response:
            operation.get_by_role("button", name="Execute").click()
        assert response.value.request.method == "GET" and response.value.status == 200
        expect(operation.locator(".live-responses-table tbody .response-col_status")).to_have_text("200")
        assert not errors
        browser.close()
