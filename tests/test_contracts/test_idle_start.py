"""A booking on an already clear, idle printer uses normal deferred dispatch."""
import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from types import SimpleNamespace

import pytest
import requests
from fastapi import BackgroundTasks
from sqlalchemy import select, text

from core import auto_start_gap as gap, scheduler_settings
from modules.jobs import auto_plan, scheduler, services
from modules.printers import dispatch, dispatch_acquisition, idle_start, quiet_dispatch, routes_controls
from modules.printers.adapters.moonraker import MoonrakerPrinter
from modules.printers.monitors import live_state
from tests.support.octoprint_http import Reply, upload_body
from tests.test_contracts.dispatch_test_support import configure_dispatch, join_background_threads
from tests.test_contracts.test_education_dispatch_policy import actual_education_dispatch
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


def previous_print(db, pid, state="STANDBY"):
    db.execute(text("UPDATE printers SET wait_for_plate_clear=TRUE,last_seen=CURRENT_TIMESTAMP,"
                    "gcode_state=:state WHERE id=:id"), {"id": pid, "state": state})
    db.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at,ended_at) "
                    "VALUES(:id,'Previous','completed','2026-01-01','2026-01-02')"), {"id": pid})
    db.commit()


def prepare(db, pid, owner, user=actor):
    previous_print(db, pid)
    observe(db.get_bind(), owner, pid)
    return clear(db, pid, user)


def configure_bookings(db, tmp_path, monkeypatch, protocol="moonraker"):
    engine, _ = configure_dispatch(db, tmp_path, monkeypatch, protocol=protocol)
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    monkeypatch.setattr(idle_start, "_confirmations", {})
    db.execute(text("UPDATE jobs SET status='pending',target_type='specific',target_filter='59',"
                    "duration_hours=1,quantity=1,hold=(id=54) WHERE id IN (53,54)"))
    gap.set_idle_start(db, True)
    db.commit()
    return engine


@pytest.fixture
def renewal(monkeypatch):
    from core import monitor_observations

    # Run the real polling loop and monitor publisher without sleeping for 15 seconds.
    clock = SimpleNamespace(elapsed=0, tick=lambda: None, stopped=False, interval=monitor_observations.REFRESH_INTERVAL)

    def wait(seconds):
        assert 0 < seconds <= 1
        clock.elapsed += seconds
        clock.tick()
        return clock.stopped

    stop = SimpleNamespace(wait=wait, is_set=lambda: clock.stopped)
    monkeypatch.setattr(idle_start, "shutdown", SimpleNamespace(get=lambda: stop))
    base = time.monotonic()
    monkeypatch.setattr(idle_start, "time", SimpleNamespace(monotonic=lambda: base + clock.elapsed))
    monkeypatch.setattr(monitor_observations, "REFRESH_INTERVAL", 0)
    return clock


@pytest.fixture
def farm(review_db, tmp_path, monkeypatch, pro_license, renewal):
    db = review_db
    engine = configure_bookings(db, tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(MoonrakerPrinter, "upload_file", lambda *args: True)
    monkeypatch.setattr(MoonrakerPrinter, "start_print", lambda *args: calls.append(args[0].host) or True)
    owner = SimpleNamespace(host="127.0.0.1", port=80)
    confirmed = prepare(db, 59, owner)
    assert marker(db) is None and not calls
    renewal.tick = lambda: observe(engine, owner) if owner._idle_target else None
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
        # A silent stop leaves the last committed row. It cannot renew at replay.
        if name == "drop":
            assert marker(farm.db)["idle_start"]
        else:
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
@pytest.mark.parametrize("protocol", ["moonraker", "elegoo", "bambu"])
@pytest.mark.parametrize("change", ["drop", "outside_print", "still_idle"])
def test_command_requires_a_new_device_read_with_a_fresh_saved_watch(
        review_db, tmp_path, monkeypatch, pro_license, protocol, change, renewal):
    from contextlib import nullcontext
    import json
    from unittest.mock import Mock

    from core.license_monitor import connection_fingerprint
    from core.monitor_observations import ObservationPublisher, cache_key, watched_idle
    from modules.printers import dispatch_readiness, support_levels
    from modules.printers.dispatch_bambu_readiness import fresh_bambu_status_is_idle
    from modules.printers.adapters.elegoo import ElegooPrinter
    from modules.printers.models import Printer
    from modules.printers.telemetry import feature_flag
    from modules.printers.telemetry.bambu import ftp_upload, session

    db = review_db
    engine = configure_bookings(db, tmp_path, monkeypatch, protocol)
    if protocol == "elegoo":
        db.execute(text("UPDATE printers SET api_key='board' WHERE id=59"))
        support_levels.set_experimental_enabled(db, db.get(Printer, 59), True, 3)
    state = "STANDBY" if protocol == "moonraker" else "IDLE"
    previous_print(db, 59, state)
    identity = {"elegoo": "board", "bambu": "SYNTHETICPRINTER"}.get(protocol)
    target = connection_fingerprint(protocol, "127.0.0.1", 3030 if protocol == "elegoo" else 80, identity)
    source = ObservationPublisher()
    source.publish(engine.begin, 59, state, idle_target=target)
    confirmed = clear(db)
    assert scheduler.run_scheduler(db).scheduled_count == 1
    assert marker(db)["idle_start"]
    saved = db.scalar(select(gap.config.c.value).where(gap.config.c.key == cache_key(59)))
    db.rollback()

    events = []
    busy = change == "outside_print"

    def renew():
        events.append("renew")
        source.publish(engine.begin, 59, state, idle_target=target)

    renewal.tick = renew

    def upload(*args):
        events.append("upload")
        return True

    def command(*args, **kwargs):
        events.append("command")
        return True

    def reply():
        events.append("read")
        if change == "drop":
            raise ConnectionError()
        return json.dumps({
            "moonraker": {"result": {"status": {"webhooks": {"state": "ready"},
                          "print_stats": {"state": "printing" if busy else "standby"},
                          "virtual_sdcard": {"is_active": busy}}}},
            "elegoo": {"MainboardID": "board", "Topic": "sdcp/status/board",
                       "Status": {"CurrentStatus": [1 if busy else 0], "PrintInfo": {"Status": 1 if busy else 0}}},
        }[protocol])

    def readiness(creds, deadline):
        if not events:
            events.append("admission")
            return True
        return dispatch_readiness.fresh_http_status_is_idle(creds, deadline)

    def bambu_report(creds, deadline):
        # The capability gate requests one report before admission and one after upload.
        after_upload = "upload" in events
        events.append("read" if after_upload else "preflight")
        client = Mock()
        client.subscribe.return_value = (0, 7)
        client.publish.return_value.rc = 0

        def deliver():
            client.on_connect(client, None, None, 0)
            client.on_subscribe(client, None, 7, [0])
            if after_upload and change == "drop":
                client.on_disconnect(client, None, None, 128)
                return
            packet = {"command": "push_status", "gcode_state": "RUNNING" if after_upload and busy else "IDLE",
                      "print_error": 0, "nozzle_type": "hardened_steel"}
            client.on_message(client, None, SimpleNamespace(topic="device/SYNTHETICPRINTER/report", retain=False,
                                                            payload=json.dumps({"print": packet}).encode()))

        client.loop_start.side_effect = deliver
        client.disconnect.side_effect = lambda: client.on_disconnect(client, None, None, 0)
        monkeypatch.setattr("paho.mqtt.client.Client", lambda *a, **kw: client)
        packet = fresh_bambu_status_is_idle(creds, deadline, return_report=True)
        return packet if isinstance(packet, dict) else None

    monkeypatch.setattr("core.itar.enforce_host_destination", lambda *a, **kw: None)
    monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", readiness)
    monkeypatch.setattr(dispatch_acquisition, "bounded_bambu_report", bambu_report)
    monkeypatch.setattr("core.itar.enforce_request_destination", lambda url: None)
    monkeypatch.setattr("core.webhook_utils.pinned_device_destination", lambda url: nullcontext())
    monkeypatch.setattr("core.webhook_utils.device_connect_ip", lambda host, port: host)
    response = SimpleNamespace(status_code=200, iter_content=lambda **kw: [reply().encode()])
    client = SimpleNamespace(get=lambda *a, **kw: nullcontext(response))
    monkeypatch.setattr(dispatch_readiness.requests, "Session", lambda: nullcontext(client))
    socket = SimpleNamespace(send=lambda data: None, settimeout=lambda t: None, recv=reply, close=lambda: None)
    monkeypatch.setattr("websocket.create_connection", lambda *a, **kw: socket)
    monkeypatch.setattr(feature_flag, "is_v2_enabled", lambda: True)
    monkeypatch.setattr(ftp_upload, "upload_file", upload)
    monkeypatch.setattr(session, "run_command", lambda *a, before_command, **kw: before_command() and command())
    for printer in (MoonrakerPrinter, ElegooPrinter):
        monkeypatch.setattr(printer, "upload_file", upload)
        monkeypatch.setattr(printer, "start_print", command)
    monkeypatch.setattr(ElegooPrinter, "connect", lambda self: True)
    monkeypatch.setattr(ElegooPrinter, "disconnect", lambda self: None)
    try:
        quiet_dispatch.retry_quiet_dispatches()
    finally:
        join_background_threads()
    expected = ["admission"]
    if protocol == "bambu":
        expected.append("preflight")
    expected.extend(["upload", "renew", "read"])
    if change == "still_idle":
        expected.append("command")
    assert events == expected
    assert marker(db) is None
    latest = db.scalar(select(gap.config.c.value).where(gap.config.c.key == cache_key(59)))
    assert latest["watch"] == saved["watch"] and latest["at"] > saved["at"]
    assert watched_idle(db, 59, target, state, confirmed.timestamp(), time.time())
    if change != "still_idle":
        assert db.scalar(text("SELECT count(*) FROM printer_dispatch_claims")) == 0
        assert db.scalar(text("SELECT status FROM jobs WHERE id=53")) == "scheduled"


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
@pytest.mark.parametrize("protocol", ["prusalink", "octoprint"])
@pytest.mark.parametrize("case", ["ready", "busy_before", "outside_print", "lost_watch", "busy",
                                  "lost_start", "lost_upload", 502, 504, 500, 200, 202, 302, 400, "malformed"])
def test_split_idle_replay(review_db, tmp_path, monkeypatch, pro_license, protocol, case, renewal, caplog):
    from modules.printers import dispatch_readiness, support_levels
    from modules.printers.models import Printer

    caplog.set_level("INFO", logger="odin.dispatch")
    db = review_db
    engine = configure_bookings(db, tmp_path, monkeypatch, protocol)
    db.execute(text("UPDATE printers SET api_key='key' WHERE id=59"))
    if protocol == "octoprint":
        db.execute(text("UPDATE printers SET api_host='127.0.0.1:5000' WHERE id=59"))
        support_levels.set_experimental_enabled(db, db.get(Printer, 59), True, 3)
    previous_print(db, 59, "IDLE")
    owner = SimpleNamespace(host="127.0.0.1:5000" if protocol == "octoprint" else "127.0.0.1",
                            client=SimpleNamespace(port=80))

    def report(busy=False):
        if protocol == "octoprint":
            return {"state": {"flags": {"operational": True, "ready": not busy, "printing": busy}}}
        return {"printer": {"state": "PRINTING" if busy else "IDLE"}}

    def publish():
        status = SimpleNamespace(raw_data=report(), internal_state="IDLE")
        live_state.stage_idle(owner, status, protocol)
        live_state.observe_status(engine, 59, status, protocol, owner=owner)

    publish()
    clear(db)
    events = []
    printer_ids = []
    send = getattr(dispatch, "_dispatch_" + protocol)

    def capture(job_id, path, name, creds, **kwargs):
        assert callable(kwargs["before_start"].before_upload)
        printer_ids.append(creds.get("printer_id"))
        return send(job_id, path, name, creds, **kwargs)

    monkeypatch.setattr(dispatch, "_dispatch_" + protocol, capture)

    def renew():
        events.append("renew")
        publish()

    def read(*args):
        events.append("read")
        busy = ((case == "busy_before" and events.count("read") == 2)
                or (case == "outside_print" and "upload" in events))
        return dispatch_readiness.raw_status_is_idle(protocol, report(busy))

    def device(method, url, **kwargs):
        if method == "GET" and url.endswith("/api/v1/storage"):
            return Reply(200, {"storage_list": [{"path": "/usb", "available": True}]})
        if method == "PUT" or url.endswith("/api/files/local"):
            events.append("upload")
            if case == "lost_upload":
                raise requests.Timeout()
            if case == "lost_watch":
                live_state.stage_idle(owner, SimpleNamespace(raw_data=report(True)), protocol)
            if protocol == "octoprint":
                name = kwargs["data"].filename
                return Reply(201, upload_body(name))
            return Reply(201)
        assert method == "POST"
        events.append("start")
        if case == "lost_start":
            raise requests.Timeout()
        if isinstance(case, int):
            return Reply(case)
        if case == "malformed":
            return Reply("204")
        return Reply(409 if case == "busy" else 204)

    monkeypatch.setattr("core.itar.enforce_request_destination", lambda url: None)
    monkeypatch.setattr("core.webhook_utils.device_request", device)
    monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", read)
    renewal.tick = renew
    assert scheduler.run_scheduler(db).scheduled_count == 1
    assert marker(db)["idle_start"]
    try:
        quiet_dispatch.retry_quiet_dispatches()
        assert marker(db) is None
        assert printer_ids == [59]
        count = {"busy_before": 2, "lost_upload": 3, "lost_watch": 4, "outside_print": 5}.get(case, 6)
        assert events == ["read", "read", "upload", "renew", "read", "start"][:count]
        assert db.scalar(text("SELECT status FROM jobs WHERE id=53")) == ("printing" if case == "ready" else "scheduled")
        claim = db.scalar(text("SELECT state FROM printer_dispatch_claims WHERE job_id=53"))
        uncertain = isinstance(case, int) or case in ("lost_start", "malformed")
        assert claim == ("uncertain" if uncertain else "accepted" if case == "ready" else None)
        if uncertain:
            db.rollback()
            idle_start.defer_bookings(engine, [59])
            assert marker(db)["idle_start"]
            quiet_dispatch.retry_quiet_dispatches()
            assert events.count("upload") == events.count("start") == 1
            assert printer_ids == [59]
            assert db.scalar(text("SELECT state FROM printer_dispatch_claims WHERE job_id=53")) == "uncertain"
        if case in ("outside_print", "lost_watch"):
            assert caplog.text.count("uploaded file remains") == 1
    finally:
        join_background_threads()


@sqlite
@pytest.mark.parametrize("storage", [Reply(404), Reply(503), requests.Timeout(),
                                     Reply(200, {"storage_list": []}), Reply(200, []),
                                     Reply(200, {"storage_list": [], "interface_missing": True}),
                                     Reply(200, [{"path": "/usb", "available": True, "read_only": True}]),
                                     Reply(200, [{"path": "/../usb", "available": True}]),
                                     Reply(200, [{"path": "/usb", "available": "true"}])])
def test_prusalink_without_storage_never_uploads(
        review_db, tmp_path, monkeypatch, pro_license, storage, caplog, renewal):
    from core.license_monitor import connection_fingerprint
    from core.monitor_observations import ObservationPublisher
    from modules.printers.adapters import prusalink

    monkeypatch.setattr(prusalink, "_no_storage", {})
    monkeypatch.setattr(prusalink, "time", SimpleNamespace(monotonic=lambda: renewal.elapsed))
    caplog.set_level("INFO", logger="odin.dispatch")
    db = review_db
    engine = configure_bookings(db, tmp_path, monkeypatch, "prusalink")
    previous_print(db, 59, "IDLE")
    publisher = ObservationPublisher()
    target = connection_fingerprint("prusalink", "127.0.0.1", 80, None)
    renewal.tick = lambda: publisher.publish(engine.begin, 59, "IDLE", idle_target=target)
    renewal.tick()
    clear(db)
    requests_sent = []

    def device(method, url, **kwargs):
        requests_sent.append((method, url))
        if len(requests_sent) == 1:
            if isinstance(storage, requests.Timeout):
                raise storage
            return storage
        if method == "GET":
            return Reply(200, {"storage_list": [{"path": "/usb", "available": True}]})
        return Reply(201 if method == "PUT" else 204)

    monkeypatch.setattr("core.itar.enforce_request_destination", lambda url: None)
    monkeypatch.setattr("core.webhook_utils.device_request", device)
    assert scheduler.run_scheduler(db).scheduled_count == 1
    assert marker(db)["idle_start"] and not requests_sent
    quiet_dispatch.retry_quiet_dispatches()
    assert marker(db) is None and "starts_with_the_upload" in caplog.text
    quiet_dispatch.retry_quiet_dispatches()
    assert requests_sent == [("GET", "http://127.0.0.1:80/api/v1/storage")]
    assert db.scalar(text("SELECT count(*) FROM printer_dispatch_claims")) == 0
    assert db.scalar(text("SELECT status FROM jobs WHERE id=53")) == "scheduled"
    db.rollback()
    reads = []
    monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", lambda *a: reads.append(1) or True)
    if getattr(storage, "status_code", None) == 404:
        renewal.elapsed = 3599
        # Admission must recognize the connection that dispatch cached.
        assert idle_start._reason(db, 59, None, False, False) == "starts_with_the_upload"
        db.rollback()
        idle_start.defer_bookings(engine, [59])
        assert marker(db) is None
        # Even a marker saved before we learned about the missing interface must stop locally.
        with engine.begin() as conn:
            gap.mark_deferred(conn, 59, after_plate_clear=True, idle_start=True)
        quiet_dispatch.retry_quiet_dispatches()
        assert marker(db) is None and not reads and len(requests_sent) == 1
        renewal.elapsed = 3600

    # Only a fresh booking can trigger the next attempt. Storage is now available.
    idle_start.defer_bookings(engine, [59])
    assert marker(db)["idle_start"] and not reads and len(requests_sent) == 1
    try:
        quiet_dispatch.retry_quiet_dispatches()
        assert marker(db) is None
        assert [method for method, _ in requests_sent] == ["GET", "GET", "PUT", "POST"]
        assert requests_sent[1] == requests_sent[0]
        assert requests_sent[2][1] == requests_sent[3][1]
        assert "/api/v1/files/usb/" in requests_sent[2][1]
        assert db.scalar(text("SELECT status FROM jobs WHERE id=53")) == "printing"
    finally:
        join_background_threads()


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
def test_stagger_counts_from_the_command_not_from_the_upload(farm, monkeypatch, renewal):
    gap.set_gap_seconds(farm.db, 120)
    farm.db.commit()
    plan(farm)
    start = gap.now_utc()
    monkeypatch.setattr(gap, "now_utc", lambda: start + timedelta(seconds=renewal.elapsed))
    quiet_dispatch.retry_quiet_dispatches()
    assert len(farm.calls) == 1 and renewal.elapsed
    assert gap.retry_at(farm.db) >= start + timedelta(seconds=120 + renewal.elapsed)


@sqlite
def test_stagger_keeps_source_and_replays_at_deadline(farm, monkeypatch, renewal):
    db = farm.db
    other = SimpleNamespace(host="second.test", port=80)
    db.execute(text("INSERT INTO printers(id,name,is_active,api_type,api_host,org_id,slot_count) "
                    "VALUES(60,'Second',TRUE,'moonraker','second.test',1,1)"))
    db.execute(text("UPDATE jobs SET hold=FALSE,target_filter='60',printer_id=60 WHERE id=54"))
    gap.set_gap_seconds(db, 120)
    prepare(db, 60, other)
    renewal.tick = lambda: (observe(farm.engine, farm.owner), observe(farm.engine, other, 60))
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
    for _ in range(12 * 60 * 2):
        clock += timedelta(seconds=30)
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
    now = farm.confirmed + timedelta(seconds=31)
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
def test_separate_monitor_process_shares_only_committed_reports(review_db, tmp_path, monkeypatch, pro_license, renewal, caplog):
    import subprocess
    import sys
    from contextlib import contextmanager
    from pathlib import Path
    from core.license_monitor import connection_fingerprint
    from core.monitor_observations import cache_key, watched_idle

    engine = configure_bookings(review_db, tmp_path, monkeypatch)
    previous_print(review_db, 59)
    target = connection_fingerprint("moonraker", "127.0.0.1", 80, None)
    producer = """
import sys
import time
from sqlalchemy import create_engine
from core.monitor_observations import ObservationPublisher
engine = create_engine(sys.argv[1])
publisher = ObservationPublisher()
while True:
    publisher.publish(engine.begin, 59, 'STANDBY', idle_target=sys.argv[2])
    time.sleep(1)
"""

    @contextmanager
    def monitor(previous=None):
        with subprocess.Popen([sys.executable, "-c", producer, str(engine.url), target],
                              cwd=Path(__file__).resolve().parents[2] / "backend") as process:
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    assert process.poll() is None
                    with engine.connect() as conn:
                        row = conn.scalar(select(gap.config.c.value).where(gap.config.c.key == cache_key(59)))
                    if row and row != previous:
                        yield row, process
                        return
                    time.sleep(0.02)
                pytest.fail("Monitor did not commit its first report")
            finally:
                process.kill()
                process.wait(timeout=10)

    with monitor() as (first, process):
        confirmed = clear(review_db)
        with engine.connect() as conn:
            assert idle_start.refusal(conn, 59) is None
        assert scheduler.run_scheduler(review_db).scheduled_count == 1
        calls = []

        def kill_after_admission(*args):
            process.kill()
            process.wait(timeout=10)
            calls.append("killed")
            # Ten minutes pass, then wall time rolls back ten minutes.
            renewal.elapsed += 601
            wall = confirmed + timedelta(seconds=renewal.elapsed)
            monkeypatch.setattr(idle_start, "now_utc", lambda: wall - timedelta(minutes=10))
            return True

        renewal.tick = lambda: None
        caplog.set_level("INFO", logger="odin.dispatch")
        monkeypatch.setattr(MoonrakerPrinter, "upload_file", kill_after_admission)
        monkeypatch.setattr(MoonrakerPrinter, "start_print", lambda *args: calls.append("started") or True)
        try:
            quiet_dispatch.retry_quiet_dispatches()
        finally:
            join_background_threads()
        assert calls == ["killed"] and "monitoring_not_renewed" in caplog.text
        assert marker(review_db) is None
    # Advance the API clock to the exact expiry boundary after a hard kill.
    with engine.connect() as conn, monkeypatch.context() as patch:
        assert watched_idle(conn, 59, target, "STANDBY", confirmed.timestamp(), first["at"] + 30)
        patch.setattr(idle_start, "now_utc", lambda: confirmed + timedelta(seconds=30.001))
        assert idle_start.refusal(conn, 59)
    with monitor(first) as (second, _), engine.connect() as conn:
        assert second["watch"]["since"] > confirmed.timestamp()
        assert second["watch"]["id"] != first["watch"]["id"]
        assert idle_start.refusal(conn, 59)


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
    assert live_state.publisher(owner, 9)._watch is None
    assert watched_idle(review_db, 9, target, "IDLE", at, at)  # No revocation write.


@sqlite
@pytest.mark.parametrize("loss", ["disconnect", "retained", "pause", "error", "empty", "delayed", "unknown_receipt"])
def test_bambu_connection_and_report_fences(review_db, loss):
    from contextlib import closing
    from core.license_monitor import connection_fingerprint
    from core.monitor_observations import watched_idle

    runtime = SimpleNamespace(get_db=lambda: closing(review_db.get_bind().raw_connection()))
    monitor = SimpleNamespace(printer_id=9, ip="printer.test", serial="synthetic", _live_mqtt_generation=1,
                              _connection_generation=1)
    target = connection_fingerprint("bambu", monitor.ip, 80, monitor.serial)
    fresh = SimpleNamespace(mqtt_retained=False, mqtt_received_at=time.time())
    live_state.observe_mqtt(monitor, fresh, {"gcode_state": "IDLE", "print_error": 0}, runtime)
    at = idle_start.now_utc().timestamp()
    assert watched_idle(review_db, 9, target, "IDLE", at, at)
    if loss == "disconnect":
        live_state.invalidate_mqtt(monitor, runtime, clear_attention=False)
    elif loss == "retained":
        live_state.stage_mqtt(monitor, SimpleNamespace(mqtt_retained=True), {"gcode_state": "IDLE"})
    elif loss == "pause":
        live_state.stage_mqtt(monitor, fresh, {"gcode_state": "PAUSE"})
    elif loss == "empty":
        live_state.stage_mqtt(monitor, fresh, {})
    elif loss in ("delayed", "unknown_receipt"):
        status = (SimpleNamespace(mqtt_retained=False, mqtt_received_at=time.time(), report_age_seconds=31)
                  if loss == "delayed" else SimpleNamespace(mqtt_retained=False))
        live_state.stage_mqtt(monitor, status, {"gcode_state": "IDLE", "print_error": 0})
    else:
        live_state.stage_mqtt(monitor, fresh, {"print_error": 1})
    assert live_state.publisher(monitor, 9)._watch is None
    assert bool(watched_idle(review_db, 9, target, "IDLE", at, at)) == (loss != "disconnect")


@sqlite
@pytest.mark.parametrize("mode", ["during_upload", "instant", "dead", "dead_after_renewal", "shutdown", "replacement", "reverted"])
def test_renewal_after_admission(farm, renewal, monkeypatch, caplog, mode):
    from core.monitor_observations import cache_key

    caplog.set_level("INFO", logger="odin.dispatch")
    plan(farm)
    events = []
    original = farm.db.scalar(select(gap.config.c.value).where(gap.config.c.key == cache_key(59)))
    farm.db.rollback()
    if mode == "instant":
        from core import monitor_observations
        monkeypatch.setattr(monitor_observations, "REFRESH_INTERVAL", renewal.interval)
        monkeypatch.setattr(monitor_observations, "time", SimpleNamespace(time=lambda: original["at"] + renewal.elapsed))
        monkeypatch.setattr(idle_start, "now_utc", lambda: farm.confirmed + timedelta(seconds=renewal.elapsed))

    def upload(*args):
        events.append("upload")
        if mode in ("during_upload", "dead_after_renewal"):
            observe(farm.engine, farm.owner)
        elif mode == "replacement":
            observe(farm.engine, SimpleNamespace(host="127.0.0.1", port=80))
        return True

    def tick():
        events.append("wait")
        assert farm.engine.pool.checkedout() == 0
        if mode == "shutdown":
            renewal.stopped = True
        elif mode not in ("dead", "dead_after_renewal"):
            observe(farm.engine, farm.owner)

    def read(*args):
        events.append("read")
        if mode == "reverted" and "upload" in events:
            with farm.engine.begin() as conn:
                conn.execute(gap.config.update().where(gap.config.c.key == cache_key(59)).values(value=original))
        return True

    renewal.tick = tick
    monkeypatch.setattr(MoonrakerPrinter, "upload_file", upload)
    monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", read)
    quiet_dispatch.retry_quiet_dispatches()
    assert marker(farm.db) is None
    assert events[:2] == ["read", "upload"]
    if mode in ("during_upload", "instant"):
        assert events[2:] == ["wait"] * (renewal.interval if mode == "instant" else 1) + ["read"]
        assert len(farm.calls) == 1
    else:
        assert not farm.calls and "monitoring_not_renewed" in caplog.text
        assert farm.db.scalar(text("SELECT status FROM jobs WHERE id=53")) == "scheduled"
        assert farm.db.scalar(text("SELECT count(*) FROM printer_dispatch_claims")) == 0
        if mode == "dead":
            assert renewal.elapsed == 25 and events.count("read") == 1
        if mode == "shutdown":
            assert renewal.elapsed == 1


@sqlite
@pytest.mark.parametrize("failure", ["admission", "live_read", "renewal", "adapter", "quiet_hours"])
def test_idle_refusal_ends_education_attempt(farm, monkeypatch, renewal, failure):
    plan(farm)
    candidates = [{"id": 53, "item_name": "Head", "education_submission_id": 52},
                  {"id": 54, "item_name": "Generic"}]
    monkeypatch.setattr(dispatch, "_scheduled_candidates", lambda pid: candidates)
    attempted = []
    original = dispatch.dispatch_job

    def send(pid, jid):
        attempted.append(jid)
        return original(pid, jid) if jid == 53 else (True, "unexpected fallback")

    def read(*args):
        if failure == "admission":
            change(farm, "disabled", monkeypatch)
        if failure == "quiet_hours":
            monkeypatch.setattr(scheduler_settings, "is_in_quiet_hours", lambda *a: True)
        return failure != "live_read" or renewal.elapsed == 0

    if failure == "renewal":
        renewal.tick = lambda: None
    if failure == "adapter":  # Bambu's fresh read lives in the gate this one wraps.
        gate = idle_start.start_gate

        def refused():
            return True
        refused.prepare = lambda: False
        monkeypatch.setattr(idle_start, "start_gate", lambda e, pid, previous, *rest: gate(e, pid, refused, *rest))
    monkeypatch.setattr(dispatch, "dispatch_job", send)
    monkeypatch.setattr(dispatch_acquisition, "bounded_status_is_idle", read)
    quiet_dispatch.retry_quiet_dispatches()
    assert attempted == [53] and not farm.calls
    assert bool(marker(farm.db)) == (failure == "quiet_hours")


@sqlite
def test_expired_education_attempt_releases_both_claims(actual_education_dispatch, renewal, monkeypatch):
    from core.license_monitor import connection_fingerprint
    from core.monitor_observations import ObservationPublisher
    from modules.printers.adapters.bambu import BambuPrinter

    db, uploaded = actual_education_dispatch
    monkeypatch.setenv("AUTO_DISPATCH", "false")
    scheduler_settings.disable_blackout(db)
    gap.set_idle_start(db, True)
    previous_print(db, 9, "IDLE")
    info = dispatch._get_printer_info(9)
    target = connection_fingerprint("bambu", info["ip"], info["port"], info["serial"])
    ObservationPublisher().publish(db.get_bind().begin, 9, "IDLE", idle_target=target)
    clear(db, 9)
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    monkeypatch.setattr(BambuPrinter, "upload_file", lambda *a: True)
    monkeypatch.setattr(BambuPrinter, "connect", lambda *a: pytest.fail("unexpected start"))
    idle_start.defer_bookings(db.get_bind(), [9])
    assert marker(db, 9)["idle_start"]
    quiet_dispatch.retry_quiet_dispatches()
    assert renewal.elapsed == 25 and marker(db, 9) is None
    assert db.scalar(text("SELECT count(*) FROM printer_dispatch_claims")) == 0
    assert db.scalar(text("SELECT count(*) FROM education_monitor_claims")) == 0
    assert db.execute(text("SELECT s.status, j.status FROM education_submissions s JOIN jobs j ON j.id=s.job_id "
                           "WHERE j.id=:id"), {"id": uploaded["job_id"]}).one() == ("scheduled", "scheduled")


def test_cancel_replay_signals_the_waiting_thread(monkeypatch):
    entered, stopped = Event(), Event()

    def worker():
        stop = idle_start.shutdown.get()
        entered.set()
        if stop.wait(3):
            stopped.set()

    async def cancel():
        task = asyncio.create_task(quiet_dispatch.run())
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(stopped.wait, 1)

    monkeypatch.setattr(quiet_dispatch, "retry_quiet_dispatches", worker)
    asyncio.run(cancel())
