"""A committed external alert must survive a stop before its channel is called."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from core import db_utils, license_manager
from core.base import AlertSeverity, AlertType
from core.registry import registry
from modules.notifications import alert_dispatch, alert_dispatcher, alert_outbox, channels, quiet_hours
from modules.organizations.services import OrgSettingsService
from modules.push import fanout
from modules.push.models import PushDevice
from tests.test_contracts.test_cert_E_notif_quiet import prefs
from tests.test_contracts.test_first_layer_done_alert import (
    both_databases, disposable_postgres, native_engine, pg_engine, restart_db,
)


DEVICE = "fixture-device"  # a push device handle for fixtures, not a credential


class ProcessStopped(BaseException):
    pass


@contextmanager
def stopped_after_commit(engine, monkeypatch):
    begin = engine.begin

    @contextmanager
    def stop_after_commit():
        with begin() as connection:
            yield connection
        raise ProcessStopped

    with monkeypatch.context() as crash:
        crash.setattr(engine, "begin", stop_after_commit)
        with pytest.raises(ProcessStopped):
            yield


def age_copies(db, age=timedelta(minutes=1)):
    db.execute(text("UPDATE alert_external_handoffs SET created_at=:stamp, lease_until=:stamp"),
               {"stamp": datetime.now(timezone.utc) - age})
    db.commit()


def assert_replay_drained(db, *transports):
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    counts = [send.call_count for send in transports]
    age_copies(db)
    assert alert_outbox.sweep(db.get_bind()) == 0
    assert [send.call_count for send in transports] == counts
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0


@both_databases
@pytest.mark.parametrize("source", ["daemon", "direct"])
@pytest.mark.parametrize("channel", ["email", "web_push", "native_push", "system_webhook", "org_webhook"])
def test_restart_between_staging_and_handoff(restart_db, channel, source, monkeypatch):
    db = restart_db
    engine = db.get_bind()
    monkeypatch.setattr(db_utils, "engine", engine)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **kwargs: False)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    handoff = Mock(return_value=True)
    if channel == "email":
        monkeypatch.setattr(channels, "send_email", handoff)
        monkeypatch.setattr(alert_dispatcher, "_deliver_email", handoff)
    elif channel == "web_push":
        monkeypatch.setattr(channels, "send_push_notification", handoff)
        monkeypatch.setattr(alert_dispatcher, "_deliver_browser_push", handoff)
    elif channel == "native_push":
        db.add(PushDevice(user_id=1, device_id="fixture", platform="apns", token=DEVICE))
        monkeypatch.setattr(fanout, "get_provider", lambda **_: SimpleNamespace(send_push_result=handoff))
        handoff.return_value = SimpleNamespace(status="accepted")
    elif channel == "system_webhook":
        db.execute(text("INSERT INTO webhooks (name,url,webhook_type) "
                        "VALUES ('Fixture','https://alerts.example.test/fixture','slack')"))
        monkeypatch.setattr(license_manager, "get_license", lambda: SimpleNamespace(has_feature=lambda _: True))
        # Run the worker inline so the observation is deterministic and no network is used.
        monkeypatch.setattr(channels, "threading", SimpleNamespace(
            Thread=lambda *, target, daemon: SimpleNamespace(start=target)))
        monkeypatch.setattr(channels, "safe_post", handoff)
        handoff.return_value = SimpleNamespace(status_code=200)
    else:
        db.execute(text("UPDATE groups SET settings_json=:settings WHERE id=1"),
                   {"settings": '{"webhook_url":"https://alerts.example.test/fixture"}'})
        monkeypatch.setattr(registry, "_providers", registry.providers | {"OrgSettingsProvider": OrgSettingsService()})
        monkeypatch.setattr(alert_dispatcher, "_send_org_webhook", handoff)
    prefs(db, 1, "bed_cooled", in_app=channel not in ("email", "web_push"),
          push=channel == "web_push", email=channel == "email")

    def dispatch(title):
        printer = None if channel == "system_webhook" else 9
        if source == "daemon":
            alert_dispatch.dispatch_alert("bed_cooled", "info", title, "Fixture message",
                                         printer_id=printer, dispatch_engine=engine)
        else:
            alert_dispatcher.dispatch_alert(db, AlertType.BED_COOLED, AlertSeverity.INFO, title,
                                            "Fixture message", printer_id=printer)

    dispatch("Control")
    handoff.assert_called_once()
    handoff.reset_mock()
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    if source == "daemon":
        with stopped_after_commit(engine, monkeypatch):
            dispatch("Interrupted")
    else:
        with monkeypatch.context() as stop:
            stop.setattr(alert_dispatcher, "deliver_staged_alert", Mock(side_effect=ProcessStopped))
            with pytest.raises(ProcessStopped):
                dispatch("Interrupted")
    handoff.assert_not_called()
    with engine.connect() as connection:
        if channel in ("email", "web_push"):
            assert connection.scalar(text("SELECT count(*) FROM alert_send_claims WHERE user_id=1 AND channel=:channel"),
                                     {"channel": "email" if channel == "email" else "push"}) == 2
        else:
            assert connection.scalar(text("SELECT count(*) FROM alerts WHERE user_id=1 AND title='Interrupted'")) == 1
    age_copies(db)
    alert_outbox.sweep(engine, older_than_seconds=0)
    handoff.assert_called_once()
    if channel == "native_push":
        assert handoff.call_args.kwargs["title"] == "Interrupted"
    elif channel == "system_webhook":
        assert "Interrupted" in handoff.call_args.kwargs["json"]["blocks"][0]["text"]["text"]
    else:
        assert "Interrupted" in handoff.call_args.args
    assert_replay_drained(db, handoff)


@both_databases
@pytest.mark.parametrize("state", ["quiet", "unsubscribed", "deleted", "expired", "young", "exhausted"])
def test_replay_uses_current_recipient_and_window(restart_db, monkeypatch, caplog, state):
    db = restart_db
    engine = db.get_bind()
    send = Mock(return_value=True)
    monkeypatch.setattr(channels, "send_email", send)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    prefs(db, 4, "bed_cooled", in_app=False, email=True)
    with stopped_after_commit(engine, monkeypatch):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Private fixture", "Private body",
                                     printer_id=9, dispatch_engine=engine)
    age = {"expired": timedelta(hours=25), "young": timedelta(seconds=1)}.get(state, timedelta(minutes=1))
    if state == "young":
        now = datetime.now(timezone.utc)
        monkeypatch.setattr(alert_outbox, "datetime", SimpleNamespace(now=lambda _: now))
    age_copies(db, age)
    if state == "quiet":
        monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: True)
    elif state == "unsubscribed":
        db.execute(text("UPDATE alert_preferences SET email=FALSE WHERE user_id=4"))
    elif state == "deleted":
        assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs WHERE user_id=4")) == 1
        db.execute(text("DELETE FROM users WHERE id=4"))
        # Both engines cascade the deletion before a sweeper can observe a missing user.
        assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    elif state == "exhausted":
        address = db.scalar(text("SELECT email FROM users WHERE id=4"))
        assert address == "outsider@example.test"

        def crash_in_transport(*args, **kwargs):
            with engine.connect() as observer:
                assert observer.scalar(text("SELECT attempts FROM alert_external_handoffs")) == send.call_count
            raise ProcessStopped

        send.side_effect = crash_in_transport
        for count in range(1, 4):
            with pytest.raises(ProcessStopped):
                alert_outbox.sweep(engine)
            assert db.scalar(text("SELECT attempts FROM alert_external_handoffs")) == count
            age_copies(db)  # Each simulated restart waits for the crashed sender's lease.
        send.reset_mock()
    db.commit()
    assert alert_outbox.sweep(engine) == 0
    send.assert_not_called()
    if state == "quiet":
        assert db.execute(text("SELECT user_id,channel,title,state FROM quiet_hours_deferred_deliveries")).one() == (
            4, "email", "Private fixture", "pending")
        assert alert_outbox.sweep(engine) == 0
        send.assert_not_called()
    if state == "young":
        assert db.scalar(text("SELECT attempts FROM alert_external_handoffs")) == 0
        assert db.scalar(text("SELECT count(*) FROM quiet_hours_deferred_deliveries")) == 0
        age_copies(db)
        monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
        assert alert_outbox.sweep(engine) == 1
        send.assert_called_once_with(4, "bed_cooled", "Private fixture", "Private body", printer_id=9, job_id=None)
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    if state == "exhausted":
        assert alert_outbox.sweep(engine) == 0
        warnings = [r for r in caplog.records if "exhausted" in r.getMessage()]
        assert len(warnings) == 1
        assert warnings[0].levelno == logging.WARNING
        assert all(word not in warnings[0].getMessage() for word in ("Private", "fixture", "body", address, "@"))
    assert_replay_drained(db, send)


@both_databases
@pytest.mark.parametrize("org", [False, True])
@pytest.mark.parametrize("change", ["unchanged", "changed", "removed"])
def test_original_webhook_only(restart_db, monkeypatch, org, change):
    db = restart_db
    engine = db.get_bind()
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(registry, "_providers", registry.providers | {"OrgSettingsProvider": OrgSettingsService()})
    if org:
        db.execute(text("""UPDATE groups SET settings_json='{"webhook_url":"https://original.example.test"}' WHERE id=1"""))
        send = Mock()
        monkeypatch.setattr(alert_dispatcher, "_send_org_webhook", send)
    else:
        db.execute(text("INSERT INTO webhooks(name,url,webhook_type) VALUES ('one','https://original.example.test','slack')"))
        monkeypatch.setattr(db_utils, "engine", engine)
        monkeypatch.setattr(license_manager, "get_license", lambda: SimpleNamespace(has_feature=lambda _: True))
        monkeypatch.setattr(channels, "threading", SimpleNamespace(
            Thread=lambda *, target, daemon: SimpleNamespace(start=target)))
        send = Mock(return_value=SimpleNamespace(status_code=200))
        monkeypatch.setattr(channels, "safe_post", send)
    db.commit()
    with stopped_after_commit(engine, monkeypatch):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Update", printer_id=9 if org else None, dispatch_engine=engine)
    row = db.execute(text("SELECT destination,fingerprint FROM alert_external_handoffs")).one()
    assert "original" not in str(row) and len(row.fingerprint) == 32
    if change != "unchanged" and org:
        db.execute(text("UPDATE groups SET settings_json=:settings WHERE id=1"),
                   {"settings": '{}' if change == "removed" else '{"webhook_url":"https://replacement.example.test"}'})
    elif change == "removed":
        db.execute(text("DELETE FROM webhooks"))
    elif change == "changed":
        db.execute(text("UPDATE webhooks SET url='https://replacement.example.test'"))
    age_copies(db)
    assert alert_outbox.sweep(engine) == int(change == "unchanged")
    if change == "unchanged":
        send.assert_called_once()
        assert send.call_args.args[0] == "https://original.example.test"
    else:
        send.assert_not_called()
    assert_replay_drained(db, send)


@both_databases
def test_normal_channel_failure_clears_only_its_claim_and_copy(restart_db, monkeypatch):
    db = restart_db
    prefs(db, 1, "bed_cooled", in_app=False, email=True, push=True)
    email = Mock(side_effect=RuntimeError)
    monkeypatch.setattr(channels, "send_email", email)
    monkeypatch.setattr(channels, "send_push_notification", Mock(return_value=True))
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    alert_dispatch.dispatch_alert("bed_cooled", "info", "Update", printer_id=9, dispatch_engine=db.get_bind())
    email.assert_called_once_with(1, "bed_cooled", "Update", "", printer_id=9, job_id=None)
    assert db.execute(text("SELECT channel FROM alert_send_claims")).scalars().all() == ["push"]
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0


@both_databases
@pytest.mark.parametrize("failed", [False, True])
def test_quiet_deferral_commits_with_inbox_even_on_stop(restart_db, monkeypatch, failed):
    from modules.notifications import deferred_deliveries
    db = restart_db
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    prefs(db, 3, "bed_cooled", in_app=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: True)
    if failed:
        def refuse(conn, **_):
            # A real statement error aborts the savepoint on PostgreSQL.
            conn.execute(text("SELECT * FROM nonexistent_deferral_fixture"))
        monkeypatch.setattr(deferred_deliveries, "record_suppressed", refuse)
    with stopped_after_commit(db.get_bind(), monkeypatch):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Quiet", printer_id=9, dispatch_engine=db.get_bind())
    assert db.execute(text("SELECT user_id FROM alerts")).scalars().all() == [3]
    assert db.execute(text("SELECT user_id FROM quiet_hours_deferred_deliveries")).scalars().all() == ([] if failed else [1])


@both_databases
@pytest.mark.parametrize("kind, actor, uid", [("queue_added", 2, 2), ("job_approved", 3, 1), ("job_submitted", 1, 3)])
def test_outbox_stage_survives_postcommit_stop(restart_db, monkeypatch, kind, actor, uid):
    db = restart_db
    engine = db.get_bind()
    prefs(db, uid, kind, in_app=False, email=True)
    db.execute(text("UPDATE groups SET owner_id=3 WHERE id=1"))
    rid = alert_outbox.enqueue(db, 13, kind, actor)
    db.commit()
    send = Mock(return_value=True)
    monkeypatch.setattr(alert_dispatcher, "_deliver_email", send)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    with monkeypatch.context() as crash:
        crash.setattr(alert_dispatcher, "_deliver_staged_alert", Mock(side_effect=ProcessStopped))
        with pytest.raises(ProcessStopped):
            alert_outbox.dispatch(engine, rid)
    assert db.scalar(text("SELECT count(*) FROM alert_outbox")) == 0
    age_copies(db)
    assert alert_outbox.sweep(engine) == 1
    assert send.call_count == 1 and send.call_args.args[1] == uid
    assert_replay_drained(db, send)


@both_databases
def test_first_layer_external_copy_survives_second_commit(restart_db, monkeypatch):
    from modules.notifications import first_layer
    from tests.test_contracts.test_first_layer_done_alert import stop_after_first_layer_claim
    db = restart_db
    prefs(db, 1, "first_layer_done", in_app=False, email=True)
    send = Mock(return_value=True)
    monkeypatch.setattr(channels, "send_email", send)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    stop_after_first_layer_claim(db, monkeypatch, 13)
    with stopped_after_commit(db.get_bind(), monkeypatch):
        first_layer.dispatch_pending(db.get_bind(), "printer.first_layer_fired.9", 71)
    age_copies(db)
    assert alert_outbox.sweep(db.get_bind()) == 1
    assert send.call_count == 1 and send.call_args.args[:2] == (1, "first_layer_done")
    assert_replay_drained(db, send)


@both_databases
def test_partial_system_fanout_replays_only_the_unfinished_destination(restart_db, monkeypatch):
    db = restart_db
    engine = db.get_bind()
    monkeypatch.setattr(db_utils, "engine", engine)
    monkeypatch.setattr(license_manager, "get_license", lambda: SimpleNamespace(has_feature=lambda _: True))
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(channels, "threading", SimpleNamespace(
        Thread=lambda *, target, daemon: SimpleNamespace(start=target)))
    for name in ("first", "second"):
        db.execute(text("INSERT INTO webhooks(name,url,webhook_type) VALUES (:name,:url,'slack')"),
                   {"name": name, "url": f"https://{name}.example.test"})
    db.commit()
    send = Mock(side_effect=[SimpleNamespace(status_code=200), ProcessStopped])
    monkeypatch.setattr(channels, "safe_post", send)
    with pytest.raises(ProcessStopped):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Two hooks", dispatch_engine=engine)
    first, second = (c.args[0] for c in send.call_args_list)
    assert second != first
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 1
    db.execute(text("INSERT INTO webhooks(name,url,webhook_type) VALUES ('later','https://later.example.test','slack')"))
    age_copies(db)
    send.reset_mock()
    send.side_effect = None
    send.return_value = SimpleNamespace(status_code=200)
    assert alert_outbox.sweep(engine) == 1
    assert [c.args[0] for c in send.call_args_list] == [second]
    assert_replay_drained(db, send)


@both_databases
def test_failed_replay_releases_the_original_claim_only(restart_db, monkeypatch):
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=True, push=True)
    monkeypatch.setattr(channels, "send_email", Mock(side_effect=RuntimeError))
    monkeypatch.setattr(channels, "send_push_notification", Mock(return_value=True))
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    with stopped_after_commit(engine, monkeypatch):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Recover", printer_id=9, dispatch_engine=engine)
    before = db.execute(text("SELECT alert_key,claimed_at FROM alert_send_claims WHERE channel='push'")).one()
    age_copies(db)
    assert alert_outbox.sweep(engine) == 2
    assert db.execute(text("SELECT channel,alert_key,claimed_at FROM alert_send_claims")).all() == [("push", *before)]
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    assert_replay_drained(db, channels.send_email, channels.send_push_notification)


@both_databases
def test_quiet_backlog_does_not_hide_other_scopes(restart_db, monkeypatch):
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    send = Mock(return_value=True)
    monkeypatch.setattr(channels, "send_email", send)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    for index, printer in enumerate([9] * 5 + [None]):
        with stopped_after_commit(engine, monkeypatch):
            alert_dispatch.dispatch_alert("bed_cooled", "info", f"Scope {index}", printer_id=printer, dispatch_engine=engine)
    now = datetime.now(timezone.utc)
    db.execute(text("UPDATE alert_external_handoffs SET created_at=:t, lease_until=:t WHERE printer_id IS NULL"),
               {"t": now - timedelta(hours=1)})
    db.execute(text("UPDATE alert_external_handoffs SET created_at=:t, lease_until=:t WHERE printer_id IS NOT NULL"),
               {"t": now - timedelta(hours=2)})
    db.commit()
    monkeypatch.setattr(alert_outbox, "MAX_SWEEP_CANDIDATES", 1)
    quiet = Mock(side_effect=lambda *, org_id, **_: org_id == 1)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", quiet)
    assert alert_outbox.sweep(engine, limit=1) == 1
    assert send.call_count == 1 and send.call_args.kwargs["printer_id"] is None
    assert db.execute(text("SELECT printer_id,attempts FROM alert_external_handoffs")).all() == [(9, 0)] * 4
    assert db.execute(text("SELECT org_id,channel,state FROM quiet_hours_deferred_deliveries")).one() == (
        1, "email", "pending")
    assert [call.kwargs["org_id"] for call in quiet.call_args_list].count(1) == 2
    for _ in range(4):
        assert alert_outbox.sweep(engine, limit=1) == 0
    assert_replay_drained(db, send)


@both_databases
def test_terminal_outbox_recovers_the_committed_external_copy(restart_db, monkeypatch):
    from core.economic_identity import _add_created
    from core.economic_source_creation import _create_attempt
    from core.job_terminal_observations import claim_terminal
    from modules.jobs.models import Job
    from modules.orders.models import Order, OrderItem, Product
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "print_complete", in_app=False, email=True)
    product = Product(name="Workshop part", org_id=1)
    db.add(product)
    db.flush()
    order = _add_created(db, Order(org_id=1), "order", owner_org_id=1)
    item = _add_created(db, OrderItem(order_id=order.id, product_id=product.id), "item", owner_org_id=1)
    job = _add_created(db, Job(item_name="Workshop part", order_item_id=item.id, charged_to_org_id=1),
                       "job", owner_org_id=1)
    job_id = job.id
    attempt = _create_attempt(db.connection(), {"scheduled_job_id": job_id, "printer_id": 9,
                              "status": "running", "started_at": datetime.now(timezone.utc)})
    db.execute(text("UPDATE print_jobs SET status='completed' WHERE id=:id"), {"id": attempt.id})
    assert claim_terminal(db.connection(), attempt.id)
    oid = db.scalar(text("SELECT id FROM alert_outbox WHERE alert_kind=:kind"), {"kind": f"terminal:{attempt.id}"})
    db.commit()
    send = Mock(return_value=True)
    monkeypatch.setattr(alert_dispatcher, "_deliver_email", send)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    with monkeypatch.context() as crash:
        crash.setattr(alert_dispatcher, "_deliver_staged_alert", Mock(side_effect=ProcessStopped))
        with pytest.raises(ProcessStopped):
            alert_outbox.dispatch(engine, oid)
    assert db.execute(text("SELECT source, user_id, printer_id, job_id FROM alert_external_handoffs")).all() == [
        ("outbox", 1, 9, job_id)]
    age_copies(db)
    assert alert_outbox.sweep(engine) == 1
    assert send.call_count == 1 and send.call_args.args[1] == 1
    assert_replay_drained(db, send)


@both_databases
def test_outbox_raising_webhook_is_finished(restart_db, monkeypatch):
    db = restart_db
    prefs(db, 1, "job_approved", in_app=True)
    db.execute(text("""UPDATE groups SET settings_json='{"webhook_url":"https://original.example.test"}' WHERE id=1"""))
    monkeypatch.setattr(registry, "_providers", registry.providers | {"OrgSettingsProvider": OrgSettingsService()})
    send = Mock(side_effect=RuntimeError)
    monkeypatch.setattr(alert_dispatcher, "_send_org_webhook", send)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    oid = alert_outbox.enqueue(db, 13, "job_approved", 3)
    db.commit()
    assert alert_outbox.dispatch(db.get_bind(), oid)
    send.assert_called_once()
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0


@both_databases
def test_replay_preserves_staged_webhook_copy(restart_db, monkeypatch):
    from modules.notifications import external_handoffs
    db = restart_db
    engine = db.get_bind()
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(registry, "_providers", registry.providers | {"OrgSettingsProvider": OrgSettingsService()})
    db.execute(text("""UPDATE groups SET settings_json='{"webhook_url":"https://original.example.test"}' WHERE id=1"""))
    db.commit()
    with monkeypatch.context() as restricted:
        restricted.setattr(external_handoffs, "external_copy", lambda *a, **k: ("Controlled work", "Status changed"))
        with stopped_after_commit(engine, monkeypatch):
            alert_dispatch.dispatch_alert("bed_cooled", "info", "Restricted original", printer_id=9, dispatch_engine=engine)
    assert db.execute(text("SELECT title,message FROM alert_external_handoffs")).one() == ("Controlled work", "Status changed")
    age_copies(db)
    send = Mock()
    monkeypatch.setattr(alert_dispatcher, "_send_org_webhook", send)
    assert alert_outbox.sweep(engine) == 1
    assert send.call_args.args[3:5] == ("Controlled work", "Status changed")
    assert_replay_drained(db, send)


@both_databases
def test_mid_fanout_stop_preserves_repeats_for_unsent_channels(restart_db, monkeypatch):
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=True, push=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(channels, "send_push_notification", Mock(side_effect=ProcessStopped))
    send = Mock(return_value=True)
    monkeypatch.setattr(channels, "send_email", send)
    with pytest.raises(ProcessStopped):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Repeat", printer_id=9, dispatch_engine=engine)
    send.assert_not_called()
    assert set(db.execute(text("SELECT channel FROM alert_send_claims")).scalars()) == {"push", "email"}
    assert set(db.execute(text("SELECT channel FROM alert_external_handoffs")).scalars()) == {"push", "email"}
    alert_dispatch.dispatch_alert("bed_cooled", "info", "Repeat", printer_id=9, dispatch_engine=engine)
    send.assert_not_called()
    monkeypatch.setattr(channels, "send_push_notification", Mock(return_value=True))
    age_copies(db)
    assert alert_outbox.sweep(engine) == 2
    send.assert_called_once()
    assert_replay_drained(db, send, channels.send_push_notification)


@both_databases
def test_native_device_quiet_hours_hold_the_original_copy(restart_db, monkeypatch):
    db = restart_db
    db.add(PushDevice(user_id=1, device_id="fixture", platform="apns", token=DEVICE))
    prefs(db, 1, "bed_cooled", in_app=True)
    engine = db.get_bind()
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(fanout, "_is_in_quiet_hours", lambda _: False)
    send = Mock(return_value=SimpleNamespace(status="accepted"))
    monkeypatch.setattr(fanout, "get_provider", lambda **_: SimpleNamespace(send_push_result=send))
    with stopped_after_commit(engine, monkeypatch):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Device window", printer_id=9, dispatch_engine=engine)
    age_copies(db)
    with monkeypatch.context() as night:
        night.setattr(fanout, "_is_in_quiet_hours", lambda _: True)
        assert alert_outbox.sweep(engine) == 0
    send.assert_not_called()
    assert db.scalar(text("SELECT attempts FROM alert_external_handoffs")) == 0
    assert alert_outbox.sweep(engine) == 1
    assert send.call_count == 1 and send.call_args.kwargs["title"] == "Device window"
    assert_replay_drained(db, send)


@both_databases
def test_replayed_outbox_push_commits_expired_subscription_cleanup(restart_db, monkeypatch):
    import pywebpush
    from tests.test_contracts.test_alert_transaction_staging_behavior import push_response_error
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "queue_added", in_app=False, push=True)
    db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) VALUES "
                    "(1,'https://push.example.test/fixture','fixture','fixture')"))
    oid = alert_outbox.enqueue(db, 13, "queue_added", 1)
    db.commit()
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "synthetic-noncredential")
    send = Mock(side_effect=push_response_error(410))
    monkeypatch.setattr(pywebpush, "webpush", send)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    with monkeypatch.context() as crash:
        crash.setattr(alert_dispatcher, "_deliver_staged_alert", Mock(side_effect=ProcessStopped))
        with pytest.raises(ProcessStopped):
            alert_outbox.dispatch(engine, oid)
    age_copies(db)
    assert alert_outbox.sweep(engine) == 1
    send.assert_called_once()
    assert db.scalar(text("SELECT count(*) FROM push_subscriptions WHERE user_id=1")) == 0
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    assert_replay_drained(db, send)


def pin_active_lease(engine, monkeypatch):
    from core.db_compat import as_utc_datetime
    with engine.begin() as conn:
        end = as_utc_datetime(conn.execute(text("SELECT lease_until FROM alert_external_handoffs")).scalar_one())
        now = end - timedelta(minutes=1)
        conn.execute(text("UPDATE alert_external_handoffs SET created_at=:created, lease_until=:lease"),
                     {"created": now - timedelta(minutes=1), "lease": now + timedelta(minutes=1)})
    monkeypatch.setattr(alert_outbox, "datetime", SimpleNamespace(now=lambda _: now))


@both_databases
@pytest.mark.parametrize("owner", ["dispatch", "sweeper"])
def test_sweep_during_active_handoff_sends_once(restart_db, monkeypatch, owner):
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    overlapping = []

    def send(*args, **kwargs):
        if not overlapping:
            overlapping.append(None)
            # The first sender has entered the channel and has not returned.
            with monkeypatch.context() as clock:
                pin_active_lease(engine, clock)
                overlapping[0] = alert_outbox.sweep(engine)
        return True

    observed = Mock(side_effect=send)
    monkeypatch.setattr(channels, "send_email", observed)

    def dispatch():
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Overlap", printer_id=9, dispatch_engine=engine)

    if owner == "dispatch":
        dispatch()
    else:
        with stopped_after_commit(engine, monkeypatch):
            dispatch()
        age_copies(db)
        assert alert_outbox.sweep(engine) == 1
    assert overlapping == [0]
    observed.assert_called_once()
    assert_replay_drained(db, observed)


@both_databases
def test_direct_dispatch_replays_under_existing_claim(restart_db, monkeypatch):
    db = restart_db
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    send = Mock(return_value=True)
    monkeypatch.setattr(alert_dispatcher, "_deliver_email", send)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    args = (db, AlertType.BED_COOLED, AlertSeverity.INFO, "Direct", "Fixture")
    with monkeypatch.context() as stop:
        stop.setattr(alert_dispatcher, "deliver_staged_alert", Mock(side_effect=ProcessStopped))
        with pytest.raises(ProcessStopped):
            alert_dispatcher.dispatch_alert(*args, printer_id=9)
    claim = db.execute(text("SELECT alert_key,claimed_at FROM alert_send_claims")).one()
    alert_dispatcher.dispatch_alert(*args, printer_id=9)
    send.assert_not_called()
    age_copies(db)
    assert alert_outbox.sweep(db.get_bind()) == 1
    assert send.call_args.args[1:4] == (1, "Direct", "Fixture")
    assert db.execute(text("SELECT alert_key,claimed_at FROM alert_send_claims")).all() == [claim]
    assert_replay_drained(db, send)


@both_databases
@pytest.mark.parametrize("source", ["daemon", "direct"])
def test_push_and_email_cleanup_is_one_write_per_recipient(restart_db, monkeypatch, source):
    from sqlalchemy import event
    db = restart_db
    engine = db.get_bind()
    for uid in (1, 2, 3):
        prefs(db, uid, "bed_cooled", in_app=False, email=True, push=True)
    statements = []

    def capture(conn, cursor, statement, *args):
        if statement.startswith(("DELETE FROM alert_external_handoffs", "UPDATE alert_external_handoffs")):
            statements.append(statement)

    send = Mock(return_value=True)
    event.listen(engine, "before_cursor_execute", capture)
    try:
        if source == "daemon":
            monkeypatch.setattr(channels, "send_email", send)
            monkeypatch.setattr(channels, "send_push_notification", send)
            monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
            alert_dispatch.dispatch_alert("bed_cooled", "info", "Batch", printer_id=9, dispatch_engine=engine)
        else:
            monkeypatch.setattr(alert_dispatcher, "_deliver_email", send)
            monkeypatch.setattr(alert_dispatcher, "_deliver_browser_push", send)
            monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
            alert_dispatcher.dispatch_alert(db, AlertType.BED_COOLED, AlertSeverity.INFO, "Batch", printer_id=9)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert send.call_count == 6
    assert len(statements) == 6  # One cleanup per returned push or email.
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0


@both_databases
@pytest.mark.parametrize("error", [RuntimeError, ProcessStopped])
def test_raising_native_handoff_finishes_only_native(restart_db, monkeypatch, error):
    db = restart_db
    db.add(PushDevice(user_id=1, device_id="fixture", platform="apns", token=DEVICE))
    prefs(db, 1, "bed_cooled", in_app=True, email=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    send = Mock(side_effect=error)
    monkeypatch.setattr(alert_outbox, "deliver_mobile", send)
    def dispatch():
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Native failure", printer_id=9, dispatch_engine=db.get_bind())

    if error is ProcessStopped:
        with pytest.raises(ProcessStopped):
            dispatch()
    else:
        dispatch()
    send.assert_called_once()
    owed = set(db.execute(text("SELECT channel FROM alert_external_handoffs")).scalars())
    assert owed == ({"email", "native"} if error is ProcessStopped else {"email"})


@both_databases
@pytest.mark.parametrize("kind", ["admin_database", "operator", "former_operator"])
def test_recovered_plan_preserves_flags(restart_db, monkeypatch, kind):
    db = restart_db
    is_admin_alert = kind == "admin_database"
    send = Mock(return_value=True)
    if is_admin_alert:
        db.add(PushDevice(user_id=3, device_id="fixture", platform="apns", token=DEVICE))
        monkeypatch.setattr(fanout, "_is_in_quiet_hours", lambda _: True)
        monkeypatch.setattr(fanout, "get_provider", lambda **_: SimpleNamespace(send_push_result=send))
        send.return_value = SimpleNamespace(status="accepted")
    else:
        monkeypatch.setattr(alert_dispatcher, "_deliver_email", send)
    prefs(db, 3, "maintenance_overdue", in_app=is_admin_alert, email=not is_admin_alert)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: is_admin_alert)
    options = {"admin_database_alert": True} if is_admin_alert else {"operator_group": 1}
    alert_dispatcher.stage_alert(db, AlertType.MAINTENANCE_OVERDUE, AlertSeverity.WARNING,
                                 "Service required", target_user_ids=[3], **options)
    db.commit()
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 1
    if kind == "former_operator":
        db.execute(text("UPDATE users SET role='viewer' WHERE id=3"))
    age_copies(db)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: is_admin_alert)
    assert alert_outbox.sweep(db.get_bind()) == int(kind != "former_operator")
    assert send.call_count == int(kind != "former_operator")
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    assert_replay_drained(db, send)


@both_databases
def test_concurrent_sweepers_claim_the_same_candidate_once(restart_db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from modules.notifications import external_handoffs
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    with stopped_after_commit(engine, monkeypatch):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Race", printer_id=9, dispatch_engine=engine)
    age_copies(db)
    selected = Barrier(2)
    current = external_handoffs._current

    def meet_before_update(conn, row, plan, now):
        eligible = current(conn, row, plan, now)
        selected.wait(timeout=10)
        return eligible

    monkeypatch.setattr(external_handoffs, "_current", meet_before_update)
    send = Mock(return_value=True)
    monkeypatch.setattr(channels, "send_email", send)
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(alert_outbox.sweep, (engine, engine))) == [0, 1]
    send.assert_called_once()
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    assert_replay_drained(db, send)


@both_databases
def test_sweep_bounds_individually_quiet_candidates(restart_db, monkeypatch):
    from modules.notifications import external_handoffs
    db = restart_db
    stamp = datetime.now(timezone.utc) - timedelta(hours=1)
    db.execute(text("INSERT INTO alert_external_handoffs "
                    "(id, user_id, channel, alert_type, severity, title, source, boot_id, lease_until, created_at) "
                    "VALUES (:id,1,:channel,'bed_cooled','info','Window','direct','fixture',:stamp,:stamp)"),
               [{"id": str(i), "channel": "native", "stamp": stamp} for i in range(105)] +
               [{"id": "later", "channel": "email", "stamp": stamp + timedelta(minutes=1)}])
    db.commit()
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    current = Mock(side_effect=lambda conn, row, plan, now: True if row.channel == "email" else None)
    monkeypatch.setattr(external_handoffs, "_current", current)
    send = Mock(return_value=True)
    monkeypatch.setattr(alert_dispatcher, "_deliver_email", send)
    assert alert_outbox.sweep(db.get_bind()) == 0
    assert current.call_count == 100
    assert db.scalar(text("SELECT sum(attempts) FROM alert_external_handoffs")) == 0
    assert alert_outbox.sweep(db.get_bind()) == 1
    send.assert_called_once()
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs WHERE channel='native'")) == 105
    age_copies(db, timedelta(hours=25))
    for _ in range(2):
        assert alert_outbox.sweep(db.get_bind()) == 0
    assert_replay_drained(db, send)


@both_databases
def test_direct_handoff_alone_requires_commit(restart_db, monkeypatch):
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "print_complete", in_app=False, email=True)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    send = Mock(return_value=True)
    monkeypatch.setattr(alert_dispatcher, "_deliver_email", send)
    args = (db, AlertType.PRINT_COMPLETE, AlertSeverity.INFO, "Finished")
    alert_dispatcher.dispatch_alert(*args, printer_id=9)  # Seed any default preferences first.
    send.assert_called_once()
    send.reset_mock()
    with monkeypatch.context() as stop:
        stop.setattr(alert_dispatcher, "deliver_staged_alert", Mock(side_effect=ProcessStopped))
        with pytest.raises(ProcessStopped):
            alert_dispatcher.dispatch_alert(*args, printer_id=9)
    db.rollback()  # Discard anything the dispatcher failed to commit.
    assert db.scalar(text("SELECT count(*) FROM alerts WHERE user_id=1")) == 0
    assert db.scalar(text("SELECT count(*) FROM alert_send_claims")) == 0
    assert db.execute(text("SELECT user_id,channel FROM alert_external_handoffs")).all() == [(1, "email")]
    age_copies(db)
    assert alert_outbox.sweep(engine) == 1
    send.assert_called_once()
    assert_replay_drained(db, send)


@both_databases
@pytest.mark.parametrize("prior_generation", ["previous", "current"])
def test_startup_recovers_prior_boot_without_stealing_live_lease(restart_db, monkeypatch, prior_generation):
    from modules.notifications import external_handoffs
    from tests.test_contracts.test_first_layer_done_alert import run_startup_replay
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    send = Mock(return_value=True)
    monkeypatch.setattr(channels, "send_email", send)
    current = "fixture:current:42:current"
    for title, boot in [("previous", f"fixture:{prior_generation}:42:old"), ("current", current)]:
        monkeypatch.setattr(external_handoffs, "BOOT_ID", boot)
        with stopped_after_commit(engine, monkeypatch):
            alert_dispatch.dispatch_alert("bed_cooled", "info", title, printer_id=9, dispatch_engine=engine)
    now = datetime.now(timezone.utc)
    db.execute(text("UPDATE alert_external_handoffs SET created_at=:created,lease_until=:lease"),
               {"created": now - timedelta(seconds=1), "lease": now + timedelta(hours=1)})
    db.commit()
    run_startup_replay(monkeypatch)
    assert [call.args[2] for call in send.call_args_list] == ["previous"]
    assert db.execute(text("SELECT boot_id,title FROM alert_external_handoffs")).one() == (current, "current")
    age_copies(db)
    assert alert_outbox.sweep(engine) == 1
    assert [call.args[2] for call in send.call_args_list] == ["previous", "current"]
    assert_replay_drained(db, send)


@both_databases
@pytest.mark.parametrize("source", ["daemon", "direct"])
@pytest.mark.parametrize("channel", ["push", "email"])
def test_finishes_returned_recipient_before_next_send(restart_db, monkeypatch, source, channel):
    db = restart_db
    for uid in (1, 3):
        prefs(db, uid, "bed_cooled", in_app=False, push=channel == "push", email=channel == "email")
    send = Mock(side_effect=[True, ProcessStopped])
    with pytest.raises(ProcessStopped):
        if source == "direct":
            monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
            monkeypatch.setattr(alert_dispatcher, "_deliver_browser_push" if channel == "push" else "_deliver_email", send)
            alert_dispatcher.dispatch_alert(db, AlertType.BED_COOLED, AlertSeverity.INFO, "Partial", printer_id=9)
        else:
            monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
            monkeypatch.setattr(channels, "send_push_notification" if channel == "push" else "send_email", send)
            alert_dispatch.dispatch_alert("bed_cooled", "info", "Partial", printer_id=9, dispatch_engine=db.get_bind())
    uid_index = 1 if source == "direct" else 0
    assert db.execute(text("SELECT user_id FROM alert_external_handoffs")).scalars().all() == [
        send.call_args.args[uid_index]]
    interrupted_uid = send.call_args.args[uid_index]
    send.reset_mock(side_effect=True)
    send.return_value = True
    age_copies(db)
    assert alert_outbox.sweep(db.get_bind()) == 1
    send.assert_called_once()
    assert send.call_args.args[uid_index] == interrupted_uid
    assert_replay_drained(db, send)


@both_databases
def test_failed_education_scope_keeps_staging_transaction_usable(restart_db, monkeypatch):
    db = restart_db
    def invalid_scope(conn, **_):
        conn.execute(text("SELECT * FROM nonexistent_education_scope_fixture"))
    monkeypatch.setattr(fanout, "education_scope", invalid_scope)
    db.execute(text("UPDATE printers SET name='Before probe' WHERE id=9"))
    plan = SimpleNamespace(org_id=1, job_id=None, printer_id=9)
    assert fanout._education_suppressed(db, plan, staging=True)
    db.execute(text("UPDATE printers SET name='After probe' WHERE id=9 AND name='Before probe'"))
    db.commit()
    assert db.scalar(text("SELECT name FROM printers WHERE id=9")) == "After probe"


@both_databases
@pytest.mark.parametrize("source", ["daemon", "direct"])
@pytest.mark.parametrize("channel", ["push", "email", "native"])
def test_replayed_transport_has_timeout_and_releases_database(restart_db, monkeypatch, source, channel):
    import pywebpush
    from sqlalchemy import event
    from core import itar_connect
    db = restart_db
    engine = db.get_bind()
    monkeypatch.setattr(db_utils, "engine", engine)
    monkeypatch.setattr(license_manager, "get_license", lambda: SimpleNamespace(has_feature=lambda _: True))
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "synthetic-noncredential")
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    prefs(db, 1, "bed_cooled", in_app=channel == "native", push=channel == "push", email=channel == "email")
    db.execute(text("UPDATE users SET email='fixture@example.invalid' WHERE id=1"))
    db.execute(text("INSERT INTO system_config(key,value) VALUES ('smtp_config',:config)"),
               {"config": '{"enabled":true,"host":"example.invalid","from_address":"fixture@example.invalid"}'})
    db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) "
                    "VALUES(1,'https://push.example.test','fixture','fixture')"))
    if channel == "native":
        db.add(PushDevice(user_id=1, device_id="fixture", platform="apns", token=DEVICE))
    db.commit()
    if source == "daemon":
        with stopped_after_commit(engine, monkeypatch):
            alert_dispatch.dispatch_alert("bed_cooled", "info", "Network", printer_id=9, dispatch_engine=engine)
    else:
        alert_dispatcher.stage_alert(db, AlertType.BED_COOLED, AlertSeverity.INFO, "Network", printer_id=9)
        db.commit()
    age_copies(db)
    connections = set()
    def track(conn, *_):
        connections.add(conn)
    raw_open = []
    original_db = channels.get_db
    @contextmanager
    def raw_db():
        with original_db() as conn:
            raw_open.append(conn)
            try:
                yield conn
            finally:
                raw_open.pop()
    monkeypatch.setattr(channels, "get_db", raw_db)
    observations = []
    def observe(*args, **kwargs):
        observations.append((kwargs.get("timeout"), bool(raw_open) or any(c.in_transaction() for c in connections)))
        return Mock(status="accepted")
    monkeypatch.setattr(pywebpush, "webpush", observe)
    monkeypatch.setattr(itar_connect, "smtp_connection", observe)
    monkeypatch.setattr(fanout, "get_provider", lambda **_: SimpleNamespace(send_push_result=observe))
    monkeypatch.setattr(alert_dispatcher, "threading", SimpleNamespace(
        Thread=lambda *, target, daemon: SimpleNamespace(start=target)))
    event.listen(engine, "before_cursor_execute", track)
    try:
        assert alert_outbox.sweep(engine) == 1
    finally:
        event.remove(engine, "before_cursor_execute", track)
    assert_replay_drained(db)
    assert observations == [(None if channel == "native" else 10, False)]


@both_databases
@pytest.mark.parametrize("channel", ["email", "push"])
def test_quiet_hours_start_between_two_replayed_copies(restart_db, monkeypatch, channel):
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=channel == "email", push=channel == "push")
    quiet = False
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: quiet)
    for i in range(2):
        with stopped_after_commit(engine, monkeypatch):
            alert_dispatch.dispatch_alert("bed_cooled", "info", f"Copy {i}", printer_id=9, dispatch_engine=engine)
    age_copies(db)
    def enter_quiet_hours(*args, **kwargs):
        nonlocal quiet
        quiet = True
        return True
    send = Mock(side_effect=enter_quiet_hours)
    target = "send_email" if channel == "email" else "send_push_notification"
    monkeypatch.setattr(channels, target, send)
    assert alert_outbox.sweep(engine) == 1
    send.assert_called_once()
    row = db.execute(text("SELECT user_id,channel,scope_key,title,state FROM quiet_hours_deferred_deliveries")).one()
    assert row[:3] == (1, channel, "system")
    assert {row.title, send.call_args.args[2]} == {"Copy 0", "Copy 1"}
    assert row.state == "pending"
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    assert_replay_drained(db, send)


@both_databases
def test_ready_native_copy_behind_scan_cursor_is_revisited(restart_db, monkeypatch):
    db = restart_db
    db.add(PushDevice(user_id=1, device_id="fixture", platform="apns", token=DEVICE))
    prefs(db, 1, "bed_cooled", in_app=True)
    engine = db.get_bind()
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(fanout, "_is_in_quiet_hours", lambda _: False)
    for i in range(3):
        with stopped_after_commit(engine, monkeypatch):
            alert_dispatch.dispatch_alert("bed_cooled", "info", f"Window {i}", printer_id=9, dispatch_engine=engine)
    age_copies(db)
    monkeypatch.setattr(alert_outbox, "MAX_SWEEP_CANDIDATES", 2)
    with monkeypatch.context() as night:
        night.setattr(fanout, "_is_in_quiet_hours", lambda _: True)
        assert alert_outbox.sweep(engine) == 0
    send = Mock(return_value=SimpleNamespace(status="accepted"))
    monkeypatch.setattr(fanout, "get_provider", lambda **_: SimpleNamespace(send_push_result=send))
    assert alert_outbox.sweep(engine) == 1
    assert alert_outbox.sweep(engine) == 2
    assert {call.kwargs["title"] for call in send.call_args_list} == {"Window 0", "Window 1", "Window 2"}
    assert_replay_drained(db, send)


@both_databases
@pytest.mark.parametrize("source", ["daemon", "direct"])
def test_failed_push_claim_release_leaves_only_unsent_recipient(restart_db, monkeypatch, source):
    from modules.notifications.send_claims import SendClaim
    db = restart_db
    for uid in (1, 2, 3):
        prefs(db, uid, "bed_cooled", in_app=False, push=True)
    send = Mock(side_effect=[True, False])
    monkeypatch.setattr(SendClaim, "release", Mock(side_effect=RuntimeError("release failed")))
    if source == "direct":
        monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
        monkeypatch.setattr(alert_dispatcher, "_deliver_browser_push", send)
        alert_dispatcher.dispatch_alert(db, AlertType.BED_COOLED, AlertSeverity.INFO, "Partial", printer_id=9)
        attempted = {call.args[1] for call in send.call_args_list}
    else:
        monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
        monkeypatch.setattr(channels, "send_push_notification", send)
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Partial", printer_id=9, dispatch_engine=db.get_bind())
        attempted = {call.args[0] for call in send.call_args_list}
    assert len(attempted) == 2
    assert set(db.scalars(text("SELECT user_id FROM alert_external_handoffs"))) == {1, 2, 3} - attempted


@both_databases
def test_failed_digest_transfer_keeps_the_copy_for_retry(restart_db, monkeypatch):
    from modules.notifications import deferred_deliveries
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    with stopped_after_commit(engine, monkeypatch):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Transfer", printer_id=9, dispatch_engine=engine)
    age_copies(db)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: True)
    send = Mock()
    monkeypatch.setattr(channels, "send_email", send)
    original = deferred_deliveries.record_suppressed
    def stop_after_insert(conn, **kwargs):
        assert original(conn, **kwargs) == 1
        raise ProcessStopped
    with monkeypatch.context() as crash:
        crash.setattr(deferred_deliveries, "record_suppressed", stop_after_insert)
        with pytest.raises(ProcessStopped):
            alert_outbox.sweep(engine)
    assert db.scalar(text("SELECT attempts FROM alert_external_handoffs")) == 0
    assert db.scalar(text("SELECT count(*) FROM quiet_hours_deferred_deliveries")) == 0
    db.commit()
    assert alert_outbox.sweep(engine) == 0
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    assert db.scalar(text("SELECT count(*) FROM quiet_hours_deferred_deliveries")) == 1
    assert_replay_drained(db, send)
    send.assert_not_called()


@both_databases
@pytest.mark.parametrize("peer_boot", ["another-container:first:42:peer", "fixture:first:42:peer"])
def test_startup_does_not_replay_a_live_peer(restart_db, monkeypatch, peer_boot):
    import os
    from modules.notifications import external_handoffs
    from tests.test_contracts.test_first_layer_done_alert import run_startup_replay
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(external_handoffs, "BOOT_ID", f"fixture:first:{os.getpid()}:sender")

    def during_send(*args, **kwargs):
        if send.call_count == 1:
            with monkeypatch.context() as peer:
                pin_active_lease(engine, peer)
                peer.setattr(external_handoffs, "BOOT_ID", peer_boot)
                run_startup_replay(peer)
        return True
    send = Mock(side_effect=during_send)
    monkeypatch.setattr(channels, "send_email", send)
    alert_dispatch.dispatch_alert("bed_cooled", "info", "Still sending", printer_id=9, dispatch_engine=engine)
    send.assert_called_once()
    assert_replay_drained(db, send)


@both_databases
@pytest.mark.parametrize("source", ["daemon", "direct"])
@pytest.mark.parametrize("channel", ["native", "email"])
def test_live_fanout_outlasts_one_hour_lease(restart_db, monkeypatch, source, channel):
    from modules.notifications import external_handoffs
    db = restart_db
    engine = db.get_bind()
    users = [{"id": uid, "name": f"recipient-{uid}", "native": channel == "native", "email": channel == "email"}
             for uid in range(100, 204)]
    db.execute(text("INSERT INTO users(id,username,password_hash,role,is_active,group_id) "
                    "VALUES (:id,:name,'fixture','viewer',TRUE,1)"), users)
    db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,email,browser_push) "
                    "VALUES (:id,'bed_cooled',:native,:email,FALSE)"), users)
    if channel == "native":
        db.add_all(PushDevice(user_id=user["id"], device_id=user["name"], platform="apns", token=user["name"])
                   for user in users)
    db.commit()
    start = now = datetime.now(timezone.utc)
    clock = SimpleNamespace(now=lambda _: now)
    monkeypatch.setattr(external_handoffs, "datetime", clock)
    monkeypatch.setattr(alert_outbox, "datetime", clock)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    delivered = []
    overlaps = []

    def slow_transport(*args, **kwargs):
        nonlocal now
        if channel == "native":
            delivered.append(int(kwargs["device_token"].removeprefix("recipient-")))
        else:
            delivered.append(args[0 if source == "daemon" else 1])
        if len(delivered) == 1:
            with engine.begin() as conn:
                conn.execute(text("UPDATE alert_external_handoffs SET created_at=:start, lease_until=:end"),
                             {"start": start, "end": start + timedelta(hours=1)})
        now += timedelta(seconds=40)
        if len(delivered) == 92:  # The original one-hour lease would now be expired.
            overlaps.append(alert_outbox.sweep(engine))
        return SimpleNamespace(status="accepted") if channel == "native" else True

    if channel == "native":
        monkeypatch.setattr(fanout, "get_provider", lambda **_: SimpleNamespace(send_push_result=slow_transport))
    if source == "daemon":
        monkeypatch.setattr(channels, "send_email", slow_transport)
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Fanout", printer_id=9, dispatch_engine=engine)
    else:
        monkeypatch.setattr(alert_dispatcher, "_deliver_email", slow_transport)
        alert_dispatcher.dispatch_alert(db, AlertType.BED_COOLED, AlertSeverity.INFO, "Fanout", printer_id=9)
    assert overlaps == [0]
    assert_replay_drained(db)
    assert sorted(delivered) == [user["id"] for user in users]
    assert db.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0


@both_databases
@pytest.mark.parametrize("peer", ["same_boot", "other_boot"])
def test_live_finish_preserves_lease_taken_by_replay(restart_db, monkeypatch, peer):
    from modules.notifications import external_handoffs
    db = restart_db
    engine = db.get_bind()
    for uid in (1, 3):
        prefs(db, uid, "bed_cooled", in_app=False, email=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    now = datetime.now(timezone.utc)
    clock = SimpleNamespace(now=lambda _: now)
    monkeypatch.setattr(external_handoffs, "datetime", clock)
    monkeypatch.setattr(alert_outbox, "datetime", clock)

    def during_send(uid, *args, **kwargs):
        nonlocal now
        now += timedelta(hours=2)  # The sender resumes after missing its renewal window.
        with engine.begin() as conn:
            conn.execute(text("UPDATE alert_external_handoffs SET created_at=CASE WHEN user_id=:uid "
                              "THEN :first ELSE :second END, lease_until=:second"),
                         {"uid": uid, "first": now - timedelta(minutes=2), "second": now - timedelta(minutes=1)})
        with monkeypatch.context() as sweeping:
            if peer == "other_boot":
                sweeping.setattr(external_handoffs, "BOOT_ID", "other:generation:42:peer")
            interrupted = Mock(side_effect=ProcessStopped)
            sweeping.setattr(channels, "send_email", interrupted)
            with pytest.raises(ProcessStopped):
                alert_outbox.sweep(engine)
            assert interrupted.call_args.args[0] == uid
        return False

    live_send = Mock(side_effect=during_send)
    monkeypatch.setattr(channels, "send_email", live_send)
    alert_dispatch.dispatch_alert("bed_cooled", "info", "Overlap", printer_id=9, dispatch_engine=engine)
    live_send.assert_called_once()
    attempts = dict(db.execute(text("SELECT user_id,attempts FROM alert_external_handoffs")).all())
    assert sorted(attempts.values()) == [0, 1]
    assert attempts[live_send.call_args.args[0]] == 1
    assert sorted(db.scalars(text("SELECT user_id FROM alert_send_claims"))) == [1, 3]
    send = Mock(return_value=True)
    monkeypatch.setattr(channels, "send_email", send)
    age_copies(db)
    assert alert_outbox.sweep(engine) == 2
    assert sorted(call.args[0] for call in send.call_args_list) == [1, 3]
    assert_replay_drained(db, send)


@both_databases
def test_limit_one_sweeps_three_sources_in_age_order(restart_db, monkeypatch):
    from tests.test_contracts.test_first_layer_done_alert import stop_after_first_layer_claim
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    prefs(db, 3, "first_layer_done", in_app=True)
    prefs(db, 1, "job_approved", in_app=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    send = Mock(return_value=True)
    monkeypatch.setattr(channels, "send_email", send)
    stop_after_first_layer_claim(db, monkeypatch, 13)
    with stopped_after_commit(engine, monkeypatch):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Oldest", printer_id=9, dispatch_engine=engine)
    oid = alert_outbox.enqueue(db, 13, "job_approved", 3)
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(alert_outbox, "datetime", SimpleNamespace(now=lambda _: now))
    db.execute(text("UPDATE alert_external_handoffs SET created_at=:t, lease_until=:t"),
               {"t": now - timedelta(minutes=3)})
    db.execute(text("UPDATE system_config SET updated_at=:t WHERE key='printer.first_layer_fired.9'"),
               {"t": now - timedelta(minutes=2)})
    db.execute(text("UPDATE alert_outbox SET created_at=:t WHERE id=:id"), {"t": now - timedelta(minutes=1), "id": oid})
    db.commit()
    assert alert_outbox.sweep(engine, limit=1) == 1
    send.assert_called_once()
    assert db.scalar(text("SELECT count(*) FROM alerts")) == 0
    assert alert_outbox.sweep(engine, limit=1) == 1
    assert db.scalars(text("SELECT CAST(alert_type AS TEXT) FROM alerts")).all() == ["first_layer_done"]
    assert alert_outbox.sweep(engine, limit=1) == 1
    assert sorted(db.scalars(text("SELECT CAST(alert_type AS TEXT) FROM alerts"))) == ["first_layer_done", "job_approved"]
    assert_replay_drained(db, send)


@both_databases
@pytest.mark.parametrize("source", ["daemon", "direct"])
def test_rollback_discards_staged_external_copy(restart_db, monkeypatch, source):
    from modules.notifications import external_handoffs
    db = restart_db
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    prefs(db, 3, "bed_cooled", in_app=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    stage = external_handoffs.stage

    def abort_transaction(conn, plan, source):
        stage(conn, plan, source)
        assert conn.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 1
        assert conn.scalar(text("SELECT count(*) FROM alert_send_claims")) == 1
        raise ProcessStopped

    monkeypatch.setattr(external_handoffs, "stage", abort_transaction)
    with engine.connect() as observer:
        with pytest.raises(ProcessStopped):
            if source == "daemon":
                alert_dispatch.dispatch_alert("bed_cooled", "info", "Rolled back", printer_id=9, dispatch_engine=engine)
            else:
                with db.begin():
                    alert_dispatcher.stage_alert(db, AlertType.BED_COOLED, AlertSeverity.INFO, "Rolled back", printer_id=9)
        assert observer.scalar(text("SELECT count(*) FROM alerts")) == 0
        assert observer.scalar(text("SELECT count(*) FROM alert_send_claims")) == 0
        assert observer.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0


@both_databases
def test_replay_after_organization_deletion(restart_db, monkeypatch):
    db = restart_db
    db.execute(text("INSERT INTO groups(id,name,is_org,settings_json) VALUES (8,'Temporary',TRUE,:settings)"),
               {"settings": '{"webhook_url":"https://original.example.test"}'})
    monkeypatch.setattr(registry, "_providers", registry.providers | {"OrgSettingsProvider": OrgSettingsService()})
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)
    alert_dispatcher.stage_alert(db, AlertType.BED_COOLED, AlertSeverity.INFO, "Org alert", operator_group=8)
    db.commit()
    assert db.execute(text("SELECT org_id,channel FROM alert_external_handoffs")).one() == (8, "org_webhook")
    db.execute(text("DELETE FROM groups WHERE id=8"))
    db.commit()
    send = Mock()
    monkeypatch.setattr(alert_dispatcher, "_send_org_webhook", send)
    with db.get_bind().connect() as observer:
        assert observer.scalar(text("SELECT count(*) FROM alert_external_handoffs")) == 0
    assert_replay_drained(db, send)


@both_databases
def test_accepted_push_keeps_claim_when_cleanup_connection_fails(restart_db, monkeypatch):
    import pywebpush
    from modules.notifications import vapid
    from tests.test_contracts.test_alert_transaction_staging_behavior import push_response_error
    db = restart_db
    engine = db.get_bind()
    monkeypatch.setattr(db_utils, "engine", engine)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(vapid, "env_override", lambda: {"private_key": "fixture"})
    db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) VALUES "
                    "(1,'first','fixture','fixture'),(1,'second','fixture','fixture')"))
    prefs(db, 1, "bed_cooled", in_app=False, push=True)
    send = Mock(side_effect=[None, push_response_error(410)])
    monkeypatch.setattr(pywebpush, "webpush", send)
    args = ("bed_cooled", "info", "Accepted")
    with monkeypatch.context() as cleanup:
        get_db = Mock(side_effect=[channels.get_db(), RuntimeError("cleanup unavailable")])
        cleanup.setattr(channels, "get_db", get_db)
        alert_dispatch.dispatch_alert(*args, printer_id=9, dispatch_engine=engine)
        assert get_db.call_count == 2
    assert db.scalars(text("SELECT channel FROM alert_send_claims WHERE user_id=1")).all() == ["push"]
    alert_dispatch.dispatch_alert(*args, printer_id=9, dispatch_engine=engine)
    assert send.call_count == 2


@both_databases
def test_replay_defers_in_app_recipient_and_digest_sends_each_channel_once(restart_db, monkeypatch):
    from modules.reporting import report_runner
    db = restart_db
    report_runner.process_quiet_hours_digest(db)
    engine = db.get_bind()
    prefs(db, 1, "bed_cooled", in_app=True, email=True, push=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    with stopped_after_commit(engine, monkeypatch):
        alert_dispatch.dispatch_alert("bed_cooled", "info", "Cool bed", printer_id=9, dispatch_engine=engine)
    assert db.scalar(text("SELECT count(*) FROM alerts WHERE user_id=1")) == 1
    age_copies(db)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: True)
    alert_outbox.sweep(engine)
    assert db.execute(text("SELECT channel,state FROM quiet_hours_deferred_deliveries ORDER BY channel")).all() == [
        ("email", "pending"), ("push", "pending")]
    email, push = Mock(return_value=True), Mock(return_value=True)
    monkeypatch.setattr(report_runner, "_deliver_digest_email", email)
    monkeypatch.setattr(report_runner, "_deliver_digest_push", push)
    monkeypatch.setattr(report_runner, "email_is_licensed", lambda: True)
    monkeypatch.setattr(report_runner, "get_smtp_config", lambda _: {"enabled": True})
    report_runner.process_quiet_hours_digest(db)
    report_runner.process_quiet_hours_digest(db)
    email.assert_called_once()
    push.assert_called_once()
    assert [r["title"] for r in email.call_args.args[3]] == ["Cool bed"]
    assert [r["title"] for r in push.call_args.args[2]] == ["Cool bed"]
