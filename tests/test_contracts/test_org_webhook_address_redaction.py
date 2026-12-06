"""Organisation settings never disclose the stored webhook address while preserving delivery."""
import json
import secrets
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.base import AlertSeverity, AlertType
from modules.notifications import alert_dispatcher
from modules.organizations import routes as org_routes
from modules.organizations.services import OrgSettingsService
from tests.test_contracts.test_cert_E_notif_channels import notif_env, signed_license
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


@pytest.fixture
def org_env(notif_env, signed_license, monkeypatch):
    from core.registry import registry
    signed_license(tier="education", features=[])
    monkeypatch.setitem(registry._providers, "OrgSettingsProvider", OrgSettingsService())
    return notif_env


@pytest.fixture
def org_api(org_env):
    from core.db import get_db
    from core.dependencies import get_current_user

    app = FastAPI()
    app.include_router(org_routes.router)

    def session():
        with Session(org_env.get_bind()) as db:
            yield db

    identity = {"id": 3, "username": "admin", "role": "admin", "group_id": None}
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = lambda: identity
    with TestClient(app) as client:
        yield client, identity


@pytest.mark.parametrize("kind,value,destination,markers", [
    ("discord", "https://discord.com/api/webhooks/hook-id/dsc-key", "https://discord.com", ("hook-id", "dsc-key")),
    ("slack", "https://hooks.slack.com/services/team-id/slk-key", "https://….slack.com", ("team-id", "slk-key", "hooks")),
    ("generic", "https://evt9k.m.trigger.test/p-1", "https://….m.trigger.test", ("evt9k", "p-1")),
    ("generic", "https://g-user:g-pass@hooks.test:8443/g-path?q=g-query#g-frag", "https://hooks.test",
     ("g-user", "g-pass", "g-path", "g-query", "g-frag", "8443")),
    ("ntfy", "https://ntfy.sh/my-topic", "https://ntfy.sh", ("my-topic",)),
    ("telegram", "bot-key|@grp_tail", "Telegram chat …tail", ("bot-key", "@grp")),
])
@pytest.mark.parametrize("caller_group", [None, 1])
def test_get_redacts_webhook_address_for_kinds_and_admins(
    org_api, kind, value, destination, markers, caller_group
):
    client, identity = org_api
    identity["group_id"] = caller_group

    put = client.put("/orgs/1/settings", json={"webhook_type": kind, "webhook_url": value})
    assert put.status_code == 200, put.text
    put_body = put.json()
    assert put_body["webhook_url"] is None
    assert put_body["webhook_url_set"] is True
    assert put_body["webhook_destination"] == destination
    assert all(marker not in put.text for marker in (*markers, value))

    get = client.get("/orgs/1/settings")
    assert get.status_code == 200, get.text
    body = get.json()
    assert body["webhook_url"] is None
    assert body["webhook_url_set"] is True
    assert body["webhook_destination"] == destination
    assert all(marker not in get.text for marker in (*markers, value))


@pytest.fixture
def scoped_token_client(org_env, monkeypatch):
    from core.auth import hash_password
    from core.db import get_db

    monkeypatch.delenv("API_KEY", raising=False)
    app = FastAPI()
    app.include_router(org_routes.router, prefix="/api")

    def session():
        with Session(org_env.get_bind()) as db:
            yield db

    app.dependency_overrides[get_db] = session

    def issue(scopes):
        raw = "odin_" + secrets.token_urlsafe(32)
        org_env.execute(
            text(
                "INSERT INTO api_tokens(user_id, name, token_hash, token_prefix, scopes) "
                "VALUES (3, 'Org test token', :hash, :prefix, :scopes)"
            ),
            {"hash": hash_password(raw), "prefix": raw[:10], "scopes": json.dumps(scopes)},
        )
        org_env.commit()
        return {"X-API-Key": raw}

    with TestClient(app) as client:
        yield client, issue


@pytest.mark.parametrize("caller_group", [None, 1])
def test_read_only_token_reads_redacted_org_settings(scoped_token_client, org_env, caller_group):
    client, issue = scoped_token_client
    org_env.execute(text("UPDATE users SET group_id = :gid WHERE id = 3"), {"gid": caller_group})
    org_env.commit()

    value = "https://hooks.slack.com/services/t-1/b-1/ro-key"
    write_resp = client.put(
        "/api/orgs/1/settings",
        json={"webhook_type": "slack", "webhook_url": value},
        headers=issue(["write"]),
    )
    assert write_resp.status_code == 200, write_resp.text

    ro_headers = issue(["read"])
    read_resp = client.get("/api/orgs/1/settings", headers=ro_headers)
    assert read_resp.status_code == 200, read_resp.text
    body = read_resp.json()
    assert body["webhook_url"] is None
    assert body["webhook_url_set"] is True
    assert body["webhook_destination"] == "https://….slack.com"
    assert all(marker not in read_resp.text for marker in ("ro-key", "hooks", "t-1", value))

    # A read-only token still cannot modify org settings.
    denied = client.put("/api/orgs/1/settings", json={"quiet_hours_enabled": True}, headers=ro_headers)
    assert denied.status_code == 403


def test_unset_and_unreadable_stored_webhook_values(org_api, org_env):
    client, _ = org_api

    empty = client.get("/orgs/1/settings")
    assert empty.status_code == 200
    body = empty.json()
    assert body["webhook_url"] is None
    assert body["webhook_url_set"] is False
    assert body["webhook_destination"] is None

    other_key = Fernet(Fernet.generate_key()).encrypt(b"old-key").decode()
    bad_cases = [
        ("generic", other_key),
        ("generic", "http://[oops"),
        ("slack", "ftp://hooks.test/p"),
        ("ntfy", "https://hooks.test:bad"),
        ("telegram", "bad-key"),
    ]
    for kind, raw_value in bad_cases:
        org_env.execute(
            text("UPDATE groups SET settings_json = :s WHERE id = 1"),
            {"s": json.dumps({"webhook_type": kind, "webhook_url": raw_value})},
        )
        org_env.commit()
        response = client.get("/orgs/1/settings")
        assert response.status_code == 200
        data = response.json()
        assert data["webhook_url"] is None
        assert data["webhook_url_set"] is True
        assert data["webhook_destination"] == "(stored value unreadable)"
        assert raw_value not in response.text


def test_put_absent_null_clear_and_replace_semantics(org_api, org_env):
    client, _ = org_api
    first = "https://hooks.slack.com/services/t-1/b-1/k-one"
    second = "https://discord.com/api/webhooks/h-2/k-two"

    assert client.put("/orgs/1/settings", json={"webhook_type": "slack", "webhook_url": first}).status_code == 200

    # Key absent keeps stored address.
    resp = client.put("/orgs/1/settings", json={"quiet_hours_enabled": True})
    assert resp.status_code == 200
    assert org_routes._get_org_settings(org_env, 1)["webhook_url"] == first
    assert client.get("/orgs/1/settings").json()["webhook_destination"] == "https://….slack.com"

    # Explicit null keeps stored address.
    resp = client.put("/orgs/1/settings", json={"webhook_url": None, "quiet_hours_start": "21:00"})
    assert resp.status_code == 200
    assert org_routes._get_org_settings(org_env, 1)["webhook_url"] == first
    assert client.get("/orgs/1/settings").json()["webhook_url_set"] is True

    # New non-empty value replaces stored address.
    resp = client.put("/orgs/1/settings", json={"webhook_type": "discord", "webhook_url": second})
    assert resp.status_code == 200
    assert org_routes._get_org_settings(org_env, 1)["webhook_url"] == second
    after_replace = client.get("/orgs/1/settings").json()
    assert after_replace["webhook_url"] is None
    assert after_replace["webhook_url_set"] is True
    assert after_replace["webhook_destination"] == "https://discord.com"

    # Empty string clears stored address.
    resp = client.put("/orgs/1/settings", json={"webhook_url": ""})
    assert resp.status_code == 200
    assert org_routes._get_org_settings(org_env, 1)["webhook_url"] is None
    after_clear = client.get("/orgs/1/settings").json()
    assert after_clear["webhook_url"] is None
    assert after_clear["webhook_url_set"] is False
    assert after_clear["webhook_destination"] is None


def test_org_alert_still_delivers_after_unrelated_settings_save(org_api, org_env, monkeypatch):
    client, _ = org_api
    stored_url = "https://hooks.test/org-p?k=k-dlv"
    assert client.put("/orgs/1/settings", json={"webhook_type": "generic", "webhook_url": stored_url}).status_code == 200

    # Save unrelated settings without webhook_url (as the web form does) and with webhook_url=None.
    assert client.put("/orgs/1/settings", json={"default_filament_type": "PETG", "webhook_type": "generic"}).status_code == 200
    assert client.put("/orgs/1/settings", json={"default_filament_color": "Blue", "webhook_url": None}).status_code == 200

    # Confirm audit log records org_settings_updated with no address.
    audit_rows = org_env.execute(
        text("SELECT action, details FROM audit_logs WHERE action = 'org_settings_updated'")
    ).fetchall()
    assert len(audit_rows) >= 3
    assert all("k-dlv" not in (row.details or "") and stored_url not in (row.details or "") for row in audit_rows)

    post = Mock(return_value=httpx.Response(200))
    monkeypatch.setattr(alert_dispatcher, "safe_post", post)
    monkeypatch.setattr(
        alert_dispatcher,
        "threading",
        SimpleNamespace(Thread=lambda target, daemon=True: Mock(start=target)),
    )

    alert_dispatcher.dispatch_alert(
        org_env,
        AlertType.PRINT_FAILED,
        AlertSeverity.CRITICAL,
        "Print failed",
        "Stopped",
        printer_id=9,
    )
    assert post.call_count == 1
    assert post.call_args.args == (stored_url,)


def test_type_only_change_revalidates_stored_destination_atomically(org_api, org_env):
    client, _ = org_api
    slack_url = "https://hooks.slack.com/services/t-1/b-1/k-val"
    assert client.put("/orgs/1/settings", json={"webhook_type": "slack", "webhook_url": slack_url}).status_code == 200

    # Compatible type-only change (slack -> discord) keeps the stored address.
    ok = client.put("/orgs/1/settings", json={"webhook_type": "discord"})
    assert ok.status_code == 200
    assert org_routes._get_org_settings(org_env, 1)["webhook_url"] == slack_url
    assert org_routes._get_org_settings(org_env, 1)["webhook_type"] == "discord"

    # Incompatible type-only change (discord URL -> telegram) fails 400 and saves nothing.
    for payload in (
        {"webhook_type": "telegram", "quiet_hours_enabled": True},
        {"webhook_type": "telegram", "webhook_url": None, "quiet_hours_enabled": True},
        {"webhook_type": "gotify", "quiet_hours_enabled": True},
    ):
        failed = client.put("/orgs/1/settings", json=payload)
        assert failed.status_code == 400
        current = org_routes._get_org_settings(org_env, 1)
        assert current["webhook_type"] == "discord"
        assert current["webhook_url"] == slack_url
        assert current["quiet_hours_enabled"] is False

    # Store a Telegram credential; type-only change to a URL kind fails 400 and saves nothing.
    tg_cred = "bot-1|@grp_ok"
    assert client.put("/orgs/1/settings", json={"webhook_type": "telegram", "webhook_url": tg_cred}).status_code == 200
    bad_url_kind = client.put("/orgs/1/settings", json={"webhook_type": "discord", "quiet_hours_enabled": True})
    assert bad_url_kind.status_code == 400
    current = org_routes._get_org_settings(org_env, 1)
    assert current["webhook_type"] == "telegram"
    assert current["webhook_url"] == tg_cred
    assert current["quiet_hours_enabled"] is False

    # Clearing while changing type succeeds.
    cleared = client.put("/orgs/1/settings", json={"webhook_type": "discord", "webhook_url": ""})
    assert cleared.status_code == 200
    current = org_routes._get_org_settings(org_env, 1)
    assert current["webhook_type"] == "discord"
    assert current["webhook_url"] is None


def test_non_text_webhook_type_is_refused_and_a_stored_one_cannot_break_reads(org_api, org_env):
    client, _ = org_api
    address = "https://hooks.slack.com/services/t-1/b-1/k-one"
    assert client.put("/orgs/1/settings", json={"webhook_type": "slack", "webhook_url": address}).status_code == 200
    assert client.put("/orgs/1/settings", json={"webhook_type": 42, "webhook_url": None}).status_code == 422
    assert org_routes._get_org_settings(org_env, 1)["webhook_type"] == "slack"
    # A row written by an older build with a non-text kind still reads without an error or a leak.
    stored = json.loads(org_env.execute(text("SELECT settings_json FROM groups WHERE id=1")).scalar())
    stored["webhook_type"] = 42
    org_env.execute(text("UPDATE groups SET settings_json=:s WHERE id=1"), {"s": json.dumps(stored)})
    org_env.commit()
    read = client.get("/orgs/1/settings")
    assert read.status_code == 200 and "k-one" not in read.text and read.json()["webhook_url_set"] is True
