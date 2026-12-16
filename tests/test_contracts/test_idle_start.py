"""A booking on an already clear, idle printer uses normal deferred dispatch."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks
from sqlalchemy import select, text

from core import auto_start_gap as gap, scheduler_settings
from modules.jobs import auto_plan, scheduler, services
from modules.printers import dispatch, dispatch_acquisition, idle_start, quiet_dispatch, routes_controls
from modules.printers.adapters.moonraker import MoonrakerPrinter
from modules.printers.monitors import live_state
from tests.test_contracts.dispatch_test_support import configure_dispatch, join_background_threads
from tests.test_contracts.test_education_followup_queues import queued, order
from tests.test_contracts.test_scheduler_auto_plan import client
from tests.test_contracts.test_scheduler_job_order import native_engine, pg_engine, review_db

sqlite = pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
actor = {"_auth_kind": "session_jwt", "id": 3, "role": "admin", "group_id": None}


def marker(db, pid=59):
    with db.get_bind().connect() as conn:
        return conn.scalar(select(gap.config.c.value).where(gap.config.c.key == gap.marker_key(pid)))


def observe(engine, owner, pid=59):
    status = SimpleNamespace(raw_data={"webhooks": {"state": "ready"}, "print_stats": {"state": "standby"},
                                       "virtual_sdcard": {"is_active": False}})
    live_state.stage_idle(owner, status, "moonraker")
    live_state.observe_status(engine, pid, status, "moonraker", owner=owner)


def clear(db, pid=59, user=actor):
    tasks = BackgroundTasks()
    result = asyncio.run(routes_controls.plate_cleared(pid, tasks, user, db))
    asyncio.run(tasks())
    return datetime.fromisoformat(result["plate_clear_confirmed_at"])


def prepare(db, pid, owner, user=actor):
    db.execute(text("UPDATE printers SET wait_for_plate_clear=TRUE,last_seen=CURRENT_TIMESTAMP,"
                    "gcode_state='STANDBY' WHERE id=:id"), {"id": pid})
    db.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at,ended_at) "
                    "VALUES(:id,'Previous','completed','2026-01-01','2026-01-02')"), {"id": pid})
    db.commit()
    observe(db.get_bind(), owner, pid)
    return clear(db, pid, user)


@pytest.fixture
def farm(review_db, tmp_path, monkeypatch, pro_license):
    db = review_db
    engine, _ = configure_dispatch(db, tmp_path, monkeypatch)
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    monkeypatch.setattr(idle_start, "_confirmations", {})
    db.execute(text("UPDATE jobs SET status='pending',target_type='specific',target_filter='59',"
                    "duration_hours=1,quantity=1,hold=(id=54) WHERE id IN (53,54)"))
    gap.set_idle_start(db, True)
    db.commit()
    calls = []
    monkeypatch.setattr(MoonrakerPrinter, "upload_file", lambda *args: True)
    monkeypatch.setattr(MoonrakerPrinter, "start_print", lambda *args: calls.append(args[0].host) or True)
    owner = SimpleNamespace(host="127.0.0.1", port=80)
    confirmed = prepare(db, 59, owner)
    assert marker(db) is None and not calls
    yield SimpleNamespace(db=db, calls=calls, engine=engine, owner=owner, confirmed=confirmed)
    join_background_threads()
    live_state.interrupt(owner)


def plan(farm):
    result = scheduler.run_scheduler(farm.db)
    assert [(a.printer_id, a.job_id) for a in result.assignments] == [(59, 53)], result.errors
    assert not farm.calls


@sqlite
@pytest.mark.parametrize("entry", ["manual", "automatic", "quick_print"])
def test_plan_after_confirmation_starts_once(farm, entry):
    db = farm.db
    if entry == "quick_print":
        assert services.assign_quick_print(db, 53, actor)["status"] == "scheduled"
        db.rollback()
    elif entry == "automatic":
        auto_plan.set_enabled(db, True)
        db.commit()
        auto_plan.Planner().tick(db)
    else:
        plan(farm)
    assert marker(db)["idle_start"] and marker(db)["after_plate_clear"] and not farm.calls
    quiet_dispatch.retry_quiet_dispatches()
    assert farm.calls == ["127.0.0.1"] and marker(db) is None
    # Even a subsequent booking after the accepted start cannot reuse this confirmation.
    db.execute(text("UPDATE jobs SET status='completed',actual_end=CURRENT_TIMESTAMP WHERE id=53"))
    db.execute(text("UPDATE jobs SET hold=FALSE WHERE id=54"))
    db.commit()
    idle_start.defer_bookings(farm.engine, [59])
    quiet_dispatch.retry_quiet_dispatches()
    assert marker(db) is None and len(farm.calls) == 1


@sqlite
def test_admin_setting_strict_audited_and_preserved(review_db, monkeypatch, tier_license):
    tier_license(None)
    monkeypatch.setenv("AUTO_DISPATCH", "false")
    admin = client(review_db)
    assert admin.get("/api/config").json()["idle_start"] is False
    for bad in (1, "true", None):
        assert admin.put("/api/config", json={"idle_start": bad}).status_code == 422
    for denied in (client(review_db, "viewer"), client(review_db, "admin", 1)):
        assert denied.put("/api/config", json={"idle_start": True}).status_code == 403
    assert admin.put("/api/config", json={"idle_start": True}).status_code == 200
    assert "idle_start" in str(review_db.scalar(text("SELECT details FROM audit_logs WHERE action='config.updated'")))
    assert admin.put("/api/config", json={"auto_start_gap_seconds": 20}).status_code == 200
    assert admin.get("/api/config").json()["idle_start"] is True
    assert admin.put("/api/config", json={"idle_start": False}).status_code == 200
    assert admin.get("/api/config").json()["idle_start"] is False


CHANGES = {
    "inactive": "UPDATE printers SET is_active=FALSE WHERE id=59",
    "no_wait": "UPDATE printers SET wait_for_plate_clear=FALSE WHERE id=59",
    "unsupported": "UPDATE printers SET api_type='elegoo_cc2' WHERE id=59",
    "missing": "DELETE FROM system_config WHERE key='plate_clear:59'",
    "no_history": "DELETE FROM print_jobs WHERE printer_id=59",
    "later_end": "UPDATE print_jobs SET ended_at='2099-01-01' WHERE printer_id=59",
    "outside_start": "INSERT INTO print_jobs(printer_id,job_name,status,started_at) "
                     "VALUES(59,'Outside','running','2099-01-01')",
    "stale": "UPDATE printers SET last_seen='2020-01-01' WHERE id=59",
    "no_watch": "DELETE FROM system_config WHERE key='printer.live_state.59'",
    "disabled": "UPDATE system_config SET value='false' WHERE key='idle_start'",
    **{state: f"UPDATE printers SET gcode_state='{state}' WHERE id=59" for state in
       ("PRINTING", "PAUSED", "ERROR", "OFFLINE", "UNKNOWN")},
}


def change(farm, name, monkeypatch):
    if name == "sending_off":
        monkeypatch.setenv("AUTO_DISPATCH", "false")
    elif name == "api_restart":
        monkeypatch.setattr(idle_start, "_confirmations", {})
    elif name in ("drop", "reconnect", "monitor_restart"):
        if name != "monitor_restart":
            live_state.interrupt(farm.owner)
        if name == "monitor_restart":
            farm.owner = SimpleNamespace(host="127.0.0.1", port=80)
        if name != "drop":
            observe(farm.engine, farm.owner)
    elif name in ("expired", "future"):
        now = farm.confirmed + (timedelta(hours=12, microseconds=1) if name == "expired" else -timedelta(seconds=1))
        monkeypatch.setattr(idle_start, "now_utc", lambda: now)
        with farm.engine.begin() as conn:
            conn.execute(text("UPDATE printers SET last_seen=:now WHERE id=59"), {"now": now})
    else:
        with farm.engine.begin() as conn:
            conn.execute(text(CHANGES[name]))


@sqlite
@pytest.mark.parametrize("when", ["booking", "admission"])
@pytest.mark.parametrize("name", [*CHANGES, "sending_off", "api_restart", "monitor_restart",
                                  "drop", "reconnect", "expired", "future"])
def test_gate_at_booking_and_again_at_locked_admission(farm, name, when, monkeypatch, caplog):
    caplog.set_level("INFO", logger="odin.dispatch")
    changed = []
    if when == "booking":
        change(farm, name, monkeypatch)
        idle_start.defer_bookings(farm.engine, [59])
        assert marker(farm.db) is None
    else:
        plan(farm)
        assert marker(farm.db)["idle_start"]

        def during_preparation(*args):
            change(farm, name, monkeypatch)
            changed.append(name)
            return True

        monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", during_preparation)
    quiet_dispatch.retry_quiet_dispatches()
    assert farm.calls == [] and marker(farm.db) is None
    if when == "admission":
        assert changed == [name]
        assert "Idle start refused" in caplog.text
        assert farm.db.scalar(text("SELECT status FROM jobs WHERE id=53")) == "scheduled"
        assert farm.db.scalar(text("SELECT count(*) FROM printer_dispatch_claims")) == 0


@sqlite
def test_drop_during_upload_prevents_command(farm, monkeypatch):
    plan(farm)
    uploaded = []

    def upload(*args):
        uploaded.append(True)
        live_state.interrupt(farm.owner)
        return True

    monkeypatch.setattr(MoonrakerPrinter, "upload_file", upload)
    quiet_dispatch.retry_quiet_dispatches()
    assert uploaded and not farm.calls and marker(farm.db) is None
    assert farm.db.scalar(text("SELECT count(*) FROM printer_dispatch_claims")) == 0


@sqlite
@pytest.mark.parametrize("name", ["expired", "disabled", "no_wait", "sending_off"])
def test_quiet_night_replay_never_downgrades_to_an_ordinary_marker(farm, monkeypatch, name):
    plan(farm)
    with monkeypatch.context() as patch:
        patch.setattr(scheduler_settings, "is_in_quiet_hours", lambda *args: True)
        quiet_dispatch.retry_quiet_dispatches()
        assert marker(farm.db)["idle_start"] and not farm.calls
    change(farm, name, monkeypatch)
    quiet_dispatch.retry_quiet_dispatches()
    assert not farm.calls and marker(farm.db) is None


@sqlite
def test_stagger_keeps_source_and_replays_at_deadline(farm, monkeypatch):
    db = farm.db
    other = SimpleNamespace(host="second.test", port=80)
    db.execute(text("INSERT INTO printers(id,name,is_active,api_type,api_host,org_id,slot_count) "
                    "VALUES(60,'Second',TRUE,'moonraker','second.test',1,1)"))
    db.execute(text("UPDATE jobs SET hold=FALSE,target_filter='60',printer_id=60 WHERE id=54"))
    gap.set_gap_seconds(db, 120)
    prepare(db, 60, other)
    assert scheduler.run_scheduler(db).scheduled_count == 2
    quiet_dispatch.retry_quiet_dispatches()
    assert len(farm.calls) == 1
    pending = marker(db) or marker(db, 60)
    assert pending["idle_start"] and pending["job_id"] in (53, 54)
    deadline = gap.retry_at(db)
    db.rollback()
    monkeypatch.setattr(gap, "now_utc", lambda: deadline - timedelta(seconds=1))
    quiet_dispatch.retry_quiet_dispatches()
    assert len(farm.calls) == 1
    monkeypatch.setattr(gap, "now_utc", lambda: deadline)
    quiet_dispatch.retry_quiet_dispatches()
    assert sorted(farm.calls) == ["127.0.0.1", "second.test"]
    live_state.interrupt(other)


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_manual_and_replay_share_one_claim(farm, monkeypatch):
    plan(farm)
    entered, finish = Event(), Event()

    def upload(*args):
        entered.set()
        return finish.wait(10)

    monkeypatch.setattr(MoonrakerPrinter, "upload_file", upload)
    with ThreadPoolExecutor(max_workers=1) as pool:
        replay = pool.submit(quiet_dispatch.retry_quiet_dispatches)
        try:
            assert entered.wait(8)
            assert dispatch.dispatch_job(59, 53)[0] is False
            with farm.engine.connect() as conn:
                assert conn.scalar(text("SELECT count(*) FROM printer_dispatch_claims")) == 1
        finally:
            finish.set()
        replay.result(10)
    assert len(farm.calls) == 1


@sqlite
def test_replay_picks_only_the_education_head(queued, monkeypatch):
    db = queued
    order(db, [42, 41, 13])
    owner = SimpleNamespace(host="127.0.0.1", port=80)
    scheduler_settings.disable_blackout(db)
    gap.set_idle_start(db, True)
    monkeypatch.setenv("AUTO_DISPATCH", "false")
    prepare(db, 9, owner)
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    ids = []
    monkeypatch.setattr(dispatch, "dispatch_job", lambda pid, jid: (ids.append(jid) or True, "accepted"))
    idle_start.defer_bookings(db.get_bind(), [9])
    quiet_dispatch.retry_quiet_dispatches()
    assert ids == [42]
    live_state.interrupt(owner)


@sqlite
@pytest.mark.parametrize("disabled", ["setting", "sending"])
def test_disabled_at_commit_leaves_no_retry(farm, disabled, monkeypatch):
    if disabled == "setting":
        gap.set_idle_start(farm.db, False)
        farm.db.commit()
    else:
        monkeypatch.setenv("AUTO_DISPATCH", "false")
    plan(farm)
    assert marker(farm.db) is None
    quiet_dispatch.retry_quiet_dispatches()
    assert not farm.calls


@sqlite
@pytest.mark.parametrize("kind", ["user_api_token", "legacy_global_api_key"])
def test_unattended_confirmation_cannot_authorize_an_idle_start(farm, kind):
    farm.db.execute(text("DELETE FROM system_config WHERE key='plate_clear:59'"))
    farm.db.commit()
    clear(farm.db, user={**actor, "_auth_kind": kind})
    plan(farm)
    assert marker(farm.db) is None


@sqlite
def test_legacy_marker_is_left_to_ordinary_replay(farm):
    with farm.engine.begin() as conn:
        gap.mark_deferred(conn, 59, after_plate_clear=True)
    original = marker(farm.db)
    plan(farm)
    assert marker(farm.db) == original
    live_state.interrupt(farm.owner)
    quiet_dispatch.retry_quiet_dispatches()
    assert len(farm.calls) == 1


@sqlite
def test_future_start_retains_the_strict_marker(farm):
    plan(farm)
    farm.db.execute(text("UPDATE jobs SET not_before='2099-01-01' WHERE id=53"))
    farm.db.commit()
    quiet_dispatch.retry_quiet_dispatches()
    assert marker(farm.db)["idle_start"] and not farm.calls
    farm.db.execute(text("UPDATE jobs SET not_before=NULL WHERE id=53"))
    farm.db.commit()
    live_state.interrupt(farm.owner)
    quiet_dispatch.retry_quiet_dispatches()
    assert marker(farm.db) is None and not farm.calls


@sqlite
def test_twelve_hours_inclusive_and_no_gap_in_monitoring(farm, monkeypatch):
    from core import monitor_observations as evidence

    clock = farm.confirmed
    monkeypatch.setattr(evidence, "time", SimpleNamespace(time=lambda: clock.timestamp()))
    monkeypatch.setattr(idle_start, "now_utc", lambda: clock)
    observe(farm.engine, farm.owner)
    for _ in range(12 * 60):
        clock += timedelta(minutes=1)
        observe(farm.engine, farm.owner)
    farm.db.execute(text("UPDATE printers SET last_seen=:now WHERE id=59"), {"now": clock})
    farm.db.commit()
    idle_start.defer_bookings(farm.engine, [59])
    assert marker(farm.db)["idle_start"]
    clock += timedelta(microseconds=1)
    quiet_dispatch.retry_quiet_dispatches()
    assert marker(farm.db) is None and not farm.calls


@sqlite
def test_unobserved_interval_cannot_be_repaired_by_one_fresh_report(farm, monkeypatch):
    from core import monitor_observations as evidence
    now = farm.confirmed + timedelta(seconds=evidence.MAX_REPORT_AGE + 1)
    monkeypatch.setattr(evidence, "time", SimpleNamespace(time=now.timestamp))
    monkeypatch.setattr(idle_start, "now_utc", lambda: now)
    observe(farm.engine, farm.owner)
    plan(farm)
    assert marker(farm.db) is None


@sqlite
def test_rejected_booking_transaction_does_not_create_a_marker(farm, monkeypatch):
    def fail():
        raise RuntimeError("Booking rolled back")

    monkeypatch.setattr(farm.db, "commit", fail)
    with pytest.raises(RuntimeError, match="Booking rolled back"):
        scheduler.run_scheduler(farm.db)
    farm.db.rollback()
    assert marker(farm.db) is None and not farm.calls


@sqlite
def test_linked_print_confirmation_and_finished_but_uncleared_bed(farm):
    db = farm.db
    db.execute(text("INSERT INTO jobs(id,printer_id,item_name,status,actual_end) "
                    "VALUES(81,59,'Finished','completed',:ended)"), {"ended": farm.confirmed + timedelta(microseconds=1)})
    db.commit()
    idle_start.defer_bookings(farm.engine, [59])
    assert marker(db) is None
    assert clear(db) > farm.confirmed
    assert db.scalar(text("SELECT actor_user_id FROM job_timeline_events WHERE job_id=81")) == 3
    db.rollback()
    plan(farm)
    quiet_dispatch.retry_quiet_dispatches()
    assert len(farm.calls) == 1


@sqlite
def test_non_idle_packet_fences_a_previously_committed_report_even_before_the_next_write(farm):
    plan(farm)
    live_state.stage_idle(farm.owner, SimpleNamespace(raw_data={"print_stats": {"state": "printing"}}), "moonraker")
    quiet_dispatch.retry_quiet_dispatches()
    assert not farm.calls and marker(farm.db) is None


@sqlite
def test_separate_monitor_process_cannot_leave_authority_on_exit(review_db):
    import subprocess
    import sys
    from pathlib import Path
    from core.monitor_observations import watched_idle

    producer = """
import sys
from sqlalchemy import create_engine
from core.monitor_observations import ObservationPublisher
engine = create_engine(sys.argv[1])
publisher = ObservationPublisher()
publisher.publish(engine.begin, 9, 'IDLE', idle_target='printer')
print('ready', flush=True)
sys.stdin.readline()
"""
    with subprocess.Popen([sys.executable, "-c", producer, str(review_db.get_bind().url)],
                          cwd=Path(__file__).resolve().parents[2] / "backend",
                          text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        try:
            assert process.stdout.readline().strip() == "ready"
            at = idle_start.now_utc().timestamp()
            # The production Linux container shares /proc. Without that
            # visibility there is deliberately no cross-process fallback.
            visible = Path(f"/proc/{process.pid}/fd").is_dir()
            assert watched_idle(review_db, 9, "printer", "IDLE", at, at) is visible
        finally:
            process.communicate("\n", timeout=10)
    assert process.returncode == 0
    assert not watched_idle(review_db, 9, "printer", "IDLE", at, at)


@sqlite
@pytest.mark.parametrize("protocol,raw", [
    ("octoprint", {"state": {"flags": {"operational": True, "ready": True}}}),
    ("prusalink", {"printer": {"state": "IDLE"}}),
    ("elegoo", {"MainboardID": "board", "Status": {"CurrentStatus": [0], "PrintInfo": {"Status": 0}}}),
])
def test_only_a_complete_idle_reading_can_sustain_a_watch(review_db, protocol, raw):
    from core.license_monitor import connection_fingerprint
    from core.monitor_observations import watched_idle

    port = 3030 if protocol == "elegoo" else 80
    owner = SimpleNamespace(host="printer.test", client=SimpleNamespace(port=port, mainboard_id=raw.get("MainboardID")))
    status = SimpleNamespace(raw_data=raw, internal_state="IDLE")
    live_state.stage_idle(owner, status, protocol)
    live_state.observe_status(review_db.get_bind(), 9, status, protocol, owner=owner)
    at = idle_start.now_utc().timestamp()
    target = connection_fingerprint(protocol, owner.host, port, raw.get("MainboardID"))
    assert watched_idle(review_db, 9, target, "IDLE", at, at)
    assert not watched_idle(review_db, 9, "different", "IDLE", at, at)
    live_state.stage_idle(owner, SimpleNamespace(raw_data={}), protocol)
    assert not watched_idle(review_db, 9, target, "IDLE", at, at)


@sqlite
@pytest.mark.parametrize("loss", ["disconnect", "retained", "pause", "error"])
def test_bambu_connection_and_report_fences(review_db, loss):
    from contextlib import closing
    from core.license_monitor import connection_fingerprint
    from core.monitor_observations import watched_idle

    runtime = SimpleNamespace(get_db=lambda: closing(review_db.get_bind().raw_connection()))
    monitor = SimpleNamespace(printer_id=9, ip="printer.test", serial="synthetic", _live_mqtt_generation=1,
                              _connection_generation=1)
    target = connection_fingerprint("bambu", monitor.ip, 80, monitor.serial)
    fresh = SimpleNamespace(mqtt_retained=False)
    live_state.observe_mqtt(monitor, fresh, {"gcode_state": "IDLE", "print_error": 0}, runtime)
    at = idle_start.now_utc().timestamp()
    assert watched_idle(review_db, 9, target, "IDLE", at, at)
    if loss == "disconnect":
        live_state.reset_mqtt(monitor, runtime, clear_attention=False)
    elif loss == "retained":
        live_state.stage_mqtt(monitor, SimpleNamespace(mqtt_retained=True), {"gcode_state": "IDLE"})
    elif loss == "pause":
        live_state.stage_mqtt(monitor, fresh, {"gcode_state": "PAUSE"})
    else:
        live_state.stage_mqtt(monitor, fresh, {"print_error": 1})
    assert not watched_idle(review_db, 9, target, "IDLE", at, at)
