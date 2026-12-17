"""Group offline notifications through the regular staged delivery path."""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.orm import sessionmaker

from core.schema import bootstrap_database
from modules.notifications import alert_dispatcher
from modules.printers.firmware import record
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_printer_offline_alerts import check, local_lock, seen
from tests.test_contracts.test_temperature_alerts import BASE, add_printer, alerts, execute, farm


def fleet(farm, minutes, online=0):
    for pid, minute in enumerate([*minutes, *([online] * max(0, 6 - len(minutes)))], 1):
        add_printer(farm, pid, f"Printer {pid}")
        seen(farm, pid, minute)


@pytest.mark.parametrize("total,dropped,expected", [(2, 2, 2), (6, 3, 1), (8, 3, 3)])
def test_thresholds_and_restart(farm, total, dropped, expected):
    for pid in range(1, total + 1):
        add_printer(farm, pid, str(pid))
        seen(farm, pid, 0 if pid <= dropped else 10)
    assert check(farm, 600, uptime=299) == 0
    assert check(farm, 601, uptime=300) == expected
    assert check(farm, 610, uptime=0) == check(farm, 920, uptime=310) == 0
    assert len(farm.delivered) == expected
    first = alerts(farm)[0]
    if expected == 1:
        assert first["metadata"]["printer_ids"] == [1, 2, 3]
        assert first["message"].startswith("3 of 6 Bambu printers")
        assert "firmware" not in first["message"] and "other makes" not in first["message"]
    else:
        assert all("printer_ids" not in a["metadata"] for a in alerts(farm))


def test_legacy_null_connection_type_matches_the_bambu_monitor(farm):
    fleet(farm, [0, 0, 0], online=10)
    execute(farm, "UPDATE printers SET api_type=NULL WHERE id=1")
    assert check(farm, 600) == 1
    group = alerts(farm)[0]["metadata"]
    assert group["make"] == "Bambu" and group["printer_ids"] == [1, 2, 3]


def test_disjoint_starts_and_late_joiners(farm):
    fleet(farm, [0, 0, 0, 20, 31, 37])
    assert check(farm, 390) == 1
    assert check(farm, 1590) == 0
    assert check(farm, 2250) == 1
    assert farm.delivered[-1].printer_id == 5
    assert check(farm, 2700) == 1
    assert farm.delivered[-1].printer_id == 6


def test_no_sliding_window_after_restart(farm):
    fleet(farm, [0, 15, 31], online=38)
    assert check(farm, 38 * 60) == 3
    assert all("printer_ids" not in a["metadata"] for a in alerts(farm))


def test_wait_expires_and_only_when_another_is_pending(farm):
    fleet(farm, [0, 3], online=6)
    assert check(farm, 390) == check(farm, 509) == 0
    assert check(farm, 510) == 1
    assert farm.delivered[0].printer_id == 1
    for pid in range(3, 7):
        seen(farm, pid, 9)
    assert check(farm, 570) == 1
    assert farm.delivered[1].printer_id == 2


def test_wait_forms_group_and_printing_alert_is_immediate(farm):
    fleet(farm, [0, 0, 1], online=7)
    seen(farm, 1, state="RUNNING")
    assert check(farm, 390) == 1
    assert farm.delivered[0].printer_id == 1 and farm.delivered[0].severity.value == "critical"
    assert check(farm, 450) == 1
    assert farm.delivered[1].severity.value == "critical"
    assert alerts(farm)[-1]["metadata"]["printer_ids"] == [1, 2, 3]
    assert check(farm, 480) == 0


def test_count_only_recent_in_service_printers(farm):
    fleet(farm, [0, 0, 0, 10, 10, 10, 0, 0, -1500])
    execute(farm, "UPDATE printers SET is_active=false WHERE id=7")
    execute(farm, """INSERT INTO system_config(key,value) VALUES('printer.maintenance.8','{"state":"hold"}')""")
    assert check(farm, 600) == 2  # One group and the old, independent outage.
    assert {a["printer_id"] for a in alerts(farm)} == {1, 9}
    assert next(a for a in alerts(farm) if a["printer_id"] == 1)["metadata"]["total"] == 6


def test_scope_and_shared_printers_stay_single(farm):
    fleet(farm, [0] * 7)
    execute(farm, "INSERT INTO groups(id,name,is_org) VALUES(1,'North',true),(2,'South',true)")
    execute(farm, "UPDATE printers SET org_id=CASE WHEN id<=4 THEN 1 ELSE 2 END,shared=(id=4)")
    execute(farm, "UPDATE users SET group_id=1 WHERE id=2")
    execute(farm, "INSERT INTO users(id,username,password_hash,role,is_active,group_id) VALUES (3,'south','x','viewer',true,2)")
    assert check(farm, 600) == 3
    assert {(a["user_id"], tuple(a["metadata"].get("printer_ids", [a["printer_id"]]))) for a in alerts(farm)} == {
        (1, (1, 2, 3)), (1, (4,)), (1, (5, 6, 7)), (2, (1, 2, 3)), (2, (4,)), (3, (5, 6, 7))}
    assert {(p.printer_id, p.org_id, tuple(sorted(p.push_users))) for p in farm.delivered} == {
        (1, 1, (1, 2)), (4, 1, (1, 2)), (5, 2, (1, 3))}


@pytest.mark.parametrize("online", [True, False])
def test_facts_and_three_examples_at_most(farm, online):
    fleet(farm, [0, 0, 0, 5, 10, 17, 17 if online else 0])
    execute(farm, "UPDATE printers SET api_type='prusalink' WHERE id=7")
    with farm.engine.begin() as db:
        for pid in range(1, 6):
            record(db, pid, "1.0", now=BASE - timedelta(days=10))
            record(db, pid, "1.1", now=BASE - timedelta(days=1 if pid < 5 else 8))
    assert check(farm, 1020) == (1 if online else 2)
    group = next(a for a in alerts(farm) if a["printer_id"] == 1)
    assert group["message"].startswith("5 of 6 Bambu printers stopped answering within 10 minutes of each other.")
    assert ("Printers of other makes still answer." if online else "Other printers stopped answering too.") in group["message"]
    assert "4 of them changed firmware in the last 7 days: Printer 1 1.0 to 1.1" in group["message"]
    assert "Printer 4" not in group["message"] and len(group["metadata"]["examples"]) == 3
    assert group["message"].endswith("Some updates switch off local access.")


@pytest.mark.postgresql
def test_postgres_group_outage(pg_engine, monkeypatch):
    bootstrap_database(pg_engine)
    farm = SimpleNamespace(engine=pg_engine, factory=sessionmaker(bind=pg_engine))
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **kwargs: False)
    monkeypatch.setattr(alert_dispatcher, "deliver_staged_alert", lambda *_: None)
    with pg_engine.begin() as db:
        db.execute(text("INSERT INTO users(id,username,password_hash,role,is_active) VALUES (1,'op','x','operator',true)"))
        for pid in range(1, 7):
            db.execute(text("INSERT INTO printers(id,name,api_type,is_active,last_seen) VALUES(:id,:name,'bambu',true,:at)")
                       .bindparams(bindparam("at", type_=DateTime)),
                       {"id": pid, "name": f"Printer {pid}", "at": (BASE + timedelta(minutes=0 if pid <= 3 else 10)).replace(tzinfo=None)})
            record(db, pid, "1", now=BASE - timedelta(days=1))
            record(db, pid, "2", now=BASE)
    assert check(farm, 600) == 1
    assert alerts(farm)[0]["metadata"]["changed"] == 3
    assert check(farm, 630) == 0


def test_restricted_printer_never_named_in_group(farm):
    fleet(farm, [0, 0, 0, 0], online=10)
    execute(farm, "INSERT INTO controlled_audiences(id,name) VALUES(1,'Members')")
    execute(farm, "INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(1,2)")
    execute(farm, "INSERT INTO jobs(id,item_name,status,printer_id) VALUES(1,'Part','printing',4)")
    execute(farm, "INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                  "VALUES(1,'CUI',1,'Secure',1,'fixture',CURRENT_TIMESTAMP)")
    assert check(farm, 600) == 2
    singles = [a for a in alerts(farm) if a["printer_id"] == 4]
    assert [a["user_id"] for a in singles] == [2]
    groups = [a for a in alerts(farm) if a["printer_id"] == 1]
    assert {a["user_id"] for a in groups} == {1, 2}
    assert all(a["metadata"]["printer_ids"] == [1, 2, 3] and a["metadata"]["total"] == 5 for a in groups)


def test_group_quiet_preferences_and_one_automation_event(farm, monkeypatch):
    import json
    from modules.notifications import automation_hooks, quiet_hours
    from modules.notifications.models import hooks

    fleet(farm, [0, 0, 0], online=10)
    execute(farm, "UPDATE alert_preferences SET browser_push=false,in_app=false,email=true "
                  "WHERE alert_type='printer_offline' AND user_id=2")
    monkeypatch.setattr(quiet_hours, "engine", farm.engine)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: True)
    monkeypatch.setattr(automation_hooks.license_manager, "get_license",
                        lambda: SimpleNamespace(has_feature=lambda feature: feature == "webhooks"))
    with farm.engine.begin() as db:
        db.execute(hooks.insert().values(name="Offline", target_url="unused", secret="unused", events=["printer_offline"]))
    assert check(farm, 600) == 1
    assert check(farm, 630) == 0
    plan, = farm.delivered
    assert plan.suppress_external and plan.in_app_users == plan.push_users == (1,) and plan.email_users == (2,)
    assert [a["user_id"] for a in alerts(farm)] == [1]
    digest = execute(farm, "SELECT channel,user_id,printer_id FROM quiet_hours_deferred_deliveries")
    assert {tuple(r) for r in digest} == {("email", 2, 1), ("push", 1, 1)}
    event = json.loads(execute(farm, "SELECT payload FROM automation_hook_deliveries").scalar_one())
    assert event["event"] == "printer_offline" and event["printer"] == {"id": 1, "name": "Printer 1"}
    assert "printer_ids" not in event
