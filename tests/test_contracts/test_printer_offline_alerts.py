"""Fleet presence checks on a disposable database with no printer or delivery connections."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from core.db import get_db
from core.dependencies import get_current_user
from core.printer_presence import last_online_key, record_online_heartbeat
from modules.notifications import alert_dispatcher, offline_alerts, quiet_hours
from modules.notifications.routes.offline import router
from tests.test_contracts.test_education_classes_migration import pg_engine
from tests.test_contracts.test_temperature_alerts import BASE, add_print, add_printer, alerts, execute, farm, stamp


@pytest.fixture(autouse=True)
def local_lock(monkeypatch, tmp_path):
    from modules.system import maintenance_alerts
    monkeypatch.setattr(maintenance_alerts, "LOCK_PATH", tmp_path / "check.lock")


def seen(farm, printer=1, minute=0, state="idle"):
    execute(farm, "UPDATE printers SET last_seen=:seen,gcode_state=:state WHERE id=:id",
            seen=stamp(minute), state=state, id=printer)


def check(farm, seconds, uptime=86400):
    return offline_alerts.check(farm.factory, now=BASE + timedelta(seconds=seconds), uptime_seconds=uptime)


def pause_log(farm):
    return execute(farm, "SELECT printer_id,kind,occurred_at,gap_before,print_job_id,process "
                         "FROM printer_pause_log ORDER BY printer_id,occurred_at,id").all()


@pytest.mark.parametrize("state,delay", [("running", 120), ("OFFLINE", 5)])
def test_one_pause_gap_per_outage(farm, state, delay):
    add_printer(farm, 1, "North", print_id=10)
    seen(farm, state=state)
    assert check(farm, delay) == 0
    first = (1, "resumed", stamp(delay / 60), 1, 10, "offline-check")
    assert pause_log(farm) == [first]
    assert check(farm, delay + 30) == 0
    assert pause_log(farm) == [first]
    seen(farm, minute=3, state="running")
    assert check(farm, 180) == 0
    seen(farm, minute=3, state=state)
    assert check(farm, 180 + delay) == 0
    assert pause_log(farm) == [first, (1, "resumed", stamp(3 + delay / 60), 1, 10, "offline-check")]


def test_recovery_marker_distinguishes_outages_with_the_same_expiry(farm):
    add_printer(farm, 1, "North", print_id=10)
    seen(farm, state="OFFLINE")
    assert check(farm, 90) == 0
    # A recovery between checks changes last_online but the stored last_seen
    # still has the same timestamp, so both outages have since = BASE + 90s.
    seen(farm, state="running")
    with farm.factory.begin() as db:
        record_online_heartbeat(db, 1)
    seen(farm, state="OFFLINE")
    assert check(farm, 120) == check(farm, 150) == 0
    assert [row.occurred_at for row in pause_log(farm)] == [stamp(1.5), stamp(2)]


def test_pause_gaps_only_for_printers_with_an_open_print(farm):
    add_printer(farm, 1, "Idle")
    add_printer(farm, 2, "Ended", print_id=20)
    execute(farm, "UPDATE print_jobs SET ended_at=:at WHERE id=20", at=stamp(1))
    add_printer(farm, 3, "Completed", print_id=30, status="completed")
    add_printer(farm, 4, "Paused", print_id=40, status="paused")
    add_printer(farm, 5, "Printing", print_id=50, status="printing")
    add_print(farm, 5, 51, status="printing")
    add_printer(farm, 6, "Online", print_id=60)
    for printer in range(1, 6):
        seen(farm, printer)
    seen(farm, 6, minute=2)
    assert check(farm, 120) == 0
    assert sorted((row.printer_id, row.print_job_id) for row in pause_log(farm)) == [(4, 40), (5, 50), (5, 51)]


def test_pause_gaps_ignore_alert_suppression_and_grace_resets(farm):
    for printer in (1, 2, 3):
        add_printer(farm, printer, str(printer), print_id=printer)
        seen(farm, printer)
    execute(farm, "UPDATE printers SET is_active=false WHERE id=1")
    execute(farm, """INSERT INTO system_config(key,value) VALUES('printer.maintenance.2','{"state":"hold"}')""")
    assert check(farm, 600, uptime=0) == 0
    assert [row.printer_id for row in pause_log(farm)] == [1, 2, 3]
    execute(farm, "UPDATE printers SET is_active=true WHERE id=1")
    execute(farm, "DELETE FROM system_config WHERE key='printer.maintenance.2'")
    assert check(farm, 630, uptime=30) == 0
    assert len(pause_log(farm)) == 3
    assert not alerts(farm)


def test_pause_gap_rolls_back_with_outage_state(farm, monkeypatch):
    add_printer(farm, 1, "North", print_id=10)
    seen(farm)
    write = offline_alerts.write_config_text

    def fail(db, key, value):
        write(db, key, value)
        raise RuntimeError("test rollback")

    with monkeypatch.context() as fault:
        fault.setattr(offline_alerts, "write_config_text", fail)
        with pytest.raises(RuntimeError, match="test rollback"):
            check(farm, 120)
    assert not pause_log(farm)
    assert check(farm, 150) == 0
    assert pause_log(farm) == [(1, "resumed", stamp(2.5), 1, 10, "offline-check")]


def test_failed_gap_insert_preserves_alerts_and_retries_only_open_prints(farm, caplog):
    for printer in (1, 2):
        add_printer(farm, printer, str(printer), print_id=printer * 10)
        seen(farm, printer)

    def state():
        with farm.factory() as db:
            return offline_alerts.read_json(db, offline_alerts.STATE_KEY)

    # FAIL leaves the inserted row in place unless the savepoint rolls it back.
    execute(farm, """CREATE TRIGGER fail_gap AFTER INSERT ON printer_pause_log
                     BEGIN SELECT RAISE(FAIL, 'private failure detail'); END""")
    assert check(farm, 600) == 2
    assert sorted(row["printer_id"] for row in alerts(farm)) == [1, 1, 2, 2]  # Two recipients each.
    assert sorted(plan.printer_id for plan in farm.delivered) == [1, 2]
    assert not pause_log(farm)
    failed = state()
    for key in ("1", "2"):
        assert failed[key]["alerted"] and failed[key]["gap_pending"] is True
    warning, = [r for r in caplog.records if r.name == offline_alerts.log.name and r.levelname == "WARNING"]
    assert "IntegrityError" in warning.getMessage() and not warning.exc_info
    assert "private failure detail" not in caplog.text and "INSERT INTO" not in caplog.text

    execute(farm, "DROP TRIGGER fail_gap")
    execute(farm, "UPDATE print_jobs SET ended_at=:at WHERE id=20", at=stamp(10.25))
    assert check(farm, 630) == 0
    for key in ("1", "2"):
        del failed[key]["gap_pending"]
    assert state() == failed
    assert pause_log(farm) == [(1, "resumed", stamp(10.5), 1, 10, "offline-check")]
    assert check(farm, 660) == 0
    assert len(pause_log(farm)) == 1 and len(farm.delivered) == 2


def test_gap_insert_that_ends_the_whole_transaction_fails_the_check(farm):
    add_printer(farm, 1, "North", print_id=10)
    seen(farm)
    # ROLLBACK ends the outer transaction, as a full disk or an I/O error can.
    execute(farm, """CREATE TRIGGER end_all AFTER INSERT ON printer_pause_log
                     BEGIN SELECT RAISE(ROLLBACK, 'gone'); END""")
    with pytest.raises(Exception):
        check(farm, 600)
    with farm.factory() as db:
        assert not offline_alerts.read_json(db, offline_alerts.STATE_KEY)
    assert not alerts(farm) and not farm.delivered and not pause_log(farm)
    execute(farm, "DROP TRIGGER end_all")
    assert check(farm, 630) == 1
    assert [row[4] for row in pause_log(farm)] == [10]


def test_next_print_outage_inside_lookahead_keeps_finished_pause_total(farm):
    from modules.jobs.paused_time import paused_time

    add_printer(farm, 1, "North", print_id=10, status="completed")
    execute(farm, "UPDATE print_jobs SET ended_at=:at WHERE id=10", at=stamp(3))
    add_print(farm, 1, 11, started=3.5)
    seen(farm, minute=3.5, state="OFFLINE")
    execute(farm, "INSERT INTO printer_pause_log(printer_id,kind,occurred_at,print_job_id,process) VALUES "
                  "(1,'started',:start,10,'monitor'),(1,'paused',:pause,NULL,'monitor'),"
                  "(1,'resumed',:resume,NULL,'monitor'),(1,'started',:next_start,11,'monitor')",
            start=stamp(0), pause=stamp(1), resume=stamp(2), next_start=stamp(3.5))
    assert check(farm, 240) == 0
    rows = [row[1:] for row in pause_log(farm)]
    now = BASE + timedelta(minutes=4)
    assert paused_time(rows, 10, BASE, stamp(3), now, False) == (60, None)
    assert paused_time(rows, 11, stamp(3.5), None, now, True) == (None, None)


def test_pause_gap_makes_an_observed_pause_total_unknown(farm):
    from modules.jobs.paused_time import paused_time

    add_printer(farm, 1, "North", print_id=10)
    seen(farm, minute=2)
    execute(farm, "INSERT INTO printer_pause_log(printer_id,kind,occurred_at,print_job_id,process) VALUES "
                  "(1,'started',:start,10,'monitor'),(1,'paused',:pause,NULL,'monitor'),"
                  "(1,'resumed',:resume,NULL,'monitor')", start=stamp(0), pause=stamp(1), resume=stamp(2))

    def read():
        return paused_time([row[1:] for row in pause_log(farm)], 10, BASE, None, BASE + timedelta(minutes=4), True)

    assert read() == (60, None)
    assert check(farm, 240) == 0
    assert read() == (None, None)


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
    digest = execute(farm, "SELECT * FROM quiet_hours_deferred_deliveries WHERE channel='push'").mappings()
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
        actor["group_id"] = 7
        assert client.get(path).json() == {"grace_minutes": 5}
        assert client.put(path, json={"grace_minutes": 10}).status_code == 403
        assert execute(farm, "SELECT count(*) FROM system_config WHERE key=:key", key=offline_alerts.SETTINGS_KEY).scalar_one() == 0
        assert execute(farm, "SELECT count(*) FROM audit_logs WHERE action='printer_offline.updated'").scalar_one() == 0
        actor["group_id"] = None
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


def test_heater_only_polls_do_not_rearm_an_explicit_disconnect(farm, monkeypatch):
    from modules.printers.adapters.moonraker import MoonrakerStatus
    from modules.printers.monitors import moonraker_monitor
    from modules.printers.parsing.moonraker import parse_status

    add_printer(farm, 1, "North")
    seen(farm)
    monitor = moonraker_monitor.MoonrakerMonitor(1, "North", "unused")
    status = MoonrakerStatus(**parse_status({"heater_bed": {"temperature": 45}}))
    monitor._prev_state = status.internal_state
    monkeypatch.setattr(moonraker_monitor, "engine", farm.engine)
    monkeypatch.setattr(moonraker_monitor, "ws_push", lambda *_: None)
    monkeypatch.setattr(moonraker_monitor, "mqtt_republish", None)
    monitor._persist_offline()
    assert check(farm, 5) == 0
    for minute in (1, 2, 3, 4, 5, 10):
        monkeypatch.setattr(moonraker_monitor, "time", SimpleNamespace(time=lambda: minute * 60))
        monkeypatch.setattr(moonraker_monitor, "sql", SimpleNamespace(now=lambda: "'" + stamp(minute) + "'"))
        monitor._process_status(status)
        row = execute(farm, "SELECT last_seen, gcode_state, bed_temp FROM printers WHERE id=1").one()
        assert tuple(row) == (stamp(minute), "OFFLINE", 45)
        assert check(farm, minute * 60 + 5) == (1 if minute == 5 else 0)
    assert len(farm.delivered) == 1
    assert "10:05 UTC" in alerts(farm)[0]["message"]


def test_reconnect_and_disconnect_between_checks_starts_new_grace(farm, monkeypatch):
    from modules.printers.adapters.moonraker import MoonrakerStatus
    from modules.printers.monitors import moonraker_monitor
    from modules.printers.parsing.moonraker import parse_status

    add_printer(farm, 1, "North")
    seen(farm, state="OFFLINE")
    assert check(farm, 600) == 1
    monitor = moonraker_monitor.MoonrakerMonitor(1, "North", "unused")
    monkeypatch.setattr(moonraker_monitor, "engine", farm.engine)
    monkeypatch.setattr(moonraker_monitor, "sql", SimpleNamespace(now=lambda: "'" + stamp(10.25) + "'"))
    monkeypatch.setattr(moonraker_monitor, "ws_push", lambda *_: None)
    monkeypatch.setattr(moonraker_monitor, "mqtt_republish", None)
    status = MoonrakerStatus(**parse_status({"print_stats": {"state": "standby"}}))
    monitor._prev_state = status.internal_state
    monitor._known_state_seen = True
    monitor._process_status(status)
    assert tuple(execute(farm, "SELECT last_seen,gcode_state FROM printers WHERE id=1").one()) == (stamp(10.25), "STANDBY")
    monitor._persist_offline()
    assert check(farm, 630) == check(farm, 929) == 0
    assert check(farm, 930) == 1
    assert check(farm, 960) == 0
    assert len(farm.delivered) == 2


def assert_heartbeat_marker_writes(engine):
    factory = sessionmaker(bind=engine)
    with engine.begin() as db:
        db.execute(text("INSERT INTO printers(id,name,api_type,is_active) VALUES(1,'North','bambu',true)"))

    def beat(second):
        with engine.begin() as db:
            db.execute(text("UPDATE printers SET last_seen=:stamp,gcode_state='idle' WHERE id=1"),
                       {"stamp": stamp(second / 60)})
            record_online_heartbeat(db, 1)
            return db.execute(text("SELECT value FROM system_config WHERE key=:key"),
                              {"key": last_online_key("1")}).scalar_one()

    def disconnect():
        with engine.begin() as db:
            db.execute(text("UPDATE printers SET gcode_state='OFFLINE' WHERE id=1"))

    def observe(second):
        return offline_alerts.check(factory, now=BASE + timedelta(seconds=second), uptime_seconds=3600)

    first = beat(0)
    for second in range(1, 11):
        assert beat(second) == first
    disconnect()
    assert observe(11) == 0
    recovered = beat(12)
    assert recovered != first
    assert beat(13) == recovered
    disconnect()
    assert observe(41) == observe(311) == 0  # The first outage's grace would expire at 311.
    assert observe(341) == 1


def test_steady_heartbeats_skip_marker_writes_and_quick_recovery_restarts_grace(farm):
    assert_heartbeat_marker_writes(farm.engine)


@pytest.mark.postgresql
def test_postgres_steady_heartbeats_and_quick_recovery(pg_engine, monkeypatch):
    from core.schema import bootstrap_database
    bootstrap_database(pg_engine)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: True)
    monkeypatch.setattr(alert_dispatcher, "deliver_staged_alert", lambda *_: None)
    assert_heartbeat_marker_writes(pg_engine)


def test_delete_printer_clears_its_online_heartbeat(farm):
    from core.printer_presence import bed_reading, bed_reading_key
    from modules.printers.models import Printer

    add_printer(farm, 1, "North")
    seen(farm)
    with farm.factory.begin() as db:
        record_online_heartbeat(db, 1, bed=bed_reading(25))
        db.delete(db.get(Printer, 1))
    assert execute(farm, "SELECT value FROM system_config WHERE key=:key", key=last_online_key("1")).first() is None
    assert execute(farm, "SELECT value FROM system_config WHERE key=:key", key=bed_reading_key(1)).first() is None


def test_manually_started_job_at_last_contact(farm):
    for printer, start in ((1, -1), (2, 1)):
        add_printer(farm, printer, str(printer))
        seen(farm, printer, state="OFFLINE")
        execute(farm, "INSERT INTO jobs(printer_id,item_name,status,actual_start) "
                      "VALUES(:id,'Test part','printing',:start)", id=printer, start=stamp(start))
    assert check(farm, 600) == 2
    for row in alerts(farm):
        running = row["printer_id"] == 1
        assert row["severity"] == ("critical" if running else "warning")
        assert ("may still be running" in row["message"]) == running


@pytest.mark.parametrize("value", ["{", "[]", "null", "{}", '{"state":"unknown"}'])
def test_invalid_maintenance_does_not_block_the_fleet(farm, caplog, value):
    for printer in (1, 2):
        add_printer(farm, printer, str(printer))
        seen(farm, printer)
    execute(farm, "INSERT INTO system_config(key,value) VALUES('printer.maintenance.1',:v)", v=value)
    assert check(farm, 600) == 2
    assert check(farm, 630) == 0
    warnings = [r for r in caplog.records if r.name == offline_alerts.log.name and r.levelname == "WARNING"]
    assert len(warnings) == 1 and "1" in warnings[0].getMessage()


def test_committed_deliveries_continue_after_one_failure(farm, monkeypatch, caplog):
    for printer in (1, 2):
        add_printer(farm, printer, str(printer))
        seen(farm, printer)

    provider_detail = "operator@example.invalid fake-token message body"

    def fail_first(db, plan):
        farm.delivered.append(plan.printer_id)
        if len(farm.delivered) == 1:
            raise RuntimeError(provider_detail)

    monkeypatch.setattr(alert_dispatcher, "deliver_staged_alert", fail_first)
    assert check(farm, 600) == 2
    assert set(farm.delivered) == {1, 2}
    failure, = [r for r in caplog.records if r.name == offline_alerts.log.name]
    assert failure.getMessage() == f"Offline alert delivery failed for printer {farm.delivered[0]}"
    assert failure.exc_info and failure.exc_info[2]
    assert "RuntimeError" in caplog.text and provider_detail not in caplog.text
    assert check(farm, 630) == 0


@pytest.mark.parametrize("excluded", ["hold", "inactive"])
def test_return_to_service_starts_full_grace(farm, excluded):
    add_printer(farm, 1, "North")
    seen(farm)
    if excluded == "hold":
        execute(farm, """INSERT INTO system_config(key,value) VALUES('printer.maintenance.1','{"state":"hold"}')""")
    else:
        execute(farm, "UPDATE printers SET is_active=false WHERE id=1")
    assert check(farm, 3600) == 0
    execute(farm, "DELETE FROM system_config WHERE key='printer.maintenance.1'")
    execute(farm, "UPDATE printers SET is_active=true WHERE id=1")
    assert check(farm, 3660) == check(farm, 3959) == 0
    assert check(farm, 3960) == 1


@pytest.mark.parametrize("document", ["FEATURES.md", "docs/features/alerts.md"])
def test_documented_default_time_from_last_contact(document):
    from core.printer_presence import ONLINE_SECONDS
    copy = (Path(__file__).resolve().parents[2] / document).read_text()
    assert str(ONLINE_SECONDS) in copy and "6½ minutes after last contact" in copy
