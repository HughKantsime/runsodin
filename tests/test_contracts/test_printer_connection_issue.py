"""Connection evidence from simulated Bambu sessions through the offline UI and alerts."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from core import crypto, db_utils
from core.db import get_db
from core.dependencies import get_current_user
from modules.printers.connection_reasons import AUTH
from modules.printers.models import Printer
from modules.printers.monitors import mqtt_printer
from modules.printers.telemetry import feature_flag
from modules.printers.telemetry.bambu.adapter import BambuTelemetryAdapter
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_printer_offline_alerts import check, local_lock, seen
from tests.test_contracts.test_temperature_alerts import add_printer, alerts, execute, farm


@pytest.fixture
def printer(review_db, monkeypatch):
    monkeypatch.setattr(db_utils, "engine", review_db.get_bind())
    review_db.add(Printer(id=199, name="Synthetic", api_type="bambu", gcode_state="OFFLINE"))
    review_db.commit()
    return review_db


def stored(db):
    return db.execute(text("SELECT connection_issue,connection_issue_at FROM printers WHERE id=199")).one()


def test_record_only_changes_and_clear(printer, caplog):
    from modules.printers.monitors import connection_issue
    printer.execute(text("""CREATE TRIGGER reject_repeat BEFORE UPDATE OF connection_issue ON printers
                            WHEN NEW.connection_issue IS OLD.connection_issue
                            BEGIN SELECT RAISE(ABORT, 'repeat'); END"""))
    printer.commit()
    assert connection_issue.record(199, AUTH) is True
    reason, at = stored(printer)
    assert reason == AUTH and at
    assert connection_issue.record(199, AUTH) is True
    assert stored(printer) == (AUTH, at)
    connection_issue.record(199, "no_free_slot")
    assert stored(printer)[0] == "no_free_slot"
    assert connection_issue.clear(199) is True
    assert stored(printer) == (None, None)
    assert connection_issue.clear(199) is True
    assert not caplog.records
    connection_issue.record(199, AUTH)
    connection_issue.record(199, "unreachable")
    assert stored(printer) == (None, None)


def test_database_error_is_safe(monkeypatch, caplog):
    from modules.printers.monitors import connection_issue

    def broken():
        raise RuntimeError("private details")

    monkeypatch.setattr(connection_issue, "get_db", broken)
    assert connection_issue.record(199, AUTH) is False
    assert connection_issue.on_failure(199, AUTH) is False
    assert connection_issue.on_failure(199, "unreachable") is False
    assert connection_issue.on_failure(199, "unknown") is True
    assert caplog.records and caplog.records[-1].levelname == "WARNING"
    assert "private details" not in caplog.text


@pytest.fixture
def monitor(printer, monkeypatch):
    instance = mqtt_printer.PrinterMonitor(199, "Synthetic", "127.0.0.1", "synthetic", "")
    monkeypatch.setattr(instance, "_recover_orphaned_jobs", lambda: None)
    return instance


def test_legacy_refusal_and_recovery(printer, monitor, monkeypatch):
    monkeypatch.setattr(feature_flag, "is_v2_enabled", lambda: False)
    answers = iter([False, True])
    monkeypatch.setattr(mqtt_printer, "BambuPrinter",
                        lambda **kw: SimpleNamespace(connect=lambda: next(answers), connect_failure=AUTH))
    assert not monitor.connect()
    assert stored(printer)[0] == AUTH
    assert monitor.connect()
    assert stored(printer) == (None, None)


def test_legacy_automatic_reconnect(printer, monitor, monkeypatch):
    monkeypatch.setattr(feature_flag, "is_v2_enabled", lambda: False)
    monkeypatch.setattr(mqtt_printer.BambuPrinter, "connect", lambda self: True)
    assert monitor.connect()
    adapter = monitor._bambu
    adapter._client = SimpleNamespace(subscribe=lambda topic: None)
    monkeypatch.setattr(adapter, "request_full_status", lambda: None)
    adapter._on_connect(adapter._client, None, {}, 5)
    assert stored(printer)[0] == AUTH
    adapter._on_connect(adapter._client, None, {}, 0)
    assert stored(printer) == (None, None)


@pytest.mark.parametrize("code, expected", [(5, AUTH), (134, AUTH), (3, None)])
def test_v2_late_refusal_disconnect_and_recovery(printer, monitor, monkeypatch, code, expected):
    monkeypatch.setattr(feature_flag, "is_v2_enabled", lambda: True)
    monkeypatch.setattr(BambuTelemetryAdapter, "start", lambda self: None)
    printer.execute(text("UPDATE printers SET connection_issue='no_free_slot' WHERE id=199"))
    printer.commit()
    assert monitor.connect()
    assert stored(printer)[0] == "no_free_slot"
    adapter = monitor._v2_adapter
    client = SimpleNamespace(subscribe=lambda *args, **kwargs: None)
    adapter._on_connect(client, None, {}, code)
    adapter._on_disconnect(client, None)
    assert stored(printer)[0] == expected
    adapter._on_connect(client, None, {}, 0)
    assert stored(printer) == (None, None)
    monitor.disconnect()
    adapter._on_connect(client, None, {}, 5)
    assert stored(printer) == (None, None)


@pytest.fixture
def client(printer, monkeypatch):
    from modules.printers import routes_crud
    from modules.jobs import scheduler_routes
    monkeypatch.setenv("ENCRYPTION_KEY", crypto.generate_key())
    app = FastAPI()
    app.include_router(routes_crud.router)
    app.include_router(scheduler_routes.router)

    def session():
        with Session(printer.get_bind()) as db:
            yield db

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[get_current_user] = lambda: dict(id=3, role="admin", group_id=None)
    monkeypatch.setattr(routes_crud, "_check_ssrf_blocklist", lambda host: [host])
    printer.execute(text("UPDATE printers SET slot_count=4 WHERE slot_count IS NULL"))
    printer.execute(text("UPDATE printers SET connection_issue='auth',connection_issue_at=CURRENT_TIMESTAMP WHERE id=199"))
    printer.commit()
    return TestClient(app)


def test_offline_only_in_list_detail_and_timeline(client, printer):
    for expected in (AUTH, None):
        detail = client.get("/printers/199").json()
        listing = client.get("/printers").json()
        timeline = client.get("/timeline").json()["printers"]
        for row in (detail, next(p for p in listing if p["id"] == 199), next(p for p in timeline if p["id"] == 199)):
            assert row["connection_issue"] == expected
            assert "connection_issue_at" not in row
        printer.execute(text("UPDATE printers SET gcode_state='IDLE',last_seen=CURRENT_TIMESTAMP WHERE id=199"))
        printer.commit()
    assert stored(printer)[0] == AUTH


@pytest.mark.parametrize("change", [{"api_key": "replacement"}, {"api_host": "192.0.2.1"}])
def test_patch_clears_only_on_connection_changes(client, printer, change):
    assert client.patch("/printers/199", json={"nickname": "Desk"}).json()["connection_issue"] == AUTH
    assert stored(printer)[1]
    assert client.patch("/printers/199", json=change).json()["connection_issue"] is None
    assert stored(printer) == (None, None)
    printer.execute(text("UPDATE printers SET connection_issue='auth' WHERE id=199"))
    printer.commit()
    assert client.patch("/printers/199", json=change).json()["connection_issue"] == AUTH


@pytest.mark.parametrize("reason, advice", [
    (AUTH, "The printer refused ODIN's sign-in. Check its access code or API key in ODIN."),
    ("no_free_slot", "The printer has no free connection for ODIN."),
])
def test_offline_alert_advice(farm, local_lock, reason, advice):
    add_printer(farm, 1, "Desk")
    seen(farm, state="OFFLINE")
    execute(farm, "UPDATE printers SET connection_issue=:issue WHERE id=1", issue=reason)
    assert check(farm, 3600) == 1
    assert alerts(farm)[0]["message"].endswith(advice)
