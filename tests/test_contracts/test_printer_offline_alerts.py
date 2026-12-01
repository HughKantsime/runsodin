"""Fleet presence checks on a disposable database with no printer or delivery connections."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db import get_db
from core.dependencies import get_current_user
from modules.notifications import alert_dispatcher, offline_alerts, quiet_hours
from modules.notifications.routes.offline import router
from tests.test_contracts.test_temperature_alerts import BASE, add_printer, alerts, execute, farm, stamp


@pytest.fixture(autouse=True)
def local_lock(monkeypatch, tmp_path):
    from modules.system import maintenance_alerts
    monkeypatch.setattr(maintenance_alerts, "LOCK_PATH", tmp_path / "check.lock")


def seen(farm, printer=1, minute=0, state="idle"):
    execute(farm, "UPDATE printers SET last_seen=:seen,gcode_state=:state WHERE id=:id",
            seen=stamp(minute), state=state, id=printer)


def check(farm, seconds, uptime=86400):
    return offline_alerts.check(farm.factory, now=BASE + timedelta(seconds=seconds), uptime_seconds=uptime)


def test_silence_grace_recovery_and_repeat(farm):
    add_printer(farm, 1, "North")
    seen(farm)
    assert check(farm, 389) == 0
    assert check(farm, 390) == 1  # 90 seconds to go offline, then 5 minutes
    execute(farm, "DELETE FROM alerts")
    assert check(farm, 4000) == 0
    seen(farm, minute=70)
    assert check(farm, 4200) == 0
    assert check(farm, 4590) == 1
    assert len(farm.delivered) == 2


def test_explicit_disconnect_starts_grace_before_heartbeat_expiry(farm):
    add_printer(farm, 1, "North")
    seen(farm, state="OFFLINE")
    assert check(farm, 5) == check(farm, 304) == 0
    assert check(farm, 305) == 1


def test_startup_delay_and_already_alerted_after_restart(farm):
    for printer in (1, 2):
        add_printer(farm, printer, str(printer))
        seen(farm, printer)
    assert check(farm, 3600, uptime=299) == 0
    assert check(farm, 3601, uptime=300) == 2
    assert check(farm, 7200, uptime=0) == check(farm, 7500, uptime=300) == 0


def test_skip_hold_inactive_and_never_seen(farm):
    for printer in (1, 2, 3):
        add_printer(farm, printer, str(printer))
    seen(farm, 1)
    seen(farm, 2)
    execute(farm, "UPDATE printers SET is_active=false WHERE id=1")
    execute(farm, """INSERT INTO system_config(key,value) VALUES('printer.maintenance.2','{"state":"hold"}')""")
    assert check(farm, 3600) == 0
    assert not alerts(farm)


def test_severity_copy_preferences_and_quiet_digest(farm, monkeypatch):
    add_printer(farm, 1, "North", print_id=10)
    add_printer(farm, 2, "South", print_id=11, started=1)  # after last contact
    execute(farm, "UPDATE print_jobs SET started_at=:at WHERE id=10", at=stamp(0) + ".000000")
    for printer in (1, 2):
        seen(farm, printer, state="offline")
    execute(farm, "UPDATE alert_preferences SET in_app=false,browser_push=false,email=false "
                  "WHERE user_id=2 AND alert_type='printer_offline'")
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: True)
    monkeypatch.setattr(quiet_hours, "engine", farm.engine)
    assert check(farm, 3600) == 2
    north, south = sorted(alerts(farm), key=lambda a: a["printer_id"])
    assert north["severity"] == "critical" and south["severity"] == "warning"
    assert north["title"] == "North stopped reporting" and "may still be running" in north["message"]
    assert "10:00 UTC" in south["message"] and "print may" not in south["message"]
    assert all(p.suppress_external and p.in_app_users == (1,) and p.push_users == (1,) for p in farm.delivered)
    now = datetime.now(timezone.utc)
    digest = quiet_hours.get_suppressed_alerts_for_window(now-timedelta(minutes=2), now+timedelta(minutes=2))
    assert {(a["alert_type"], a["printer_id"], a["user_id"]) for a in digest} == {
        ("printer_offline", 1, 1), ("printer_offline", 2, 1)}


def test_two_workers_commit_once(farm):
    add_printer(farm, 1, "North")
    seen(farm)
    ready = Barrier(2)

    def run(_):
        ready.wait(timeout=10)
        return check(farm, 600)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run, range(2))) == [0, 1]
    assert len(farm.delivered) == 1


def test_rollback_retries_whole_pass(farm, monkeypatch):
    for printer in (1, 2):
        add_printer(farm, printer, str(printer))
        seen(farm, printer)
    stage = alert_dispatcher.stage_alert

    def fail_second(*args, **kwargs):
        if kwargs["printer_id"] == 2:
            raise RuntimeError("test rollback")
        return stage(*args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(alert_dispatcher, "stage_alert", fail_second)
        with pytest.raises(RuntimeError, match="test rollback"):
            check(farm, 600)
    assert not alerts(farm) and not farm.delivered
    assert check(farm, 630) == 2


def test_admin_delay_persists_and_controls_checker(farm):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    actor = {"id": 1, "role": "admin", "group_id": None}

    def database():
        with farm.factory() as db:
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: actor
    path = "/api/config/printer-offline"
    with TestClient(app) as client:
        assert client.get(path).json() == {"grace_minutes": 5}
        for value in [1, 61, 2.5, True, None]:
            assert client.put(path, json={"grace_minutes": value}).status_code == 422
        for value in [60, 2]:
            assert client.put(path, json={"grace_minutes": value}).status_code == 200
            assert client.get(path).json() == {"grace_minutes": value}
        actor["role"] = "operator"
        assert client.get(path).status_code == 403
        assert client.put(path, json={"grace_minutes": 5}).status_code == 403
    add_printer(farm, 1, "North")
    seen(farm)
    assert check(farm, 209) == 0 and check(farm, 210) == 1


def test_http_preferences_and_filtered_inbox(farm):
    from modules.notifications.routes.alerts import router as inbox
    app = FastAPI()
    app.include_router(inbox)
    actor = {"id": 1, "role": "admin", "group_id": None}

    def database():
        with farm.factory() as db:
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: actor
    add_printer(farm, 1, "North")
    seen(farm)
    execute(farm, "DELETE FROM alert_preferences WHERE alert_type='printer_offline'")
    with TestClient(app) as client:
        defaults = next(row for row in client.get("/alert-preferences").json() if row["alert_type"] == "printer_offline")
        assert (defaults["in_app"], defaults["browser_push"], defaults["email"]) == (True, True, False)
        assert check(farm, 600) == 1
        response = client.get("/alerts", params={"alert_type": "printer_offline"})
        assert response.status_code == 200
        assert [row["alert_type"] for row in response.json()] == ["printer_offline"]
        assert client.put("/alert-preferences", json={"preferences": [
            {"alert_type": "printer_offline", "in_app": False, "browser_push": False, "email": False}
        ]}).status_code == 200
        seen(farm, minute=20)
        assert check(farm, 1800) == 1
        assert len(client.get("/alerts?alert_type=printer_offline").json()) == 1
