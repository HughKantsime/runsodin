"""Automation hooks through HTTP, alert transactions and the background delivery sweep."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
from importlib import import_module
import json
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import insert, select, text, update
from sqlalchemy.orm import Session

from core import crypto, webhook_utils
from core.base import AlertSeverity, AlertType
from core.schema import bootstrap_database
from modules.notifications import alert_dispatch, alert_dispatcher, automation_hooks, automation_sender
from modules.notifications.event_selection import PRIVATE_EVENTS
from modules.notifications.models import deliveries, hooks
from modules.notifications.routes.automation import router
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_traceability import world
from tests.test_contracts.test_api_token_delegation_behavior import token_client, review_db

ROOT = "/api/automation"
HOOKS = ROOT + "/hooks"
DRAFT = {"name": "Farm events", "target_url": "https://hooks.example.test/private/path?key=example",
         "events": ["print_failed", "first_layer_done"]}


@pytest.fixture
def farm(world, monkeypatch):
    client, engine, user, license, _ = world
    client.app.include_router(router, prefix="/api")
    monkeypatch.setenv("ENCRYPTION_KEY", crypto.generate_key())
    return client, engine, user, license


def create(client, org=None):
    url = HOOKS if org is None else f"{HOOKS}?org_id={org}"
    response = client.post(url, json=DRAFT)
    assert response.status_code == 201
    return response.json()


def records(engine):
    with engine.connect() as db:
        return db.execute(select(deliveries).order_by(deliveries.c.id)).mappings().all()


def test_classifies_every_alert():
    assert set(automation_hooks.EVENTS).isdisjoint(PRIVATE_EVENTS)
    assert set(automation_hooks.EVENTS) | PRIVATE_EVENTS == {item.value for item in AlertType}
    assert PRIVATE_EVENTS == {"audit_integrity"}


def test_public_resource_names_strip_paths_and_email_addresses():
    assert automation_hooks.public_name("/some/private/folder/Widget.gcode", "Print", False) == "Widget"
    assert automation_hooks.public_name("team@example.test", "Print", False) == "Print"
    assert automation_hooks.public_name("Staff printer", "Printer", True) == "Printer"


def test_routes_encryption_validation_scope_and_audit(farm):
    client, engine, user, _ = farm
    hook = create(client, 1)
    url = f"{HOOKS}/{hook['id']}"
    assert set(hook) == {"id", "events", "is_enabled", "secret", "name"}
    with engine.connect() as db:
        stored = db.execute(select(hooks)).one()
        assert crypto.is_encrypted(stored.target_url) and crypto.is_encrypted(stored.secret)
        assert crypto.decrypt(stored.secret) == hook["secret"]
        assert crypto.decrypt(stored.target_url) == DRAFT["target_url"]
    result = client.get(url).json()
    assert result["target_url"] == "https://hooks.example.test" and "secret" not in result
    assert client.get(HOOKS, params={"org_id": 1}).json() == [result]
    events = client.get(ROOT + "/events").json()
    assert {row["event"] for row in events} == set(automation_hooks.EVENTS)
    for row in events:
        assert row["label"] and row["sample"]["event"] == row["event"]
    for invalid in ([], None, ["all"], ["other"], ["audit_integrity"]):
        assert client.post(HOOKS, json={**DRAFT, "events": invalid}).status_code == 422
        assert client.patch(url, json={"events": invalid}).status_code == 422
    for key in ("target_url", "secret"):
        assert client.patch(url, json={key: "replacement"}).status_code == 422
    assert client.patch(url, json={"name": "Updated", "events": ["bed_cooled"]}).json()["events"] == ["bed_cooled"]
    user["group_id"] = 2
    assert client.get(url).status_code == client.delete(url).status_code == 404
    assert client.get(HOOKS).json() == []
    for role in ("viewer", "operator"):
        user["role"] = role
        for identifier in (hook["id"], 99999):
            assert client.get(f"{HOOKS}/{identifier}").status_code == 403
    user.update(group_id=1, role="admin", _token_scopes=["read"])
    assert client.get(HOOKS).status_code == client.get(url).status_code == 200
    assert client.post(HOOKS, json=DRAFT).status_code == client.delete(url).status_code == 403
    user["_token_scopes"] = ["write"]
    assert client.delete(url).status_code == 204
    with engine.connect() as db:
        actions = db.execute(text("SELECT action FROM audit_logs WHERE action LIKE 'automation_hook.%'")).scalars().all()
        assert sorted(actions) == ["automation_hook.changed", "automation_hook.created", "automation_hook.deleted"]


@pytest.mark.parametrize("daemon", [True, False])
def test_occurrence_once_per_hook_with_three_users_quiet_and_scoped(farm, monkeypatch, daemon):
    client, engine, user, _ = farm
    one, another, global_hook, other = [create(client, owner)["id"] for owner in (1, 1, None, 2)]
    with engine.begin() as db:
        db.execute(text("UPDATE users SET group_id=1"))
        db.execute(text("INSERT INTO users(id,username,password_hash,role,group_id,is_active) VALUES(3,'private-person','x','viewer',1,TRUE)"))
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **kw: True)
    monkeypatch.setattr("modules.notifications.quiet_hours.should_suppress_notification", lambda **kw: True)
    monkeypatch.setattr("modules.notifications.quiet_hours.critical_bypasses_quiet_hours", lambda *args: False)
    monkeypatch.setattr(alert_dispatch, "engine", engine)
    for job, printer in [(1, 1), (2, None), (None, None)]:
        args = (AlertType.PRINT_FAILED, AlertSeverity.WARNING, "Failed", "private-person /private/client/file.gcode")
        if daemon:
            alert_dispatch.dispatch_alert(*args, job_id=job, printer_id=printer)
        else:
            with Session(engine) as db:
                alert_dispatcher.stage_alert(db, *args, job_id=job, printer_id=printer)
                db.commit()
    rows = records(engine)
    for hook_id, expected in [(one, [1]), (another, [1]), (other, [2]), (global_hook, [1, 2, None])]:
        assert [json.loads(r["payload"])["org_id"] for r in rows if r["hook_id"] == hook_id] == expected
    unscoped, = [json.loads(r["payload"]) for r in rows if json.loads(r["payload"])["org_id"] is None]
    assert unscoped["job"] is None and unscoped["printer"] is None
    first = [json.loads(r["payload"]) for r in rows if json.loads(r["payload"])["org_id"] == 1]
    assert len(first) == 3 and first.count(first[0]) == 3
    payload = first[0]
    assert set(payload) == {"id", "event", "occurred_at", "org_id", "title", "message", "severity", "printer", "job"}
    assert datetime.fromisoformat(payload["occurred_at"]).utcoffset() == timedelta(0)
    assert payload["job"] == {"id": 1, "name": "Widget", "status": "completed"}
    assert payload["printer"] == {"id": 1, "name": "P1"}
    assert all("private-person" not in r["payload"] and "/private/" not in r["payload"] for r in rows)
    user["group_id"] = 1
    assert client.get(ROOT + "/samples/print_failed").json() == [payload]
    client.delete(f"{HOOKS}/{one}")
    client.delete(f"{HOOKS}/{another}")
    assert client.get(ROOT + "/samples/print_failed").json() == [payload]
    assert client.get(ROOT + "/samples/first_layer_done").json() == [automation_hooks.sample("first_layer_done")]
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(DISTINCT user_id) FROM alerts WHERE job_id=1")) == 3


def test_hook_failure_rolls_back_only_its_savepoint(farm, monkeypatch):
    client, engine, *_ = farm
    create(client)
    create(client)
    original = automation_hooks.enqueue
    def fail(db, hook_id, payload):
        original(db, hook_id, payload)
        raise RuntimeError
    monkeypatch.setattr(automation_hooks, "enqueue", fail)
    with Session(engine) as db:
        plan = alert_dispatcher.stage_alert(db, AlertType.PRINT_FAILED, AlertSeverity.WARNING, "Failed", job_id=1)
        assert plan.alerts_created
        db.commit()
    assert records(engine) == []
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM alerts")) > 0


def test_limit_and_licence(farm, monkeypatch):
    client, engine, _, license = farm
    for _ in range(20):
        create(client, 1)
    assert client.post(HOOKS + "?org_id=1", json=DRAFT).status_code == 409
    global_hook = create(client)["id"]
    url = f"{HOOKS}/{global_hook}"
    assert client.post(url + "/test").status_code == 200
    license.has_feature.return_value = False
    for method, path in [("get", "/events"), ("get", "/hooks"), ("get", "/hooks/1"),
                         ("get", "/samples/print_failed"), ("get", "/settings"), ("get", "/hooks/1/deliveries")]:
        assert client.request(method, ROOT + path).status_code == 403
    assert client.post(HOOKS, json=DRAFT).status_code == client.delete(url).status_code == 403
    with engine.begin() as db:
        assert not automation_hooks.stage_occurrence(db, "print_failed", "info", None, None, None)
    post = Mock()
    monkeypatch.setattr(automation_sender, "safe_post", post)
    automation_sender.sweep(engine)
    assert len(records(engine)) == 1 and records(engine)[0]["attempts"] == 0
    post.assert_not_called()


def test_deliveries_sign_retry_disable_reset_and_gone(farm, monkeypatch):
    client, engine, *_ = farm
    hook = create(client)
    url = f"{HOOKS}/{hook['id']}"
    post = Mock(return_value=SimpleNamespace(status_code=503))
    monkeypatch.setattr(automation_sender, "safe_post", post)
    for failed_row in range(4):
        delivery = client.post(url + "/test").json()["id"]
        for attempt in range(1, 6):
            with engine.begin() as db:
                db.execute(update(deliveries).where(deliveries.c.id == delivery).values(next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
            automation_sender.sweep(engine)
            row = records(engine)[-1]
            assert row["attempts"] == attempt
            assert row["status"] == ("failed" if attempt == 5 else "pending")
            if attempt < 5:
                delta = row["next_attempt_at"].replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
                assert abs(delta.total_seconds() - [60, 300, 1800, 7200][attempt-1]) < 5
        assert post.call_args.kwargs["follow_redirects"] is False
    disabled = client.get(url).json()
    assert not disabled["is_enabled"] and "20" in disabled["disabled_reason"]
    assert client.post(url + "/test").status_code == 409
    with engine.begin() as db:
        assert not automation_hooks.stage_occurrence(db, "print_failed", "info", None, None, None)
    assert client.patch(url, json={"is_enabled": True}).json()["disabled_reason"] is None
    with engine.begin() as db:
        assert db.scalar(select(hooks.c.consecutive_failures)) == 0
        db.execute(update(hooks).values(consecutive_failures=9))
    delivery = client.post(url + "/test").json()["id"]
    post.return_value.status_code = 204
    automation_sender.sweep(engine)
    row = records(engine)[-1]
    assert row["delivered_at"] and row["status"] == "delivered"
    kwargs = post.call_args.kwargs
    body, headers = kwargs["content"], kwargs["headers"]
    assert body == row["payload"].encode() and kwargs["timeout"] == 10
    assert kwargs["status_deadline"] == 15
    assert headers["X-ODIN-Event"] == "test" and headers["X-ODIN-Delivery"] == str(delivery)
    assert headers["Content-Type"] == "application/json" and headers["User-Agent"] == "ODIN-Hooks"
    stamp, sig = headers["X-ODIN-Signature"].split(",v1=")
    signed = stamp.removeprefix("t=").encode() + b"." + body
    assert hmac.new(hook["secret"].encode(), signed, sha256).hexdigest() == sig
    assert hmac.new(b"other", signed, sha256).hexdigest() != sig
    history = client.get(url + "/deliveries").json()
    assert history[0]["id"] == delivery and "payload" not in history[0]
    with engine.begin() as db:
        assert db.scalar(select(hooks.c.consecutive_failures)) == 0
        db.execute(update(deliveries).where(deliveries.c.id != delivery).values(created_at=datetime.now(timezone.utc) - timedelta(days=8)))
    automation_sender.sweep(engine)
    assert len(records(engine)) == 1
    client.post(url + "/test")
    post.return_value.status_code = 410
    automation_sender.sweep(engine)
    assert client.get(url).status_code == 404 and not records(engine)


def test_private_setting_and_sender_rules(farm, monkeypatch):
    client, engine, user, _ = farm
    save = lambda host: client.post(HOOKS, json={**DRAFT, "target_url": f"http://{host}/trigger"}).status_code
    settings = ROOT + "/settings"
    assert not client.get(settings).json()["allow_private"]
    assert save("192.168.1.8") == 400 and save("8.8.8.8") == 201
    assert client.put(settings, json={"allow_private": True}).json()["allow_private"]
    user["group_id"] = 1
    assert client.put(settings, json={"allow_private": False}).status_code == client.get(settings).status_code == 403
    for ip in ["10.0.0.8", "172.31.0.8", "192.168.1.8", "[fd00::8]"]:
        assert save(ip) == 201
        with pytest.raises(HTTPException):
            webhook_utils._validate_webhook_url(f"http://{ip}")
        assert webhook_utils._resolve_and_pin(f"http://{ip}", allow_hook_private=True)[0]
    for ip in ["127.0.0.1", "169.254.1.8", "[fe80::8]", "[::]", "224.0.0.8", "[::1]"]:
        assert save(ip) == 400
        with pytest.raises(webhook_utils.WebhookSSRFError):
            webhook_utils._resolve_and_pin(f"http://{ip}", allow_hook_private=True)
    from tests.test_contracts.test_itar_webhook_single_resolution import Resolver
    Resolver(monkeypatch, ("10.0.0.8", "127.0.0.1"))
    with pytest.raises(webhook_utils.WebhookSSRFError):
        webhook_utils.safe_post("https://hooks.example.test", allow_hook_private=True)
    monkeypatch.setenv("ODIN_ITAR_MODE", "1")
    assert save("8.8.8.8") == 400 and save("192.168.1.8") == 201
    with pytest.raises(webhook_utils.WebhookSSRFError):
        webhook_utils.safe_post("http://8.8.8.8", allow_hook_private=True)
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM audit_logs WHERE action='automation_hooks.private_network_changed'")) == 1


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_upgrade_and_concurrent_workers(native_engine, monkeypatch):
    engine = native_engine
    bootstrap_database(engine)
    migration = import_module("core.schema.migrations.082_automation_hooks")
    with engine.begin() as db:
        deliveries.drop(db)
        hooks.drop(db)
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id": migration.MIGRATION_ID})
    assert bootstrap_database(engine)["applied"] == [migration.MIGRATION_ID]
    monkeypatch.setenv("ENCRYPTION_KEY", crypto.generate_key())
    monkeypatch.setattr("license_manager.get_license", lambda: Mock(has_feature=lambda _: True))
    with engine.begin() as db:
        hook = db.scalar(insert(hooks).values(name="Farm", target_url=crypto.encrypt(DRAFT["target_url"]),
                         secret=crypto.encrypt("example"), events=[]).returning(hooks.c.id))
        identifier = automation_hooks.enqueue(db, hook, automation_hooks.occurrence("test", None, "info"))
    barrier = Barrier(2)
    post = Mock(return_value=SimpleNamespace(status_code=200))
    monkeypatch.setattr(automation_sender, "safe_post", post)
    def worker():
        barrier.wait(timeout=10)
        automation_sender.send_one(engine, identifier)
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(worker), pool.submit(worker)
        a.result(timeout=20)
        b.result(timeout=20)
    post.assert_called_once()
    assert records(engine)[0]["attempts"] == 1


def test_explicit_opt_in_uses_caller_transaction_and_redacts_education_names(farm, monkeypatch):
    client, engine, *_ = farm
    hook = create(client, 1)
    monkeypatch.setattr(automation_hooks, "education_notification_scope", lambda *args, **kwargs: True)
    with Session(engine) as db:
        plan = alert_dispatcher.stage_alert(db, AlertType.FIRST_LAYER_DONE, AlertSeverity.INFO, "First layer finished",
                                            printer_id=1, job_id=1)
        assert plan.commit_required
        db.rollback()
    assert records(engine) == []
    with Session(engine) as db:
        alert_dispatcher.stage_alert(db, AlertType.FIRST_LAYER_DONE, AlertSeverity.INFO, "First layer finished",
                                     printer_id=1, job_id=1)
        db.commit()
    row, = records(engine)
    payload = json.loads(row["payload"])
    assert row["hook_id"] == hook["id"] and row["event"] == "first_layer_done"
    assert payload["job"]["name"] == "Print" and payload["printer"]["name"] == "Printer"


def test_history_and_samples_bounds_and_setting_applied_on_each_send(farm, monkeypatch):
    client, engine, *_ = farm
    hook_id = create(client, 1)["id"]
    private_url = "https://destination.example.test/trigger"
    with engine.begin() as db:
        db.execute(update(hooks).values(target_url=crypto.encrypt(private_url)))
        for _ in range(52):
            payload = automation_hooks.occurrence("first_layer_done", 1, "info")
            automation_hooks.enqueue(db, hook_id, payload)
    history = client.get(f"{HOOKS}/{hook_id}/deliveries").json()
    assert len(history) == 50 and history[0]["id"] > history[-1]["id"]
    samples = client.get(ROOT + "/samples/first_layer_done?org_id=1").json()
    assert len(samples) == 3 and samples[0]["id"] == payload["id"]
    # Only the HTTP transport is replaced. The sender still resolves and validates the address.
    import httpx
    from tests.test_contracts.test_itar_webhook_single_resolution import Resolver
    Resolver(monkeypatch, ("192.168.1.8",))
    requests, closed = [], []

    class UnreadBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            pytest.fail("a hook sender read the response body")
            yield b""

        async def aclose(self):
            closed.append(True)

    def receive(request):
        requests.append(request)
        return httpx.Response(200, stream=UnreadBody())

    async_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: async_client(transport=httpx.MockTransport(receive), **kw))
    automation_sender.send_one(engine, history[1]["id"])
    assert not requests
    assert client.put(ROOT + "/settings", json={"allow_private": True}).status_code == 200
    automation_sender.send_one(engine, history[0]["id"])
    request, = requests
    assert request.url.host == "192.168.1.8"
    assert request.headers["host"] == request.extensions["sni_hostname"] == "destination.example.test"
    assert closed == [True]
    result = client.get(f"{HOOKS}/{hook_id}/deliveries").json()
    assert result[0]["status"] == "delivered" and result[1]["status"] == "pending"


def test_registered_routes_with_both_personal_token_headers(token_client, monkeypatch):
    from modules.notifications import register
    client, issue = token_client
    monkeypatch.setattr("license_manager.get_license", lambda: Mock(has_feature=lambda _: True))
    register(client.app, Mock())
    token = issue(["read"])["X-API-Key"]
    for prefix, headers in [("/api", {"X-API-Key": token}), ("/api/v1", {"Authorization": "Bearer " + token})]:
        path = prefix + "/automation/hooks"
        assert client.get(path, headers=headers).status_code == 200
        assert client.post(path, headers=headers, json=DRAFT).status_code == 403
        assert client.patch(path + "/99999", headers=headers, json={"name": "Updated"}).status_code == 403
        assert client.delete(path + "/99999", headers=headers).status_code == 403
        assert client.post(path + "/99999/test", headers=headers).status_code == 403


def test_blocked_hook_does_not_delay_outbox_replay(monkeypatch):
    import asyncio
    from threading import Event
    from modules.notifications import alert_outbox

    started, release = Event(), Event()
    replayed_while_blocked = Event()

    def block(engine, *, stop_event=None):
        started.set()
        release.wait(3)

    def replay(engine, *, older_than_seconds, startup):
        assert startup == (older_than_seconds == 0)
        if started.is_set() and not release.is_set() and older_than_seconds > 0:
            replayed_while_blocked.set()
        return 0

    monkeypatch.setattr(automation_sender, "sweep", block)
    monkeypatch.setattr(alert_outbox, "sweep", replay)
    monkeypatch.setattr("core.db.current_engine", lambda: None)

    async def run():
        tasks = [asyncio.create_task(alert_outbox.run_sweeper(0.01)),
                 asyncio.create_task(automation_sender.run_sweeper(0.01))]
        try:
            assert await asyncio.to_thread(replayed_while_blocked.wait, 1)
        finally:
            release.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(run())


def test_hook_sweep_budget_leaves_due_rows_for_next_pass(farm, monkeypatch):
    client, engine, *_ = farm
    url = f"{HOOKS}/{create(client)['id']}/test"
    for _ in range(5):
        assert client.post(url).status_code == 200
    elapsed = 0

    def post(*args, **kwargs):
        nonlocal elapsed
        elapsed += 15
        return SimpleNamespace(status_code=204)

    monkeypatch.setattr(automation_sender, "monotonic", lambda: elapsed)
    monkeypatch.setattr(automation_sender, "safe_post", post)
    automation_sender.sweep(engine)
    assert [r["attempts"] for r in records(engine)] == [1, 1, 1, 1, 0]
    automation_sender.sweep(engine)
    assert [r["status"] for r in records(engine)] == ["delivered"] * 5


def test_shutdown_during_first_send_leaves_second_row_due(farm, monkeypatch):
    client, engine, *_ = farm
    url = f"{HOOKS}/{create(client)['id']}/test"
    for _ in range(2):
        assert client.post(url).status_code == 200
    stop = Event()

    def post(*args, **kwargs):
        stop.set()
        return SimpleNamespace(status_code=204)

    monkeypatch.setattr(automation_sender, "safe_post", post)
    automation_sender.sweep(engine, stop_event=stop)
    assert [(r["status"], r["attempts"]) for r in records(engine)] == [("delivered", 1), ("pending", 0)]


def test_expired_fifth_claim_fails_once_without_another_post(farm, monkeypatch):
    client, engine, _, license = farm
    url = f"{HOOKS}/{create(client)['id']}"
    identifier = client.post(url + "/test").json()["id"]
    with engine.begin() as db:
        db.execute(update(deliveries).values(attempts=4))
        db.execute(update(hooks).values(consecutive_failures=19))
    post = Mock(side_effect=SystemExit)
    monkeypatch.setattr(automation_sender, "safe_post", post)
    with pytest.raises(SystemExit):
        automation_sender.send_one(engine, identifier)
    post.assert_called_once()
    post.reset_mock()
    post.side_effect = None
    post.return_value = SimpleNamespace(status_code=204)
    automation_sender.sweep(engine)
    assert records(engine)[0]["status"] == "pending"
    with engine.begin() as db:
        db.execute(update(deliveries).values(next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    automation_sender.send_one(engine, identifier)
    license.has_feature.return_value = False
    automation_sender.sweep(engine)
    assert records(engine)[0]["status"] == "pending"
    license.has_feature.return_value = True
    automation_sender.sweep(engine)
    automation_sender.sweep(engine)
    post.assert_not_called()
    row, = records(engine)
    assert (row["attempts"], row["status"], row["last_status_code"], row["last_error"]) == (
        5, "failed", None, "ODIN could not confirm the last attempt.")
    with engine.connect() as db:
        assert db.scalar(select(hooks.c.consecutive_failures)) == 20
    assert not client.get(url).json()["is_enabled"]


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_success_survives_concurrent_disabling_failure(farm, native_engine, monkeypatch):
    engine = native_engine
    bootstrap_database(engine)
    with engine.begin() as db:
        hook_id = db.scalar(insert(hooks).values(name="Farm", target_url=DRAFT["target_url"],
            secret="example", events=[], consecutive_failures=19).returning(hooks.c.id))
        failed, succeeded = [automation_hooks.enqueue(db, hook_id, automation_hooks.occurrence("test", None, "info"))
                             for _ in range(2)]
    together = Barrier(2)
    failure_recorded = Event()

    def post(*args, headers, **kwargs):
        success = int(headers["X-ODIN-Delivery"]) == succeeded
        together.wait(timeout=5)
        # Exercise both transactions racing on PostgreSQL. On SQLite force the
        # ordering where disable retires the successful worker's claimed row.
        if success and engine.dialect.name == "sqlite":
            if not failure_recorded.wait(5):
                raise TimeoutError
        return SimpleNamespace(status_code=204 if success else 503)

    monkeypatch.setattr(automation_sender, "safe_post", post)
    with ThreadPoolExecutor(2) as pool:
        failure = pool.submit(automation_sender.send_one, engine, failed)
        success = pool.submit(automation_sender.send_one, engine, succeeded)
        try:
            failure.result(timeout=10)
        finally:
            failure_recorded.set()
        success.result(timeout=10)
    first, second = records(engine)
    assert first["last_status_code"] == 503
    assert (second["status"], second["last_status_code"]) == ("delivered", 204)


def test_malformed_hook_port_returns_existing_bad_request(farm):
    client, *_ = farm
    target = "https://host:abc/x"
    response = client.post(HOOKS, json={**DRAFT, "target_url": target})
    assert response.status_code == 400
    assert response.json()["detail"] == "Enter a valid web address without a username or password."
    with pytest.raises(HTTPException) as error:
        webhook_utils._validate_webhook_url(target, allow_hook_private=False)
    assert (error.value.status_code, error.value.detail) == (400, "Invalid webhook URL")


def test_deadline_accepts_anyio_3_resolver_signature(monkeypatch):
    import anyio
    import httpx

    async def legacy_run_sync(func, *, cancellable=False):
        assert cancellable
        return func()

    monkeypatch.setattr(anyio.to_thread, "run_sync", legacy_run_sync)
    transport = httpx.MockTransport(lambda request: httpx.Response(204))
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
    assert webhook_utils.safe_post("https://8.8.8.8/", status_deadline=1).status_code == 204


def test_hook_sender_uses_shared_decryption(farm, monkeypatch):
    client, engine, *_ = farm
    hook = create(client)
    identifier = client.post(f"{HOOKS}/{hook['id']}/test").json()["id"]
    with engine.begin() as db:
        # The shared reader supports older plaintext fields as well as encrypted values.
        db.execute(update(hooks).values(target_url=DRAFT["target_url"], secret=hook["secret"]))
    post = Mock(return_value=SimpleNamespace(status_code=204))
    monkeypatch.setattr(automation_sender, "safe_post", post)
    automation_sender.send_one(engine, identifier)
    post.assert_called_once()
    assert post.call_args.args == (DRAFT["target_url"],)
    assert records(engine)[0]["status"] == "delivered"


@pytest.mark.parametrize("automatic", [False, True])
def test_disable_retires_only_pending_rows_for_this_hook(farm, monkeypatch, automatic):
    client, engine, *_ = farm
    hook_id = create(client)["id"]
    url = f"{HOOKS}/{hook_id}"
    other = f"{HOOKS}/{create(client)['id']}"
    first, second = [client.post(url + "/test").json()["id"] for _ in range(2)]
    client.post(other + "/test")
    post = Mock(return_value=SimpleNamespace(status_code=503))
    monkeypatch.setattr(automation_sender, "safe_post", post)
    if automatic:
        with engine.begin() as db:
            db.execute(update(hooks).where(hooks.c.id == hook_id).values(consecutive_failures=19))
        automation_sender.send_one(engine, first)
    else:
        assert client.patch(url, json={"is_enabled": False}).status_code == 200
    assert [(r["status"], r["last_error"]) for r in records(engine)] == [
        ("failed", "The hook was disabled."), ("failed", "The hook was disabled."), ("pending", None)]
    assert client.patch(url, json={"is_enabled": True}).status_code == 200
    post.reset_mock()
    automation_sender.send_one(engine, second)
    post.assert_not_called()


def test_private_setting_rejects_odin_services_at_save_and_send(farm, monkeypatch):
    from tests.test_contracts.test_itar_webhook_single_resolution import Resolver

    client, *_ = farm
    assert client.put(ROOT + "/settings", json={"allow_private": True}).status_code == 200
    monkeypatch.setattr(webhook_utils, "configured_service_ports", lambda: {5432})
    monkeypatch.setattr(webhook_utils, "own_service_ports", lambda: {8000})
    monkeypatch.setattr(webhook_utils, "own_interface_addresses", lambda: {"10.0.0.2"})
    for target in ("http://10.0.0.8:5432", "http://10.0.0.2:8000"):
        assert client.post(HOOKS, json={**DRAFT, "target_url": target}).status_code == 400
        with pytest.raises(webhook_utils.WebhookSSRFError):
            webhook_utils._resolve_and_pin(target, allow_hook_private=True)
    Resolver(monkeypatch, ("10.0.0.3", "10.0.0.2"))
    with pytest.raises(webhook_utils.WebhookSSRFError):
        webhook_utils.safe_post("http://example.test:8000", allow_hook_private=True)


@pytest.mark.parametrize("allow_private", [True, False])
def test_itar_hook_save_rejects_own_service_regardless_of_setting(farm, monkeypatch, allow_private):
    client, *_ = farm
    monkeypatch.setenv("ODIN_ITAR_MODE", "1")
    monkeypatch.setattr(webhook_utils, "configured_service_ports", lambda: {5432})
    assert client.put(ROOT + "/settings", json={"allow_private": allow_private}).status_code == 200
    target = "http://10.0.0.8:5432"
    assert client.post(HOOKS, json={**DRAFT, "target_url": target}).status_code == 400
    with pytest.raises(webhook_utils.WebhookSSRFError):
        webhook_utils.safe_post(target, allow_hook_private=allow_private)


def test_reenable_retires_pending_rows_of_previously_disabled_hook(farm):
    client, engine, *_ = farm
    hook_id = create(client)["id"]
    url = f"{HOOKS}/{hook_id}"
    client.post(url + "/test")
    # Simulate a hook disabled before pending deliveries were retired on disable.
    with engine.begin() as db:
        db.execute(update(hooks).where(hooks.c.id == hook_id).values(is_enabled=False))
    assert client.patch(url, json={"is_enabled": True}).status_code == 200
    row, = records(engine)
    assert (row["status"], row["last_error"]) == ("failed", "The hook was disabled.")


def test_committed_two_minute_lease_fences_stale_result(farm, monkeypatch):
    client, engine, *_ = farm
    identifier = client.post(f"{HOOKS}/{create(client)['id']}/test").json()["id"]
    lease = []

    def replace_claim(*args, **kwargs):
        with engine.begin() as db:
            row = db.execute(select(deliveries)).one()
            lease.append((row.attempts, row.next_attempt_at.replace(tzinfo=timezone.utc)))
            db.execute(update(deliveries).values(attempts=row.attempts + 1))
        return SimpleNamespace(status_code=204)

    monkeypatch.setattr(automation_sender, "safe_post", replace_claim)
    start = datetime.now(timezone.utc)
    automation_sender.send_one(engine, identifier)
    assert lease[0][0] == 1 and 119 < (lease[0][1] - start).total_seconds() < 121
    row, = records(engine)
    assert row["attempts"] == 2 and row["status"] == "pending"


def test_hook_deadline_stops_trickling_headers_and_records_timeout(farm, monkeypatch):
    import asyncio
    import httpx

    client, engine, *_ = farm
    identifier = client.post(f"{HOOKS}/{create(client)['id']}/test").json()["id"]
    with engine.begin() as db:
        db.execute(update(hooks).values(target_url=crypto.encrypt("https://8.8.8.8/hook")))
    received = bytearray()
    status_headers = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"

    async def trickle(request):
        for byte in status_headers:
            received.append(byte)
            await asyncio.sleep(0.01)
        return httpx.Response(200)

    async_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: async_client(transport=httpx.MockTransport(trickle), **kw))
    monkeypatch.setattr(httpx, "Client", Mock(side_effect=AssertionError("unexpected synchronous request")))
    monkeypatch.setattr(automation_sender, "SEND_DEADLINE_SECONDS", 0.15)
    automation_sender.send_one(engine, identifier)
    row, = records(engine)
    assert 0 < len(received) < len(status_headers) and row["status"] == "pending"
    assert row["last_error"] == "The destination took too long to respond."


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_delete_returns_during_send(farm, native_engine, monkeypatch):
    from threading import Event
    from core.db import get_db

    client, *_ = farm
    engine = native_engine
    bootstrap_database(engine)

    def session():
        with Session(engine) as db:
            yield db

    client.app.dependency_overrides[get_db] = session
    with engine.begin() as db:
        hook = db.scalar(insert(hooks).values(name="Farm", target_url=crypto.encrypt(DRAFT["target_url"]),
                         secret=crypto.encrypt("example"), events=[]).returning(hooks.c.id))
        identifier = automation_hooks.enqueue(db, hook, automation_hooks.occurrence("test", None, "info"))
    started, release = Event(), Event()

    def post(*args, **kwargs):
        started.set()
        release.wait(8)
        return SimpleNamespace(status_code=204)

    monkeypatch.setattr(automation_sender, "safe_post", post)
    with ThreadPoolExecutor(2) as pool:
        sender = pool.submit(automation_sender.send_one, engine, identifier)
        try:
            assert started.wait(3)
            response = pool.submit(client.delete, f"{HOOKS}/{hook}").result(timeout=2)
            assert response.status_code == 204
        finally:
            release.set()
        sender.result(timeout=3)
    assert records(engine) == []
