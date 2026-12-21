"""Nightly retention against the same disposable database and routes as manual cleanup."""
import asyncio
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from starlette.responses import JSONResponse

from tests.test_contracts.test_ip_allowlist_behavior import allowlist_app, owned_runtime, review_db


URL = "/api/config/retention"
UTC = ZoneInfo("UTC")


@pytest.fixture
def client(allowlist_app, monkeypatch):
    from modules.system import routes_config

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 3, 7, 12, tzinfo=timezone.utc)

    monkeypatch.setattr(routes_config, "datetime", Clock)
    with TestClient(allowlist_app, client=("198.51.100.7", 50000)) as client:
        yield client


def tick(db, day, hour, zone=UTC):
    from modules.system.retention_job import check_daily
    now = datetime(2026, 3, day, hour, tzinfo=timezone.utc)
    return check_daily(db.get_bind(), clock=lambda: now, zone=zone)


def audits(db):
    return [json.loads(value) for value in db.execute(text(
        "SELECT details FROM audit_logs WHERE action='retention_auto_cleanup' ORDER BY id"
    )).scalars()]


def test_setting_requires_explicit_opt_in_and_replaces(client, review_db):
    defaults = client.get(URL).json()
    assert defaults["auto_cleanup"] is False and defaults["last_auto_run"] is None
    assert client.put(URL, json={"auto_cleanup": True, "completed_jobs_days": 10}).json()["auto_cleanup"] is True
    assert client.get(URL).json()["auto_cleanup"] is True
    for invalid in [None, "true", 1]:
        assert client.put(URL, json={"auto_cleanup": invalid}).status_code == 422
    assert client.put(URL, json={}).json()["auto_cleanup"] is False
    assert client.get(URL).json() == defaults
    assert json.loads(review_db.execute(text(
        "SELECT value FROM system_config WHERE key='data_retention'"
    )).scalar_one()) == {"auto_cleanup": False}


def test_off_never_calls_cleanup(client, review_db, monkeypatch):
    from modules.system import retention_job
    monkeypatch.setattr(retention_job, "run_retention_cleanup", lambda db: pytest.fail("disabled"))
    tick(review_db, 8, 12)
    client.put(URL, json={"auto_cleanup": True})
    client.put(URL, json={"audit_logs_days": 90})
    tick(review_db, 9, 12)
    assert client.get(URL).json()["last_auto_run"] is None
    assert audits(review_db) == []


def test_enable_before_three_and_edit_after_three_does_not_postpone(client, review_db, monkeypatch):
    from modules.system import routes_config
    # 12:00 UTC = 02:00 in Honolulu. A subsequent policy edit is not a new opt-in.
    zone = ZoneInfo("Pacific/Honolulu")
    client.put(URL, json={"auto_cleanup": True})
    assert tick(review_db, 7, 12, zone) is None
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 3, 7, 14, tzinfo=timezone.utc)
    monkeypatch.setattr(routes_config, "datetime", Later)
    client.put(URL, json={"auto_cleanup": True, "timelapses_days": 0})
    assert tick(review_db, 7, 15, zone)["state"] == "ok"


def test_opt_out_between_claim_and_cleanup_stops_deletion(client, review_db, monkeypatch):
    from modules.system import retention_job
    client.put(URL, json={"auto_cleanup": True})
    claim = retention_job._claim

    def disable(*args):
        claimed = claim(*args)
        assert client.put(URL, json={"auto_cleanup": False}).is_success
        return claimed

    monkeypatch.setattr(retention_job, "_claim", disable)
    monkeypatch.setattr(retention_job, "run_retention_cleanup", lambda db: pytest.fail("opted out"))
    assert tick(review_db, 8, 6)["state"] == "conflict"
    assert client.get(URL).json()["auto_cleanup"] is False


def test_next_three_farm_time_dst_restart_and_zone_change(client, review_db):
    # Noon UTC is already past 3 am in New York. The next 3 am is after the DST jump.
    ny = ZoneInfo("America/New_York")
    assert client.put(URL, json={"auto_cleanup": True, "timelapses_days": 0}).is_success
    assert tick(review_db, 7, 13, ny) is None
    assert tick(review_db, 8, 6, ny) is None
    first = tick(review_db, 8, 7, ny)
    assert first == client.get(URL).json()["last_auto_run"]
    assert first["date"] == "2026-03-08" and first["state"] == "ok"
    assert first["farm_timezone"] == ny.key
    assert first["refused"] == [] and first["deleted"]["alerts"] == 0
    assert tick(review_db, 8, 22, ny) is None
    assert tick(review_db, 9, 4, ny) is None
    assert tick(review_db, 9, 4, UTC)["date"] == "2026-03-09"
    assert tick(review_db, 9, 4, ny) is None
    assert len(audits(review_db)) == 2


@pytest.mark.parametrize("zone,enabled,check,due", [
    # Chatham jumps from 02:45 to 03:45. There is no 03:00 that day.
    ("Pacific/Chatham", "2026-09-27T03:50+13:45", "2026-09-27T03:51+13:45", False),
    ("America/New_York", "2026-03-08T01:59-05:00", "2026-03-08T03:00-04:00", True),
    ("America/New_York", "2026-11-01T02:59-05:00", "2026-11-01T03:01-05:00", True),
    ("America/New_York", "2026-11-01T03:00-05:00", "2026-11-01T03:01-05:00", False),
])
def test_first_run_uses_local_opt_in_hour(client, review_db, zone, enabled, check, due):
    from modules.system.retention_job import check_daily

    client.put(URL, json={"auto_cleanup": True})
    opted_in = datetime.fromisoformat(enabled).astimezone(timezone.utc)
    review_db.execute(text("UPDATE system_config SET value=:value WHERE key='data_retention_enabled_at'"),
                      {"value": json.dumps(opted_in.isoformat())})
    review_db.commit()
    local = datetime.fromisoformat(check)
    now = local.astimezone(timezone.utc)
    result = check_daily(review_db.get_bind(), clock=lambda: now, zone=ZoneInfo(zone))
    if due:
        assert result["date"] == local.date().isoformat()
    else:
        assert result is None
        tomorrow = local + timedelta(days=1)
        now = tomorrow.replace(hour=3, minute=0).astimezone(timezone.utc)
        result = check_daily(review_db.get_bind(), clock=lambda: now, zone=ZoneInfo(zone))
        assert result["date"] == tomorrow.date().isoformat()


def _opt_in_at(client, db, value):
    client.put(URL, json={"auto_cleanup": True})
    db.execute(text("UPDATE system_config SET value=:value WHERE key='data_retention_enabled_at'"),
               {"value": json.dumps(value)})
    db.commit()


def test_opt_in_time_without_offset_is_utc_not_server_time(client, review_db, monkeypatch):
    """A hand-edited 03:50 with no offset, on a server in Tokyo, is 03:50 UTC: no run that day."""
    import time
    from modules.system.retention_job import check_daily

    _opt_in_at(client, review_db, "2026-03-08T03:50:00")
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        now = datetime(2026, 3, 8, 4, tzinfo=timezone.utc)
        assert check_daily(review_db.get_bind(), clock=lambda: now, zone=UTC) is None
        now = datetime(2026, 3, 9, 3, tzinfo=timezone.utc)
        assert check_daily(review_db.get_bind(), clock=lambda: now, zone=UTC)["date"] == "2026-03-09"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_check_sampled_before_the_opt_in_never_runs(client, review_db):
    """Chatham repeats 02:45-03:45 on 5 April 2026. A check that read 03:44 before the clocks went
    back must not run for an opt-in made at 02:45 after they did."""
    from modules.system.retention_job import check_daily

    opted_in = datetime.fromisoformat("2026-04-05T02:45+12:45")
    now = datetime.fromisoformat("2026-04-05T03:44+13:45").astimezone(timezone.utc)
    assert now < opted_in
    _opt_in_at(client, review_db, opted_in.astimezone(timezone.utc).isoformat())
    assert check_daily(review_db.get_bind(), clock=lambda: now, zone=ZoneInfo("Pacific/Chatham")) is None


@pytest.mark.parametrize("hour", [2, 12])
def test_missing_opt_in_time_waits_for_next_three(client, review_db, hour):
    client.put(URL, json={"auto_cleanup": True})
    review_db.execute(text("DELETE FROM system_config WHERE key='data_retention_enabled_at'"))
    review_db.commit()
    assert tick(review_db, 8, hour) is None
    value = review_db.execute(text("SELECT value FROM system_config WHERE key='data_retention_enabled_at'")).scalar_one()
    assert json.loads(value) == datetime(2026, 3, 8, hour, tzinfo=timezone.utc).isoformat()
    assert client.get(URL).json()["last_auto_run"] is None
    if hour >= 3:
        assert tick(review_db, 8, 13) is None
    assert tick(review_db, 8 if hour < 3 else 9, 3)["state"] == "partial"


def test_policy_lock_works_inside_sqlite_transaction_and_requires_row(client, review_db):
    from modules.system.retention_job import _still_enabled

    client.put(URL, json={"auto_cleanup": True})
    enabled = review_db.execute(text("SELECT value FROM system_config WHERE key='data_retention_enabled_at'")).scalar_one()
    review_db.execute(text("UPDATE system_config SET value=value WHERE key='data_retention_enabled_at'"))
    assert _still_enabled(review_db, enabled)
    review_db.execute(text("DELETE FROM system_config WHERE key='data_retention'"))
    assert not _still_enabled(review_db, enabled)


def test_automatic_counts_and_refusal_manual_does_not_claim(client, review_db):
    from core.farm_time import set_farm_timezone
    set_farm_timezone(review_db, "Asia/Tokyo")
    review_db.commit()
    client.put(URL, json={"auto_cleanup": True, "alert_history_days": 10})
    assert client.post("/api/admin/retention/cleanup").json()["status"] == "partial"
    assert client.get(URL).json()["last_auto_run"] is None
    review_db.execute(text("INSERT INTO alerts(user_id,alert_type,severity,title,created_at) "
                           "VALUES(3,'print_complete','info','old','2000-01-01')"))
    review_db.commit()
    result = tick(review_db, 7, 19, None)
    assert result["date"] == "2026-03-08" and result["state"] == "partial"
    assert result["deleted"]["alerts"] == 1 and result["refused"] == ["timelapses"]
    assert result["started_at"] == result["finished_at"] == "2026-03-07T19:00:00+00:00"
    assert audits(review_db) == [result]
    assert client.post("/api/admin/retention/cleanup").is_success
    assert client.get(URL).json()["last_auto_run"] == result


@pytest.mark.parametrize("state", ["conflict", "failed"])
def test_safe_outcome_no_retry_until_tomorrow(client, review_db, monkeypatch, state):
    from modules.system import retention_job

    def blocked(db):
        internal = "SELECT internal FROM private_table"
        if state == "conflict":
            return JSONResponse(status_code=409, content={"message": internal})
        raise RuntimeError(internal)

    client.put(URL, json={"auto_cleanup": True})
    monkeypatch.setattr(retention_job, "run_retention_cleanup", blocked)
    result = tick(review_db, 8, 4)
    assert result["state"] == state and result["finished_at"]
    assert result["deleted"] == {} and result["refused"] == []
    assert "private_table" not in json.dumps(result) and "Traceback" not in json.dumps(result)
    assert client.get(URL).json()["last_auto_run"] == result
    assert tick(review_db, 8, 15) is None
    assert audits(review_db) == [result]
    assert tick(review_db, 9, 4)["state"] == state


@pytest.mark.parametrize("status,state", [(409, "conflict"), (503, "failed")])
def test_response_rolls_back_cleanup_before_storing_outcome(client, review_db, monkeypatch, status, state):
    from modules.system import retention_job

    def unfinished(db):
        db.execute(text("DELETE FROM system_config WHERE key='data_retention'"))
        return JSONResponse(status_code=status, content={})

    client.put(URL, json={"auto_cleanup": True})
    monkeypatch.setattr(retention_job, "run_retention_cleanup", unfinished)
    result = tick(review_db, 8, 4)
    assert result["state"] == state
    assert client.get(URL).json()["auto_cleanup"] is True
    assert client.get(URL).json()["last_auto_run"] == result
    assert audits(review_db) == [result]


def test_late_finish_warns_without_overwriting_new_claim(client, review_db, monkeypatch, caplog):
    from modules.system import retention_job

    def late(db):
        db.execute(text("UPDATE system_config SET value=:new WHERE key='data_retention_last_run'"),
                   {"new": json.dumps({"date": "2026-03-09", "state": "running"})})
        db.commit()
        return {"status": "ok", "deleted": {}, "refused": {}}

    client.put(URL, json={"auto_cleanup": True})
    monkeypatch.setattr(retention_job, "run_retention_cleanup", late)
    result = tick(review_db, 8, 4)
    assert client.get(URL).json()["last_auto_run"]["date"] == "2026-03-09"
    assert audits(review_db) == [result]
    warning = "Nightly retention outcome did not match the current claim"
    assert ("odin.retention", logging.WARNING, warning) in caplog.record_tuples


@pytest.mark.parametrize("prior", [False, True])
def test_concurrent_workers_claim_once(client, review_db, monkeypatch, prior):
    from modules.system import retention_job
    client.put(URL, json={"auto_cleanup": True})
    if prior:
        tick(review_db, 8, 3)
    engine = review_db.get_bind()
    barrier = threading.Barrier(2)
    calls = []

    def synchronize(conn, cursor, statement, parameters, context, many):
        if "INSERT INTO system_config" in statement and "data_retention_last_run" in statement:
            barrier.wait(timeout=5)

    def cleanup(db):
        calls.append(db)
        return {"status": "ok", "deleted": {}, "refused": {}}

    monkeypatch.setattr(retention_job, "run_retention_cleanup", cleanup)
    event.listen(engine, "before_cursor_execute", synchronize)
    try:
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: tick(review_db, 9, 3), range(2)))
    finally:
        event.remove(engine, "before_cursor_execute", synchronize)
    assert results.count(None) == 1 and len(calls) == 1
    assert len(audits(review_db)) == 1 + int(prior)
    assert review_db.execute(text(
        "SELECT COUNT(*) FROM audit_logs WHERE action='retention_auto_cleanup_started'"
    )).scalar_one() == 1 + int(prior)


def test_crash_leaves_durable_claim_until_next_day(client, review_db, monkeypatch):
    from modules.system import retention_job

    def crash(db):
        raise SystemExit

    client.put(URL, json={"auto_cleanup": True})
    with monkeypatch.context() as patch:
        patch.setattr(retention_job, "run_retention_cleanup", crash)
        with pytest.raises(SystemExit):
            tick(review_db, 8, 3)
    assert client.get(URL).json()["last_auto_run"]["state"] == "running"
    assert tick(review_db, 8, 23) is None
    assert tick(review_db, 9, 3)["state"] == "partial"


def test_start_audit_survives_crash_after_cleanup_commit(client, review_db, monkeypatch):
    from modules.system import retention_job
    cleanup = retention_job.run_retention_cleanup

    def crash(db):
        cleanup(db)
        raise SystemExit

    client.put(URL, json={"auto_cleanup": True})
    with monkeypatch.context() as patch:
        patch.setattr(retention_job, "run_retention_cleanup", crash)
        with pytest.raises(SystemExit):
            tick(review_db, 7, 19, ZoneInfo("Asia/Tokyo"))
    assert audits(review_db) == []
    assert tick(review_db, 9, 3)["state"] == "partial"
    starts = review_db.execute(text(
        "SELECT details FROM audit_logs WHERE action='retention_auto_cleanup_started' ORDER BY id"
    )).scalars()
    assert [json.loads(value)["date"] for value in starts] == ["2026-03-08", "2026-03-09"]


def test_start_audit_failure_rolls_back_claim(client, review_db):
    from sqlalchemy.exc import IntegrityError

    client.put(URL, json={"auto_cleanup": True})
    review_db.execute(text("""CREATE TRIGGER reject_start BEFORE INSERT ON audit_logs
                            WHEN NEW.action='retention_auto_cleanup_started'
                            BEGIN SELECT RAISE(ABORT, 'start rejected'); END"""))
    review_db.commit()
    with pytest.raises(IntegrityError, match="start rejected"):
        tick(review_db, 8, 3)
    assert client.get(URL).json()["last_auto_run"] is None


def test_lifespan_loop_uses_worker_thread(monkeypatch, review_db):
    from modules.system import retention_job
    main_thread = threading.get_ident()
    calls = []

    def check(engine):
        calls.append((threading.get_ident(), engine))
        raise asyncio.CancelledError

    monkeypatch.setattr(retention_job, "check_daily", check)
    monkeypatch.setattr("core.db.current_engine", lambda: review_db.get_bind())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(asyncio.wait_for(retention_job.run(), timeout=5))
    assert calls[0][0] != main_thread and calls[0][1] is review_db.get_bind()
