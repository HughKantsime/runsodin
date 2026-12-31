"""The automatic sending switch on real database connections with simulated printers."""
import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select, text

from core import auto_start_gap as gap, scheduler_settings
from core.models import AuditLog, SystemConfig
from core.request_settings import read_settings
from core.attended_hours import set_attended_hours
from modules.jobs.routes.jobs_crud import list_jobs
from modules.printers import dispatch, quiet_dispatch
from modules.printers.adapters.moonraker import MoonrakerPrinter
from modules.printers.routes_crud import list_printers
from modules.printers.models import Printer
from modules.printers.plate_clear import plate_clear_states
from tests.test_contracts.dispatch_test_support import configure_dispatch, join_background_threads
from tests.test_contracts.test_attended_finish import HOURS
from tests.test_contracts.test_idle_start import actor, farm, marker, plan, renewal
from tests.test_contracts.test_scheduler_auto_plan import client
from tests.test_contracts.test_scheduler_job_order import native_engine, pg_engine, review_db

KEY = "auto_dispatch_enabled"


def save(db, enabled):
    response = client(db).put("/api/config", json={KEY: enabled})
    assert response.status_code == 200, response.text


def test_precedence(review_db, monkeypatch):
    db = review_db
    monkeypatch.setattr("core.db.engine", db.get_bind())
    for value in (None, True, False, 1, 0, "true", "false", {}):
        if value is not None:
            db.merge(SystemConfig(key=KEY, value=value))
            db.commit()
        for env in (None, "true", "false"):
            if env is None:
                monkeypatch.delenv("AUTO_DISPATCH", raising=False)
            else:
                monkeypatch.setenv("AUTO_DISPATCH", env)
            expected = value if type(value) is bool else env == "true"
            read = scheduler_settings.auto_dispatch_enabled
            assert read(db) is expected
            assert read(db.connection()) is expected
            assert read(settings=read_settings(db, [KEY])) is expected
            assert read() is expected


def test_api(review_db, monkeypatch):
    db = review_db
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    admin = client(db)
    for denied in (client(db, "operator"), client(db, "admin", 1)):
        for key in (KEY, "idle_start"):
            assert denied.put("/api/config", json={key: False}).status_code == 403
    for value in (1, "true", None):
        assert admin.put("/api/config", json={KEY: value}).status_code == 422
    assert admin.put("/api/config", json={"idle_start": True}).status_code == 200
    assert db.get(SystemConfig, KEY) is None
    assert admin.get("/api/config").json()[KEY] is True
    for enabled in (False, True):
        save(db, enabled)
        assert admin.get("/api/config").json()[KEY] is enabled
        details = db.scalar(select(AuditLog.details).where(AuditLog.action == "config.updated")
                            .order_by(AuditLog.id.desc()).limit(1))
        assert details[KEY] == {"from": not enabled, "to": enabled}


@pytest.fixture
def device(review_db, tmp_path, monkeypatch, pro_license):
    configure_dispatch(review_db, tmp_path, monkeypatch)
    monkeypatch.setenv("AUTO_DISPATCH", "false")
    calls = []
    monkeypatch.setattr(MoonrakerPrinter, "upload_file", lambda *a: calls.append("upload") or True)
    monkeypatch.setattr(MoonrakerPrinter, "start_print", lambda *a: calls.append("start") or True)
    yield calls
    join_background_threads()


def test_enable_waits_for_next_finished_print(review_db, device):
    quiet_dispatch.dispatch_after_idle(59)
    assert not device and marker(review_db) is None
    save(review_db, True)
    assert not device and marker(review_db) is None
    quiet_dispatch.dispatch_after_idle(59)
    assert device == ["upload", "start"]


def test_worker_survives_disabled_startup(review_db, device, monkeypatch):
    passes = []

    async def after_pass(seconds):
        assert seconds == 60
        passes.append(list(device))
        if len(passes) == 1:
            save(review_db, True)
            quiet_dispatch.save_marker(59)
        else:
            raise asyncio.CancelledError()

    monkeypatch.setattr(quiet_dispatch.asyncio, "sleep", after_pass)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(quiet_dispatch.run())
    assert passes == [[], ["upload", "start"]]
    assert marker(review_db) is None


def test_off_and_markers_commit_together(review_db, device, monkeypatch):
    db = review_db
    save(db, True)
    quiet_dispatch.save_marker(59)
    quiet_dispatch.save_marker(10, after_plate_clear=True)
    with monkeypatch.context() as patch:
        def reject():
            assert db.scalar(select(SystemConfig.key).where(SystemConfig.key.startswith(gap.MARKER_PREFIX))) is None
            raise RuntimeError("reject save")
        patch.setattr(db, "commit", reject)
        with pytest.raises(RuntimeError, match="reject save"):
            save(db, False)
        db.rollback()
    assert marker(db) and marker(db, 10) and scheduler_settings.auto_dispatch_enabled(db)
    save(db, False)
    assert marker(db) is None and marker(db, 10) is None
    # A start being queued during the save can still commit its marker afterwards.
    quiet_dispatch.save_marker(59)
    save(db, True)
    assert marker(db) is None
    quiet_dispatch.retry_quiet_dispatches()
    assert not device
    quiet_dispatch.save_marker(59)
    save(db, True)  # No change: a retry saved while sending is on stays.
    assert marker(db)


@pytest.mark.parametrize("source", ["finished", "plate", "idle", "manual"])
def test_disable_during_upload(farm, source, monkeypatch):
    db = farm.db
    if source == "finished":
        db.execute(text("UPDATE printers SET wait_for_plate_clear=FALSE WHERE id=59"))
        db.commit()
    plan(farm)
    uploads = []

    def upload(*args):
        uploads.append(59)
        save(db, False)
        return True

    monkeypatch.setattr(MoonrakerPrinter, "upload_file", upload)
    if source == "idle":
        assert marker(db)["idle_start"]
        quiet_dispatch.retry_quiet_dispatches()
    elif source == "manual":
        assert dispatch.dispatch_job(59, 53)[0]
    else:
        quiet_dispatch.dispatch_after_idle(59, after_plate_clear=source == "plate")
    assert uploads == [59]
    assert len(farm.calls) == int(source == "manual")
    assert marker(db) is None
    if source != "manual":
        assert db.scalar(text("SELECT count(*) FROM printer_dispatch_claims")) == 0


def test_read_failure_keeps_transition(review_db, device, monkeypatch, caplog):
    save(review_db, True)

    def unreadable(*args, **kwargs):
        raise RuntimeError("private detail")

    with monkeypatch.context() as patch:
        patch.setattr(scheduler_settings, "auto_dispatch_enabled", unreadable)
        assert dispatch.attempt_dispatch(10) is False
        assert len(caplog.messages) == 1 and "RuntimeError" in caplog.messages[0]
        assert "private detail" not in caplog.text
        quiet_dispatch.dispatch_after_idle(59)
        before = marker(review_db)
        assert before
        with pytest.raises(RuntimeError):
            quiet_dispatch.retry_quiet_dispatches()
        assert marker(review_db) == before and not device
    quiet_dispatch.retry_quiet_dispatches()
    assert device == ["upload", "start"]


@pytest.mark.parametrize("size", [1, 40])
def test_one_read_for_fleet_and_planning(farm, size):
    db = farm.db
    db.execute(text("UPDATE printers SET is_active=FALSE WHERE id<>59"))
    for pid in range(60, 59 + size):
        db.add(Printer(id=pid, name=f"Printer {pid}", api_type="moonraker", is_active=True,
                       wait_for_plate_clear=True, org_id=1))
    set_attended_hours(db, HOURS)
    db.commit()
    printers = db.query(Printer).filter_by(is_active=True).all()
    assert len(printers) == size
    reads = []

    def count(conn, cursor, statement, params, *args):
        if "system_config" in statement and KEY in (params.values() if isinstance(params, dict) else params):
            reads.append(statement)

    event.listen(farm.engine, "before_cursor_execute", count)
    try:
        assert len(plate_clear_states(db, printers, actor)) == size
        assert len(reads) == 1
        reads.clear()
        assert len(list_printers(db=db, current_user=actor, active_only=True)) == size
        assert len(reads) == 1
        reads.clear()
        plan(farm)
        assert len(reads) == 1
        reads.clear()
        assert list_jobs(db=db, current_user=actor, status=None, limit=50)
        assert len(reads) == 1
    finally:
        event.remove(farm.engine, "before_cursor_execute", count)


@pytest.mark.parametrize("stage", ["admission", "command"])
def test_setting_failure_during_dispatch_defers_retry(review_db, device, monkeypatch, stage):
    save(review_db, True)
    read = scheduler_settings.auto_dispatch_enabled

    def fail_at_gate(db_or_conn=None, *, settings=None):
        if db_or_conn is not None and (stage == "admission" or device):
            raise RuntimeError("unavailable")
        return read(db_or_conn, settings=settings)

    with monkeypatch.context() as patch:
        patch.setattr(scheduler_settings, "auto_dispatch_enabled", fail_at_gate)
        quiet_dispatch.dispatch_after_idle(59)
        assert device == ([] if stage == "admission" else ["upload"])
        assert marker(review_db)
    quiet_dispatch.retry_quiet_dispatches()
    assert device[-2:] == ["upload", "start"]
    assert marker(review_db) is None


def test_pass_with_sending_off_only_reads(review_db, device):
    db = review_db
    save(db, False)
    writes = []

    def record(conn, cursor, statement, params, *args):
        if not statement.lstrip().upper().startswith("SELECT"):
            writes.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", record)
    try:
        quiet_dispatch.retry_quiet_dispatches()
        assert writes == []
        quiet_dispatch.save_marker(59)
        writes.clear()
        quiet_dispatch.retry_quiet_dispatches()
        assert len(writes) == 1 and marker(db) is None
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", record)
    assert not device


@pytest.mark.parametrize("v2", [True, False])
@pytest.mark.parametrize("source", ["idle", None])
def test_bambu_disable_during_upload(review_db, tmp_path, monkeypatch, source, v2):
    from modules.printers.adapters import bambu
    from modules.printers.telemetry import feature_flag
    from modules.printers.telemetry.bambu import ftp_upload, session
    db = review_db
    configure_dispatch(db, tmp_path, monkeypatch, protocol="bambu")
    save(db, True)
    commands = []

    def upload(*args, **kwargs):
        save(db, False)
        return True

    def run_command(*args, before_command=None, **kwargs):
        if before_command() is not True:
            return False
        commands.append(args[1])
        return True

    monkeypatch.setattr(ftp_upload, "upload_file", upload)
    monkeypatch.setattr(session, "run_command", run_command)
    monkeypatch.setattr(feature_flag, "is_v2_enabled", lambda: v2)
    monkeypatch.setattr(bambu, "BambuPrinter", lambda **kwargs: SimpleNamespace(
        upload_file=upload, connect=lambda: True, disconnect=lambda: None,
        start_print=lambda *args, **kwargs: commands.append("start_print") or True))
    token = dispatch._automatic.set(source)
    try:
        success, message = dispatch.dispatch_job(59, 53)
    finally:
        dispatch._automatic.reset(token)
        join_background_threads()
    claims = db.scalar(text("SELECT count(*) FROM printer_dispatch_claims"))
    if source:
        assert (success, message) == (False, "Automatic sending is off. No print was started.")
        assert commands == [] and claims == 0
        assert db.scalar(text("SELECT status FROM jobs WHERE id=53")) == "scheduled"
    else:
        assert success, message
        assert commands == ["start_print"]


def test_lost_connection_at_the_command_check_is_no_start(review_db, device):
    from modules.printers import maintenance_gate

    class Lost:
        def connect(self):
            raise RuntimeError("connection lost")

    save(review_db, True)
    errors = dispatch._sending_error.set(None)
    source = dispatch._automatic.set("idle")
    try:
        assert dispatch.sending_allowed(engine=Lost()) is False
        assert dispatch._sending_error.get() == "RuntimeError"
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(maintenance_gate, "refusal", lambda *a: None)
            patch.setattr(maintenance_gate, "experimental_refusal", lambda *a, **k: None)
            with maintenance_gate.command_context(Lost(), {"printer_id": 59}):
                with pytest.raises(maintenance_gate.AutomaticSendingOff):
                    maintenance_gate.check_command()
    finally:
        dispatch._automatic.reset(source)
        dispatch._sending_error.reset(errors)
