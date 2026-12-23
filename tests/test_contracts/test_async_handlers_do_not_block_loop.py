"""Exercise FastAPI's actual sync/async dispatch, with no device or external service."""
import ast
import asyncio
import io
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from sqlalchemy import text

from core.db import get_db
from tests.test_contracts.test_api_token_delegation_behavior import token_client
from tests.test_contracts.test_education_review_workflow import review_db, _principal
from tests.test_contracts.test_profile_library_behavior import profile_client
from tests.test_contracts.test_slicer_receiver import receiver, mint, multi_plate, UPLOAD


def application(module, db, actor=None):
    """Keep the registered endpoints and route classes. Supply an authenticated caller."""
    app = FastAPI()
    app.include_router(module.router)
    for route in module.router.routes:
        for dependency in route.dependant.dependencies:
            app.dependency_overrides[dependency.call] = lambda: actor or _principal(3, "admin")
    app.dependency_overrides[get_db] = lambda: db
    return app


class Wait:
    """Only count ticks between entering the blocking helper and its return."""

    def __init__(self, result=None):
        self.result = result
        self.entered = threading.Event()
        self.release = threading.Event()
        self.timed_out = False

    def __call__(self, *args, **kwargs):
        self.entered.set()
        if not self.release.wait(0.5):
            self.timed_out = True
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def request(self, app, method, path, status=200, **kwargs):
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://testserver") as client:
                task = asyncio.create_task(client.request(method, path, **kwargs))
                ticks = 0
                try:
                    while not task.done() and ticks < 4:
                        await asyncio.sleep(0.002)
                        if self.entered.is_set() and not self.timed_out:
                            ticks += 1
                finally:
                    self.release.set()
                response = await task
                assert response.status_code == status
                assert ticks == 4 and not self.timed_out, path
                return response
        return asyncio.run(run())


@pytest.mark.parametrize("action,body,message", [
    ("stop", {}, "Print stopped"),
    ("pause", {}, "Print paused"),
    ("resume", {}, "Print resumed"),
    ("clear-errors", {}, "There was no stored error to clear. Clear command sent to the printer."),
    ("speed", {"speed": 2}, "Speed set to Standard"),
    ("fan", {"fan": "chamber", "speed": 90}, "chamber fan set to 90/255"),
])
def test_printer_controls(review_db, monkeypatch, action, body, message):
    from modules.printers import routes_controls as routes
    wait = Wait(True)
    helper = "_send_printer_command" if action in ("stop", "pause", "resume") else "_bambu_command_direct"
    monkeypatch.setattr(routes, helper, wait)
    result = wait.request(application(routes, review_db), "POST", f"/printers/9/{action}", json=body).json()
    assert result["success"] and result["message"] == message


def test_bambu_probe(review_db, monkeypatch):
    from modules.printers import route_utils, routes_bambu
    wait = Wait({"success": False, "message": "Connection failed"})
    monkeypatch.setattr(routes_bambu, "BAMBU_AVAILABLE", True)
    monkeypatch.setattr(route_utils, "_check_ssrf_blocklist", lambda host: [])
    monkeypatch.setattr(route_utils, "check_saved_probe", lambda *args: None)
    monkeypatch.setattr(routes_bambu, "test_bambu_connection", wait)
    response = wait.request(application(routes_bambu, review_db), "POST", "/bambu/test-connection",
                            json=dict(ip_address="printer.invalid", serial_number="fixture", access_code="fixture"))
    assert response.json() == wait.result


def test_bambu_sync(review_db, monkeypatch):
    from modules.printers import routes_ams, routes_bambu
    wait = Wait({"slots_synced": 1})
    monkeypatch.setattr(routes_ams, "sync_ams_state", wait)
    result = wait.request(application(routes_bambu, review_db), "POST", "/printers/9/bambu/sync-ams").json()
    assert result["success"] and result["slots_updated"] == 1 and result["printer_name"] == "P1S-09"


@pytest.mark.parametrize("suffix,helper,value,expected", [
    ("/state", "get_power_state", True, {"power_state": True}),
    ("/energy", "get_energy", {"watts": 15}, {"watts": 15}),
    ("", "_checked_plug_host", "plug.invalid", {"status": "ok", "message": "Smart plug configuration updated"}),
])
def test_plug(review_db, monkeypatch, suffix, helper, value, expected):
    from modules.printers import routes_smart_plug as routes
    wait = Wait(value)
    monkeypatch.setattr(routes.smart_plug if suffix else routes, helper, wait)
    response = wait.request(application(routes, review_db), "GET" if suffix else "PUT",
                            "/printers/9/plug" + suffix, json=None if suffix else {"type": "tasmota", "host": value})
    assert response.json() == expected


def test_apply_profile(profile_client, review_db, monkeypatch):
    from core.audit_actor import register_request_session
    from core.middleware.audit_actor import AuditActorMiddleware
    from modules.printers import services
    from sqlalchemy.orm import Session

    client, issue, _, _ = profile_client
    client.app.add_middleware(AuditActorMiddleware)

    def database(request: Request):
        with Session(review_db.get_bind()) as db:
            register_request_session(db, request)
            yield db

    client.app.dependency_overrides[get_db] = database
    wait = Wait(True)
    monkeypatch.setattr(services, "moonraker_for_printer", lambda printer: SimpleNamespace(send_gcode=wait))
    response = wait.request(client.app, "POST", "/profiles/101/apply", json={"printer_id": 9},
                            headers=issue(["read:models", "write:printers"]))
    assert response.json() == {"applied": True, "outcome": "applied", "commands_sent": 2, "commands_failed": 0}
    actor = review_db.execute(text("SELECT actor_user_id, actor_auth_kind FROM audit_logs WHERE action='apply'")).one()
    assert tuple(actor) == (3, "user_api_token")


@pytest.mark.parametrize("save", [False, True])
def test_setup_network(review_db, monkeypatch, save):
    from modules.printers import route_utils
    from modules.system import routes_setup
    monkeypatch.delenv("ODIN_HOST_IP", raising=False)
    ip = "192.0.2.1"
    wait = Wait(ip)
    if save:
        monkeypatch.setattr(route_utils, "sync_go2rtc_config", wait)
        expected = {"success": True, "host_ip": ip}
    else:
        monkeypatch.setattr(routes_setup, "_get_lan_ip", wait)
        expected = {"detected_ip": ip, "configured_ip": ""}
    response = wait.request(application(routes_setup, review_db), "POST" if save else "GET",
                            "/setup/network", json={"host_ip": ip} if save else None)
    assert response.json() == expected


@pytest.fixture
def camera_db(review_db):
    review_db.execute(text("UPDATE printers SET camera_enabled=TRUE, camera_url='rtsp://camera.invalid/live' WHERE id=9"))
    review_db.commit()
    return review_db


@pytest.mark.parametrize("unreachable", [False, True])
def test_webrtc_sync(camera_db, monkeypatch, unreachable):
    from modules.printers import camera_routes
    wait = Wait()
    monkeypatch.setattr(camera_routes, "sync_go2rtc_config", wait)
    monkeypatch.setattr(camera_routes, "audit_view", lambda *args: None)
    monkeypatch.setattr(camera_routes, "go2rtc_target", lambda: SimpleNamespace(url="http://relay.invalid", client_kwargs={}))
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(
        side_effect=httpx.ConnectError("offline") if unreachable else None, return_value=httpx.Response(200, json={})))
    monkeypatch.setattr(httpx.AsyncClient, "post", AsyncMock(return_value=httpx.Response(200, content=b"answer")))
    response = wait.request(application(camera_routes, camera_db), "POST", "/cameras/9/webrtc", content=b"offer")
    assert response.content == b"answer"


@pytest.mark.parametrize("path", ["/cameras/9/webrtc", "/cameras/9/snapshot", "/cameras/9/mjpeg",
                                  "/overlay/9/snapshot", "/overlay/9/camera"])
def test_camera_address_check(camera_db, monkeypatch, path):
    from modules.printers import camera_routes, routes_camera_snapshot, mjpeg_relay
    overlay = path.startswith("/overlay")
    webrtc = path.endswith("/webrtc")
    routes = camera_routes if overlay or webrtc else routes_camera_snapshot
    viewer = dict(user_id=3, token_id=1, privileged=True)
    monkeypatch.setattr(camera_routes, "overlay_camera_principal", lambda *args: _principal(3, "admin"))
    monkeypatch.setattr(camera_routes, "_overlay_check", lambda *args: viewer)
    monkeypatch.setattr(routes_camera_snapshot, "_mjpeg_check", lambda *args: viewer)
    for cache in ("_snapshot_frames", "_snapshot_failures", "_snapshot_locks"):
        monkeypatch.setattr(camera_routes, cache, {})
    wait = Wait(HTTPException(503, "Address unavailable"))
    owner = mjpeg_relay if path.endswith(("/mjpeg", "/camera")) else routes
    monkeypatch.setattr(owner, "go2rtc_target", wait)
    app = application(routes, camera_db, {**_principal(3, "admin"), "_auth_kind": "session_jwt"})
    response = wait.request(app, "POST" if webrtc else "GET", path, status=503)
    assert response.json() == {"detail": "Address unavailable"}


@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_private_webhook_address_check(review_db, monkeypatch, method):
    from core import webhook_utils
    from modules.notifications.routes import webhooks
    monkeypatch.setattr(webhooks, "require_feature", lambda name: None)
    monkeypatch.setattr(webhooks.network, "allow_private", lambda db, kind: True)
    monkeypatch.setattr(webhooks, "_encrypt_webhook_url", lambda value: value)
    wait = Wait(set())
    monkeypatch.setattr(webhook_utils, "own_interface_addresses", wait)
    path, expected = "/webhooks", {"success": True}
    if method == "PATCH":
        review_db.execute(text("INSERT INTO webhooks(id,name,url,webhook_type,is_enabled) "
                               "VALUES(1,'Test','https://example.invalid/hook','generic',1)"))
        path += "/1"
    else:
        expected["message"] = "Webhook created"
    response = wait.request(application(webhooks, review_db), method, path,
                            json={"webhook_type": "generic", "url": "http://10.0.0.9:8554/hook"})
    assert response.json() == expected


@pytest.mark.parametrize("kind,helper", [("generic", "safe_post"), ("gotify", "gotify_post")])
def test_webhook_delivery(review_db, monkeypatch, kind, helper):
    from modules.notifications.routes import webhooks
    review_db.execute(text("INSERT INTO webhooks(id,name,url,webhook_type,is_enabled) "
                           "VALUES(1,'Test','https://example.invalid/hook',:kind,1)"), {"kind": kind})
    monkeypatch.setattr(webhooks, "require_feature", lambda name: None)
    wait = Wait(httpx.Response(200))
    monkeypatch.setattr(webhooks, helper, wait)
    response = wait.request(application(webhooks, review_db), "POST", "/webhooks/1/test")
    assert response.json() == {"success": True, "message": "Test message sent"}


@pytest.mark.parametrize("path,body,expected", [
    ("/users", dict(username="new_user", email="new@example.test", send_welcome_email=True),
     {"status": "created", "welcome_email": "sent"}),
    ("/users/1/reset-password-email", None, {"status": "password_reset_email_sent"}),
    ("/auth/forgot-password", {"email": "student@example.test"},
     {"status": "ok", "message": "If that email is registered, a reset link has been sent."}),
])
def test_account_email(review_db, monkeypatch, path, body, expected):
    from modules.organizations import routes_auth, routes_users, password_reset
    routes = routes_auth if path.startswith("/auth") else routes_users
    routes_auth.limiter._storage.reset()
    monkeypatch.setattr("license_manager.check_user_limit", lambda count: None)
    monkeypatch.setattr(password_reset, "reset_mail_base_url", lambda db: "https://example.invalid")
    wait = Wait(True)
    monkeypatch.setattr(routes, "_send_odin_email", wait)
    assert wait.request(application(routes, review_db), "POST", path, json=body).json() == expected


def test_forgot_password_rate_limit(review_db, monkeypatch):
    from fastapi.testclient import TestClient
    from slowapi import _rate_limit_exceeded_handler
    from slowapi.errors import RateLimitExceeded
    from modules.organizations import routes_auth, password_reset

    monkeypatch.setattr(password_reset, "reset_mail_base_url", lambda db: "https://example.invalid")
    app = application(routes_auth, review_db)
    app.state.limiter = routes_auth.limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    routes_auth.limiter._storage.reset()
    try:
        with TestClient(app) as client:
            codes = [client.post("/auth/forgot-password", json={"email": "unknown@example.test"}).status_code
                     for _ in range(6)]
        assert codes == [200] * 5 + [429]
    finally:
        routes_auth.limiter._storage.reset()


def test_report_email(review_db, monkeypatch):
    from modules.reporting.routes import reports
    from modules.reporting import report_runner
    review_db.execute(text("INSERT INTO report_schedules(id,name,report_type,frequency,recipients,is_active) "
                           "VALUES(1,'Report','job_summary','daily','[]',0)"))
    monkeypatch.setattr(reports, "require_feature", lambda name: None)
    wait = Wait()
    monkeypatch.setattr(report_runner, "run_report", wait)
    assert wait.request(application(reports, review_db), "POST", "/report-schedules/1/run").json() == {"status": "sent"}


def test_push_delivery(review_db, monkeypatch):
    from modules.push.routes import push
    review_db.add(push.PushDevice(user_id=3, device_id="test", token="a" * 64))
    review_db.commit()
    monkeypatch.setattr("modules.push.policy.education_scope", lambda *args, **kwargs: False)
    wait = Wait(push.PushResult("sent"))
    monkeypatch.setattr(push, "get_provider", lambda **kwargs: SimpleNamespace(send_push_result=wait))
    result = wait.request(application(push, review_db), "POST", "/push/test").json()
    assert result["sent"] == result["total_devices"] == 1
    assert result["devices"][0]["status"] == "sent"


def test_training_export(review_db, monkeypatch):
    from modules.vision import training_service
    from modules.vision.routes import detections
    wait = Wait(io.BytesIO(b"archive"))
    monkeypatch.setattr(training_service, "export_frames", wait)
    response = wait.request(application(detections, review_db), "GET", "/vision/training-data/export")
    assert response.content == b"archive" and response.headers["content-type"] == "application/zip"


@pytest.mark.parametrize("method,path,fields", [
    ("POST", "/cost-centers", {"name": "Lab", "code": "LAB"}),
    ("PATCH", "/cost-centers/7", {"revision": 1, "name": "Lab"}),
    ("POST", "/cost-centers/7/archive", {"revision": 1, "reason": "closed"}),
    ("POST", "/cost-centers/7/reopen", {"revision": 1, "reason": "open"}),
    ("PUT", "/cost-centers/7/grants", {"revision": 1, "grants": []}),
    ("PUT", "/cost-centers/7/printers", {"revision": 1, "printer_ids": []}),
    ("POST", "/submissions/14/approve", {"revision": 1, "printer_id": 9}),
    ("POST", "/submissions/14/reject", {"revision": 1, "reason": "revise"}),
    ("POST", "/submissions/14/archive", {"revision": 1}),
    ("POST", "/cost-centers/7/trainings", {"name": "Safety"}),
    ("PUT", "/trainings/{}", {"name": "Safety", "edit_version": 1, "revision": 1}),
    ("POST", "/trainings/{}/quiz", {"revision": 1, "answers": []}),
    ("POST", "/trainings/{}/students/1/signoff", {"revision": 1}),
    ("POST", "/trainings/{}/students/1/revoke", {"revision": 1}),
    ("POST", "/classroom/courses/course/import", {}),
])
def test_education_command_replay(review_db, monkeypatch, method, path, fields):
    """A duplicate request may poll a pending claim up to 49 times before replay."""
    from modules.organizations import (
        education_admin_support, education_review_service, education_submission_archive,
        routes_classroom, routes_education, routes_education_reviews, routes_education_training,
    )
    from tests.test_contracts.test_education_training import create

    actor = _principal(1) if path.endswith("/quiz") else _principal(3, "admin")
    routes = routes_education
    owner = education_admin_support
    if path.startswith("/submissions"):
        routes = routes_education_reviews
        owner = education_submission_archive if path.endswith("/archive") else education_review_service
    elif "/trainings" in path:
        routes = routes_education_training
        if "{}" in path:
            path = path.format(create(review_db)["id"])
    elif path.startswith("/classroom"):
        routes = routes_classroom
        monkeypatch.setattr(routes, "get_roster", AsyncMock(return_value={"teachers": [], "students": []}))
        monkeypatch.setattr(routes, "_connection", lambda *args: True)
    wait = Wait({"id": 7, "revision": 2})
    monkeypatch.setattr(owner, "claim_command", wait)
    response = wait.request(application(routes, review_db, actor), method, "/education" + path,
                            status=201 if path == "/cost-centers" else 200,
                            json={"command_id": str(uuid4()), **fields})
    assert response.json() == wait.result


def test_slicer_plate_analysis(receiver, monkeypatch):
    from modules.models_library.routes import models_crud
    wait = Wait([])
    monkeypatch.setattr(models_crud, "_plate_summaries", wait)
    name = "part.gcode.3mf"
    response = wait.request(receiver.app, "POST", UPLOAD, status=201, headers=mint(receiver, arrival="queue"),
                            files={"file": (name, multi_plate())}, data={"plateindex": "2"})
    assert response.json() == {"done": True, "files": {"local": {"name": name}}}


# Extend with the final function/method name of each new synchronous I/O helper.
# Passing the callable to a worker is safe. Calling it while building worker arguments isn't.
BLOCKING = {
    "_send_printer_command", "_bambu_command_direct", "test_bambu_connection", "sync_ams_state",
    "get_energy", "get_power_state", "_checked_plug_host", "sync_go2rtc_config", "go2rtc_target",
    "_get_lan_ip", "send_gcode", "_apply_profile_commands", "safe_post", "gotify_post", "trusted_post",
    "_validate_webhook_destination",
    "_send_odin_email", "send_reset_link", "run_report", "send_push_result", "export_frames",
    "claim_command", "mutation_context", "approve_submission", "reject_submission", "archive_submission",
    "save_training", "assess", "_plate_summaries", "plate_summaries_blocking",
}
ROUTE_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket"}


class DirectCalls(ast.NodeVisitor):
    # Nested callbacks (e.g. MJPEG configuration) have their own execution context.
    def __init__(self):
        self.calls = []

    def visit_FunctionDef(self, node):
        pass

    visit_AsyncFunctionDef = visit_Lambda = visit_FunctionDef

    def visit_Call(self, node):
        name = getattr(node.func, "attr", getattr(node.func, "id", None))
        if name in BLOCKING:
            self.calls.append((node.lineno, name))
        self.generic_visit(node)


def test_no_direct_blocking_calls_in_async_routes():
    backend = Path(__file__).resolve().parents[2] / "backend"
    violations = []
    for path in backend.rglob("*.py"):
        if any(part.startswith("preserved") for part in path.parts):
            continue
        source = path.read_bytes()
        if b"async def" not in source:
            continue
        for node in ast.walk(ast.parse(source, filename=str(path))):
            if not isinstance(node, ast.AsyncFunctionDef):
                continue
            if not any(isinstance(d, ast.Call) and getattr(d.func, "attr", None) in ROUTE_METHODS
                       for d in node.decorator_list):
                continue
            visitor = DirectCalls()
            for statement in node.body:
                visitor.visit(statement)
            for line, name in visitor.calls:
                violations.append(f"{path.relative_to(backend)}:{line} {node.name} calls {name}")
    assert not violations, "\n".join(violations)


def test_cancelled_request_waits_for_transaction_worker():
    from core.request_worker import run_serially

    async def run():
        wait = Wait()
        task = asyncio.create_task(run_serially(wait))
        try:
            while not wait.entered.is_set() and not task.done():
                await asyncio.sleep(0.002)
            assert wait.entered.is_set()
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            wait.release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not wait.timed_out

    asyncio.run(run())
