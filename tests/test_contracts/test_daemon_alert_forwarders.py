"""Alerts must reach live pages and MQTT even without the API lifespan."""
import json
from time import monotonic
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text

from core import db as core_db, event_bus, ws_hub
from core.base import AlertSeverity, AlertType
from core.database_config import create_database_engine
from core.interfaces.event_bus import Event
from core.system_config_values import write_config_text
from modules import notifications
from modules.notifications import alert_dispatch, alert_dispatcher, mqtt_republish, quiet_hours, recipient_policy
from tests.test_contracts.test_cert_E_notif_quiet import prefs
from tests.test_contracts.test_first_layer_done_alert import (
    both_databases, disposable_postgres, native_engine, pg_engine, restart_db,
)


@pytest.fixture
def bus(monkeypatch):
    fresh = event_bus.InMemoryEventBus()
    monkeypatch.setattr(event_bus, "_bus", fresh)
    monkeypatch.setattr(mqtt_republish, "_config_cache", None)
    monkeypatch.setattr(mqtt_republish, "_config_ts", 0)
    monkeypatch.setattr(mqtt_republish, "_publish", Mock())
    return fresh


def live_alerts(db):
    rows = db.scalars(text("SELECT data FROM ws_events WHERE event_type='alert_new' ORDER BY id"))
    return [json.loads(row) for row in rows]


def send(title):
    alert_dispatch.dispatch_alert("bed_cooled", "info", title, printer_id=9)


@both_databases
@pytest.mark.parametrize("path", ["daemon", "staged"])
def test_fresh_bus_forwards_to_in_app_recipients(restart_db, bus, path):
    prefs(restart_db, 1, "bed_cooled")
    prefs(restart_db, 2, "bed_cooled", in_app=False)
    if path == "daemon":
        send("Bed ready")
    else:
        alert_dispatcher.dispatch_alert(restart_db, AlertType.BED_COOLED, AlertSeverity.INFO,
                                        "Bed ready", printer_id=9)
    [row] = live_alerts(restart_db)
    assert row["data"]["title"] == "Bed ready"
    assert row["_audience"]["user_ids"] == [1]


@both_databases
def test_once_per_dispatch_with_and_without_api_subscribers(restart_db, bus, monkeypatch):
    prefs(restart_db, 1, "bed_cooled")
    handler = Mock(wraps=mqtt_republish._on_alert_dispatched)
    monkeypatch.setattr(mqtt_republish, "_on_alert_dispatched", handler)
    # Only so the global is restored afterwards: subscribe_to_bus below assigns the real set.
    monkeypatch.setattr(ws_hub, "_TRANSLATED_EVENTS", frozenset())
    send("First monitor alert")
    send("Second monitor alert")

    api_bus = event_bus.InMemoryEventBus()
    monkeypatch.setattr(event_bus, "_bus", api_bus)
    ws_hub.subscribe_to_bus(api_bus)
    notifications.register_subscribers(api_bus)
    send("First API alert")
    send("Second API alert")
    assert "notifications.alert_dispatched" in ws_hub._TRANSLATED_EVENTS
    # The staged path on the same bus: still one row and one MQTT call per alert.
    alert_dispatcher.dispatch_alert(restart_db, AlertType.BED_COOLED, AlertSeverity.INFO,
                                    "Staged API alert", printer_id=9)
    titles = ["First monitor alert", "Second monitor alert", "First API alert", "Second API alert",
              "Staged API alert"]
    assert [row["data"]["title"] for row in live_alerts(restart_db)] == titles
    assert [call.args[0].data["title"] for call in handler.call_args_list] == titles


@both_databases
def test_daemon_mqtt_respects_exclusions_and_disabled_config(restart_db, bus, monkeypatch):
    db = restart_db
    write_config_text(db, "mqtt_republish_enabled", "true")
    write_config_text(db, "mqtt_republish_host", "broker.invalid")
    prefs(db, 1, "bed_cooled")
    send("Bed ready")
    publish = mqtt_republish._publish
    publish.assert_called_once()
    topic, payload = publish.call_args.args
    assert (topic, payload["title"]) == ("alerts", "Bed ready")
    publish.reset_mock()
    kind = "notifications.alert_dispatched"
    data = {"alert_type": "bed_cooled", "printer_id": 9, "title": "Bed ready"}
    bus.publish(Event(kind, "notifications", {**data, "alert_type": "first_layer_done"}))
    bus.publish(Event(kind, "notifications", {**data, "_skip_mqtt": True}))
    publish.assert_not_called()

    write_config_text(db, "mqtt_republish_enabled", "false")
    db.commit()
    monkeypatch.setattr(mqtt_republish, "_config_cache", None)
    scope, quiet = Mock(), Mock()
    monkeypatch.setattr(recipient_policy, "resolve_alert_scope", scope)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", quiet)
    bus.publish(Event(kind, "notifications", data))
    publish.assert_not_called()
    scope.assert_not_called()
    quiet.assert_not_called()


@both_databases
def test_unread_printer_error_does_not_forward_twice(restart_db, bus):
    restart_db.execute(text("UPDATE users SET is_active=FALSE WHERE id<>1"))
    prefs(restart_db, 1, "printer_error")
    for _ in range(2):
        alert_dispatch.dispatch_alert("printer_error", "warning", "Camera stopped", "Check camera",
                                      printer_id=9, metadata={"kind": "camera_frozen"})
    assert [row["data"]["title"] for row in live_alerts(restart_db)] == ["Camera stopped"]


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_monitor_commits_before_second_connection_writes_event(restart_db, bus, monkeypatch):
    prefs(restart_db, 1, "bed_cooled")
    monitor = create_database_engine(restart_db.get_bind().url, role="monitor")
    monkeypatch.setattr(core_db, "engine", monitor)
    writers = {}

    @event.listens_for(monitor, "before_cursor_execute")
    def track_writes(conn, cursor, statement, *args):
        for table in ("alerts", "ws_events"):
            if statement.lstrip().startswith(f"INSERT INTO {table} "):
                writers[table] = conn.connection.driver_connection

    try:
        started = monotonic()
        send("Bed ready")
        assert monotonic() - started < 2
        assert [row["data"]["title"] for row in live_alerts(restart_db)] == ["Bed ready"]
        assert writers["alerts"] is not writers["ws_events"]
    finally:
        monitor.dispose()
