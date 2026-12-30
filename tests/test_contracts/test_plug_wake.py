"""Wake a sleeping printer through the real dispatch gates, with device boundaries replaced."""
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, Mock
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from core import auto_start_gap as gap
from core.models import AuditLog
from core.printer_presence import heartbeat_time
from modules.printers import dispatch, dispatch_acquisition, dispatch_background, plug_power_acquisition, quiet_dispatch
from modules.printers.models import Printer
from tests.test_contracts.test_auto_start_gap import clock, configure
from tests.test_contracts.test_deploy_dispatch_freeze import dispatch_case, window
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_power_circuits import restore_gate_open
from tests.test_contracts.test_scheduler_job_order import review_db

pytestmark = pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
WAKING = "The plug was switched on and the printer is starting up; no print command was sent"
UNCONFIRMED = "Power-on was not confirmed; check plug state before retrying"


@pytest.fixture
def wake(dispatch_case, clock, monkeypatch):
    engine, client = dispatch_case
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    with engine.begin() as db:
        db.execute(text("UPDATE printers SET plug_type='tasmota',plug_auto_on=TRUE,plug_host='plug.test' WHERE id=59"))
    case = SimpleNamespace(engine=engine, client=client, calls=[], confirmed=True, reason="no_reply_before_deadline")

    def power(*args):
        case.calls.append("power")
        return plug_power_acquisition.PowerAttempt("accepted" if case.confirmed else "uncertain", case.confirmed)

    def ready(*args):
        case.calls.append("ready")
        if case.reason:
            dispatch_acquisition._refusal_reasons.get().append(case.reason)
            return False
        return True

    def start(*args, **kwargs):
        case.calls.append("start")
        return True, "Started"

    monkeypatch.setattr(plug_power_acquisition, "bounded_power_on", power)
    monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", ready)
    monkeypatch.setattr(dispatch, "_dispatch_moonraker", start)
    return case


def marker(engine):
    with engine.connect() as db:
        return db.scalar(select(gap.config.c.value).where(gap.config.c.key == gap.marker_key(59)))


def seen(engine, when):
    with engine.begin() as db:
        db.execute(text("UPDATE printers SET last_seen=:seen WHERE id=59"), {"seen": when})


def failure(engine, kind, job, now):
    with engine.connect() as db:
        assert heartbeat_time(db.scalar(select(Printer.plug_wake_failed_at).where(Printer.id == 59))) == now
        rows = db.execute(select(AuditLog.entity_type, AuditLog.entity_id, AuditLog.details)
                          .where(AuditLog.action == "printer.plug_wake_failed")).all()
        assert rows == [("printer", 59, {"class": kind, "job_id": job})]


def readiness(reason):
    return f"Fresh printer readiness was not confirmed ({reason}); no print command was sent"


@pytest.mark.parametrize("condition,expected", [
    ("online", readiness("no_reply_before_deadline")), ("auto_off", readiness("no_reply_before_deadline")),
    ("not_ready_or_unreachable", readiness("not_ready_or_unreachable")), ("printer_not_ready", readiness("printer_not_ready")),
    ("reader_exit_unconfirmed", readiness("reader_exit_unconfirmed")), ("unconfirmed", UNCONFIRMED),
    ("no_reply_before_deadline", WAKING), ("unreachable", WAKING), ("read_error:TimeoutError", WAKING),
])
def test_attempt(wake, clock, condition, expected):
    if condition == "online":
        seen(wake.engine, clock[0])
    elif condition == "auto_off":
        with wake.engine.begin() as db:
            db.execute(text("UPDATE printers SET plug_auto_on=FALSE WHERE id=59"))
    elif condition == "unconfirmed":
        wake.confirmed = False
    else:
        wake.reason = condition
    assert dispatch.dispatch_job(59, 53) == (False, expected)
    assert wake.calls == (["power"] if not wake.confirmed else ["ready"] if condition == "auto_off" else ["power", "ready"])
    with wake.engine.connect() as db:
        assert db.scalar(text("SELECT COUNT(*) FROM printer_dispatch_claims")) == 0


def test_cc2_refusal(wake, review_db):
    from core import crypto
    from modules.printers import support_levels
    from modules.printers.adapters.elegoo_cc2 import NO_TRAY
    review_db.execute(text("UPDATE printers SET api_type='elegoo_cc2',api_key=:key WHERE id=59"),
                      {"key": crypto.encrypt("fixture|")})
    support_levels.set_experimental_enabled(review_db, review_db.get(Printer, 59), False, 3, send_jobs=True)
    review_db.commit()
    wake.reason = "cc2_no_tray"
    assert dispatch.dispatch_job(59, 53) == (False, NO_TRAY)
    assert wake.calls == ["power", "ready"]


def test_boot_wait_and_start(wake, clock, monkeypatch):
    configure(wake.engine, 30)
    calls = []
    for owner, name in [(gap, "record_start"), (dispatch, "attempt_dispatch")]:
        original = getattr(owner, name)
        def counted(*args, fn=original, action=name, **kwargs):
            calls.append(action)
            return fn(*args, **kwargs)
        monkeypatch.setattr(owner, name, counted)
    quiet_dispatch.save_marker(59)
    quiet_dispatch.retry_quiet_dispatches()
    saved = marker(wake.engine)
    assert saved["job_id"] == 54 and saved["waking_since"] == clock[0].isoformat()
    for _ in range(3):
        clock[0] += timedelta(seconds=60)
        quiet_dispatch.retry_quiet_dispatches()
        assert marker(wake.engine) == saved
    assert calls == ["attempt_dispatch", "record_start"] and wake.calls == ["power", "ready"]
    seen(wake.engine, clock[0])
    wake.reason = None
    quiet_dispatch.retry_quiet_dispatches()
    assert calls == ["attempt_dispatch", "record_start"] * 2
    assert wake.calls == ["power", "ready"] * 2 + ["start"]
    assert marker(wake.engine) is None
    with wake.engine.connect() as db:
        assert db.scalar(text("SELECT status FROM jobs WHERE id=54")) == "printing"


@pytest.mark.parametrize("quiet", [False, True])
def test_second_wake_and_timeout(wake, clock, monkeypatch, quiet):
    start = clock[0]
    quiet_dispatch.dispatch_after_idle(59)
    clock[0] += timedelta(seconds=60)
    # A fresh idle callback can find the row offline again after the replay check.
    assert dispatch.attempt_dispatch(59) is False
    assert marker(wake.engine)["waking_since"] == start.isoformat()
    monkeypatch.setattr("core.scheduler_settings.is_in_quiet_hours", lambda *args: quiet)
    clock[0] = start + timedelta(seconds=601)
    quiet_dispatch.retry_quiet_dispatches()
    assert marker(wake.engine) is None
    failure(wake.engine, "printer_silent", 54, clock[0])
    quiet_dispatch.retry_quiet_dispatches()
    assert wake.calls == ["power", "ready"] * 2


def test_newer_deferral_survives_timeout(wake, clock, monkeypatch):
    quiet_dispatch.dispatch_after_idle(59)
    clock[0] += timedelta(seconds=601)
    delete = quiet_dispatch._delete_marker
    def replace(*args):
        quiet_dispatch.save_marker(59, after_plate_clear=True)
        return delete(*args)
    monkeypatch.setattr(quiet_dispatch, "_delete_marker", replace)
    quiet_dispatch.retry_quiet_dispatches()
    assert marker(wake.engine)["after_plate_clear"] is True
    with wake.engine.connect() as db:
        assert db.scalar(select(Printer.plug_wake_failed_at).where(Printer.id == 59)) is None


@pytest.mark.parametrize("entry", ["automatic", "send", "start_next"])
@pytest.mark.parametrize("confirmed", [False, True])
def test_outcome(wake, clock, entry, confirmed):
    from modules.printers.start_next import load
    wake.confirmed = confirmed
    if entry == "automatic":
        quiet_dispatch.save_marker(59, after_plate_clear=True)
        quiet_dispatch.retry_quiet_dispatches()
        if confirmed:
            assert marker(wake.engine)["after_plate_clear"]
            assert wake.calls == ["power", "ready"]
            return
    else:
        if entry == "send":
            response = wake.client.post("/api/jobs/53/dispatch")
        else:
            response = wake.client.post("/api/printers/59/start-next", json={
                "suggested_job_id": 53, "suggestion_fingerprint": "f" * 64,
                "request_id": str(uuid4()), "bed_clear_confirmed": True})
        assert response.status_code == 202, response.text
        assert dispatch_background.drain(5)
        with wake.engine.connect() as db:
            result = load(db, dispatch_background.result_key(53))
        assert (result["phase"], result["message"]) == ("refused", WAKING if confirmed else UNCONFIRMED)
    assert marker(wake.engine) is None
    quiet_dispatch.retry_quiet_dispatches()
    assert wake.calls == (["power", "ready"] if confirmed else ["power"])
    if not confirmed:
        failure(wake.engine, "plug_unconfirmed", 54 if entry == "automatic" else 53, clock[0])


def test_planning_and_waiting(review_db, monkeypatch):
    from modules.jobs import auto_plan
    from modules.jobs.schemas import WaitingReason
    from modules.jobs.services import planning_skipped_hours
    from tests.test_contracts.test_job_waiting_reason import reasons
    from tests.test_contracts.test_scheduler_skip_offline import (
        START, FixedClock, add_job, assert_offline, heartbeat, run, save, set_plug,
    )
    monkeypatch.setattr("modules.jobs.scheduler.datetime", FixedClock)
    monkeypatch.setattr("modules.jobs.scheduler_planning.datetime", FixedClock)
    db = review_db
    save(db, 72)
    heartbeat(db, 9, 100)
    set_plug(db, 9, "mqtt", True)
    add_job(db, 901, target_filter="9")
    before = auto_plan.fingerprint(db, START)
    printer = db.get(Printer, 9)
    printer.plug_wake_failed_at = START
    db.commit()
    assert before != auto_plan.fingerprint(db, START)
    assert planning_skipped_hours(printer, START, 72) == 72
    result = run(db)
    assert not result.assignments
    assert_offline(db, result, 901)
    add_job(db, 902, status="scheduled", printer=9)
    add_job(db, 903, status="scheduled", printer=9, hold=True)
    found = reasons(db)
    assert found[901] == {"code": "printer_offline_long", "hours": 72}
    assert found[902] == {"code": "plug_wake_failed", "printer_id": 9}
    assert WaitingReason(**found[902]).code == "plug_wake_failed"
    assert found[903] == {"code": "on_hold"}
    from modules.jobs.scheduler_planning import plug_wake_failed
    assert plug_wake_failed(printer)
    printer.last_seen = START
    db.commit()
    assert not plug_wake_failed(printer)
    printer.last_seen = None
    db.commit()
    assert plug_wake_failed(printer)
    assert planning_skipped_hours(printer, START, 72) is None
    assert reasons(db)[902]["code"] == "plug_wake_failed"
    printer.last_seen = START + timedelta(seconds=1)
    db.commit()
    assert not plug_wake_failed(printer)
    assert reasons(db)[902]["code"] == "printer_offline"


@pytest.mark.parametrize("remove", [False, True])
def test_change_plug_clears_failure(wake, review_db, monkeypatch, remove):
    from modules.printers import routes_smart_plug as routes
    monkeypatch.setattr(routes.mqtt_energy, "settings_changed", lambda: None)
    actor = {"id": 3, "role": "admin", "group_id": 1}
    wake.confirmed = False
    assert dispatch.dispatch_job(59, 53) == (False, UNCONFIRMED)
    assert review_db.get(Printer, 59).plug_wake_failed_at is not None
    if remove:
        asyncio.run(routes.remove_plug_config(59, actor, review_db))
    else:
        request = SimpleNamespace(json=AsyncMock(return_value={"entity_id": "replacement"}))
        asyncio.run(routes.update_plug_config(59, request, actor, review_db))
    review_db.expire_all()
    assert review_db.get(Printer, 59).plug_wake_failed_at is None


def test_failure_audit_rolls_back_after_release(wake, monkeypatch, caplog):
    wake.confirmed = False
    observed = []
    def unavailable(db, *args):
        observed.append(db.scalar(text("SELECT COUNT(*) FROM printer_dispatch_claims")))
        raise RuntimeError
    monkeypatch.setattr("core.audit.log_audit", unavailable)
    assert dispatch.dispatch_job(59, 53) == (False, UNCONFIRMED)
    assert observed == [0] and "Could not record failed wake" in caplog.text
    with wake.engine.connect() as db:
        assert db.scalar(select(Printer.plug_wake_failed_at).where(Printer.id == 59)) is None


def test_online_deferral_drops_wake(wake, clock, monkeypatch):
    quiet_dispatch.dispatch_after_idle(59)
    seen(wake.engine, clock[0])
    monkeypatch.setattr(dispatch, "attempt_dispatch", lambda pid: False)
    quiet_dispatch.retry_quiet_dispatches()
    assert "waking_since" not in marker(wake.engine)


def test_wake_keeps_newer_idle_start_checks(wake, clock, monkeypatch):
    ready = dispatch_acquisition.bounded_status_is_idle

    def defer_during_read(*args):
        quiet_dispatch.save_marker(59, after_plate_clear=True, idle_start=True)
        return ready(*args)

    monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", defer_during_read)
    quiet_dispatch.dispatch_after_idle(59)
    saved = marker(wake.engine)
    assert saved["waking_since"] and saved["idle_start"] is True
    seen(wake.engine, clock[0])
    refusal = Mock(return_value="no_current_confirmation")
    monkeypatch.setattr("modules.printers.idle_start.refusal", refusal)
    quiet_dispatch.retry_quiet_dispatches()
    refusal.assert_called_once()
    assert marker(wake.engine) is None and wake.calls == ["power", "ready"]


def assert_no_failure(engine):
    with engine.connect() as db:
        assert db.scalar(select(Printer.plug_wake_failed_at).where(Printer.id == 59)) is None
        assert not db.scalar(select(AuditLog.id).where(AuditLog.action == "printer.plug_wake_failed"))


@pytest.mark.parametrize("seconds", [60, 601])
def test_online_homing_during_wake(wake, clock, monkeypatch, seconds):
    quiet_dispatch.dispatch_after_idle(59)
    saved = marker(wake.engine)
    clock[0] += timedelta(seconds=seconds)
    with wake.engine.begin() as db:
        db.execute(text("UPDATE printers SET gcode_state='HOMING', last_seen=:now WHERE id=59"), {"now": clock[0]})
    attempt = Mock()
    monkeypatch.setattr(dispatch, "attempt_dispatch", attempt)
    quiet_dispatch.retry_quiet_dispatches()
    attempt.assert_not_called()
    assert marker(wake.engine) == (saved if seconds == 60 else None)
    assert_no_failure(wake.engine)


@pytest.mark.parametrize("change", ["host", "remove"])
def test_expiry_ignores_changed_plug(wake, clock, monkeypatch, change):
    ready = dispatch_acquisition.bounded_status_is_idle

    def change_during_read(*args):
        with wake.engine.begin() as db:
            if change == "host":
                db.execute(text("UPDATE printers SET plug_host='replacement.test' WHERE id=59"))
            else:
                db.execute(text("UPDATE printers SET plug_type=NULL, plug_host=NULL WHERE id=59"))
        return ready(*args)

    monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", change_during_read)
    quiet_dispatch.dispatch_after_idle(59)
    saved = marker(wake.engine)
    assert saved["waking_since"]
    clock[0] += timedelta(seconds=601)
    quiet_dispatch.retry_quiet_dispatches()
    assert marker(wake.engine) is None
    assert_no_failure(wake.engine)
    assert saved["waking_plug"] == {"plug_type": "tasmota", "plug_host": "plug.test", "plug_entity_id": None}


@pytest.mark.parametrize("gate", ["quiet", "gap"])
def test_idle_ends_wake_before_deferred_start(wake, clock, monkeypatch, gate):
    if gate == "gap":
        configure(wake.engine, 120)
    quiet_dispatch.dispatch_after_idle(59)
    monkeypatch.setattr("core.scheduler_settings.is_in_quiet_hours", lambda *args: gate == "quiet")
    seen(wake.engine, clock[0])
    quiet_dispatch.retry_quiet_dispatches()
    saved = marker(wake.engine)
    assert "waking_since" not in saved and "waking_plug" not in saved
    clock[0] += timedelta(seconds=601)
    monkeypatch.setattr("core.scheduler_settings.is_in_quiet_hours", lambda *args: True)
    quiet_dispatch.retry_quiet_dispatches()
    assert marker(wake.engine) == saved and wake.calls == ["power", "ready"]
    assert_no_failure(wake.engine)


def test_token_only_save_clears_failure_and_keeps_power_state(wake, review_db, monkeypatch):
    from modules.printers import routes_smart_plug as routes
    monkeypatch.setattr(routes.mqtt_energy, "settings_changed", lambda: None)
    wake.confirmed = False
    assert dispatch.dispatch_job(59, 53) == (False, UNCONFIRMED)
    assert review_db.get(Printer, 59).plug_wake_failed_at is not None
    review_db.execute(text("UPDATE printers SET plug_power_state=TRUE WHERE id=59"))
    request = SimpleNamespace(json=AsyncMock(return_value={"auth_token": "fixture"}))
    asyncio.run(routes.update_plug_config(59, request, {"id": 3, "role": "admin", "group_id": 1}, review_db))
    review_db.expire_all()
    printer = review_db.get(Printer, 59)
    assert printer.plug_wake_failed_at is None and printer.plug_power_state is True


def test_request_actor_on_manual_failure(wake, review_db):
    from core.audit_actor import RequestAuditScope, bind_verified_actor
    from core.audit_dispatch import caller_records_acceptance
    scope = RequestAuditScope(None)
    scope.register(review_db)
    bind_verified_actor(review_db, {"id": 3, "username": "operator"}, "session_jwt")
    wake.confirmed = False
    try:
        with caller_records_acceptance(review_db):
            assert dispatch.dispatch_job(59, 53) == (False, UNCONFIRMED)
        dispatch.attempt_dispatch(59)
    finally:
        scope.clear()
    actors = review_db.scalars(text("SELECT actor_user_id FROM audit_logs WHERE action='printer.plug_wake_failed' ORDER BY id"))
    assert actors.all() == [3, None]
