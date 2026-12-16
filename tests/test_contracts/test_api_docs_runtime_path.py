"""Offline API viewer, including the advertised /api/docs entry point."""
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
