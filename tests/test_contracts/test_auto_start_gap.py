"""Stagger automatic starts across real dispatch paths with simulated printer hardware."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from core import auto_start_gap as gap
from core.farm_time import set_farm_timezone
from core.scheduler_settings import set_blackout
from modules.printers import quiet_dispatch
from tests.test_contracts.test_attended_hours import _config_client
from tests.test_contracts.test_deploy_dispatch_freeze import dispatch_case, window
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
    quiet_dispatch.retry_quiet_dispatches()
    assert power == [59]
    clock[0] = START + timedelta(seconds=120)
    quiet_dispatch.dispatch_after_idle(60)  # A later printer cannot jump the replay queue.
    quiet_dispatch.retry_quiet_dispatches()
    assert power == [59, 62]
    clock[0] += timedelta(seconds=120)
    quiet_dispatch.retry_quiet_dispatches()
    assert power == [59, 62, 60]
    assert starts == [START + timedelta(seconds=n) for n in (0, 120, 240)]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM system_config WHERE key LIKE 'quiet-dispatch:%'")).scalar() == 0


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
