"""Stagger automatic starts across real dispatch paths with simulated printer hardware."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier, get_ident
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from core import auto_start_gap as gap
from core.farm_time import set_farm_timezone
from core.scheduler_settings import set_blackout
from modules.printers import quiet_dispatch
from tests.test_contracts.test_attended_hours import _config_client
from tests.test_contracts.test_deploy_dispatch_freeze import _start_s1, dispatch_case, s1_case, window
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_job_waiting_reason import OPERATOR, add_job, db, stamp


START = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


@pytest.fixture
def clock(monkeypatch):
    value = [START]
    monkeypatch.setattr(gap, "now_utc", lambda: value[0])
    return value


def configure(engine, seconds):
    with Session(engine) as session:
        gap.set_gap_seconds(session, seconds)
        session.commit()


@pytest.fixture
def farm(dispatch_case, clock, monkeypatch):
    from modules.printers.adapters.moonraker import MoonrakerPrinter
    from modules.printers import smart_plug

    engine, client = dispatch_case
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    # The two extra printers have distinct target identities. No transport leaves the test.
    with engine.begin() as conn:
        for pid in (60, 62):
            conn.execute(text("INSERT INTO printers(id,name,is_active,api_type,api_host,org_id,slot_count,gcode_state) "
                              "VALUES(:pid,:host,TRUE,'moonraker',:host,1,1,'IDLE')"),
                         {"pid": pid, "host": f"p{pid}.test"})
            conn.execute(text("INSERT INTO jobs(id,model_id,item_name,status,printer_id,charged_to_org_id,hold) "
                              "VALUES(:pid,51,'Test','scheduled',:pid,1,FALSE)"), {"pid": pid})
    starts, power = [], []
    prepare = smart_plug.prepare_bounded_dispatch_power

    def power_on(pid, deadline):
        power.append(pid)
        return prepare(pid, deadline)

    monkeypatch.setattr(smart_plug, "prepare_bounded_dispatch_power", power_on)
    monkeypatch.setattr(MoonrakerPrinter, "upload_file", lambda *args: True)
    monkeypatch.setattr(MoonrakerPrinter, "start_print", lambda *args: starts.append(clock[0]) or True)
    return engine, client, power, starts


@pytest.mark.parametrize("after_quiet", [False, True])
def test_three_printers_replay_in_deferral_order(farm, clock, monkeypatch, after_quiet):
    from core import scheduler_settings

    engine, _, power, starts = farm
    configure(engine, 120)
    quiet = [after_quiet]
    monkeypatch.setattr(scheduler_settings, "is_in_quiet_hours", lambda *args: quiet[0])
    if after_quiet:
        clock[0] -= timedelta(minutes=1)
    for pid in (59, 62, 60):
        quiet_dispatch.dispatch_after_idle(pid)
        clock[0] += timedelta(microseconds=1)
    if after_quiet:
        assert not power
        quiet[0] = False
        clock[0] = START
        quiet_dispatch.retry_quiet_dispatches()
    assert power == [59]
    clock[0] = START + timedelta(seconds=119, microseconds=999999)
    quiet_dispatch.dispatch_after_idle(60)  # Even a fresh idle event must respect the gap.
    quiet_dispatch.retry_quiet_dispatches()
    assert power == [59]
    clock[0] = START + timedelta(seconds=120)
    quiet_dispatch.retry_quiet_dispatches()
    assert power == [59, 62]
    clock[0] += timedelta(seconds=120)
    quiet_dispatch.retry_quiet_dispatches()
    assert power == [59, 62, 60]
    assert starts == [START + timedelta(seconds=n) for n in (0, 120, 240)]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM system_config WHERE key LIKE 'quiet-dispatch:%'")).scalar() == 0


@pytest.mark.parametrize("stage", ["claim", "admission", "newer_start"])
def test_power_wait_preserves_gap_and_replays(farm, clock, monkeypatch, tier_license, caplog, stage):
    from modules.printers import dispatch, dispatch_background
    from tests.test_contracts.test_power_circuits import create

    engine, _, power, starts = farm
    tier_license("pro")
    configure(engine, 120)
    with Session(engine) as db:
        create(db, ids=(59, 60))
    if stage == "admission":
        clock[0] -= timedelta(seconds=120)
        gap.record_start(engine, automatic=False)
        clock[0] = START
    # Fill the circuit after selection so the queue filter cannot hide a refusal.
    target, name = ((dispatch, "_scheduled_candidates") if stage == "claim" else (dispatch_background, "claimed"))
    original = getattr(target, name)

    def fill(*args, **kwargs):
        result = original(*args, **kwargs)
        with engine.begin() as conn:
            conn.execute(text("UPDATE jobs SET status='printing' WHERE id=53"))
        if stage == "newer_start":
            clock[0] += timedelta(seconds=1)
            gap.record_start(engine, automatic=False)
        return result

    with monkeypatch.context() as scoped:
        scoped.setattr(target, name, fill)
        quiet_dispatch.dispatch_after_idle(60)
    assert not starts
    assert power == ([] if stage == "claim" else [60])
    with engine.connect() as conn:
        expected = {"claim": None, "admission": START, "newer_start": START + timedelta(seconds=121)}
        assert gap.retry_at(conn) == expected[stage]
        assert conn.execute(text("SELECT status,actual_start,fail_reason FROM jobs WHERE id=60")).one() == (
            "scheduled", None, None)
        assert not conn.scalar(text("SELECT COUNT(*) FROM printer_dispatch_claims WHERE job_id=60"))
        assert not conn.scalar(text("SELECT COUNT(*) FROM alerts WHERE job_id=60"))
        assert not conn.scalar(text("SELECT COUNT(*) FROM job_timeline_events WHERE job_id=60"))
    assert "Auto-dispatch failed" not in caplog.text
    if stage == "newer_start":
        clock[0] = expected[stage]
    ready = clock[0]
    quiet_dispatch.dispatch_after_idle(62)
    assert starts == [ready] and power[-1] == 62
    clock[0] += timedelta(seconds=120)
    quiet_dispatch.retry_quiet_dispatches()
    assert starts == [ready]
    with engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='completed' WHERE id=53"))
    quiet_dispatch.retry_quiet_dispatches()
    assert starts == [ready, clock[0]] and power[-1] == 60


def test_default_starts_together_without_a_clock(farm, clock):
    engine, _, power, starts = farm
    for pid in (60, 59, 62):
        quiet_dispatch.dispatch_after_idle(pid)
    assert power == [60, 59, 62] and starts == [START] * 3
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM system_config WHERE key=:key"), {"key": gap.CLOCK_KEY}).scalar() == 0


@pytest.mark.parametrize("entry", ["dispatch", "start-next"])
@pytest.mark.parametrize("background", [False, True])
def test_manual_send_advances_clock_without_waiting(farm, clock, entry, background):
    from modules.printers import dispatch_background
    engine, client, power, starts = farm
    configure(engine, 120)
    quiet_dispatch.dispatch_after_idle(60)
    quiet_dispatch.dispatch_after_idle(62)
    clock[0] += timedelta(seconds=90)
    params = {} if background else {"wait": "true"}
    if entry == "dispatch":
        response = client.post("/api/jobs/53/dispatch", params=params)
    else:
        response = client.post("/api/printers/59/start-next", params=params, json={
            "suggested_job_id": 53, "suggestion_fingerprint": "f" * 64,
            "request_id": str(uuid4()), "bed_clear_confirmed": True})
    if background:
        assert response.status_code == 202 and response.json()["accepted"], response.text
        assert dispatch_background.drain(5)
    else:
        assert response.status_code == 200 and response.json()["success"], response.text
    clock[0] = START + timedelta(seconds=120)
    quiet_dispatch.retry_quiet_dispatches()
    assert power == [60, 59]
    clock[0] += timedelta(seconds=90)
    quiet_dispatch.retry_quiet_dispatches()
    assert power == [60, 59, 62]
    assert starts == [START + timedelta(seconds=n) for n in (0, 90, 210)]


def test_manual_upload_refusal_preserves_prior_clock(farm, clock, monkeypatch):
    from modules.printers.adapters.moonraker import MoonrakerPrinter
    engine, client, _, starts = farm
    configure(engine, 120)
    quiet_dispatch.dispatch_after_idle(60)
    clock[0] += timedelta(seconds=90)
    monkeypatch.setattr(MoonrakerPrinter, "upload_file", lambda *args: False)
    response = client.post("/api/jobs/53/dispatch?wait=true")
    assert response.status_code == 400
    assert starts == [START]
    with engine.connect() as conn:
        assert gap.retry_at(conn) == START + timedelta(seconds=120)


def test_failed_start_keeps_stamp(farm, clock, monkeypatch):
    from modules.printers.adapters.moonraker import MoonrakerPrinter
    engine, _, power, starts = farm
    configure(engine, 120)
    monkeypatch.setattr(MoonrakerPrinter, "upload_file", lambda *args: False)
    quiet_dispatch.dispatch_after_idle(59)
    quiet_dispatch.dispatch_after_idle(60)
    assert not starts and power == [59]
    with engine.connect() as conn:
        assert gap.retry_at(conn) == START + timedelta(seconds=120)


def _unavailable(*args):
    raise RuntimeError("synthetic error detail")


def test_manual_clock_failure_allows_bambu_command(farm, monkeypatch):
    from modules.printers import dispatch, maintenance_gate
    from modules.printers.telemetry.bambu import ftp_upload, session
    engine, _, _, _ = farm
    sent = []
    adapter = SimpleNamespace(start=lambda: None, stop=lambda: None, is_connected=lambda: True,
                              start_print=lambda name: sent.append(name) or True)
    monkeypatch.setattr(session, "BambuCommandAdapter", lambda config: adapter)
    monkeypatch.setattr(ftp_upload, "upload_file", lambda *args: True)
    monkeypatch.setattr(gap, "gap_seconds", _unavailable)
    with maintenance_gate.command_context(engine, {"printer_id": 59}):
        ok, _ = dispatch._dispatch_bambu_v2(53, "part.3mf", "part.3mf",
                                            {"ip": "printer.test", "serial": "test", "access_code": ""})
    assert ok and sent == ["part.3mf"]


def test_manual_clock_failure_allows_s1_publish(s1_case, monkeypatch, caplog):
    from tests.test_contracts.s1_preflight_test_support import passing_preflight
    passing_preflight(monkeypatch)
    engine, client, device = s1_case
    monkeypatch.setattr(gap, "gap_seconds", _unavailable)
    response = _start_s1(client)
    assert response.status_code == 200 and response.json()["state"] == "dispatched"
    assert len(device.publishes) == 1
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM system_config WHERE key LIKE 's1_start:%'")).scalar_one() == 1
    assert any("RuntimeError" in msg for msg in caplog.messages)
    assert all("synthetic error detail" not in msg for msg in caplog.messages)


def test_unreadable_marker_allows_idle_attempt(farm, monkeypatch, caplog):
    from modules.printers import dispatch
    calls = []
    monkeypatch.setattr(quiet_dispatch, "select", _unavailable)
    monkeypatch.setattr(dispatch, "attempt_dispatch", calls.append)
    quiet_dispatch.dispatch_after_idle(60)
    assert calls == [60]
    assert any("RuntimeError" in msg for msg in caplog.messages)
    assert all("synthetic error detail" not in msg for msg in caplog.messages)


@pytest.mark.parametrize("stale", ["cancelled", "offline", "deleted"])
def test_stale_marker_allows_another_printer_at_deadline(farm, clock, stale):
    engine, _, power, starts = farm
    configure(engine, 120)
    assert gap.record_start(engine, automatic=False)
    pid = 61 if stale == "deleted" else 60
    assert not gap.record_start(engine, automatic=True, printer_id=pid, job_id=pid)
    with engine.begin() as conn:
        if stale == "cancelled":
            conn.execute(text("UPDATE jobs SET status='cancelled' WHERE id=60"))
        elif stale == "offline":
            conn.execute(text("UPDATE printers SET gcode_state='OFFLINE' WHERE id=60"))
        else:
            assert conn.execute(text("SELECT id FROM printers WHERE id=61")).first() is None
    clock[0] += timedelta(seconds=120)
    quiet_dispatch.dispatch_after_idle(62)
    assert power == [62] and starts == [clock[0]]


def test_failed_education_start_and_fallback_leave_next_gap_free(farm, clock, monkeypatch):
    from modules.printers import dispatch, dispatch_acquisition
    engine, _, power, starts = farm
    configure(engine, 120)
    # Supply an Education head and a generic fallback to the real dispatch pipeline.
    select_job = dispatch._scheduled_candidates

    def candidate(pid, **kwargs):
        if pid != 59:
            return select_job(pid, **kwargs)
        return [{"id": 53, "item_name": "Head", "education_submission_id": 1},
                {"id": 54, "item_name": "Fallback"}]

    calls = []
    record = gap.record_start

    def observed_claim(engine, **kwargs):
        calls.append((kwargs.get("job_id"), kwargs["automatic"], get_ident()))
        return record(engine, **kwargs)

    monkeypatch.setattr(dispatch, "_scheduled_candidates", candidate)
    monkeypatch.setattr(gap, "record_start", observed_claim)
    monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", lambda *args: power[-1] != 59)
    thread = get_ident()
    assert dispatch.attempt_dispatch(59) is False
    assert calls == [(53, True, thread), (54, True, thread)]
    assert power == [59] and not starts
    with engine.connect() as conn:
        assert gap.staggered_jobs(conn, [59]) == {gap.marker_key(59): 54}
    clock[0] += timedelta(seconds=120)
    dispatch.attempt_dispatch(62)
    assert calls[-1] == (62, True, thread)
    assert power == [59, 62] and starts == [clock[0]]


def test_claim_with_unavailable_insert_rowcount(clock):
    # psycopg clears rowcount on cursor close. SQLite normally retains it.
    class Cursor(sqlite3.Cursor):
        closed = False

        def close(self):
            self.closed = True
            super().close()

        @property
        def rowcount(self):
            return -1 if self.closed else super().rowcount

    class Connection(sqlite3.Connection):
        def cursor(self):
            return super().cursor(Cursor)

    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(":memory:", factory=Connection))
    try:
        gap.config.create(engine)
        configure(engine, 120)
        claim = dict(automatic=True, printer_id=1, job_id=1)
        assert gap.record_start(engine, **claim)
        assert not gap.record_start(engine, **claim)
        clock[0] += timedelta(seconds=120)
        assert gap.record_start(engine, **claim)
    finally:
        engine.dispose()


def test_replay_observes_injected_clock_at_deadline(farm, clock, monkeypatch):
    from modules.printers import dispatch
    engine, _, _, _ = farm
    clock[0] = datetime(2000, 1, 1, tzinfo=timezone.utc)
    configure(engine, 120)
    gap.record_start(engine, automatic=False)
    assert not gap.record_start(engine, automatic=True, printer_id=60, job_id=60)
    calls = []
    monkeypatch.setattr(dispatch, "attempt_dispatch", calls.append)
    clock[0] += timedelta(seconds=119)
    quiet_dispatch.retry_quiet_dispatches()
    assert calls == []
    clock[0] += timedelta(seconds=1)
    quiet_dispatch.retry_quiet_dispatches()
    assert calls == [60]


def test_new_gap_off_deferral_survives_older_callback(farm, monkeypatch):
    from modules.printers import dispatch
    engine, _, _, _ = farm
    quiet_dispatch.save_marker(60)
    monkeypatch.setattr(dispatch, "attempt_dispatch", quiet_dispatch.save_marker)
    quiet_dispatch.dispatch_after_idle(60)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT key FROM system_config WHERE key='quiet-dispatch:60'")).first()


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize("previous_start", [False, True])
def test_concurrent_workers_and_restart(native_engine, clock, previous_start):
    gap.config.create(native_engine)
    configure(native_engine, 120)
    if previous_start:
        clock[0] = START - timedelta(seconds=120)
        assert gap.record_start(native_engine, automatic=False)
        clock[0] = START
    barrier = Barrier(6)

    def claim(pid):
        barrier.wait(timeout=10)
        return gap.record_start(native_engine, automatic=True, printer_id=pid, job_id=pid)

    with ThreadPoolExecutor(max_workers=6) as workers:
        assert list(workers.map(claim, range(1, 7))).count(True) == 1
    reopened = create_engine(native_engine.url)
    try:
        with reopened.connect() as conn:
            assert gap.retry_at(conn) == START + timedelta(seconds=120)
        assert not gap.record_start(reopened, automatic=True, printer_id=7, job_id=7)
    finally:
        reopened.dispose()


def test_config_range_and_permissions(review_db):
    def client(role, group):
        return _config_client(review_db, {"id": 3, "role": role, "group_id": group, "is_active": True})
    admin = client("admin", None)
    field = gap.GAP_KEY
    assert admin.get("/api/config").json()[field] == 0
    for bad in (-1, 1801, 1.5, "12", True, None):
        assert admin.put("/api/config", json={field: bad}).status_code == 422
    for restricted in (client("viewer", 1), client("admin", 1)):
        assert restricted.put("/api/config", json={field: 90}).status_code == 403
    for seconds in (1800, 0):
        assert admin.put("/api/config", json={field: seconds}).status_code == 200
        assert admin.put("/api/config", json={"farm_timezone": "UTC"}).status_code == 200
        assert admin.get("/api/config").json()[field] == seconds


def test_waiting_reason_job_farm_time_and_precedence(db, monkeypatch, clock):
    from modules.jobs.models import Job
    from modules.jobs.waiting_reason import add_waiting_reasons
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    db.execute(text("UPDATE printers SET last_seen=:now WHERE id=9"), {"now": stamp(START)})
    set_farm_timezone(db, "America/New_York")
    gap.set_gap_seconds(db, 120)
    db.commit()
    engine = db.get_bind()
    assert gap.record_start(engine, automatic=True, printer_id=10, job_id=999)
    assert not gap.record_start(engine, automatic=True, printer_id=9, job_id=950)
    add_job(db, 950, "scheduled", printer_id=9, scheduled_start=stamp(START + timedelta(hours=3)))
    add_job(db, 951, "scheduled", printer_id=9)
    jobs = [db.get(Job, jid) for jid in (950, 951)]
    def reasons():
        add_waiting_reasons(db, jobs, OPERATOR, now=START)
        return {job.id: job.waiting_reason for job in jobs}
    found = reasons()
    assert found[950] == {"code": "staggered_start", "until": START + timedelta(seconds=120),
                          "detail": "Waiting for a staggered start (about 07:02)"}
    assert found[951] is None
    set_blackout(db, "11:00", "13:00", "UTC")
    db.commit()
    assert reasons()[950]["code"] == "quiet_hours"
    db.execute(text("UPDATE jobs SET not_before=:later WHERE id=950"), {"later": datetime(2099, 1, 1)})
    db.commit()
    assert reasons()[950]["code"] == "scheduled_later"


@pytest.mark.parametrize("already_waiting", [False, True])
def test_an_older_idle_callback_cannot_clear_a_newer_deferral(farm, clock, monkeypatch, already_waiting):
    from modules.printers import dispatch
    engine, _, _, _ = farm
    configure(engine, 120)
    if already_waiting:
        gap.record_start(engine, automatic=False)
        assert not gap.record_start(engine, automatic=True, printer_id=60, job_id=60)
        clock[0] += timedelta(seconds=120)

    def overlapping_attempt(pid):
        gap.record_start(engine, automatic=False)
        assert not gap.record_start(engine, automatic=True, printer_id=pid, job_id=60)
        # This callback has finished, but a different worker just deferred the printer again.

    monkeypatch.setattr(dispatch, "attempt_dispatch", overlapping_attempt)
    quiet_dispatch.dispatch_after_idle(60)
    with engine.connect() as conn:
        assert gap.staggered_jobs(conn, [60]) == {gap.marker_key(60): 60}
