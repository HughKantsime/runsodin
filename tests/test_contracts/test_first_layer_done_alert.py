"""First-layer transitions, durable attempt claims, and explicit delivery choices."""
import asyncio
import multiprocessing
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest
from sqlalchemy import create_engine, event, text

from core import db_compat, ws_hub
from core.base import AlertSeverity, AlertType
from modules.notifications import alert_dispatch, alert_dispatcher, alert_outbox, alert_policy, channels, first_layer
from modules.notifications.event_selection import selects_event
from tests.test_contracts.test_cert_E_notif_channels import notif_env, review_db, signed_license
from tests.test_contracts.test_cert_E_notif_wire import wire_app
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine as disposable_postgres
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_queue_maintenance_external_alerts import _queue_workers, _set_prefs


KIND = "first_layer_done"


def capture_delivery(sent):
    def dispatch(kind, severity, _title, *, printer_id, dispatch_engine, pending_claim):
        with dispatch_engine.begin() as conn:
            payload = pending_claim(conn)
        if payload is not None:
            title, message, job_id = payload
            sent(kind, severity, title, message, printer_id=printer_id, job_id=job_id)
            return True
        return False
    return dispatch


@pytest.fixture
def detector(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'layers.db'}")
    with engine.begin() as db:
        db.exec_driver_sql("CREATE TABLE printers (id INTEGER PRIMARY KEY, name TEXT, nickname TEXT)")
        db.exec_driver_sql("CREATE TABLE print_jobs (id INTEGER PRIMARY KEY, printer_id INTEGER, status TEXT, "
                           "scheduled_job_id INTEGER, job_name TEXT, filename TEXT, "
                           "started_at TEXT DEFAULT CURRENT_TIMESTAMP, ended_at TEXT, economic_birth_nonce TEXT)")
        db.exec_driver_sql("CREATE TABLE jobs (id INTEGER PRIMARY KEY, item_name TEXT)")
        db.exec_driver_sql("INSERT INTO jobs VALUES(81, 'Gear')")
        db.exec_driver_sql("CREATE TABLE system_config (key TEXT PRIMARY KEY, value JSON, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
        db.exec_driver_sql("CREATE TABLE alert_preferences (id INTEGER PRIMARY KEY, user_id INTEGER, "
                           "alert_type TEXT, in_app BOOLEAN, browser_push BOOLEAN, email BOOLEAN, threshold_value REAL)")
        db.exec_driver_sql("INSERT INTO alert_preferences VALUES(1,1,'first_layer_done',1,0,0,NULL)")
        db.exec_driver_sql("CREATE TABLE webhooks (id INTEGER PRIMARY KEY, alert_types TEXT, is_enabled BOOLEAN)")
        db.exec_driver_sql("INSERT INTO printers VALUES(1,'North',NULL)")
        db.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,status,scheduled_job_id,job_name,filename) "
                           "VALUES(5,1,'running',81,'odin-dispatch-fixture.gcode',NULL)")
    sent = Mock()
    monkeypatch.setattr(first_layer, "live_engine", engine)
    monkeypatch.setattr(first_layer, "_armed", {})
    monkeypatch.setattr(first_layer, "dispatch_alert", capture_delivery(sent))
    monkeypatch.setattr(first_layer, "_interest", (0, False))
    yield engine, sent
    engine.dispose()


@pytest.mark.parametrize("layers,fires", [
    ([0, 1, 2, 2, 5], True), ([1, 3], True), ([0, 2], True), ([5, 6], False),
    ([1, None, 2], True), ([0, 0], False), ([None, None], False),
    ([1, -1, True, "2", 0.5, 2.0], True), ([False, 2], False),
])
def test_layer_sequence(detector, layers, fires):
    _, sent = detector
    for layer in layers:
        first_layer.observe(1, layer)
    drain_detector()
    if fires:
        sent.assert_called_once_with(KIND, "info", "First layer done: North",
                                     "Gear has started its second layer.", printer_id=1, job_id=81)
    else:
        sent.assert_not_called()


def test_first_layer_dispatch_uses_enum_members(detector):
    _, sent = detector
    first_layer.observe(1, 1)
    first_layer.observe(1, 2)
    drain_detector()
    alert_type, severity = sent.call_args.args[:2]
    assert alert_type is AlertType.FIRST_LAYER_DONE
    assert severity is AlertSeverity.INFO


def test_restart_reset_and_newest_running_attempt(detector):
    engine, sent = detector
    for layer in (1, 2, 0, 2):
        first_layer.observe(1, layer)
    drain_detector()
    first_layer._armed.clear()
    for layer in (1, 2):
        first_layer.observe(1, layer)
    drain_detector()
    assert sent.call_count == 1
    with engine.begin() as db:
        db.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,status,scheduled_job_id,job_name,filename) "
                           "VALUES(6,1,'running',NULL,'Wheel',NULL)")
    for layer in (1, 3):
        first_layer.observe(1, layer)
    drain_detector()
    assert sent.call_count == 2
    assert sent.call_args.args[3] == "Wheel has started its second layer."
    assert sent.call_args.kwargs["job_id"] is None
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT key, value FROM system_config").all() == [("printer.first_layer_fired.1", 6)]


def test_no_running_attempt(detector):
    engine, sent = detector
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE print_jobs SET status='completed'")
    first_layer.observe(1, 1)
    first_layer.observe(1, 2)
    drain_detector()
    sent.assert_not_called()


def test_running_attempt_with_null_start_delivers_once(detector):
    engine, sent = detector
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE print_jobs SET started_at=NULL WHERE id=5")
    for _ in range(2):
        first_layer.observe(1, 1)
        first_layer.observe(1, 2)
        drain_detector()
    sent.assert_called_once_with(KIND, "info", "First layer done: North",
                                 "Gear has started its second layer.", printer_id=1, job_id=81)


def test_detector_sql_and_delivery_share_one_background_thread(detector):
    engine, sent = detector
    db_threads, delivery_threads = [], []
    event.listen(engine, "before_cursor_execute", lambda *args: db_threads.append(threading.get_ident()))
    sent.side_effect = lambda *args, **kwargs: delivery_threads.append(threading.get_ident())
    for pid in (1, 2):
        first_layer.observe(pid, 1)
        first_layer.observe(pid, 3)
    drain_detector()
    assert len(set(db_threads)) == 1
    assert delivery_threads == [db_threads[0]]
    assert db_threads[0] != threading.get_ident()


def test_no_interest_skips_attempt_reads_and_refreshes_after_sixty_seconds(detector, monkeypatch):
    engine, sent = detector
    clock = Mock(return_value=100)
    monkeypatch.setattr(first_layer, "monotonic", clock)
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE alert_preferences SET in_app=0")
        db.exec_driver_sql("""INSERT INTO webhooks VALUES(1,'["all"]',1),(2,'["FIRST_LAYER_DONE"]',0)""")
    statements = []
    event.listen(engine, "before_cursor_execute", lambda c, cur, stmt, *args: statements.append(stmt))
    first_layer.observe(1, 1)
    first_layer.observe(1, 2)
    drain_detector()
    assert all("print_jobs" not in stmt and "system_config" not in stmt for stmt in statements)
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE webhooks SET is_enabled=1 WHERE id=2")
    statements.clear()
    clock.return_value = 159
    first_layer.observe(1, 3)
    drain_detector()
    assert not statements
    clock.return_value = 160
    first_layer.observe(1, 4)
    drain_detector()
    sent.assert_called_once()


@pytest.mark.parametrize("failure", ["late running row", "write failure"])
def test_unclaimed_crossing_retries_after_ten_seconds(detector, monkeypatch, failure):
    engine, sent = detector
    clock = Mock(return_value=100)
    monkeypatch.setattr(first_layer, "monotonic", clock)
    with engine.begin() as db:
        if failure == "late running row":
            db.exec_driver_sql("UPDATE print_jobs SET status='pending'")
        else:
            db.exec_driver_sql("CREATE TRIGGER fail_claim BEFORE INSERT ON system_config "
                               "BEGIN SELECT RAISE(ABORT,'write failure'); END")
    first_layer.observe(1, 1)
    first_layer.observe(1, 2)
    drain_detector()
    sent.assert_not_called()
    with engine.begin() as db:
        if failure == "late running row":
            db.exec_driver_sql("UPDATE print_jobs SET status='running'")
        else:
            db.exec_driver_sql("DROP TRIGGER fail_claim")
    clock.return_value = 109
    first_layer.observe(1, 1)  # A repeated low sample cannot bypass a failed claim's backoff.
    first_layer.observe(1, 3)
    drain_detector()
    sent.assert_not_called()
    clock.return_value = 110
    first_layer.observe(1, 4)
    drain_detector()
    sent.assert_called_once()


def test_reset_while_worker_reads_does_not_claim_replacement_print(detector, monkeypatch):
    engine, sent = detector
    reading, resume = threading.Event(), threading.Event()
    has_interest = first_layer._has_interest

    def wait_for_reset():
        reading.set()
        assert resume.wait(10)
        return has_interest()

    monkeypatch.setattr(first_layer, "_has_interest", wait_for_reset)
    first_layer.observe(1, 1)
    first_layer.observe(1, 2)
    try:
        assert reading.wait(10)
        with engine.begin() as db:
            db.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,status,scheduled_job_id,job_name,filename) "
                           "VALUES(6,1,'running',NULL,'Wheel',NULL)")
        first_layer.observe(1, 0)
    finally:
        resume.set()
    drain_detector()
    sent.assert_not_called()
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT count(*) FROM system_config").scalar_one() == 0
    first_layer.observe(1, 2)
    drain_detector()
    sent.assert_called_once_with(KIND, "info", "First layer done: North",
                                 "Wheel has started its second layer.", printer_id=1, job_id=None)


def test_crossing_during_delivery_runs_for_next_attempt(detector):
    engine, sent = detector
    delivering, resume, second = (threading.Event() for _ in range(3))

    def deliver(*args, **kwargs):
        if kwargs["job_id"] == 81:
            delivering.set()
            assert resume.wait(10)
        else:
            second.set()

    sent.side_effect = deliver
    first_layer.observe(1, 0)
    first_layer.observe(1, 2)
    try:
        assert delivering.wait(10)
        with engine.begin() as db:
            db.exec_driver_sql("INSERT INTO print_jobs(id,printer_id,status,scheduled_job_id,job_name,filename) "
                           "VALUES(6,1,'running',NULL,'Wheel',NULL)")
        first_layer.observe(1, 1)
        first_layer.observe(1, 2)
    finally:
        resume.set()
    assert second.wait(10)
    drain_detector()
    assert sent.call_count == 2


def drain_detector():
    # A crossing can enqueue its successor while the barrier is already queued.
    while True:
        first_layer._worker.submit(lambda: None).result(timeout=10)
        with first_layer._lock:
            if not first_layer._pending:
                return


def race_monitor(url, barrier, result):
    engine = create_engine(url)
    sent = Mock()
    with patch.object(first_layer, "live_engine", engine), \
            patch.object(first_layer, "dispatch_alert", capture_delivery(sent)):
        first_layer.observe(1, 1)
        barrier.wait(timeout=20)
        first_layer.observe(1, 2)
        drain_detector()
        result.put(sent.call_count)
    engine.dispose()


def test_two_monitor_processes_deliver_once(detector):
    ctx = multiprocessing.get_context("spawn")
    barrier, result = ctx.Barrier(2), ctx.Queue()
    workers = [ctx.Process(target=race_monitor, args=(str(detector[0].url), barrier, result)) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert worker.exitcode == 0
    assert sorted(result.get(timeout=1) for _ in workers) == [0, 1]


def test_telemetry_crossing_delivers_to_subscribed_user(notif_env, monkeypatch):
    engine = notif_env.get_bind()
    monkeypatch.setattr(ws_hub, "engine", engine)
    monkeypatch.setattr(first_layer, "live_engine", engine)
    monkeypatch.setattr(first_layer, "_armed", {})
    monkeypatch.setattr(first_layer, "_interest", (0, False))
    _set_prefs(notif_env, 3, KIND, in_app=True)
    notif_env.execute(text("INSERT INTO print_jobs(printer_id, started_at, status, job_name) "
                          "VALUES(9, CURRENT_TIMESTAMP, 'running', 'Bracket')"))
    notif_env.commit()
    for layer in (0, 1, 2, 3):
        ws_hub.push_event("printer_telemetry", {"printer_id": 9, "current_layer": layer})
    drain_detector()
    assert notif_env.execute(text("SELECT user_id, severity, title, message FROM alerts")).all() == [
        (3, "info", "First layer done: P1S-09", "Bracket has started its second layer.")
    ]


@pytest.fixture(scope="module")
def pg_engine(request):
    try:
        return request.getfixturevalue("disposable_postgres")
    except pytest.skip.Exception as exc:
        pytest.fail(f"First-layer restart tests require PostgreSQL: {exc}")


both_databases = pytest.mark.parametrize(
    "native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)


@pytest.fixture
def restart_db(native_engine, monkeypatch):
    from core import db as core_db
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    monkeypatch.setattr(core_db, "engine", native_engine)
    with review_session(native_engine) as db:
        yield db


def age_first_layer_claim(db):
    db.execute(text("UPDATE system_config SET updated_at=:old WHERE key='printer.first_layer_fired.9'"),
               {"old": datetime.now(timezone.utc) - timedelta(minutes=1)})
    db.commit()


def age_job_alert(db, outbox_id):
    db.execute(text("UPDATE alert_outbox SET created_at=:old WHERE id=:id"),
               {"old": datetime.now(timezone.utc) - timedelta(minutes=1), "id": outbox_id})


def stop_after_first_layer_claim(db, monkeypatch, job_id=None):
    engine = db.get_bind()
    db.execute(text("INSERT INTO print_jobs(id,printer_id,started_at,status,job_name,scheduled_job_id) "
                    "VALUES(71,9,'2026-01-01 09:00:00','running','Bracket',:job)"), {"job": job_id})
    db.commit()
    crossing = first_layer._Crossing(above_first=True)
    monkeypatch.setattr(first_layer, "_armed", {9: crossing})
    begin = engine.begin

    @contextmanager
    def stop_after_commit():
        with begin() as conn:
            yield conn
        raise InterruptedError("Stopped after the durable claim")

    with monkeypatch.context() as crash:
        crash.setattr(engine, "begin", stop_after_commit)
        with pytest.raises(InterruptedError):
            first_layer._claim_and_dispatch(9, crossing)
    first_layer._armed.clear()
    engine.dispose()
    assert db.scalar(text("SELECT count(*) FROM system_config WHERE key='printer.first_layer_fired.9'")) == 1
    assert db.scalar(text("SELECT count(*) FROM alerts")) == 0
    age_first_layer_claim(db)


def run_startup_replay(monkeypatch):
    async def stop_at_interval(_):
        raise asyncio.CancelledError

    with monkeypatch.context() as startup:
        startup.setattr(asyncio, "sleep", stop_at_interval)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(alert_outbox.run_sweeper())


@both_databases
@pytest.mark.parametrize("job_id", [13, None], ids=["scheduled", "external"])
def test_startup_replays_committed_first_layer_once(restart_db, monkeypatch, job_id):
    db = restart_db
    engine = db.get_bind()
    _set_prefs(db, 3, KIND, in_app=True)
    stop_after_first_layer_claim(db, monkeypatch, job_id)
    run_startup_replay(monkeypatch)
    assert alert_outbox.sweep(engine, older_than_seconds=0) == 0
    name = "Class Gear" if job_id else "Bracket"
    assert db.execute(text("SELECT user_id, printer_id, job_id, title, message FROM alerts")).all() == [
        (3, 9, job_id, "First layer done: P1S-09", f"{name} has started its second layer.")
    ]


@both_databases
@pytest.mark.parametrize("state", ["ended", "deleted", "reused"])
def test_stale_first_layer_claim_is_removed(restart_db, monkeypatch, state):
    db = restart_db
    _set_prefs(db, 3, KIND, in_app=True)
    stop_after_first_layer_claim(db, monkeypatch)
    if state == "ended":
        db.execute(text("UPDATE print_jobs SET status='completed', ended_at=CURRENT_TIMESTAMP WHERE id=71"))
    else:
        db.execute(text("DELETE FROM print_jobs WHERE id=71"))
        if state == "reused":
            db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) "
                            "VALUES(71,9,'running','2026-01-02 09:00:00')"))
    db.commit()
    run_startup_replay(monkeypatch)
    assert db.scalar(text("SELECT count(*) FROM alerts")) == 0
    assert db.scalar(text("SELECT count(*) FROM system_config WHERE key='printer.first_layer_fired.9'")) == 0


@both_databases
@pytest.mark.parametrize("changed", ["started", "birth"])
def test_new_crossing_replaces_reused_pending_id(restart_db, monkeypatch, changed):
    db = restart_db
    _set_prefs(db, 3, KIND)
    stop_after_first_layer_claim(db, monkeypatch)
    crossing = first_layer._Crossing(above_first=True)
    monkeypatch.setitem(first_layer._armed, 9, crossing)
    with patch.object(first_layer, "dispatch_pending") as dispatch:
        assert first_layer._claim_and_dispatch(9, crossing)
        dispatch.assert_not_called()

    started = "2026-01-02 09:00:00" if changed == "started" else "2026-01-01 09:00:00"
    birth = "a" * 32 if changed == "birth" else None
    db.execute(text("DELETE FROM print_jobs WHERE id=71"))
    db.execute(text("INSERT INTO print_jobs(id,printer_id,status,job_name,started_at,economic_birth_nonce) "
                    "VALUES(71,9,'running','Wheel',:started,:birth)"), {"started": started, "birth": birth})
    if birth:
        db.execute(text("INSERT INTO cost_source_lifetimes(birth_nonce,resource_kind,resource_id,state) "
                        "VALUES(:birth,'attempt',71,'unresolved')"), {"birth": birth})
    db.commit()
    assert first_layer._claim_and_dispatch(9, crossing)
    assert db.scalars(text("SELECT message FROM alerts")).all() == ["Wheel has started its second layer."]
    db.rollback()
    assert alert_outbox.sweep(db.get_bind(), older_than_seconds=0) == 0


@both_databases
def test_periodic_replay_retries_failed_digest_staging(restart_db, monkeypatch):
    from modules.notifications import deferred_deliveries, quiet_hours
    db = restart_db
    engine = db.get_bind()
    _set_prefs(db, 3, KIND, in_app=False, email=True)
    stop_after_first_layer_claim(db, monkeypatch)
    monkeypatch.setattr(quiet_hours, "should_suppress_notification", lambda **kwargs: True)
    monkeypatch.setattr(quiet_hours, "governing_scope", lambda *args: "system")
    with monkeypatch.context() as failure:
        failure.setattr(deferred_deliveries, "record_suppressed", Mock(side_effect=RuntimeError("write failed")))
        assert alert_outbox.sweep(engine) == 0
    assert alert_outbox.sweep(engine) == 1
    assert alert_outbox.sweep(engine, older_than_seconds=0) == 0
    assert db.scalar(text("SELECT count(*) FROM alerts")) == 0
    assert db.execute(text("SELECT user_id, channel, state FROM quiet_hours_deferred_deliveries")).all() == [
        (3, "email", "pending")
    ]


@both_databases
def test_newer_crossing_and_competing_replays_keep_both_alerts(restart_db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    db = restart_db
    engine = db.get_bind()
    _set_prefs(db, 3, KIND)
    stop_after_first_layer_claim(db, monkeypatch)
    # A second monitor has claimed a newer running attempt while the first
    # process is down. Both claims must survive until their hand-offs.
    db.execute(text("INSERT INTO print_jobs(id,printer_id,started_at,status,job_name) "
                    "VALUES(72,9,CURRENT_TIMESTAMP,'running','Wheel')"))
    db.commit()
    crossing = first_layer._Crossing(above_first=True)
    monkeypatch.setitem(first_layer._armed, 9, crossing)
    with patch.object(first_layer, "dispatch_pending", return_value=False):
        assert first_layer._claim_and_dispatch(9, crossing)
    age_first_layer_claim(db)
    barrier = threading.Barrier(2)

    def replay():
        barrier.wait(timeout=10)
        return alert_outbox.sweep(engine, older_than_seconds=0)

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = [workers.submit(replay) for _ in range(2)]
        assert sum(result.result(timeout=15) for result in results) == 2
    assert alert_outbox.sweep(engine, older_than_seconds=0) == 0
    assert sorted(db.scalars(text("SELECT message FROM alerts"))) == [
        "Bracket has started its second layer.", "Wheel has started its second layer.",
    ]


@both_databases
def test_first_layer_and_job_outbox_replay_together(restart_db, monkeypatch):
    db = restart_db
    engine = db.get_bind()
    for user_id, event_kind in [(1, "job_approved"), (2, "queue_added"), (3, "job_submitted"), (3, KIND)]:
        _set_prefs(db, user_id, event_kind)
    stop_after_first_layer_claim(db, monkeypatch, 13)
    db.execute(text("UPDATE groups SET owner_id=3 WHERE id=1"))
    for kind, actor in [("job_submitted", 1), ("queue_added", 2), ("job_approved", 3)]:
        outbox_id = alert_outbox.enqueue(db, 13, kind, actor)
        age_job_alert(db, outbox_id)
    db.commit()
    # Exercise a sweep host whose clock lags the database.
    lagging_host = datetime.now(timezone.utc) - timedelta(seconds=10)
    monkeypatch.setattr(alert_outbox, "datetime", Mock(now=Mock(return_value=lagging_host)))
    assert alert_outbox.sweep(engine, older_than_seconds=0, limit=2) == 2
    assert alert_outbox.sweep(engine, older_than_seconds=0) == 2
    assert alert_outbox.sweep(engine, older_than_seconds=0) == 0
    rows = db.execute(text("SELECT user_id, CAST(alert_type AS TEXT) FROM alerts")).all()
    assert sorted(rows) == [(1, "job_approved"), (2, "queue_added"), (3, KIND), (3, "job_submitted")]


def test_detector_failure_preserves_event_and_snapshot(review_db, monkeypatch):
    monkeypatch.setattr(ws_hub, "engine", review_db.get_bind())
    observe = Mock(side_effect=RuntimeError("detector failed"))
    monkeypatch.setattr(first_layer, "observe", observe)
    ws_hub.push_event("printer_telemetry", {"printer_id": 9, "current_layer": 2})
    observe.assert_called_once_with(9, 2)
    assert ws_hub.read_events_since(0)[0][-1]["data"]["current_layer"] == 2
    assert review_db.scalar(text("SELECT json_extract(value,'$.current_layer') FROM system_config "
                                 "WHERE key='printer.live_values.9'")) == 2


def test_support_census_and_visible_endpoint(wire_app, notif_env):
    from modules.printers.layer_support import LAYER_SUPPORT
    from modules.printers.support_levels import SUPPORT_TABLE
    assert LAYER_SUPPORT.keys() == SUPPORT_TABLE.keys()
    for pid, name, protocol, org, shared in [(20, "West", "prusalink", 2, True), (21, "Private", "elegoo", 2, False),
                                             (22, "East", "moonraker", None, False)]:
        notif_env.execute(text("INSERT INTO printers(id,name,api_type,org_id,shared) VALUES(:p,:n,:t,:o,:s)"),
                          dict(p=pid, n=name, t=protocol, o=org, s=shared))
    notif_env.execute(text("INSERT INTO printers(id,name,model,api_type,org_id) "
                          "VALUES(23,'Stock S1','Kobra S1','anycubic_lan',1)"))
    notif_env.execute(text("INSERT INTO printers(id,name,api_host,api_key,org_id) "
                          "VALUES(24,'Legacy MQTT','example.invalid','fixture',1)"))
    # Raw inserts bypass the ORM defaults required by the printer list response.
    notif_env.execute(text("UPDATE printers SET slot_count=COALESCE(slot_count, 1), is_active=COALESCE(is_active, TRUE)"))
    notif_env.execute(text("UPDATE printers SET nickname='West bench' WHERE id=20"))
    notif_env.commit()
    client, actor = wire_app
    from modules.printers.routes_crud import router as printer_routes
    client.app.include_router(printer_routes)
    actor.update(role="viewer", group_id=1)
    endpoint = "/alert-preferences/first-layer-support"
    rows = client.get(endpoint).json()
    assert {r["id"] for r in rows} == {9, 10, 20, 22, 23, 24}
    assert {r["id"] for r in rows} == {r["id"] for r in client.get("/printers").json()}
    assert {"id": 9, "name": "P1S-09", "support": "yes"} in rows
    assert {"id": 20, "name": "West bench", "support": "no"} in rows
    assert {"id": 22, "name": "East", "support": "slicer"} in rows
    assert {"id": 23, "name": "Stock S1", "support": "slicer"} in rows
    assert {"id": 24, "name": "Legacy MQTT", "support": "yes"} in rows
    actor["group_id"] = None
    assert {r["id"] for r in client.get(endpoint).json()} == {20, 22}
    assert {r["id"] for r in client.get("/printers").json()} == {20, 22}
    actor["role"] = "admin"
    assert {r["id"] for r in client.get(endpoint).json()} == {r["id"] for r in client.get("/printers").json()}


def test_wildcard_mqtt_republish_skips_opt_in_event(monkeypatch):
    from modules.notifications import mqtt_republish
    send = Mock()
    monkeypatch.setattr(mqtt_republish, "republish_alert", send)
    monkeypatch.setattr(mqtt_republish, "_get_config", lambda: {"enabled": True})
    mqtt_republish._on_alert_dispatched(Mock(data={"alert_type": KIND}))
    send.assert_not_called()


def test_five_minute_repeat_policy():
    assert not alert_policy.uses_daily_destination_claim(KIND, printer_id=9, job_id=13)
    assert alert_policy.uses_external_send_claim(KIND)
    assert alert_policy.external_claim_spec(KIND, org_id=1, printer_id=9, job_id=13,
                                           spool_id=None, title="Layer", message="Done")[1] == "-5 minutes"
    assert selects_event(["all", "FIRST_LAYER_DONE"], KIND)


def add_hooks(db):
    for url, selection in (("wildcard", None), ("all", '["all"]'), ("explicit", '["first_layer_done"]')):
        db.execute(text("INSERT INTO webhooks(name,url,webhook_type,is_enabled,alert_types) "
                        "VALUES('Hook',:url,'generic',TRUE,:selection)"),
                   {"url": f"https://{url}.example.test", "selection": selection})
    db.commit()


@pytest.mark.parametrize("path", ["daemon", "api"])
def test_both_dispatchers_require_opt_in(notif_env, monkeypatch, path):
    from core.registry import registry
    from modules.organizations.services import OrgSettingsService
    monkeypatch.setitem(registry._providers, "OrgSettingsProvider", OrgSettingsService())
    db = notif_env
    db.execute(text("""UPDATE groups SET settings_json='{"webhook_url":"https://org.example.test"}' WHERE id=1"""))
    add_hooks(db)
    monkeypatch.setattr(channels, "get_db", lambda: closing(db.get_bind().raw_connection()))
    workers = _queue_workers(monkeypatch)
    post = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(channels, "safe_post", post)
    monkeypatch.setattr(alert_dispatcher, "safe_post", post)

    def fire(printer_id, title):
        if path == "api":
            alert_dispatcher.dispatch_alert(db, AlertType.FIRST_LAYER_DONE, AlertSeverity.INFO, title, printer_id=printer_id)
        else:
            alert_dispatch.dispatch_alert(KIND, "info", title, printer_id=printer_id)
        while workers:
            workers.pop()()

    assert db.scalar(text("SELECT count(*) FROM alert_preferences WHERE alert_type=:t"), {"t": KIND}) == 0
    fire(9, "Scoped print")
    post.assert_not_called()
    fire(None, "Public print")
    assert [c.args[0] for c in post.call_args_list] == ["https://explicit.example.test"]
    assert db.scalar(text("SELECT count(*) FROM alerts")) == 0
    _set_prefs(db, 1, KIND, in_app=True)
    fire(9, "Another print")
    assert db.execute(text("SELECT user_id, title FROM alerts")).all() == [(1, "Another print")]
    assert post.call_count == 1


def test_quiet_digest_only_sends_to_explicit_destination(notif_env, monkeypatch):
    from modules.notifications import deferred_deliveries as deferred
    from modules.reporting import report_runner
    db = notif_env
    add_hooks(db)
    assert deferred.webhook_destination_exists(db, None, KIND)
    assert not deferred.webhook_destination_exists(db, 1, KIND)
    assert deferred.record_suppressed(db, org_id=None, scope="system", recipients={}, alert_type=KIND,
                                      title="Layer", severity="info") == 1
    rows = db.execute(text("SELECT * FROM quiet_hours_deferred_deliveries")).mappings().all()
    deliver = Mock(return_value=True)
    monkeypatch.setattr(report_runner, "_deliver_digest_webhook", deliver)
    report_runner._deliver_webhook_digests(db, None, "System", {"webhook_url": "https://system.example.test"},
                                          datetime.now(timezone.utc), rows, from_rows=True)
    assert [call.args[0] for call in deliver.call_args_list] == ["https://explicit.example.test"]
    assert db.scalar(text("SELECT state FROM quiet_hours_deferred_deliveries")) == "sent"


def test_reporting_scope_service_uses_lazy_selection_policy(monkeypatch):
    from modules.notifications import event_selection, services
    check = Mock(return_value=False)
    monkeypatch.setattr(event_selection, "allows_webhook_scope", check)
    assert services.allows_webhook_scope(KIND, None) is False
    check.assert_called_once_with(KIND, None)
