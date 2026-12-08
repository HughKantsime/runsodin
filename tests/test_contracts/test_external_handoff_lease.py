"""A send that outlives its lease is finished by its own sender and never frees another sender's claim (B215)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from core import license_manager
from core.base import AlertSeverity, AlertType
from modules.notifications import (
    alert_dispatch, alert_dispatcher, alert_outbox, channels, external_handoffs, quiet_hours,
)
from tests.test_contracts.test_cert_E_notif_quiet import prefs
from tests.test_contracts.test_external_alert_handoff import ProcessStopped, age_copies, assert_replay_drained
from tests.test_contracts.test_first_layer_done_alert import (
    both_databases, disposable_postgres, native_engine, pg_engine, restart_db,
)

SOURCES = pytest.mark.parametrize("source", ["daemon", "direct"])


class Clock:
    """The hand-off and sweep clocks, moved explicitly by the test."""

    def __init__(self, monkeypatch):
        self.moment = datetime.now(timezone.utc)
        for module in (external_handoffs, alert_outbox):
            monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda _: self.moment))

    def pass_lease(self, engine):
        """Move past every lease as written. Rows keep the value their sender wrote."""
        with engine.connect() as conn:
            latest = conn.execute(text("SELECT lease_until FROM alert_external_handoffs "
                                       "ORDER BY lease_until DESC")).scalars().first()
        assert latest is not None
        if isinstance(latest, str):
            latest = datetime.fromisoformat(latest)
        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=timezone.utc)
        self.moment = max(self.moment, latest) + timedelta(minutes=1)
        with engine.begin() as conn:  # old enough for the sweep, leases untouched
            conn.execute(text("UPDATE alert_external_handoffs SET created_at=:old"),
                         {"old": self.moment - timedelta(minutes=5)})


def email_recipient(db, monkeypatch):
    prefs(db, 1, "bed_cooled", in_app=False, email=True)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **_: False)
    monkeypatch.setattr(alert_dispatcher, "should_suppress_notification", lambda **_: False)


def dispatch(db, source, title="Lease"):
    if source == "daemon":
        alert_dispatch.dispatch_alert("bed_cooled", "info", title, "Fixture", printer_id=9,
                                      dispatch_engine=db.get_bind())
    else:
        alert_dispatcher.dispatch_alert(db, AlertType.BED_COOLED, AlertSeverity.INFO, title, "Fixture",
                                        printer_id=9)


def set_transport(monkeypatch, source, send):
    if source == "daemon":
        monkeypatch.setattr(channels, "send_email", send)
    else:
        monkeypatch.setattr(alert_dispatcher, "_deliver_email", send)


def rows(db):
    db.rollback()
    return db.execute(text("SELECT attempts FROM alert_external_handoffs")).scalars().all()


def claims(db):
    db.rollback()
    return db.scalar(text("SELECT count(*) FROM alert_send_claims WHERE user_id=1 AND channel='email'"))


@both_databases
@SOURCES
def test_t1_send_outliving_its_lease_is_finished_by_its_sender(restart_db, monkeypatch, source):
    db = restart_db
    engine = db.get_bind()
    email_recipient(db, monkeypatch)
    clock = Clock(monkeypatch)

    def slow(*args, **kwargs):
        clock.pass_lease(engine)  # no replay takes the copy while the send is stalled
        return True

    send = Mock(side_effect=slow)
    set_transport(monkeypatch, source, send)
    dispatch(db, source)
    send.assert_called_once()
    assert rows(db) == []
    assert_replay_drained(db, send)


@both_databases
@SOURCES
def test_t2_finish_leaves_a_copy_taken_by_a_replay(restart_db, monkeypatch, source):
    db = restart_db
    engine = db.get_bind()
    email_recipient(db, monkeypatch)
    clock = Clock(monkeypatch)

    def slow(*args, **kwargs):
        clock.pass_lease(engine)
        with monkeypatch.context() as replaying:
            set_transport(replaying, source, Mock(side_effect=ProcessStopped))
            with pytest.raises(ProcessStopped):
                alert_outbox.sweep(engine)
        return True

    send = Mock(side_effect=slow)
    set_transport(monkeypatch, source, send)
    dispatch(db, source)
    send.assert_called_once()
    assert rows(db) == [1]
    assert claims(db) == 1


def run_inline(monkeypatch, deferred=None):
    """Run the dispatcher's email worker in the caller, or collect it for later."""
    def start(target):
        return deferred.append(target) if deferred is not None else target()
    monkeypatch.setattr(alert_dispatcher, "threading", SimpleNamespace(
        Thread=lambda *, target, daemon: SimpleNamespace(start=lambda: start(target))))


def real_email(db, monkeypatch, connect):
    """The dispatcher's own email worker, with only the mail server replaced."""
    from core import itar_connect
    db.execute(text("UPDATE users SET email='recipient@example.test' WHERE id=1"))
    db.commit()
    monkeypatch.setattr(license_manager, "get_license", lambda: SimpleNamespace(has_feature=lambda _: True))
    monkeypatch.setattr(alert_dispatcher, "_get_smtp_config", lambda _: {
        "host": "mail.example.test", "from_address": "odin@example.test", "use_tls": False})
    monkeypatch.setattr(itar_connect, "smtp_connection", connect)


@both_databases
@SOURCES
def test_t3_failure_after_a_replay_delivered_keeps_the_claim(restart_db, monkeypatch, source):
    db = restart_db
    engine = db.get_bind()
    email_recipient(db, monkeypatch)
    clock = Clock(monkeypatch)
    accepted = Mock()
    servers = []

    def replay_delivers():
        clock.pass_lease(engine)
        assert alert_outbox.sweep(engine) == 1

    if source == "daemon":
        def send(*args, **kwargs):
            servers.append(None)
            if len(servers) == 1:
                replay_delivers()
                return False
            accepted()
            return True

        monkeypatch.setattr(channels, "send_email", Mock(side_effect=send))
    else:
        def connect(*args, **kwargs):
            servers.append(None)
            if len(servers) == 1:
                replay_delivers()
                raise OSError("stalled")
            return SimpleNamespace(send_message=accepted, quit=lambda: None)

        run_inline(monkeypatch)
        real_email(db, monkeypatch, connect)
    dispatch(db, source)
    assert len(servers) == 2
    accepted.assert_called_once()  # the replay delivered the copy
    assert rows(db) == []
    assert claims(db) == 1
    dispatch(db, source)  # same claim key, inside the window
    assert len(servers) == 2
    assert rows(db) == []
    assert claims(db) == 1


@both_databases
@pytest.mark.parametrize("source", ["daemon", "direct", "direct_after_finish"])
def test_t4_failure_while_owning_the_copy_releases_the_claim(restart_db, monkeypatch, source):
    db = restart_db
    email_recipient(db, monkeypatch)
    Clock(monkeypatch)
    deferred = []
    if source == "daemon":
        send = Mock(return_value=False)
        monkeypatch.setattr(channels, "send_email", send)
    else:
        send = Mock(side_effect=OSError("refused"))
        run_inline(monkeypatch, deferred if source == "direct_after_finish" else None)
        real_email(db, monkeypatch, send)
    dispatch(db, "daemon" if source == "daemon" else "direct")
    if source == "direct_after_finish":
        assert rows(db) == []  # the sender finished its copy when the worker started
        assert claims(db) == 1
        deferred.pop()()
    send.assert_called_once()
    assert rows(db) == []
    assert claims(db) == 0
    dispatch(db, "daemon" if source == "daemon" else "direct")  # not suppressed: the claim was released
    if deferred:
        deferred.pop()()
    assert send.call_count == 2


@both_databases
def test_failed_replay_after_a_later_replay_delivered_keeps_the_claim(restart_db, monkeypatch):
    db = restart_db
    engine = db.get_bind()
    email_recipient(db, monkeypatch)
    clock = Clock(monkeypatch)
    calls = []

    def send(*args, **kwargs):
        calls.append(None)
        if len(calls) == 1:
            raise ProcessStopped  # the live sender stops before its send
        if len(calls) == 2:  # the first replay stalls past its lease, a second one delivers
            clock.pass_lease(engine)
            assert alert_outbox.sweep(engine) == 1
            return False
        return True

    monkeypatch.setattr(channels, "send_email", Mock(side_effect=send))
    with pytest.raises(ProcessStopped):
        dispatch(db, "daemon")
    assert rows(db) == [0]
    clock.pass_lease(engine)
    assert alert_outbox.sweep(engine) == 1
    assert len(calls) == 3
    assert rows(db) == []
    assert claims(db) == 1
    dispatch(db, "daemon")
    assert len(calls) == 3
