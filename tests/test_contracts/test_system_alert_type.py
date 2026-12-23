"""Administrator delivery, list and destination selection for system alerts."""
import json
from contextlib import closing
from importlib import import_module
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from core.base import AlertSeverity, AlertType
from modules.notifications import alert_dispatcher, channels
from modules.system.backup_failure_alerts import stage_admin_alert
from tests.test_contracts.test_cert_E_notif_channels import notif_env, review_db, signed_license
from tests.test_contracts.test_cert_E_notif_wire import wire_app
from tests.test_contracts.test_db_alerts_quiet_hours import Clock, NIGHT, phones
from tests.test_contracts.test_queue_maintenance_external_alerts import _queue_workers, _set_prefs


@pytest.mark.parametrize("kind", ["disk_space_low", "backup_failed", "database_integrity"])
def test_system_alert_reaches_muted_admin_and_bypasses_quiet_hours(phones, kind):
    Clock.current = NIGHT
    with phones.factory() as db:
        _set_prefs(db, 1, "system")
        _set_prefs(db, 2, "system", in_app=False)
        plan = stage_admin_alert(db, "System warning", "Check the server.", {"kind": kind}, [1, 2])
        db.commit()
        assert plan.alert_type == AlertType.SYSTEM and plan.admin_database_alert
        assert not plan.suppress_external and plan.in_app_users == (1,)
        alert_dispatcher.deliver_staged_alert(db, plan)
        rows = db.execute(text("SELECT user_id,alert_type,severity,metadata_json FROM alerts ORDER BY user_id"))
        assert [(uid, event, severity, json.loads(meta)["kind"]) for uid, event, severity, meta in rows] == [
            (1, "system", "critical", kind), (2, "system", "critical", kind)]
    assert phones.sent == [(NIGHT, "System warning")]


def test_system_alert_list_and_partial_preference_defaults(wire_app, notif_env):
    client, user = wire_app
    uid = user["id"]
    notif_env.execute(text("UPDATE users SET group_id=NULL WHERE id=:uid"), {"uid": uid})
    _set_prefs(notif_env, uid, "print_failed")
    response = client.get("/alert-preferences")
    assert response.status_code == 200
    default, = [row for row in response.json() if row["alert_type"] == "system"]
    assert (default["in_app"], default["browser_push"], default["email"]) == (True, False, False)
    alert_dispatcher.seed_alert_preferences(notif_env, uid)
    assert notif_env.execute(text("SELECT in_app,browser_push,email FROM alert_preferences "
                                  "WHERE user_id=:uid AND alert_type='system'"), {"uid": uid}).one() == (1, 0, 0)
    stage_admin_alert(notif_env, "Low disk space", "Check disk space.", {"kind": "disk_space_low"}, [uid])
    notif_env.commit()
    for path in ("/alerts", "/alerts?alert_type=system"):
        response = client.get(path)
        assert response.status_code == 200
        row, = response.json()
        assert row["alert_type"] == "system" and row["metadata_json"]["kind"] == "disk_space_low"


def test_system_only_webhook_round_trip(wire_app):
    client, _ = wire_app
    created = client.post("/webhooks", json={
        "name": "System alerts", "url": "https://example.test/hook", "webhook_type": "generic",
        "alert_types": ["system"],
    })
    assert created.status_code == 200
    response = client.get("/webhooks")
    assert response.status_code == 200
    hook, = response.json()
    assert json.loads(hook["alert_types"]) == ["system"]


def test_system_automation_event_and_hook_round_trip(wire_app):
    from modules.notifications.routes import automation

    client, _ = wire_app
    client.app.include_router(automation.router)
    events = client.get("/automation/events")
    assert events.status_code == 200
    assert "system" in [row["event"] for row in events.json()]
    created = client.post("/automation/hooks", json={
        "target_url": "https://example.test/automation", "events": ["system"],
    })
    assert created.status_code == 201
    response = client.get(f"/automation/hooks/{created.json()['id']}")
    assert response.status_code == 200
    assert response.json()["events"] == ["system"]


def test_system_preference_round_trip(wire_app):
    client, user = wire_app
    preference = {"alert_type": "system", "in_app": False, "browser_push": True, "email": True}
    saved = client.put("/alert-preferences", json={"preferences": [preference]})
    assert saved.status_code == 200
    response = client.get("/alert-preferences")
    assert response.status_code == 200
    row, = [item for item in response.json() if item["alert_type"] == "system"]
    assert row["id"] > 0 and row["user_id"] == user["id"]
    assert {key: row[key] for key in preference} == preference


def test_upgraded_and_system_only_webhooks(notif_env, monkeypatch):
    db = notif_env
    # Global destinations only receive events from printers outside organizations.
    db.execute(text("UPDATE users SET group_id=NULL WHERE id=3"))
    db.execute(text("INSERT INTO printers(id,name,org_id) VALUES(11,'Workshop',NULL)"))
    _set_prefs(db, 3, "maintenance_overdue")
    for event in ("maintenance_overdue", "system"):
        db.execute(text("INSERT INTO webhooks(name,url,webhook_type,is_enabled,alert_types) "
                        "VALUES('Hook',:url,'generic',TRUE,:selection)"),
                   {"url": f"https://{event}.example.test", "selection": json.dumps([event])})
    import_module("core.schema.migrations.108_system_alert_type").apply(db.connection())
    db.commit()
    monkeypatch.setattr(channels, "get_db", lambda: closing(db.get_bind().raw_connection()))
    workers = _queue_workers(monkeypatch)
    post = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(channels, "safe_post", post)
    monkeypatch.setattr(alert_dispatcher, "safe_post", post)

    def deliver(plan):
        db.commit()
        alert_dispatcher.deliver_staged_alert(db, plan)
        while workers:
            workers.pop()()
        calls = sorted((call.args[0], call.kwargs["json"]["event"]) for call in post.call_args_list)
        post.reset_mock()
        return calls

    assert deliver(stage_admin_alert(db, "Backup failed", "Check backups.", {"kind": "backup_failed"}, [3])) == [
        ("https://maintenance_overdue.example.test", "system"), ("https://system.example.test", "system")]
    assert deliver(alert_dispatcher.stage_alert(
        db, AlertType.MAINTENANCE_OVERDUE, AlertSeverity.WARNING, "Maintenance due", "Check the printer.",
        printer_id=11, metadata={"kind": "maintenance_task"})) == [
        ("https://maintenance_overdue.example.test", "maintenance_overdue")]


def test_automation_and_mqtt_use_system_event(notif_env, monkeypatch):
    from core import event_bus
    from modules.notifications import mqtt_republish

    db = notif_env
    db.execute(text("UPDATE users SET group_id=NULL WHERE id=3"))
    _set_prefs(db, 3, "system")
    db.execute(text("""INSERT INTO automation_hooks(name,target_url,secret,events)
                       VALUES('Hook','https://example.test','unused','["system"]')"""))
    bus = event_bus.InMemoryEventBus()
    mqtt_republish.register_subscribers(bus)
    monkeypatch.setattr(event_bus, "get_event_bus", lambda: bus)
    monkeypatch.setattr(mqtt_republish, "engine", db.get_bind())
    monkeypatch.setattr(mqtt_republish, "_get_config", lambda: {"enabled": True})
    publish = Mock()
    monkeypatch.setattr(mqtt_republish, "_publish", publish)
    plan = stage_admin_alert(db, "Low disk space", "Check disk space.", {"kind": "disk_space_low"}, [3])
    db.commit()
    alert_dispatcher.deliver_staged_alert(db, plan)
    payload = json.loads(db.execute(text("SELECT payload FROM automation_hook_deliveries")).scalar_one())
    assert (payload["event"], payload["title"]) == ("system", "System alert")
    publish.assert_called_once()
    assert publish.call_args.args[0] == "alerts" and publish.call_args.args[1]["type"] == "system"
