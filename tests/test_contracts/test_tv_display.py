"""Wall-screen authority on the real router, using only local fixtures."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import re
import secrets
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from starlette.websockets import WebSocketDisconnect

from core.auth import create_access_token
from core.app_websocket import ConnectionManager
from core.display_session import COOKIE, decode, socket_user
from tests.test_contracts.test_camera_mjpeg import upstream  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401
from tests.test_contracts.test_slicer_receiver import production_client  # noqa: F401

EXCHANGE = "/api/display/session"
TV = "/api/v1"


def signed(name="admin"):
    return {"Authorization": "Bearer " + create_access_token({"sub": name, "role": "admin"})}


@pytest.fixture
def browser(production_client, review_db, monkeypatch):
    monkeypatch.setattr("core.db.engine", review_db.get_bind())
    review_db.execute(text("UPDATE printers SET slot_count=1"))
    review_db.commit()
    production_client.base_url = "https://testserver"
    return production_client


def mint(client, scopes=("display:tv",), name="admin", **extra):
    return client.post("/api/tokens", headers=signed(name), json={"name": "Hall", "scopes": scopes, **extra})


def start(client, cameras=False, name="admin"):
    link = mint(client, ["display:tv", "display:cameras"] if cameras else ["display:tv"], name)
    assert link.status_code == 200
    row = link.json()
    opened = client.post(EXCHANGE, json={"token": row["token"]})
    assert opened.status_code == 200
    assert opened.json() == {"id": row["id"], "cameras": cameras}
    return row


@pytest.mark.parametrize("cameras", [False, True])
def test_registered_routes_deny_by_default(browser, cameras):
    start(browser, cameras)
    allowed = {("GET", "/auth/me"), ("GET", "/printers"), ("GET", "/alerts/summary"), ("POST", "/auth/ws-token")}
    camera_routes = {("GET", "stream"), ("GET", "snapshot"), ("GET", "mjpeg")}
    if cameras:
        allowed.update((verb, "/cameras/9/" + suffix) for verb, suffix in camera_routes)
    cookie = COOKIE + "=" + browser.cookies[COOKIE]
    count = 0
    for route in browser.app.routes:
        for method in getattr(route, "methods", ()):
            path = re.sub(r"\{[^}]+\}", "9", route.path)
            if any((method, path.removeprefix(prefix)) in allowed for prefix in (TV, "/api")):
                continue
            response = browser.request(method, path, headers={"Cookie": cookie}, follow_redirects=False)
            assert response.status_code == 403, (method, path, response.status_code)
            count += 1
    assert count > 600
    if not cameras:
        for verb, suffix in camera_routes:
            assert browser.request(verb, TV + "/cameras/9/" + suffix).status_code == 403


def test_no_general_authority_or_reverse_exchange(browser, review_db):
    link = start(browser)
    raw = link["token"]
    from core.log_redaction import redact_text
    assert raw not in redact_text("/tv#display=" + raw)
    session = browser.cookies[COOKIE]
    payload = decode(session)
    assert payload["exp"] - payload["iat"] == 900
    assert payload["role"] == "viewer" and payload["token_id"] == link["id"]
    assert "sub" not in payload and payload["group_id"] == 1
    assert browser.get(TV + "/auth/me").json() == {"display": True, "role": "viewer", "group_id": 1}
    assert browser.get(TV + "/tokens", headers=signed()).status_code == 403
    assert browser.get(TV + "/auth/me", headers=signed()).json()["display"] is True
    assert browser.get("/api/auth/me", headers=signed()).json()["role"] == "admin"
    assert browser.get(TV + "/auth/me", headers={"X-ODIN-Display": "0", **signed()}).status_code == 401
    assert browser.get(TV + "/printers/", follow_redirects=False).status_code == 403
    assert browser.get(TV + "/printers/9", headers={"Host": "testserver/api/v1/printers"}).status_code == 403
    for credential in (session, raw):
        for headers in ({"X-API-Key": credential}, {"Authorization": "Bearer " + credential},
                        {"Cookie": "session=" + credential}):
            assert browser.get("/api/auth/me", headers=headers).status_code == 401
    normal = mint(browser, ["read"]).json()["token"]
    assert browser.post(EXCHANGE, json={"token": normal}).status_code == 401
    again = browser.post(EXCHANGE, json={"token": raw})
    assert again.status_code == 200
    cookie = again.headers["set-cookie"].lower()
    assert all(part in cookie for part in ("httponly", "samesite=strict", "secure", "max-age=900", "path=/api/v1"))
    assert review_db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='display_session_started'")) == 1
    assert browser.put(f"/api/tokens/{link['id']}/square-setup", headers=signed(), json={"enabled": False}).status_code == 409


def test_only_interactive_operator_or_admin_and_bounded_expiry(browser, review_db):
    assert mint(browser, name="student").status_code == 403
    for days in (0, 366, True, "30"):
        assert mint(browser, expires_days=days).status_code == 422
    review_db.execute(text("UPDATE users SET role='operator' WHERE id=2"))
    review_db.commit()
    row = start(browser, name="manager")
    remaining = datetime.fromisoformat(row["expires_at"]) - datetime.now(timezone.utc)
    assert timedelta(days=89) < remaining <= timedelta(days=90)
    assert mint(browser, expires_days=365).status_code == 200
    key = mint(browser, ["admin"]).json()["token"]
    assert browser.post("/api/tokens", headers={"X-API-Key": key},
                        json={"name": "Hall", "scopes": ["display:tv"]}).status_code == 403
    path = "/api/tokens?managed_displays=true"
    listed = browser.get(path, headers=signed()).json()
    assert any(t.get("owner_username") == "manager" and t["id"] == row["id"] and "token" not in t for t in listed)
    assert browser.get(path, headers=signed("foreign")).json() == []
    assert browser.delete(f"/api/tokens/{row['id']}", headers=signed("foreign")).status_code == 403
    assert browser.delete(f"/api/tokens/{row['id']}", headers=signed()).status_code == 200
    assert set(review_db.scalars(text("SELECT action FROM audit_logs WHERE action LIKE 'display_link_%'"))) == {
        "display_link_created", "display_link_revoked"}


def test_scope_combinations_rejected_and_revoked_at_startup(browser, review_db):
    from core.api_token_policy import revoke_invalid_displays
    valid = start(browser, cameras=True)
    for scopes in [["display:cameras"], ["display:tv", "read"], ["display:tv", "read:cameras"],
                   ["display:tv", "display:cameras", "admin"], ["display:tv", "submit:slicer"]]:
        assert mint(browser, scopes).status_code == 422
        review_db.execute(text("INSERT INTO api_tokens(user_id,name,token_hash,token_prefix,scopes) "
                               "VALUES(3,'Invalid',:h,:p,:s)"),
                          {"h": secrets.token_hex(), "p": secrets.token_hex(5), "s": json.dumps(scopes)})
    review_db.commit()
    revoke_invalid_displays(review_db)
    assert list(review_db.scalars(text("SELECT id FROM api_tokens"))) == [valid["id"]]
    assert review_db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='display_link_revoked'")) == 5


@pytest.mark.parametrize("change", ["UPDATE api_tokens SET expires_at='2000-01-01'", "DELETE FROM api_tokens",
                                    "UPDATE users SET is_active=FALSE", "UPDATE users SET role='viewer'",
                                    "UPDATE users SET group_id=2"])
def test_exchange_and_live_recheck(browser, review_db, change):
    row = start(browser)
    review_db.execute(text(change))
    review_db.commit()
    assert browser.post(EXCHANGE, json={"token": row["token"]}).status_code == 401
    assert browser.get(TV + "/printers").status_code == 401


def test_limit_and_ip_allowlist(browser, monkeypatch):
    monkeypatch.setattr("core.config.settings.api_key", secrets.token_hex())
    for _ in range(10):
        assert browser.post(EXCHANGE, json={}).status_code == 401
    assert browser.post(EXCHANGE, json={}).status_code == 429
    monkeypatch.setattr("core.ip_allowlist_cache.policy", lambda _: {"enabled": True, "cidrs": ["192.0.2.0/24"]})
    assert browser.post(EXCHANGE, json={}).status_code == 403


@pytest.mark.parametrize("exchange", [EXCHANGE, TV + "/display/session"])
def test_display_with_global_api_key(browser, upstream, monkeypatch, exchange):
    link = mint(browser, ["display:tv", "display:cameras"]).json()
    monkeypatch.setattr("core.config.settings.api_key", secrets.token_hex())
    assert browser.get(TV + "/printers").status_code == 401
    assert browser.get(exchange).status_code == 401
    assert browser.post(exchange + "/", follow_redirects=False).status_code == 401
    assert browser.post(exchange, json={"token": link["token"]}).status_code == 200
    assert browser.get(TV + "/auth/me").json()["display"] is True
    assert browser.get(TV + "/printers?active_only=true").status_code == 200
    assert browser.get(TV + "/alerts/summary").status_code == 200
    assert browser.post(TV + "/auth/ws-token").status_code == 200
    for suffix in ("stream", "mjpeg", "snapshot"):
        assert browser.get(TV + "/cameras/901/" + suffix).status_code == 200
    assert browser.get(TV + "/printers/901").status_code == 403
    assert browser.post(TV + "/cameras/901/webrtc").status_code == 403

    cookie = browser.cookies[COOKIE]
    browser.cookies.clear()
    expired = create_access_token(decode(cookie), timedelta(minutes=-1))
    for invalid in (cookie + "x", expired):
        assert browser.get(TV + "/printers", headers={"Cookie": COOKIE + "=" + invalid}).status_code == 401


def test_active_group_only_and_owner_counts(browser, review_db):
    review_db.execute(text("INSERT INTO printers(id,name,is_active,org_id,shared) VALUES(12,'Other',TRUE,2,FALSE)"))
    review_db.execute(text("INSERT INTO printers(id,name,is_active,org_id) VALUES(11,'Off',FALSE,1)"))
    review_db.execute(text("INSERT INTO alerts(user_id,alert_type,title,severity,is_read) VALUES "
                           "(3,'print_failed','Failed','error',FALSE),(1,'spool_low','Low','warning',FALSE)"))
    review_db.commit()
    start(browser, cameras=True)
    response = browser.get(TV + "/printers?active_only=false&org_id=2")
    assert response.status_code == 200
    assert [p["id"] for p in response.json()] == [9, 10]
    assert browser.get(TV + "/cameras/12/stream").status_code == 404
    assert browser.get(TV + "/alerts/summary").json() == dict(total=1, print_paused=0, print_failed=1, spool_low=0, maintenance_overdue=0)


def test_socket_group_controlled_redaction_and_revocation(browser, review_db):
    row = start(browser)
    raw = browser.post(TV + "/auth/ws-token").json()["token"]
    actor = socket_user(raw)
    assert actor["role"] == "viewer" and actor["_token_id"] == row["id"]
    assert browser.get("/api/auth/me", headers={"Authorization": "Bearer " + raw}).status_code == 401
    with browser.websocket_connect("/ws?token=" + raw) as ws:
        ws.send_text("ping")
        assert ws.receive_text() == "pong"
    for sql in (
        "INSERT INTO printers(id,name,is_active,org_id,shared) VALUES(12,'Other',TRUE,2,FALSE)",
        "INSERT INTO controlled_audiences(id,name) VALUES(1,'Secure')",
        "INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(1,3)",
        "INSERT INTO jobs(id,item_name,status,printer_id) VALUES(101,'Private','printing',9)",
        "INSERT INTO print_jobs(id,printer_id,scheduled_job_id,job_name,status,started_at) "
        "VALUES(50,9,101,'Private','running',CURRENT_TIMESTAMP)",
        "INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
        "VALUES(101,'CUI',1,'Secure',7,'private','2026-11-01')",
    ):
        review_db.execute(text(sql))
    review_db.commit()
    assert "Private" in browser.get("/api/printers", headers=signed()).text
    protected = browser.get(TV + "/printers")
    assert protected.status_code == 200 and "Private" not in protected.text
    manager = ConnectionManager()
    owner, display = AsyncMock(), AsyncMock()
    manager.active = [(owner, {"id": 3, "role": "admin", "group_id": 1}), (display, actor)]

    async def broadcast():
        await manager.broadcast({"type": "printer_telemetry", "data": {"printer_id": 12}})
        await manager.broadcast({"type": "printer_telemetry", "_audience": {"user_ids": [3]}, "data": {"printer_id": 9}})
        display.send_json.assert_not_called()
        await manager.broadcast({"type": "printer_telemetry", "data": {"printer_id": 9, "job_name": "Private"}})
        display.send_json.assert_awaited_once()
        assert "Private" not in str(display.send_json.await_args)
        assert "Private" in str(owner.send_json.await_args)
    asyncio.run(broadcast())
    browser.delete(f"/api/tokens/{row['id']}", headers=signed()).raise_for_status()
    asyncio.run(manager.heartbeat_cycle())
    display.close.assert_awaited_once()
    with pytest.raises(WebSocketDisconnect), browser.websocket_connect("/ws?token=" + raw):
        pytest.fail("revoked link connected")


def test_camera_relay_cap_audit_and_recheck(browser, review_db, upstream, monkeypatch):
    from modules.printers import mjpeg_relay
    from modules.printers.routes_camera_snapshot import _mjpeg_check
    row = start(browser, cameras=True)
    data = decode(browser.cookies[COOKIE])
    path = TV + "/cameras/901/"
    assert browser.get(path + "stream").json()["transport"] == "mjpeg"
    assert browser.post(path + "webrtc").status_code == 403
    assert browser.get(path + "mjpeg").status_code == 200
    detail = review_db.scalar(text("SELECT details FROM audit_logs WHERE action='camera.viewed'"))
    assert json.loads(detail)["display_name"] == "Hall"
    monkeypatch.setattr(mjpeg_relay, "STREAMS", [{"token_id": row["id"], "printer_id": i} for i in range(16)])
    monkeypatch.setattr("modules.printers.camera_routes._overlay_streams", mjpeg_relay.STREAMS)
    assert browser.get(path + "mjpeg").status_code == 429
    mjpeg_relay.STREAMS.clear()
    browser.delete(f"/api/tokens/{row['id']}", headers=signed()).raise_for_status()
    with pytest.raises(HTTPException) as error:
        _mjpeg_check(review_db.get_bind(), "display", data, 3, 901)
    assert error.value.status_code == 401
