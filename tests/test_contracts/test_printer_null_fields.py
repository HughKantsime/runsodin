"""Printer create, PATCH and read contracts on the bootstrapped SQLite schema."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from core import crypto
from core.db import get_db
from core.dependencies import get_current_user
from modules.printers.models import Printer
from modules.printers.routes_crud import router
from modules.printers.schemas import PrinterCreate
from tests.test_contracts.test_cert_A_harness import fernet_env
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_license_user_limits import signed_license


@pytest.fixture
def printer_client(review_db, monkeypatch):
    review_db.add(Printer(
        id=42, org_id=2, name="Workshop", model="Test model", nickname="North",
        tags=["blue"], shared=True, timelapse_enabled=True, api_type="manual",
        api_host="printer.invalid", api_key="test-only", camera_url="http://camera.invalid/",
        bed_x_mm=200, bed_y_mm=180,
    ))
    review_db.commit()
    monkeypatch.setattr("modules.printers.route_utils.sync_go2rtc_config", lambda db: None)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"id": 5, "role": "admin", "group_id": 2}

    def session():
        with Session(review_db.get_bind()) as db:
            yield db

    app.dependency_overrides[get_db] = session
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("field", ["tags", "timelapse_enabled", "shared", "name", "slot_count", "is_active"])
def test_required_field_rejects_null_without_saving(printer_client, review_db, field):
    row = text("SELECT * FROM printers WHERE id=42")
    before = review_db.execute(row).one()
    response = printer_client.patch("/api/printers/42", json={field: None, "nickname": "Changed"})
    assert response.status_code == 422
    error, = response.json()["detail"]
    assert error["loc"] == ["body", field]
    assert f"{field.replace('_', ' ')} cannot be null" in error["msg"]
    with Session(review_db.get_bind()) as fresh:
        assert fresh.execute(row).one() == before
    listing = printer_client.get("/api/printers")
    assert listing.status_code == 200
    assert [p["id"] for p in listing.json()] == [42]


@pytest.mark.parametrize("field", ["model", "nickname", "api_type", "api_host", "api_key", "camera_url", "bed_x_mm", "bed_y_mm"])
def test_nullable_field_can_be_cleared(printer_client, review_db, field):
    assert getattr(review_db.get(Printer, 42), field) is not None
    response = printer_client.patch("/api/printers/42", json={field: None})
    assert response.status_code == 200
    body = response.json()
    if field == "api_key":
        assert "api_key" not in body and body["has_api_key"] is False
    else:
        assert body[field] is None
    assert body["tags"] == ["blue"] and body["timelapse_enabled"] is True and body["shared"] is True
    with Session(review_db.get_bind()) as fresh:
        assert getattr(fresh.get(Printer, 42), field) is None


@pytest.mark.parametrize("stored_tags", [None, "null"], ids=["sql-null", "json-null"])
def test_existing_nulls_read_as_defaults_and_allow_other_edits(printer_client, review_db, stored_tags):
    review_db.execute(text("UPDATE printers SET tags=:tags, timelapse_enabled=NULL, shared=NULL WHERE id=42"),
                      {"tags": stored_tags})
    review_db.commit()
    listing = printer_client.get("/api/printers")
    detail = printer_client.get("/api/printers/42")
    tags = printer_client.get("/api/printers/tags")
    assert listing.status_code == detail.status_code == tags.status_code == 200
    assert tags.json() == []
    edited = printer_client.patch("/api/printers/42", json={"nickname": "South"})
    assert edited.status_code == 200 and edited.json()["nickname"] == "South"
    for printer in [*listing.json(), detail.json(), edited.json()]:
        assert printer["id"] == 42 and printer["tags"] == []
        assert printer["timelapse_enabled"] is False and printer["shared"] is False
    assert len(listing.json()) == 1
    with Session(review_db.get_bind()) as fresh:
        assert fresh.execute(text("SELECT tags,timelapse_enabled,shared FROM printers WHERE id=42")).one() == (
            stored_tags, None, None)


@pytest.mark.parametrize("nickname,expected", [("Bay 5", "Bay 5"), ("", None), (" \t ", None), (None, None)])
def test_create_returns_and_stores_display_name(printer_client, review_db, signed_license, nickname, expected):
    signed_license(max_printers=10)
    response = printer_client.post("/api/printers", json={"name": "Bay-5", "nickname": nickname})
    assert response.status_code == 201
    body = response.json()
    with Session(review_db.get_bind()) as fresh:
        stored = fresh.get(Printer, body["id"])
        assert (body["nickname"], stored.nickname) == (expected, expected)


def test_create_keeps_add_printer_form_fields(printer_client, review_db, signed_license, fernet_env):
    signed_license(max_printers=10)
    fields = {
        "name": "Workshop-2", "nickname": "Workshop 2", "model": "MK4", "slot_count": 1,
        "tags": ["Workshop", "PLA"], "timelapse_enabled": True, "shared": True,
        "bed_x_mm": 250, "bed_y_mm": 210, "wait_for_plate_clear": True, "bed_clear_minutes": 12,
        "api_type": "prusalink", "api_host": "192.0.2.40", "camera_url": "rtsp://192.0.2.41/live",
    }
    payload = {**fields, "api_key": "test-only"}
    assert PrinterCreate.model_validate(payload).model_fields_set == set(payload)
    response = printer_client.post("/api/printers", json=payload)
    assert response.status_code == 201
    body = response.json()
    assert "api_key" not in body and body["has_api_key"] is True
    with Session(review_db.get_bind()) as fresh:
        stored = fresh.get(Printer, body["id"])
        assert stored.org_id == 2
        assert crypto.is_encrypted(stored.api_key) and crypto.decrypt(stored.api_key) == payload["api_key"]
        assert {key: getattr(stored, key) for key in fields} == fields
    assert {key: body[key] for key in fields} == fields


@pytest.mark.parametrize("value,expected", [(" Moonraker ", "moonraker"), ("  ", None)])
def test_create_normalizes_printer_type(printer_client, review_db, signed_license, value, expected):
    signed_license(max_printers=10)
    response = printer_client.post("/api/printers", json={"name": "New printer", "api_type": value})
    assert response.status_code == 201
    assert review_db.get(Printer, response.json()["id"]).api_type == expected


def test_unknown_printer_type_rejected_on_create_and_change(printer_client, review_db, signed_license):
    signed_license(max_printers=10)
    created = printer_client.post("/api/printers", json={"name": "New printer", "api_type": "unlisted"})
    edited = printer_client.patch("/api/printers/42", json={"api_type": "unlisted"})
    for response in (created, edited):
        assert response.status_code == 422
        assert "unlisted" in response.json()["detail"]
    assert review_db.query(Printer).filter_by(name="New printer").count() == 0
    assert review_db.get(Printer, 42).api_type == "manual"


@pytest.mark.parametrize("stored", ["Moonraker", "old-connection"])
def test_unrelated_printer_edit_preserves_stored_type(printer_client, review_db, stored):
    review_db.get(Printer, 42).api_type = stored
    review_db.commit()
    edited = printer_client.patch("/api/printers/42", json={"nickname": "South"})
    assert edited.status_code == 200
    assert edited.json()["nickname"] == "South"
    assert review_db.get(Printer, 42).api_type == stored


def test_update_normalizes_provided_type(printer_client, review_db):
    for provided, expected in [("manual", "manual"), (" Moonraker ", "moonraker"), ("  ", None)]:
        response = printer_client.patch("/api/printers/42", json={"api_type": provided})
        assert response.status_code == 200
        review_db.expire_all()
        assert review_db.get(Printer, 42).api_type == expected
