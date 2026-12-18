"""Group offline notifications through the regular staged delivery path."""
from datetime import datetime, timedelta, timezone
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
    assert event["printer_ids"] == [1, 2, 3] and event["printer_count"] == 3


both = pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)],
                               indirect=True)


@pytest.fixture
def outage(native_engine, monkeypatch):
    from core import db_compat
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    monkeypatch.setattr(db_compat, "IS_POSTGRES", native_engine.dialect.name == "postgresql")
    bootstrap_database(native_engine)
    farm = SimpleNamespace(engine=native_engine, factory=sessionmaker(bind=native_engine), delivered=[])
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(alert_dispatcher, "deliver_staged_alert", lambda db, plan: farm.delivered.append(plan))
    with farm.factory() as db:
        db.execute(text("INSERT INTO users(id,username,password_hash,role,is_active) VALUES(1,'op','x','operator',true)"))
        db.execute(text("INSERT INTO printers(id,name,api_type,is_active,last_seen) VALUES(:id,:name,'bambu',true,:at)")
                   .bindparams(bindparam("at", type_=DateTime)),
                   [{"id": pid, "name": f"Printer {pid}", "at": (BASE + timedelta(minutes=0 if pid <= 3 else 10))
                     .replace(tzinfo=None)} for pid in range(1, 7)])
        alert_dispatcher.seed_alert_preferences(db, 1)
    return farm


def contact(farm, ids, when, state="idle"):
    with farm.engine.begin() as db:
        db.execute(text("UPDATE printers SET last_seen=:at,gcode_state=:state WHERE id IN :ids")
                   .bindparams(bindparam("at", type_=DateTime), bindparam("ids", expanding=True)),
                   {"ids": ids, "at": when.replace(tzinfo=None), "state": state})


@both
@pytest.mark.parametrize("recovered", [False, True])
def test_late_print_is_critical_idle_is_silent_even_across_recovery(outage, recovered):
    from modules.notifications.offline_alerts import STATE_KEY, read_json
    assert check(outage, 600) == 1
    if recovered:
        contact(outage, [1, 2, 3], BASE + timedelta(minutes=11))
        assert check(outage, 660, uptime=0) == 0
        contact(outage, [1, 2, 3], BASE + timedelta(minutes=17))
    contact(outage, [4], BASE + timedelta(minutes=11), "RUNNING")
    contact(outage, [5], BASE + timedelta(minutes=11))
    contact(outage, [6], BASE + timedelta(minutes=17))
    assert check(outage, 1050) == 1
    assert check(outage, 1080) == 0
    _, single = outage.delivered
    assert single.printer_id == 4 and single.severity.value == "critical" and not single.printer_ids
    if recovered:
        contact(outage, [1, 2, 3], BASE + timedelta(minutes=41))
    assert check(outage, 2500) == 1
    assert outage.delivered[-1].printer_id == 6
    with outage.factory() as db:
        assert "groups" not in read_json(db, STATE_KEY)


@both
def test_print_in_initial_batch_has_own_alert_too(outage):
    contact(outage, [2], BASE, "PRINTING")
    assert check(outage, 600) == 2
    single, group = outage.delivered
    assert single.printer_id == 2 and group.printer_ids == (1, 2, 3)
    assert single.severity.value == group.severity.value == "critical"
    assert check(outage, 630) == 0


@both
@pytest.mark.parametrize("result", ["partial", "recovered", "moved"])
def test_digest_rechecks_every_member_and_webhook_summary(outage, monkeypatch, result):
    from modules.notifications import channels, digest_queue
    from modules.reporting import report_digest

    now = BASE + timedelta(minutes=12)
    monkeypatch.setattr(digest_queue, "utc_now", lambda: now)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: True)
    execute(outage, "INSERT INTO webhooks(name,url,webhook_type,is_enabled) VALUES('Group','unused','generic',true)")
    execute(outage, "UPDATE alert_preferences SET in_app=false,email=true WHERE alert_type='printer_offline'")
    assert check(outage, 600) == 1 and not alerts(outage)
    contact(outage, [1, 2], now)
    with outage.factory() as db:
        rows = digest_queue.ready(db, "system", now)
        assert {r["channel"] for r in rows} == {"email", "push", "webhook"}
        assert all(r["message"] == outage.delivered[0].message for r in rows)
        claimed = digest_queue.claim(db, rows)
        if result == "recovered":
            contact(outage, [3], now)
        elif result == "moved":
            execute(outage, "INSERT INTO groups(id,name,is_org) VALUES(2,'Other',true)")
            execute(outage, "UPDATE printers SET org_id=2 WHERE id=2")
        _, ready, _ = digest_queue.delivery_window(db, claimed)
        if result != "partial":
            assert not ready
            return
        assert len(ready) == 3
        payloads = []
        monkeypatch.setattr(channels, "post_typed_webhook",
                            lambda *args, **kw: payloads.append(kw["generic_body"]) or True)
        assert report_digest._deliver_digest_webhook("unused", "generic",
            [r for r in ready if r["channel"] == "webhook"], "", now)
        alert, = payloads[0]["alerts"]
        assert alert["printer_ids"] == [1, 2, 3] and alert["printer_count"] == 3


@both
@pytest.mark.parametrize("recovered", [False, True])
def test_outbox_replay_restores_group_and_rechecks_recovery(outage, monkeypatch, recovered):
    from modules.notifications import external_handoffs

    assert check(outage, 600) == 1
    now = datetime.now(timezone.utc) + timedelta(hours=1)
    contact(outage, [1, 2, 3] if recovered else [1, 2], now)
    rid = execute(outage, "SELECT id FROM alert_external_handoffs WHERE channel='push'").scalar_one()
    copies = []
    monkeypatch.setattr(alert_dispatcher, "_deliver_browser_push", lambda db, user, title, message, severity:
                        copies.append(message) or True)
    assert external_handoffs.replay(outage.engine, rid, now) is not recovered
    assert copies == ([] if recovered else [outage.delivered[0].message])


def test_generic_webhooks_include_members_only_for_groups(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import MagicMock
    from core import license_manager, controlled_events
    from modules.notifications import channels

    payloads = []
    connection = MagicMock()
    connection.cursor.return_value.fetchall.return_value = [(1, "unused", "generic", None)]
    monkeypatch.setattr(channels, "get_db", lambda: nullcontext(connection))
    monkeypatch.setattr(license_manager, "get_license", lambda: SimpleNamespace(has_feature=lambda _: True))
    monkeypatch.setattr(controlled_events, "external_copy_decision", lambda title, body, **kw: (title, body, True))
    for module in (channels, alert_dispatcher):
        monkeypatch.setattr(module, "threading", SimpleNamespace(
            Thread=lambda target, **kw: SimpleNamespace(start=target)))
        monkeypatch.setattr(module, "safe_post", lambda *args, **kw: payloads.append(kw["json"]) or True)
    for ids in ((1, 2, 3), ()):
        args = ("printer_offline", "Outage", "Message", "warning")
        channels.send_webhook(*args, printer_id=1, printer_ids=ids)
        alert_dispatcher._send_org_webhook("unused", "generic", *args, printer_ids=ids)
    assert len(payloads) == 4
    for body in payloads[:2]:
        assert body["printer_ids"] == [1, 2, 3] and body["printer_count"] == 3
    for body in payloads[2:]:
        assert "printer_ids" not in body and "printer_count" not in body


@both
def test_member_moving_out_of_scope_redacts_inbox_and_blocks_replay_and_automation(outage, monkeypatch):
    import asyncio
    from modules.notifications import automation_hooks, automation_sender, external_handoffs
    from modules.notifications.models import hooks
    from modules.notifications.routes.alerts import list_alerts

    monkeypatch.setattr(automation_hooks.license_manager, "get_license",
                        lambda: SimpleNamespace(has_feature=lambda feature: feature == "webhooks"))
    with outage.engine.begin() as db:
        db.execute(hooks.insert().values(name="Offline", target_url="unused", secret="unused", events=["printer_offline"]))
    assert check(outage, 600) == 1

    def inbox():
        with outage.factory() as db:
            return asyncio.run(list_alerts(current_user=dict(id=1, role="operator", group_id=None), db=db))

    assert len(inbox()) == 1
    execute(outage, "INSERT INTO groups(id,name,is_org) VALUES(2,'Other',true)")
    execute(outage, "UPDATE printers SET org_id=2 WHERE id=3")
    assert inbox()[0].title == "Several printers stopped reporting"
    rid = execute(outage, "SELECT id FROM alert_external_handoffs WHERE channel='push'").scalar_one()
    now = datetime.now(timezone.utc) + timedelta(hours=1)
    assert not external_handoffs.replay(outage.engine, rid, now)
    delivery = execute(outage, "SELECT id FROM automation_hook_deliveries").scalar_one()
    monkeypatch.setattr(automation_sender, "safe_post", lambda *a, **kw: pytest.fail("private alert sent"))
    automation_sender.send_one(outage.engine, delivery)
    assert execute(outage, "SELECT status FROM automation_hook_deliveries").scalar_one() == "failed"


@both
def test_replay_into_quiet_hours_keeps_membership_and_original_text(outage, monkeypatch):
    from modules.notifications import digest_queue, external_handoffs, quiet_hours

    assert check(outage, 600) == 1
    now = datetime.now(timezone.utc) + timedelta(hours=1)
    contact(outage, [1, 2], now)
    rid = execute(outage, "SELECT id FROM alert_external_handoffs WHERE channel='push'").scalar_one()
    monkeypatch.setattr(digest_queue, "utc_now", lambda: now)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **kw: True)
    assert not external_handoffs.replay(outage.engine, rid, now)
    with outage.factory() as db:
        row, = digest_queue.ready(db, "system", now)
        assert row["printer_ids"] == [1, 2, 3] and row["message"] == outage.delivered[0].message
        contact(outage, [3], now)
        assert not digest_queue.claim(db, [row])


@both
@pytest.mark.parametrize("deleted", [False, True])
def test_group_webhook_replay_preserves_fields_and_text(outage, monkeypatch, deleted):
    from modules.notifications import channels, external_handoffs

    execute(outage, "INSERT INTO webhooks(name,url,webhook_type,is_enabled) VALUES('Group','unused','generic',true)")
    assert check(outage, 600) == 1
    now = datetime.now(timezone.utc) + timedelta(hours=1)
    if deleted:
        delete_first(outage, monkeypatch)
    else:
        contact(outage, [1], now)
    rid = execute(outage, "SELECT id FROM alert_external_handoffs WHERE channel='system_webhook'").scalar_one()
    calls = []
    monkeypatch.setattr(channels, "send_webhook", lambda *args, **kw: calls.append((args, kw)) or True)
    assert external_handoffs.replay(outage.engine, rid, now)
    (args, kw), = calls
    assert args[2] == outage.delivered[0].message
    assert kw["printer_ids"] == ((2, 3) if deleted else (1, 2, 3))
    assert kw["printer_id"] == kw["printer_ids"][0]


def delete_first(outage, monkeypatch):
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService
    from modules.printers.printer_deletion import delete_printer

    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    with outage.factory() as db:
        assert delete_printer(db, 1, dict(id=1, role="admin", group_id=None)).status_code == 204


@both
@pytest.mark.parametrize("change", ["deleted", "moved", "restricted", "authorized", "all_moved"])
def test_group_stays_readable_and_export_uses_same_redaction(outage, monkeypatch, change):
    import asyncio
    from starlette.requests import Request
    from modules.notifications.routes import alerts as routes
    from modules.organizations.routes_sessions import export_user_data

    with outage.engine.begin() as db:
        record(db, 2, "1", now=BASE - timedelta(days=1))
        record(db, 2, "2", now=BASE)
    assert check(outage, 600) == 1
    original, = alerts(outage)
    assert "Printer 2" in original["message"]
    if change == "deleted":
        delete_first(outage, monkeypatch)
        assert execute(outage, "SELECT printer_id FROM alerts").scalar_one() is None
    elif change in ("moved", "all_moved"):
        execute(outage, "INSERT INTO groups(id,name,is_org) VALUES(2,'Other',true)")
        execute(outage, "UPDATE printers SET org_id=2 WHERE id<=:last", last=3 if change == "all_moved" else 1)
    else:
        execute(outage, "INSERT INTO controlled_audiences(id,name) VALUES(1,'Members')")
        execute(outage, "INSERT INTO jobs(id,item_name,status,printer_id) VALUES(1,'Part','printing',2)")
        execute(outage, "INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                        "VALUES(1,'CUI',1,'Secure',1,'fixture',CURRENT_TIMESTAMP)")
        if change == "authorized":
            execute(outage, "INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(1,1)")
        from core.recipient_policy import outage_available
        with outage.factory() as db:
            assert not outage_available(db, [1, 2, 3], None, now=BASE + timedelta(minutes=12))

    actor = dict(id=1, role="admin" if change == "all_moved" else "operator", group_id=None)
    with outage.factory() as db:
        def unread():
            rows = asyncio.run(routes.list_alerts(current_user=actor, db=db, is_read=False))
            assert asyncio.run(routes.get_unread_count(actor, db)) == {"unread_count": len(rows)}
            return rows

        alert, = unread()
        exported, = asyncio.run(export_user_data(1, actor, db))["alerts"]
        assert (alert.title, alert.message) == (exported["title"], exported["message"])
        assert "metadata_json" not in exported
        if change in ("deleted", "authorized"):
            assert alert.message == original["message"]
            assert alert.metadata_json["printer_ids"] == ([2, 3] if change == "deleted" else [1, 2, 3])
        else:
            assert alert.title == alert.message == "Several printers stopped reporting"
            assert alert.printer_name is None and alert.printer_id is None
            assert "examples" not in alert.metadata_json and "Printer" not in str(alert.metadata_json)
        result = asyncio.run(routes.mark_alert_read(alert.id, Request({"type": "http"}), current_user=actor, db=db))
        assert result["is_read"] and not unread()


@both
def test_shared_redaction_lookup_is_fail_safe_and_bounded(outage):
    """Many outage alerts in one response: same redaction as one by one, with a fixed number of reads."""
    import json
    from sqlalchemy import event
    from core.controlled_redaction import redact_export

    assert check(outage, 600) == 1
    execute(outage, "INSERT INTO controlled_audiences(id,name) VALUES(1,'Members')")
    execute(outage, "INSERT INTO jobs(id,item_name,status,printer_id) VALUES(1,'Part','printing',2)")
    execute(outage, "INSERT INTO controlled_jobs(job_id,label,audience_id,printer_tag,retention_days,reason,marked_at) "
                    "VALUES(1,'CUI',1,'Secure',1,'fixture',CURRENT_TIMESTAMP)")
    actor = dict(id=1, role="operator", group_id=None)

    def alert(meta):
        return dict(id=1, alert_type="printer_offline", title="Named", message="Printer 2 and others",
                    printer_id=2, printer_name="Printer 2", metadata_json=meta)

    plain = dict(kind="group_outage", printer_ids=[1, 2, 3], examples=[dict(name="Printer 2")])
    # Valid JSON that a plain text search for the kind would miss.
    escaped = json.dumps(plain).replace("group_outage", "group\\u005foutage")
    assert "group_outage" not in escaped and json.loads(escaped) == plain
    oversized = dict(plain, printer_ids=[2, 2**63])

    def run(payload):
        reads = []

        def track(conn, cursor, statement, *args):
            if statement.lstrip().upper().startswith("SELECT"):
                reads.append(statement)

        with outage.factory() as db:
            event.listen(db.get_bind(), "before_cursor_execute", track)
            try:
                return redact_export(db, actor, payload, resource_kind="alert"), len(reads)
            finally:
                event.remove(db.get_bind(), "before_cursor_execute", track)

    for meta in (plain, escaped):
        (hidden,), _ = run([alert(meta)])
        assert hidden["title"] == hidden["message"] == "Several printers stopped reporting"
        assert hidden["metadata_json"] == {"kind": "group_outage"} and hidden["printer_name"] is None
    # An unusable member list is never sent to the database and names no printer it cannot check.
    (odd,), _ = run([alert(oversized)])
    assert odd["metadata_json"]["printer_ids"] == []
    few, few_reads = run([alert(plain), alert(escaped)])
    many, many_reads = run([alert(plain if n % 2 else escaped) for n in range(14)])
    assert many_reads == few_reads
    assert all(row["title"] == "Several printers stopped reporting" for row in few + many)
    execute(outage, "INSERT INTO controlled_audience_members(audience_id,user_id) VALUES(1,1)")
    (shown,), _ = run([alert(escaped)])
    assert shown["title"] == "Named" and shown["metadata_json"]["printer_ids"] == [1, 2, 3]


@both
def test_deferred_group_survives_first_deletion_until_last_recovery(outage, monkeypatch):
    from core.recipient_policy import resolve_deferred_scope
    from modules.notifications import digest_queue

    now = BASE + timedelta(minutes=12)
    monkeypatch.setattr(digest_queue, "utc_now", lambda: now)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: True)
    assert check(outage, 600) == 1
    delete_first(outage, monkeypatch)
    contact(outage, [2], now)
    with outage.factory() as db:
        rows = digest_queue.ready(db, "system", now)
        claimed = digest_queue.claim(db, rows)
        row, = claimed
        assert row["printer_ids"] == [2, 3] and row["printer_id"] == 2
        assert resolve_deferred_scope(db, row) == ({1}, None)
        contact(outage, [3], now)
        assert not digest_queue.delivery_window(db, claimed)[1]


@both
def test_pending_push_survives_first_deletion(outage, monkeypatch):
    from modules.notifications import external_handoffs

    assert check(outage, 600) == 1
    rid = execute(outage, "SELECT id FROM alert_external_handoffs WHERE channel='push'").scalar_one()
    delete_first(outage, monkeypatch)
    assert execute(outage, "SELECT printer_id FROM alert_external_handoffs WHERE id=:id", id=rid).scalar_one() is None
    now = datetime.now(timezone.utc) + timedelta(hours=1)
    contact(outage, [2], now)
    copies = []
    monkeypatch.setattr(alert_dispatcher, "_deliver_browser_push", lambda db, user, title, message, severity:
                        copies.append(message) or True)
    assert external_handoffs.replay(outage.engine, rid, now)
    assert copies == [outage.delivered[0].message]
