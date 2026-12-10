"""Cert-E F13-13.2-03 / F10-10.9-07: quiet-hours deferred deliveries (migration 032).

Migration 032 is registered through the post-027 mechanism (docs/SCHEMA_MIGRATIONS.md); these
tests also re-apply it to the bootstrapped test database (idempotent) and then exercise the real
production chain: org quiet hours configured over HTTP, both dispatchers, the real digest
driver, a real SMTP protocol peer and a real Web Push receiver.
"""
import importlib
import json
from datetime import timedelta

import http_ece
import pytest
from sqlalchemy import inspect, text
from core.db_compat import as_utc_datetime
from tests.test_contracts.test_first_layer_done_alert import (
    both_databases, disposable_postgres, native_engine, pg_engine, restart_db,
)

from tests.test_contracts.test_cert_E_notif_quiet import (  # noqa: F401
    admin_api, browser, configure_smtp, dispatch_printer, move_quiet_clock, notif_env, org_api, prefs, push_api,
    put_org, receiver, review_db, run_digest, signed_license, smtp_peer, subscribe, synthetic_dns, vapid, window)

MIGRATION = importlib.import_module("core.schema.migrations.032_quiet_hours_deferred_deliveries")


@pytest.fixture
def deferral_table(notif_env):
    engine = notif_env.get_bind()
    with engine.connect() as conn:
        MIGRATION.apply(conn)
        conn.commit()
    with engine.connect() as conn:
        MIGRATION.validate(conn)
    return engine


def _rows(engine, channels=("email", "push")):
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(
            "SELECT user_id,org_id,scope_key,channel,alert_type,state,outcome_reason FROM quiet_hours_deferred_deliveries "
            "ORDER BY user_id,channel")).mappings() if r["channel"] in channels]


def test_migration_032_is_additive_and_idempotent(notif_env):
    engine = notif_env.get_bind()
    with engine.connect() as conn:
        before = set(inspect(conn).get_table_names())
        # Registered: the bootstrapped database already has the table (additive upgrade of a
        # pre-032 database is covered by test_post027_migration_032.py).
        assert "quiet_hours_deferred_deliveries" in before
        MIGRATION.apply(conn); conn.commit()
        MIGRATION.apply(conn); conn.commit()  # re-apply: no error, no change
        MIGRATION.validate(conn)
        assert set(inspect(conn).get_table_names()) == before
    with pytest.raises(Exception):
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO quiet_hours_deferred_deliveries(id,user_id,scope_key,channel,alert_type,severity,title) "
                              "VALUES('x',1,'system','sms','print_failed','info','t')"))


@pytest.mark.parametrize("path", ["orm", "daemon"])
def test_email_only_user_receives_digest_of_suppressed_alert(org_api, admin_api, notif_env, deferral_table, smtp_peer,
                                                             monkeypatch, path):
    run_digest(notif_env)
    base, start, end = window()
    put_org(org_api, 1, quiet_hours_enabled=True, quiet_hours_start=start, quiet_hours_end=end)
    configure_smtp(admin_api, smtp_peer)
    prefs(notif_env, 1, "print_failed", in_app=False, email=True)
    dispatch_printer(path, 9, notif_env)
    assert smtp_peer.messages == []  # suppressed in real time
    with notif_env.get_bind().connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM alerts WHERE user_id=1")).scalar_one() == 0  # no in-app row
        assert conn.execute(text("SELECT message FROM quiet_hours_deferred_deliveries "
                                 "WHERE user_id=1 AND channel='email'")).scalar_one() == (
            "Details. Check the printer and filament before retrying.")
    assert _rows(deferral_table) == [{"user_id": 1, "org_id": 1, "scope_key": "org:1", "channel": "email",
                                      "alert_type": "print_failed", "state": "pending", "outcome_reason": None}]
    move_quiet_clock(monkeypatch, base + timedelta(minutes=35))
    run_digest(notif_env)
    message, = smtp_peer.wait(1)
    assert message["To"] == "student@example.test"
    html = message.get_body(preferencelist=("html",)).get_content()
    assert html.count("P1S-09: print failed") == 1
    assert _rows(deferral_table)[0]["state"] == "sent"
    run_digest(notif_env)  # same window: idempotent
    assert len(smtp_peer.messages) == 1


def test_push_only_user_and_in_app_user_are_not_double_delivered(org_api, admin_api, push_api, notif_env, deferral_table,
                                                                 receiver, smtp_peer, vapid, browser, monkeypatch):
    """Push-only user gets the deferred push; an in-app recipient gets one email row."""
    run_digest(notif_env)
    base, start, end = window()
    receiver.status = 201
    put_org(org_api, 1, quiet_hours_enabled=True, quiet_hours_start=start, quiet_hours_end=end)
    configure_smtp(admin_api, smtp_peer)
    subscribe(push_api, receiver, browser)
    prefs(notif_env, 1, "print_failed", in_app=False, email=False, push=True)
    prefs(notif_env, 3, "print_failed", in_app=True, email=True)
    dispatch_printer("daemon", 9, notif_env)
    assert [(r["user_id"], r["channel"]) for r in _rows(deferral_table)] == [(1, "push"), (3, "email")]
    move_quiet_clock(monkeypatch, base + timedelta(minutes=35))
    run_digest(notif_env)
    request, = receiver.wait(1)
    payload = json.loads(http_ece.decrypt(request["body"], private_key=browser["private"],
                                          auth_secret=browser["auth_raw"], version="aes128gcm"))
    assert payload["title"] == "1 alert during quiet hours"
    assert _rows(deferral_table)[0]["state"] == "sent"


def test_sibling_org_rows_stay_in_their_own_scope(org_api, notif_env, deferral_table, monkeypatch):
    """The resource-free row cannot establish its claimed org-2 ownership."""
    from unittest.mock import Mock
    from modules.reporting import report_runner
    send = Mock(return_value=True)
    monkeypatch.setattr(report_runner, "_deliver_digest_email", send)
    run_digest(notif_env)
    base, start, end = window()
    put_org(org_api, 1, quiet_hours_enabled=True, quiet_hours_start=start, quiet_hours_end=end)
    monkeypatch.setattr(report_runner, "get_smtp_config", lambda _: {"enabled": True})
    with notif_env.get_bind().begin() as conn:
        conn.execute(text("INSERT INTO quiet_hours_deferred_deliveries(id,user_id,org_id,scope_key,channel,alert_type,severity,title) "
                          "VALUES('org2row',1,2,'org:2','email','print_failed','critical','Other org alert')"))
        conn.execute(text("UPDATE quiet_hours_deferred_deliveries SET created_at=:at WHERE id='org2row'"),
                     {"at": base + timedelta(minutes=1)})
    move_quiet_clock(monkeypatch, base + timedelta(minutes=35))
    run_digest(notif_env)
    send.assert_not_called()
    assert [(r["state"], r["outcome_reason"]) for r in _rows(deferral_table)] == [("failed", "recipient_not_authorized")]


def test_undeliverable_deferred_row_is_marked_failed_with_reason(org_api, notif_env, deferral_table, monkeypatch):
    """No SMTP configured: the row is recorded failed (visible), never silently kept or resent."""
    run_digest(notif_env)
    base, start, end = window()
    put_org(org_api, 1, quiet_hours_enabled=True, quiet_hours_start=start, quiet_hours_end=end)
    prefs(notif_env, 1, "print_failed", in_app=False, email=True)
    dispatch_printer("orm", 9, notif_env)
    move_quiet_clock(monkeypatch, base + timedelta(minutes=35))
    run_digest(notif_env)
    row, = _rows(deferral_table)
    assert (row["state"], row["outcome_reason"]) == ("failed", "email:unconfigured")
    with notif_env.get_bind().connect() as conn:
        assert conn.execute(text("SELECT delivery_status FROM quiet_hours_digest_sends WHERE user_id=1")).scalar_one() \
            == "failed:email:unconfigured"


def test_retention_purges_sent_after_7_days_and_unsent_after_30(notif_env, deferral_table):
    from datetime import datetime, timezone
    from modules.notifications import deferred_deliveries
    now = datetime(2026, 10, 15, 12, tzinfo=timezone.utc)
    rows = [("s-old", "sent", "2026-10-07 11:00:00"), ("s-new", "sent", "2026-10-09 13:00:00"),
            ("f-old", "failed", "2026-09-14 11:00:00"), ("p-new", "pending", "2026-09-16 13:00:00")]
    with deferral_table.begin() as conn:
        for row_id, state, created in rows:
            conn.execute(text("INSERT INTO quiet_hours_deferred_deliveries(id,user_id,scope_key,channel,alert_type,severity,"
                              "title,state,created_at) VALUES(:i,1,'system','email','print_failed','info','t',:s,:c)"),
                         {"i": row_id, "s": state, "c": created})
    with deferral_table.begin() as conn:
        assert deferred_deliveries.purge(conn, now=now) == 2
    with deferral_table.connect() as conn:
        assert sorted(conn.execute(text("SELECT id FROM quiet_hours_deferred_deliveries")).scalars()) == ["p-new", "s-new"]


def test_without_table_recording_is_a_noop(notif_env):
    """A database not yet upgraded by 032 keeps the previous behaviour (no error, nothing recorded).
    032 is registered, so the bootstrapped table is dropped to model that database."""
    from modules.notifications import deferred_deliveries
    with notif_env.get_bind().begin() as conn:
        conn.execute(text("DROP TABLE quiet_hours_deferred_deliveries"))
    with notif_env.get_bind().begin() as conn:
        assert deferred_deliveries.available(conn) is False
        assert deferred_deliveries.record_suppressed(conn, org_id=1, scope="org:1", recipients={1: {"email"}},
                                                     alert_type="print_failed", severity="critical", title="t") == 0


def system_quiet_hours(db, start, end):
    from modules.notifications import quiet_hours
    for key, value in [('quiet_hours_enabled', 'true'), ('quiet_hours_start', start), ('quiet_hours_end', end)]:
        db.execute(text('DELETE FROM system_config WHERE key=:k'), {'k': key})
        db.execute(text('INSERT INTO system_config(key,value) VALUES(:k,:v)'), {'k': key, 'v': value})
    db.commit()
    quiet_hours.invalidate_cache()


@pytest.mark.parametrize("path", ["orm", "daemon"])
def test_org_alert_suppressed_by_system_quiet_hours_is_digested_by_the_system_digest(
        admin_api, notif_env, deferral_table, smtp_peer, monkeypatch, path):
    """Review M1: org 1 has no quiet hours of its own, so system quiet hours suppress its printer's
    alert. The deferral records scope 'system' and the system digest delivers it exactly once;
    the in-app recipient's digest (inherited gap) is delivered by the same system digest."""
    from modules.notifications import quiet_hours
    run_digest(notif_env)
    base, start, end = window()
    system_quiet_hours(notif_env, start, end)
    configure_smtp(admin_api, smtp_peer)
    prefs(notif_env, 1, "print_failed", in_app=False, email=True)   # email-only -> deferred row
    prefs(notif_env, 3, "print_failed", in_app=True, email=True)    # in-app plus held email
    dispatch_printer(path, 9, notif_env)
    assert smtp_peer.messages == []
    rows = _rows(deferral_table)
    assert [(r["user_id"], r["org_id"], r["scope_key"]) for r in rows] == [(1, 1, "system"), (3, 1, "system")]
    move_quiet_clock(monkeypatch, base + timedelta(minutes=35))
    quiet_hours.invalidate_cache()
    run_digest(notif_env)
    messages = smtp_peer.wait(2)
    assert sorted(m["To"] for m in messages) == ["admin@example.test", "student@example.test"]
    assert _rows(deferral_table)[0]["state"] == "sent"
    run_digest(notif_env)
    assert len(smtp_peer.messages) == 2


def test_webhook_digest_lists_each_alert_once_including_alerts_without_in_app_rows(
        org_api, notif_env, deferral_table, receiver, synthetic_dns, monkeypatch):
    """Review M2: two in-app recipients of one alert, plus a second alert nobody receives in-app:
    the org webhook digest carries each alert exactly once."""
    run_digest(notif_env)
    base, start, end = window()
    receiver.status = 204
    put_org(org_api, 1, quiet_hours_enabled=True, quiet_hours_start=start, quiet_hours_end=end,
            webhook_url=f"{synthetic_dns}/digest", webhook_type="generic")
    prefs(notif_env, 1, "print_failed", in_app=True)
    prefs(notif_env, 3, "print_failed", in_app=True)
    prefs(notif_env, 1, "print_complete", in_app=False)
    from core.base import AlertSeverity, AlertType
    from modules.notifications import alert_dispatch
    alert_dispatch.dispatch_alert("print_failed", "critical", "Shared failure", "x", printer_id=9)
    alert_dispatch.dispatch_alert("print_complete", "info", "Nobody in-app", "x", printer_id=9)
    with notif_env.get_bind().connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM alerts WHERE alert_type='print_complete'")).scalar_one() == 0
    move_quiet_clock(monkeypatch, base + timedelta(minutes=35))
    run_digest(notif_env)
    request, = receiver.wait(1)
    body = json.loads(request["body"])
    assert body["alert_count"] == 2
    assert sorted(a["title"] for a in body["alerts"]) == ["P1S-09: print failed", "P1S-09: print finished"]
    assert {r["state"] for r in _rows(deferral_table, channels=("webhook",))} == {"sent"}
    run_digest(notif_env)
    assert len(receiver.requests) == 1


@pytest.fixture
def held_clock(monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import Mock
    from modules.reporting import report_runner

    held = datetime.now(timezone.utc).replace(hour=2, minute=0, second=0, microsecond=0)
    move_quiet_clock(monkeypatch, held)
    send = Mock(return_value=True)
    monkeypatch.setattr(report_runner, "_deliver_digest_email", send)
    monkeypatch.setattr(report_runner, "get_smtp_config", lambda db: {"enabled": True})
    return held, send


def _set_farm(db, **settings):
    from modules.notifications import quiet_hours
    for key, value in settings.items():
        db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,:value) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value"),
                   {"key": key, "value": json.dumps(value)})
    db.commit()
    quiet_hours.invalidate_cache()


@pytest.mark.parametrize("path", ["orm", "daemon"])
@pytest.mark.parametrize("in_app", [True, False])
def test_zone_confirmation_delivers_held_alert_once(notif_env, held_clock, monkeypatch, path, in_app):
    from unittest.mock import Mock
    from modules.reporting import report_runner, report_digest
    held, _ = held_clock
    send = Mock(return_value=True)
    monkeypatch.setattr(report_runner, "_deliver_digest_email", report_digest._deliver_digest_email)
    monkeypatch.setattr(report_runner, "send_report_email", send)
    _set_farm(notif_env, quiet_hours_enabled=True, quiet_hours_start="22:00", quiet_hours_end="07:00",
              farm_timezone="Etc/GMT+6")
    run_digest(notif_env)
    prefs(notif_env, 1, "print_failed", in_app=in_app, email=True)
    dispatch_printer(path, 9, notif_env)
    for table in ("alerts", "quiet_hours_deferred_deliveries"):
        notif_env.execute(text(f"UPDATE {table} SET created_at=:held"), {"held": held})
    notif_env.commit()
    move_quiet_clock(monkeypatch, held + timedelta(hours=1))
    _set_farm(notif_env, quiet_hours_timezone_confirmed=True)
    run_digest(notif_env)
    run_digest(notif_env)
    send.assert_called_once()
    _, recipient, subject, html = send.call_args.args
    assert recipient == "student@example.test"
    assert "1 alert (" in subject and html.count("P1S-09: print failed") == 1
    assert notif_env.execute(text("SELECT delivery_status,window_ended_at FROM quiet_hours_digest_sends "
                                  "WHERE user_id=1")).one() == ("sent", (held + timedelta(hours=1)).isoformat())
    assert [r["state"] for r in _rows(notif_env.get_bind())] == ["sent"]


@pytest.mark.parametrize("change", ["edited", "off", "org_off", "org_on", "disabled", "org_disabled",
                                     "late", "expired", "live"])
def test_held_rows_follow_current_settings(notif_env, held_clock, monkeypatch, change):
    held, send = held_clock
    db = notif_env
    def org(**settings):
        db.execute(text("UPDATE groups SET settings_json=:settings WHERE id=1"),
                   {"settings": json.dumps(settings)})
        db.commit()
    _set_farm(db, quiet_hours_enabled=change not in ("org_off", "org_disabled", "live"))
    if change in ("org_off", "org_disabled"):
        org(quiet_hours_enabled=True)
    prefs(db, 1, "print_failed", in_app=True, email=True)
    from unittest.mock import Mock
    from modules.notifications import alert_dispatcher
    immediate = Mock(return_value=True)
    monkeypatch.setattr(alert_dispatcher, "_deliver_email", immediate)
    dispatch_printer("orm", 9, db)
    assert immediate.call_count == int(change == "live")
    if change == "edited":
        _set_farm(db, quiet_hours_start="12:00", quiet_hours_end="14:00")
    elif change == "org_off":
        org(quiet_hours_enabled=False)
    elif change == "org_disabled":
        org(quiet_hours_enabled=True, quiet_hours_digest_enabled=False)
    elif change == "disabled":
        _set_farm(db, quiet_hours_digest=False)
    elif change == "org_on":
        org(quiet_hours_enabled=True, quiet_hours_start="12:00", quiet_hours_end="14:00")
    elif change == "expired":
        db.execute(text("UPDATE quiet_hours_deferred_deliveries SET created_at=:ts"), {"ts": held-timedelta(hours=49)})
        db.commit()
    elif change == "late":
        move_quiet_clock(monkeypatch, held.replace(hour=7, minute=2))
        db.execute(text("UPDATE quiet_hours_deferred_deliveries SET created_at=:ts"), {"ts": held.replace(hour=7, minute=1)})
        db.commit()
    elif change == "live":
        db.execute(text("UPDATE alerts SET created_at=:ts"), {"ts": held + timedelta(minutes=5)})
        db.commit()
        _set_farm(db, quiet_hours_enabled=True)
        move_quiet_clock(monkeypatch, held.replace(hour=7))
    else:
        _set_farm(db, quiet_hours_enabled=False)
    run_digest(db)
    run_digest(db)
    rows = _rows(db.get_bind())
    if change in ("expired", "disabled", "org_disabled"):
        send.assert_not_called()
        assert [(r["state"], r["outcome_reason"]) for r in rows] == [
            ("failed", "expired" if change == "expired" else "digest_disabled")]
    elif change == "live":
        assert rows == []
        send.assert_not_called()
    else:
        send.assert_called_once()
        assert [r["state"] for r in rows] == ["sent"]


def test_max_hold_boundary_and_late_row_after_first_send(notif_env, held_clock, monkeypatch):
    from modules.notifications.deferred_deliveries import record_suppressed
    held, send = held_clock
    def enqueue(title, stamp):
        record_suppressed(notif_env, org_id=1, scope="system", recipients={1: {"email"}},
                          alert_type="print_failed", severity="info", title=title, printer_id=9, webhook=False)
        notif_env.execute(text("UPDATE quiet_hours_deferred_deliveries SET created_at=:ts WHERE title=:title"),
                          {"ts": stamp, "title": title})
        notif_env.commit()
    enqueue("At the limit", held - timedelta(hours=48))
    enqueue("Too old", held - timedelta(hours=48, microseconds=1))
    run_digest(notif_env)
    enqueue("Arrived after the poll", held)
    run_digest(notif_env)
    run_digest(notif_env)
    assert [[r["title"] for r in call.args[3]] for call in send.call_args_list] == [
        ["At the limit"], ["Arrived after the poll"]]
    assert notif_env.scalar(text("SELECT outcome_reason FROM quiet_hours_deferred_deliveries WHERE title='Too old'")) == "expired"


def test_poll_flushes_a_monitor_suppression_using_stale_settings(notif_env, held_clock, monkeypatch):
    from modules.notifications import quiet_hours
    held, send = held_clock
    _set_farm(notif_env, quiet_hours_enabled=True)
    run_digest(notif_env)
    assert quiet_hours.should_suppress_notification()  # Populate the monitor's 30-second cache.
    notif_env.execute(text("INSERT INTO system_config(key,value) VALUES('quiet_hours_end','02:01')"))
    notif_env.commit()
    move_quiet_clock(monkeypatch, held.replace(minute=2))
    prefs(notif_env, 1, "print_failed", in_app=True, email=True)
    dispatch_printer("daemon", 9, notif_env)
    assert [r["state"] for r in _rows(notif_env.get_bind())] == ["pending"]
    run_digest(notif_env)
    send.assert_called_once()
    assert [r["state"] for r in _rows(notif_env.get_bind())] == ["sent"]


def _held_email(db, stamp, *, owner=1, uid=1, printer=9, scope="system", title="Held"):
    from modules.notifications.deferred_deliveries import record_suppressed
    record_suppressed(db, org_id=owner, scope=scope, recipients={uid: {"email"}},
                      title=title, alert_type="print_failed", severity="warning", printer_id=printer, webhook=False)
    db.execute(text("UPDATE quiet_hours_deferred_deliveries SET created_at=:ts WHERE title=:title"),
               {"ts": stamp, "title": title})
    db.commit()


def _org_hours(db, org, enabled, end="07:00"):
    db.execute(text("UPDATE groups SET settings_json=:s WHERE id=:org"),
               {"org": org, "s": json.dumps({"quiet_hours_enabled": enabled, "quiet_hours_start": "22:00",
                                             "quiet_hours_end": end, "quiet_hours_digest_enabled": True})})
    db.commit()


@both_databases
@pytest.mark.usefixtures("pro_license")
def test_upgrade_delivers_only_recorded_holds(restart_db, held_clock, monkeypatch):
    db = restart_db
    held, send = held_clock
    _set_farm(db, quiet_hours_enabled=True)
    prefs(db, 1, "print_failed", in_app=True, email=True)
    prefs(db, 3, "print_failed", in_app=False, email=True)
    # The released dispatcher wrote an email row only for the external-only user.
    db.execute(text("INSERT INTO alerts(user_id,alert_type,severity,title,printer_id,created_at) "
                    "VALUES(1,'print_failed','warning','Old inbox alert',9,:t)"), {"t": held})
    db.execute(text("INSERT INTO quiet_hours_deferred_deliveries(id,user_id,org_id,scope_key,channel,alert_type,"
                    "severity,title,printer_id,created_at) VALUES('old',3,1,'system','email','print_failed',"
                    "'warning','Old external alert',9,:t)"), {"t": held})
    db.commit()
    move_quiet_clock(monkeypatch, held.replace(hour=7))
    _race_poll(db, monkeypatch)
    send.assert_called_once()
    assert send.call_args.args[2] == 3
    assert [r["title"] for r in send.call_args.args[3]] == ["Old external alert"]
    move_quiet_clock(monkeypatch, held.replace(hour=22))
    from core.base import AlertSeverity, AlertType
    from modules.notifications.alert_dispatcher import dispatch_alert
    assert dispatch_alert(db, AlertType.PRINT_FAILED, AlertSeverity.WARNING, "New inbox alert",
                          printer_id=9, target_user_ids=[1]) == 1
    move_quiet_clock(monkeypatch, held.replace(hour=7) + timedelta(days=1))
    run_digest(db)
    run_digest(db)
    assert sorted((c.args[2], [r["title"] for r in c.args[3]]) for c in send.call_args_list) == [
        (1, ["P1S-09: print failed"]), (3, ["Old external alert"])]
    assert db.scalar(text("SELECT count(*) FROM alerts WHERE title='Old inbox alert'")) == 1


@both_databases
@pytest.mark.usefixtures("pro_license")
@pytest.mark.parametrize("age_days", [4, 31])
def test_first_poll_expires_old_hold(restart_db, held_clock, age_days):
    held, send = held_clock
    _held_email(restart_db, held - timedelta(days=age_days))
    run_digest(restart_db)
    assert restart_db.execute(text("SELECT state,outcome_reason FROM quiet_hours_deferred_deliveries")).one() == (
        "failed", "expired")
    send.assert_not_called()


@pytest.mark.parametrize("switch_off", [False, True])
@both_databases
@pytest.mark.usefixtures("pro_license")
def test_org_rows_use_recorded_digest_switch_and_own_recipient(restart_db, held_clock, monkeypatch, switch_off):
    held, send = held_clock
    db = restart_db
    _set_farm(db, quiet_hours_enabled=False, quiet_hours_digest=False)
    _org_hours(db, 1, True)
    _org_hours(db, 2, True, end="09:00")
    db.execute(text("INSERT INTO printers(id,name,org_id) VALUES(11,'Other printer',2)"))
    db.commit()
    run_digest(db)
    _held_email(db, held, title="First", scope="org:1")
    _held_email(db, held, title="Second", scope="org:2", owner=2, uid=5, printer=11)
    if switch_off:
        _org_hours(db, 1, False)
    move_quiet_clock(monkeypatch, held.replace(hour=7))
    run_digest(db)
    assert [(c.args[2], c.args[3][0]["title"]) for c in send.call_args_list] == [(1, "First")]
    assert db.scalar(text("SELECT state FROM quiet_hours_deferred_deliveries WHERE title='Second'")) == "pending"
    db.execute(text("UPDATE groups SET settings_json=NULL WHERE id=2"))
    db.commit()
    run_digest(db)
    assert [(c.args[2], c.args[3][0]["title"]) for c in send.call_args_list] == [(1, "First"), (5, "Second")]


@both_databases
@pytest.mark.usefixtures("pro_license")
@pytest.mark.parametrize("reopen_by", ["clock", "settings"])
def test_reopened_window_leaves_next_recipient_pending(restart_db, held_clock, monkeypatch, reopen_by):
    held, send = held_clock
    db = restart_db
    _set_farm(db, quiet_hours_enabled=True)
    run_digest(db)
    for uid in (1, 3):
        _held_email(db, held, title=str(uid), uid=uid)
    move_quiet_clock(monkeypatch, held.replace(hour=7, minute=2))
    def reopen(*args):
        if reopen_by == "clock":
            move_quiet_clock(monkeypatch, held.replace(hour=22))
        else:
            _set_farm(db, quiet_hours_end="09:00")
        return True
    send.side_effect = reopen
    run_digest(db)
    send.assert_called_once()
    assert sorted(r["state"] for r in _rows(db.get_bind())) == ["pending", "sent"]
    ended, sent = db.execute(text("SELECT window_ended_at,sent_at FROM quiet_hours_digest_sends")).one()
    assert (as_utc_datetime(ended), as_utc_datetime(sent)) == (held.replace(hour=7), held.replace(hour=7, minute=2))


@pytest.mark.parametrize("release", ["scheduled", "edited"])
@both_databases
@pytest.mark.usefixtures("pro_license")
def test_generic_webhook_reports_window_end_and_attempt_separately(restart_db, held_clock, monkeypatch, release):
    from modules.notifications import channels, deferred_deliveries
    held, _ = held_clock
    db = restart_db
    _org_hours(db, 1, True)
    db.execute(text("UPDATE groups SET settings_json=:s WHERE id=1"), {"s": json.dumps({
        "quiet_hours_enabled": True, "webhook_url": "https://example.invalid/hook"})})
    db.commit()
    deferred_deliveries.record_suppressed(db, org_id=1, scope="org:1", recipients={}, webhook=True,
        alert_type="print_failed", severity="warning", title="Printer warning", printer_id=9)
    db.execute(text("UPDATE quiet_hours_deferred_deliveries SET created_at=:at"), {"at": held})
    db.commit()
    move_quiet_clock(monkeypatch, held + timedelta(minutes=1))
    run_digest(db)
    attempt = held.replace(hour=4 if release == "edited" else 7, minute=5)
    move_quiet_clock(monkeypatch, attempt)
    if release == "edited":
        db.execute(text("UPDATE groups SET settings_json=:s WHERE id=1"), {"s": json.dumps({
            "quiet_hours_enabled": True, "quiet_hours_end": "03:00", "webhook_url": "https://example.invalid/hook"})})
        db.commit()
    bodies = []
    def post(*args, **kwargs):
        bodies.append(kwargs["generic_body"])
        move_quiet_clock(monkeypatch, attempt + timedelta(minutes=10))
        return True
    monkeypatch.setattr(channels, "post_typed_webhook", post)
    run_digest(db)
    run_digest(db)
    body, = bodies
    stamps = (attempt if release == "edited" else held.replace(hour=7), attempt)
    assert (body["window_ended_at"], body["sent_at"]) == tuple(t.isoformat() for t in stamps)
    row = db.execute(text("SELECT window_ended_at,sent_at FROM quiet_hours_org_digest_sends")).one()
    assert tuple(map(as_utc_datetime, row)) == stamps


def _race_poll(db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from modules.notifications import digest_queue

    claim = digest_queue.claim
    barrier = Barrier(2)
    def compete(session, rows):
        barrier.wait(timeout=10)
        return claim(session, rows)
    with monkeypatch.context() as race:
        race.setattr(digest_queue, "claim", compete)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(run_digest, [db, db]))


@both_databases
@pytest.mark.usefixtures("pro_license")
@pytest.mark.parametrize("channel", ["email", "push", "webhook"])
def test_quiet_reopens_after_claim_before_first_call(restart_db, held_clock, monkeypatch, channel):
    from unittest.mock import Mock
    from modules.notifications import deferred_deliveries, digest_queue
    from modules.reporting import report_runner
    db = restart_db
    held, _ = held_clock
    _set_farm(db, quiet_hours_enabled=True)
    db.execute(text("UPDATE groups SET settings_json=:s WHERE id=1"),
               {"s": json.dumps({"webhook_url": "https://org.invalid"})})
    deferred_deliveries.record_suppressed(db, org_id=1, scope="system", printer_id=9,
        recipients={} if channel == "webhook" else {1: {channel}}, webhook=channel == "webhook",
        title="Held", alert_type="print_failed", severity="warning")
    db.commit()
    move_quiet_clock(monkeypatch, held.replace(hour=7))
    claim = digest_queue.claim
    def reopen(session, rows):
        claimed = claim(session, rows)
        move_quiet_clock(monkeypatch, held.replace(hour=22))
        return claimed
    send = Mock(return_value=True)
    monkeypatch.setattr(report_runner, "_deliver_digest_" + channel, send)
    with monkeypatch.context() as during_claim:
        during_claim.setattr(digest_queue, "claim", reopen)
        run_digest(db)
    send.assert_not_called()
    assert db.execute(text("SELECT state, delivered_at FROM quiet_hours_deferred_deliveries")).one() == ("pending", None)
    history = "quiet_hours_org_digest_sends" if channel == "webhook" else "quiet_hours_digest_sends"
    query = text(f"SELECT window_ended_at,delivery_status FROM {history}")
    assert db.execute(query).all() == []
    next_end = held.replace(hour=7) + timedelta(days=1)
    move_quiet_clock(monkeypatch, next_end)
    run_digest(db)
    send.assert_called_once()
    end, status = db.execute(query).one()
    assert (as_utc_datetime(end), status) == (next_end, "sent")


@both_databases
@pytest.mark.usefixtures("pro_license")
@pytest.mark.parametrize("change", ["quiet", "disabled", "org_disabled"])
def test_recheck_between_email_and_push(restart_db, held_clock, monkeypatch, change):
    from unittest.mock import Mock
    from modules.notifications.deferred_deliveries import record_suppressed
    from modules.reporting import report_runner
    db = restart_db
    held, email = held_clock
    _set_farm(db, quiet_hours_enabled=True)
    scope = "org:1" if change == "org_disabled" else "system"
    if scope == "org:1":
        _org_hours(db, 1, True)
    record_suppressed(db, org_id=1, scope=scope, recipients={1: {"email", "push"}},
                      title="Held", alert_type="print_failed", severity="warning", printer_id=9, webhook=False)
    db.commit()
    move_quiet_clock(monkeypatch, held.replace(hour=7))
    def after_email(*_):
        assert db.scalar(text("SELECT delivery_status FROM quiet_hours_digest_sends")) == "pending"
        if change == "disabled":
            _set_farm(db, quiet_hours_digest=False)
        elif change == "org_disabled":
            db.execute(text("UPDATE groups SET settings_json=:settings WHERE id=1"),
                       {"settings": json.dumps({"quiet_hours_enabled": True, "quiet_hours_digest_enabled": False})})
            db.commit()
        else:
            move_quiet_clock(monkeypatch, held.replace(hour=22))
        return True
    email.side_effect = after_email
    push = Mock(return_value=True)
    monkeypatch.setattr(report_runner, "_deliver_digest_push", push)
    run_digest(db)
    email.assert_called_once()
    push.assert_not_called()
    if change != "quiet":
        assert db.execute(text("SELECT channel,state,outcome_reason FROM quiet_hours_deferred_deliveries "
                               "ORDER BY channel")).all() == [("email", "sent", None), ("push", "failed", "digest_disabled")]
        return
    assert db.execute(text("SELECT channel,state FROM quiet_hours_deferred_deliveries ORDER BY channel")).all() == [
        ("email", "sent"), ("push", "pending")]
    db.commit()
    move_quiet_clock(monkeypatch, held.replace(hour=7) + timedelta(days=1))
    _race_poll(db, monkeypatch)
    run_digest(db)
    email.assert_called_once()
    push.assert_called_once()


@both_databases
@pytest.mark.usefixtures("pro_license")
@pytest.mark.parametrize("first_ok,expire", [(True, False), (False, False), (True, True)])
def test_recheck_between_webhook_destinations(restart_db, held_clock, monkeypatch, first_ok, expire):
    from modules.notifications.deferred_deliveries import record_suppressed
    from modules.reporting import report_runner
    db = restart_db
    held, _ = held_clock
    _set_farm(db, quiet_hours_enabled=True)
    urls = ["https://first.invalid", "https://second.invalid"]
    for url in urls:
        db.execute(text("INSERT INTO webhooks(name,url,webhook_type,is_enabled) VALUES('Digest',:url,'generic',TRUE)"),
                   {"url": url})
    record_suppressed(db, org_id=None, scope="system", recipients={}, title="Held",
                      alert_type="print_failed", severity="warning")
    end = held.replace(hour=7)
    if expire:
        db.execute(text("UPDATE quiet_hours_deferred_deliveries SET created_at=:stamp"),
                   {"stamp": end - timedelta(hours=48)})
    db.commit()
    stale_row = db.execute(text("SELECT * FROM quiet_hours_deferred_deliveries")).mappings().one()
    db.commit()
    calls = []
    def deliver(url, *_args, **_kwargs):
        calls.append(url)
        if url == urls[0]:
            move_quiet_clock(monkeypatch, end + timedelta(microseconds=1) if expire else held.replace(hour=22))
            return first_ok
        return True
    monkeypatch.setattr(report_runner, "_deliver_digest_webhook", deliver)
    move_quiet_clock(monkeypatch, held.replace(hour=7))
    run_digest(db)
    assert calls == urls[:1]
    hook_ids = db.scalars(text("SELECT id FROM webhooks ORDER BY id")).all()
    history = text("SELECT scope_key,window_ended_at,delivery_status FROM quiet_hours_org_digest_sends ORDER BY window_ended_at")
    first_status = "sent" if first_ok else "failed:webhook"
    first = db.execute(history).one()
    assert (first.scope_key, as_utc_datetime(first.window_ended_at), first.delivery_status) == (
        f"webhook:{hook_ids[0]}", end, first_status)
    if expire:
        assert db.execute(text("SELECT state,outcome_reason FROM quiet_hours_deferred_deliveries")).one() == (
            "failed", "expired")
        return
    assert db.scalar(text("SELECT state FROM quiet_hours_deferred_deliveries")) == "pending"
    db.commit()
    move_quiet_clock(monkeypatch, held.replace(hour=7) + timedelta(days=1))
    # A worker that selected the original row before the pause cannot replay its first hook.
    from modules.notifications import digest_queue
    assert digest_queue.claim(db, [stale_row]) == []
    _race_poll(db, monkeypatch)
    run_digest(db)
    assert calls == urls
    assert [(key, as_utc_datetime(stamp), status) for key, stamp, status in db.execute(history)] == [
        (f"webhook:{hook_ids[0]}", end, first_status), (f"webhook:{hook_ids[1]}", end + timedelta(days=1), "sent")]
    assert db.scalar(text("SELECT state FROM quiet_hours_deferred_deliveries")) == ("sent" if first_ok else "failed")
