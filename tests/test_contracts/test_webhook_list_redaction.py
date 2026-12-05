"""Installation webhooks are usable for delivery without disclosing their stored destinations."""
from unittest.mock import Mock

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from modules.notifications.routes import webhooks
from tests.test_contracts.test_api_token_delegation_behavior import token_client
from tests.test_contracts.test_cert_E_notif_channels import admin_api, notif_env, signed_license
from tests.test_contracts.test_education_classes_migration import native_engine
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_idempotency_postgres import pg_engine

pytestmark = pytest.mark.parametrize(
    "native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True
)


@pytest.fixture
def review_db(native_engine, monkeypatch):
    # The SQL helpers pick their dialect from a process-wide flag set at import; match it to this engine.
    from core import db_compat
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    with review_session(native_engine) as db:
        yield db


def create(client, kind, value):
    response = client.post("/webhooks", json={"name": kind, "webhook_type": kind, "url": value})
    assert response.status_code == 200


@pytest.mark.parametrize("kind,value,destination,markers", [
    ("discord", "https://discord.com/api/webhooks/hook-id/dsc-key", "https://discord.com", ("hook-id", "dsc-key")),
    ("slack", "https://hooks.slack.com/services/team-id/slk-key", "https://….slack.com", ("team-id", "slk-key", "hooks")),
    # A random subdomain can be the whole credential (hosted trigger services).
    ("generic", "https://evt9k.m.trigger.test", "https://….m.trigger.test", ("evt9k",)),
    ("generic", "https://alerts.भारत/hook-p", "https://alerts.भारत", ("hook-p",)),
    ("generic", "http://93.184.216.34:8080/ip-path", "http://93.184.216.34", ("ip-path", "8080")),
    ("generic", "https://g-user:g-pass@hooks.test:8443/g-path?q=g-query#g-frag", "https://hooks.test",
     ("g-user", "g-pass", "g-path", "g-query", "g-frag", "8443")),
    ("ntfy", "https://ntfy.sh/my-topic", "https://ntfy.sh", ("my-topic",)),
    ("gotify", "https://alerts.test:8443/g-prefix|app-key", "https://alerts.test:8443", ("g-prefix", "app-key")),
    ("telegram", "bot-key|@grp_tail", "Telegram chat …tail", ("bot-key", "@grp")),
    ("pushover", "user-key|push-key", "Pushover", ("user-key", "push-key")),
    ("whatsapp", "981727|+123456789|wa-key", "WhatsApp …6789",
     ("981727", "+12345", "wa-key")),
])
def test_list_exposes_only_the_display_destination(admin_api, kind, value, destination, markers):
    create(admin_api, kind, value)
    response = admin_api.get("/webhooks")
    assert response.status_code == 200
    row, = response.json()
    assert row["destination"] == destination and row["has_credentials"] is True
    assert "url" not in row
    assert all(marker not in response.text for marker in (*markers, value))
    if kind == "gotify":
        assert row["has_token"] is True


def test_bad_rows_do_not_hide_other_destinations(admin_api, notif_env):
    other_key = Fernet(Fernet.generate_key()).encrypt(b"old-key").decode()
    bad = [
        ("generic", other_key), ("generic", "http://[oops"), ("ntfy", "https://hooks.test:bad"),
        ("gotify", "https://alerts.test/no-key"), ("telegram", "bad-key"), ("pushover", "bad|key|x"),
        ("whatsapp", "bad|123|x"), ("discord", "http://bad|host"), ("slack", "ftp://hooks.test"),
    ]
    rows = [(kind, value, None) for kind, value in bad] + [
        ("generic", "http://[2001:db8::1]:8080/old-path", "http://[2001:db8::1]"),
        ("telegram", " bot-key|@old_tail ", "Telegram chat …tail"),
    ]
    for index, (kind, value, _) in enumerate(rows):
        notif_env.execute(text("INSERT INTO webhooks(name, webhook_type, url) VALUES (:name, :kind, :value)"),
                          {"name": str(index), "kind": kind, "value": value})
    notif_env.commit()
    response = admin_api.get("/webhooks")
    assert response.status_code == 200
    listed = {row["name"]: row for row in response.json()}
    assert len(listed) == len(rows)
    for index, (kind, value, destination) in enumerate(rows):
        row = listed[str(index)]
        assert row["destination"] == (destination or "(stored value unreadable)")
        assert row["has_credentials"] is (destination is not None)
        assert value not in response.text
        if kind == "gotify":
            assert row["has_token"] is False


def test_name_only_patch_keeps_test_delivery_destination(admin_api, monkeypatch):
    value = "https://hooks.test/keep-path?k=keep-key"
    create(admin_api, "generic", value)
    row, = admin_api.get("/webhooks").json()
    path = f"/webhooks/{row['id']}"
    assert admin_api.patch(path, json={"name": "Renamed"}).status_code == 200
    post = Mock(return_value=httpx.Response(200))
    monkeypatch.setattr(webhooks, "safe_post", post)
    assert admin_api.post(path + "/test").json()["success"] is True
    assert post.call_args.args == (value,)
    assert post.call_count == 1


def test_read_only_admin_token_can_list_without_credentials(token_client, admin_api, notif_env):
    client, issue = token_client
    client.app.include_router(webhooks.router, prefix="/api")
    notif_env.execute(text("UPDATE users SET group_id=NULL WHERE id=3"))
    notif_env.commit()
    create(admin_api, "pushover", "read-user|read-key")
    response = client.get("/api/webhooks", headers=issue(["read"]))
    assert response.status_code == 200
    row, = response.json()
    assert row["destination"] == "Pushover" and row["has_credentials"] is True and "url" not in row
    assert "read-key" not in response.text and "read-user" not in response.text
