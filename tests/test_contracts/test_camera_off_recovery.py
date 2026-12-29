"""Camera recovery through the real routes with an owned Moonraker transport."""
import json

import pytest
from sqlalchemy import text

from modules.printers.camera_urls import DifferentCameraHost
from modules.printers.services import camera_pickup_refusal
from tests.test_contracts.test_cert_A_destination_policy import resolver
from tests.test_contracts.test_cert_A_harness import cert_app, cert_client, fernet_env, review_db
from tests.test_contracts.test_moonraker_webcam_resolution import route, transport


@pytest.mark.parametrize("protocol, enabled, explicit, error, reason", [
    ("moonraker", False, True, None, "camera_off"),
    ("elegoo", True, True, None, "already_set"),
    ("moonraker", True, False, DifferentCameraHost(), "different_host"),
    ("bambu", True, False, None, "not_supported"),
    ("unknown", True, False, None, "not_supported"),
    ("prusalink", True, False, ValueError(), "invalid"),
    ("moonraker", True, False, None, None),
])
def test_pickup_refusal(protocol, enabled, explicit, error, reason):
    assert camera_pickup_refusal(protocol, enabled, explicit, error) == reason


@pytest.fixture
def toggle_client(cert_app):
    from modules.printers import camera_routes
    cert_app.app.include_router(camera_routes.router)
    return cert_app


def test_toggle_sets_requested_state_or_flips_without_body(toggle_client, review_db):
    path = "/cameras/302/toggle"
    headers = toggle_client.roles["operator"]
    for desired, expected in [(True, True), (True, True), (False, False), (None, True), (None, False)]:
        payload = {} if desired is None else {"json": {"enabled": desired}}
        response = toggle_client.patch(path, headers=headers, **payload)
        assert response.status_code == 200
        assert response.json() == {"id": 302, "camera_enabled": expected}
        assert review_db.execute(text("SELECT camera_enabled FROM printers WHERE id=302")).scalar_one() == expected


@pytest.mark.parametrize("value", ["true", 1, None])
def test_toggle_rejects_non_boolean(toggle_client, value):
    response = toggle_client.patch("/cameras/302/toggle", headers=toggle_client.roles["operator"], json={"enabled": value})
    assert response.status_code == 422


@pytest.mark.parametrize("role, org, status", [("viewer", 1, 403), ("operator", 2, 404)])
def test_set_camera_checks_write_access(toggle_client, review_db, role, org, status):
    review_db.execute(text("UPDATE printers SET org_id=:org, shared=1, camera_enabled=0 WHERE id=302"), {"org": org})
    review_db.commit()
    response = toggle_client.patch("/cameras/302/toggle", headers=toggle_client.roles[role], json={"enabled": True})
    assert response.status_code == status
    assert not review_db.execute(text("SELECT camera_enabled FROM printers WHERE id=302")).scalar_one()


@pytest.mark.parametrize("listed", ["http://klipper.test:bad/live", "http://klipper.test/caméra"])
def test_invalid_stream_reports_pickup_refusal(route, review_db, transport, resolver, listed):
    client, syncs = route
    resolver["klipper.test"] = ["192.0.2.21"]
    transport.update(peer="192.0.2.21", webcams=[{"stream_url": listed}])
    state = text("SELECT camera_url, camera_enabled FROM printers WHERE id=302")
    before = review_db.execute(state).one()
    response = client.post("/printers/302/camera/rediscover", headers=client.roles["operator"])
    assert response.status_code == 200
    assert response.json() == {"found": False, "camera_url": None, "camera_enabled": False,
                               "reason": "blocked_by_policy", "pickup_reason": "invalid"}
    assert review_db.execute(state).one() == before
    assert not syncs and not transport["connections"]


def test_refused_stream_reports_only_its_host(route, review_db, transport, resolver):
    client, syncs = route
    resolver.update({"klipper.test": ["192.0.2.21"], "camera.test": ["192.0.2.22"]})
    transport.update(peer="192.0.2.21", webcams=[{"stream_url": "http://camera.test:8080/private?token=fixture"}])
    response = client.post("/printers/302/camera/rediscover", headers=client.roles["operator"])
    assert response.status_code == 200
    assert response.json() == {"found": False, "camera_url": None, "camera_enabled": False,
                               "reason": "not_same_host", "pickup_reason": "different_host", "host": "camera.test"}
    audit = review_db.execute(text("SELECT details FROM audit_logs WHERE action='printer.camera_rediscovered'")).scalar_one()
    assert json.loads(audit) == {"_writer": "system", "reason": "not_same_host"}
    assert not syncs and not transport["connections"]


def test_empty_webcam_list_keeps_an_enabled_camera(route, review_db, transport):
    client, syncs = route
    review_db.execute(text("UPDATE printers SET camera_enabled=TRUE WHERE id=302"))
    review_db.commit()
    state = text("SELECT camera_url, camera_enabled FROM printers WHERE id=302")
    before = review_db.execute(state).one()
    transport.update(webcams=[])
    response = client.post("/printers/302/camera/rediscover", headers=client.roles["operator"])
    assert response.status_code == 200
    assert response.json() == {"found": False, "camera_url": None, "camera_enabled": True, "reason": "no_webcam_listed"}
    assert review_db.execute(state).one() == before
    assert not syncs


def test_rediscovery_respects_a_camera_turned_off_during_search(route, review_db, monkeypatch):
    from modules.printers.adapters.moonraker import MoonrakerPrinter
    from modules.printers.moonraker_webcam import WebcamResult

    client, syncs = route
    review_db.execute(text("UPDATE printers SET camera_enabled=TRUE WHERE id=302"))
    review_db.commit()
    original = review_db.execute(text("SELECT camera_url FROM printers WHERE id=302")).scalar_one()

    def discover(_printer):
        review_db.execute(text("UPDATE printers SET camera_enabled=FALSE WHERE id=302"))
        review_db.commit()
        return WebcamResult(stream="http://192.0.2.21/live")

    monkeypatch.setattr(MoonrakerPrinter, "discover_webcam", discover)
    response = client.post("/printers/302/camera/rediscover", headers=client.roles["operator"])
    assert response.status_code == 409
    assert review_db.execute(text("SELECT camera_url, camera_enabled FROM printers WHERE id=302")).one() == (original, False)
    assert not syncs


@pytest.mark.parametrize("org_id, allowed", [(1, True), (2, False)])
def test_edit_form_receives_org_write_access(cert_app, review_db, org_id, allowed):
    review_db.execute(text("UPDATE printers SET org_id=:org, shared=1 WHERE id=302"), {"org": org_id})
    review_db.commit()
    headers = cert_app.roles["operator"]
    detail = cert_app.get("/printers/302", headers=headers)
    listing = cert_app.get("/printers", headers=headers)
    assert detail.status_code == listing.status_code == 200
    assert detail.json()["org_write_allowed"] is allowed
    assert next(p for p in listing.json() if p["id"] == 302)["org_write_allowed"] is allowed
