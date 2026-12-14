"""Per-print energy across monitor restarts and competing terminal callbacks."""
import json
import multiprocessing
from unittest.mock import Mock, patch

import pytest
from sqlalchemy import create_engine, event, text

from core import db_compat, event_bus, events
from core.interfaces.event_bus import Event
from core.monitor_bootstrap import bootstrap_monitor_authority
from modules.printers import smart_plug as plug
from tests.test_contracts.test_cert_A_harness import bind_engine
from tests.test_contracts.test_education_review_workflow import review_db, review_session
from tests.test_contracts.test_energy_tariff import setting
from tests.test_contracts.test_first_layer_done_alert import (
    both_databases, disposable_postgres, native_engine, pg_engine,
)
from tests.test_contracts.test_telemetry_timelapse_energy_claim_acceptance import _archive, _energy, metered


def status8(total, epoch=None):
    energy = {"Total": total}
    if epoch is not None:
        energy["TotalStartTime"] = epoch
    return 200, json.dumps({"StatusSNS": {"ENERGY": energy}})


def pending(db):
    return db.execute(text("SELECT print_job_id FROM plug_energy_open ORDER BY print_job_id")).scalars().all()


@pytest.fixture
def running_print(native_engine, monkeypatch):
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    monkeypatch.setattr(plug, "engine", native_engine)
    with review_session(native_engine) as db:
        db.execute(text("UPDATE printers SET plug_type='tasmota',plug_host='meter.invalid' WHERE id=9"))
        db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(993,9,'running',CURRENT_TIMESTAMP)"))
        db.commit()
        yield db


@both_databases
@pytest.mark.parametrize("late_reply", [status8(9), (503, "")])
def test_slow_cancelled_start_preserves_replacement(running_print, monkeypatch, late_reply):
    db = running_print

    def read(url):
        if meter.call_count == 1:
            db.execute(text("UPDATE print_jobs SET status='cancelled',ended_at=CURRENT_TIMESTAMP WHERE id=993"))
            db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(994,9,'running',CURRENT_TIMESTAMP)"))
            _archive(db, "cancelled")
            plug.record_energy_start(9, 994)
            return late_reply
        return status8(10 if meter.call_count == 2 else 11)

    meter = Mock(side_effect=read)
    monkeypatch.setattr(plug, "_http_request", meter)
    plug.record_energy_start(9, 993)
    assert pending(db) == [994]
    db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE id=994"))
    db.execute(text("INSERT INTO print_archives(print_job_id,printer_id,print_name,status) "
                    "VALUES(994,9,'Replacement','completed')"))
    db.commit()
    assert plug.record_energy_for_print(9, 994) == 1
    assert db.execute(text("SELECT energy_kwh,energy_cost FROM print_archives WHERE print_job_id=994")).one() == (1, .12)
    assert _energy(db) == ((None, None), 1)


@both_databases
@pytest.mark.parametrize("cancelled", [False, True])
def test_lower_id_starts_later_and_keeps_its_reading(running_print, monkeypatch, cancelled):
    db = running_print
    db.execute(text("UPDATE print_jobs SET started_at='2000-01-01' WHERE id=993"))
    db.commit()

    def read(url):
        if meter.call_count == 2:
            if cancelled:
                db.execute(text("UPDATE print_jobs SET status='cancelled',ended_at=CURRENT_TIMESTAMP WHERE id=993"))
            db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(992,9,'running',CURRENT_TIMESTAMP)"))
            db.commit()
            plug.record_energy_start(9, 992)
            return status8(9)
        return status8({1: 8, 3: 10, 4: 11}[meter.call_count])

    meter = Mock(side_effect=read)
    monkeypatch.setattr(plug, "_http_request", meter)
    plug.record_energy_start(9, 993)
    assert pending(db) == [993]
    plug.record_energy_start(9, 993)
    assert pending(db) == [992]
    db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE id=992"))
    db.execute(text("INSERT INTO print_archives(print_job_id,printer_id,print_name,status) "
                    "VALUES(992,9,'Replacement','completed')"))
    db.commit()
    assert plug.record_energy_for_print(9, 992) == 1
    assert pending(db) == []


@both_databases
@pytest.mark.parametrize("seconds", [10, 300])
def test_duplicate_after_failed_end_claim(running_print, monkeypatch, seconds):
    db = running_print
    meter = Mock(side_effect=[status8(10), status8(11)])
    monkeypatch.setattr(plug, "_http_request", meter)
    plug.record_energy_start(9, 993)
    db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE id=993"))
    _archive(db)

    def outage(conn, cursor, statement, *args):
        if "UPDATE plug_energy_open SET end_claimed_at" in statement:
            raise OSError("database unavailable")

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", outage)
    try:
        assert plug.record_energy_for_print(9, 993) is None
    finally:
        event.remove(engine, "before_cursor_execute", outage)
    assert pending(db) == [993] and meter.call_count == 1
    ago = ("datetime(CURRENT_TIMESTAMP, '-' || :seconds || ' seconds')" if engine.dialect.name == "sqlite"
           else "CURRENT_TIMESTAMP - :seconds * INTERVAL '1 second'")
    db.execute(text(f"UPDATE print_jobs SET ended_at={ago} WHERE id=993"), {"seconds": seconds})
    db.commit()
    assert plug.record_energy_for_print(9, 993) == (1 if seconds == 10 else None)
    assert _energy(db) == (((1, .12), 1) if seconds == 10 else ((None, None), None))
    assert pending(db) == [] and meter.call_count == (2 if seconds == 10 else 1)


@both_databases
def test_end_without_timestamp_requires_current_running_print(running_print, monkeypatch):
    db = running_print
    meter = Mock(side_effect=[status8(10), status8(11)])
    monkeypatch.setattr(plug, "_http_request", meter)
    plug.record_energy_start(9, 993)
    db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) "
                    "SELECT 994,9,'running',started_at FROM print_jobs WHERE id=993"))
    _archive(db)
    assert plug.record_energy_for_print(9, 993) is None
    assert pending(db) == [] and meter.call_count == 1


@pytest.mark.parametrize("changed", [False, True])
def test_stored_ha_prefix_is_part_of_meter_identity(metered, review_db, monkeypatch, changed):
    meter = Mock(side_effect=[(200, '{"state":"5"}'), (200, '{"state":"5"}'), (200, '{"state":"6"}')])
    monkeypatch.setattr(plug, "_http_request", meter)
    review_db.execute(text("UPDATE printers SET plug_type='homeassistant',plug_host='https://meter.invalid/HA/',"
                           "plug_entity_id='switch.workshop' WHERE id=9"))
    review_db.commit()
    assert plug.get_energy(9) == {"total_kwh": 5., "power_w": 0, "voltage": 0, "current": 0}
    plug.record_energy_start(9, 993)
    assert pending(review_db) == [993]
    review_db.execute(text("UPDATE printers SET plug_host=:host WHERE id=9"),
                      {"host": "https://meter.invalid/ha" if changed else "https://meter.invalid/HA"})
    _archive(review_db)
    plug.record_energy_for_print(9, 993)
    assert _energy(review_db) == (((None, None), 0) if changed else ((1, .2), 1))
    assert [call.args[0] for call in meter.call_args_list] == [
        "https://meter.invalid/HA/api/states/sensor.workshop_energy"] * (2 if changed else 3)
    assert pending(review_db) == []


def test_tasmota_live_values_without_total_never_supply_a_counter(metered, review_db, monkeypatch):
    live = (200, '{"StatusSNS":{"ENERGY":{"Power":40,"Voltage":230,"Current":0.2}}}')
    meter = Mock(side_effect=[live, live, live, status8(0), live])
    monkeypatch.setattr(plug, "_http_request", meter)
    expected = {"total_kwh": 0, "power_w": 40, "voltage": 230, "current": .2}
    assert plug.tasmota_energy("owned.invalid") == expected
    assert plug.get_energy(9) == expected
    plug.record_energy_start(9, 993)
    assert pending(review_db) == []
    plug.record_energy_start(9, 993)
    assert pending(review_db) == [993]
    _archive(review_db)
    assert plug.record_energy_for_print(9, 993) is None
    assert pending(review_db) == [] and _energy(review_db) == ((None, None), 0)


@both_databases
def test_delayed_archive_uses_first_end_sample(running_print, monkeypatch):
    db = running_print
    meter = Mock(side_effect=[status8(10), status8(11), status8(12)])
    monkeypatch.setattr(plug, "_http_request", meter)
    timer = Mock()
    monkeypatch.setattr(plug.threading, "Timer", timer)
    plug.record_energy_start(9, 993)
    db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE id=993"))
    db.commit()
    assert plug.record_energy_for_print(9, 993) == 1
    _, callback, args = timer.call_args.args
    _archive(db)
    # Another worker gets the event after cooldown has begun, before the retry.
    plug.record_energy_for_print(9, 993)
    assert _energy(db) == ((1, .12), 1)
    callback(*args)
    assert _energy(db) == ((1, .12), 1)
    assert pending(db) == [] and meter.call_count == 2


def test_end_sample_cannot_move_to_a_changed_baseline(metered, review_db, monkeypatch):
    plug.record_energy_start(9, 993)
    _archive(review_db)

    def read(url):
        review_db.execute(text("UPDATE plug_energy_open SET start_kwh=15 WHERE print_job_id=993"))
        review_db.commit()
        return status8(13)

    monkeypatch.setattr(plug, "_http_request", read)
    assert plug.record_energy_for_print(9, 993) is None
    assert pending(review_db) == [] and _energy(review_db) == ((None, None), 0)


def test_persistent_discard_failure_is_logged(metered, review_db, caplog):
    plug.record_energy_start(9, 993)
    _archive(review_db)
    engine = review_db.get_bind()

    def outage(conn, cursor, statement, *args):
        if "SELECT 1 FROM print_archives" in statement or "DELETE FROM plug_energy_open" in statement:
            raise OSError("database unavailable")

    event.listen(engine, "before_cursor_execute", outage)
    try:
        assert plug.record_energy_for_print(9, 993) is None
    finally:
        event.remove(engine, "before_cursor_execute", outage)
    assert "Failed to record plug energy" in caplog.text
    assert "discard" in caplog.text.lower()
    assert _energy(review_db) == ((None, None), 0)


@pytest.mark.parametrize("native_engine", [pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_postgres_sweep_across_session_time_zones(running_print):
    db = running_print
    db.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE id=993"))
    db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(994,10,'cancelled',CURRENT_TIMESTAMP)"))
    db.execute(text("INSERT INTO plug_energy_open(printer_id,print_job_id,plug_fingerprint,start_kwh) "
                    "VALUES(9,993,'meter',1),(10,994,'other',2)"))
    db.execute(text("SET LOCAL TIME ZONE 'Asia/Tokyo'"))
    plug._sweep_energy(db.connection())
    assert pending(db) == [993, 994]
    db.execute(text("UPDATE print_jobs SET ended_at=CURRENT_TIMESTAMP - INTERVAL '11 minutes' WHERE id=993"))
    db.execute(text("UPDATE plug_energy_open SET started_at=CURRENT_TIMESTAMP - INTERVAL '11 minutes'"))
    db.execute(text("SET LOCAL TIME ZONE 'America/New_York'"))
    plug._sweep_energy(db.connection())
    assert pending(db) == []


def test_monitor_restart_resumes_without_second_start_and_prices_archive(review_db, monkeypatch):
    from modules.notifications import alert_dispatch, job_events
    from modules.printers.monitors import mqtt_job_lifecycle as mqtt

    bind_engine(monkeypatch, review_db.get_bind())
    monkeypatch.setattr(plug, "_ENERGY_START_DELAY", 0)
    monkeypatch.setattr(plug, "_in_background", lambda callback, *args: callback(*args))
    monkeypatch.setattr(plug, "on_print_start", Mock())
    monkeypatch.setattr(plug, "on_print_complete", Mock())
    monkeypatch.setattr(alert_dispatch, "_start_bed_cooled_monitor", Mock())
    monkeypatch.setattr(alert_dispatch, "dispatch_alert", Mock())
    meter = Mock(side_effect=[status8(10), status8(10.8)])
    monkeypatch.setattr(plug, "_http_request", meter)
    review_db.execute(text("UPDATE printers SET plug_type='tasmota',plug_host='meter.invalid' WHERE id=9"))
    band = [{"start": "00:00", "end": "24:00", "price": .30}]
    setting(review_db, "energy_tariff", {"versions": [{"effective_from": "2020-01-01",
                                                     "weekday": band, "weekend": band}]})
    setting(review_db, "energy_cost_per_kwh", .12)
    monkeypatch.setattr(event_bus, "_bus", event_bus.InMemoryEventBus())
    bootstrap_monitor_authority()
    state = {"subtask_name": "part.3mf", "gcode_file": "part.3mf", "job_id": "part-1"}
    job, linked, weights = mqtt.record_job_started(9, "Workshop", state, Mock(), Mock())
    assert job and pending(review_db) == [job]
    review_db.execute(text("UPDATE print_jobs SET started_at=datetime('now','-5 minutes') WHERE id=:id"), {"id": job})
    review_db.commit()

    monkeypatch.setattr(event_bus, "_bus", event_bus.InMemoryEventBus())
    bootstrap_monitor_authority()
    assert job_events.job_started(9, "part.3mf", observed_elapsed=300) == job
    assert meter.call_count == 1
    mqtt.record_job_ended(9, "Workshop", job, linked, "completed", state, weights, Mock())
    assert meter.call_count == 2
    assert review_db.execute(text("SELECT energy_kwh,energy_cost FROM print_archives "
                                  "WHERE print_job_id=:id"), {"id": job}).one() == (.8, .24)
    assert pending(review_db) == []


@pytest.mark.parametrize("change", ["host", "port", "scheme", "entity", "removed", "mqtt", "during_read"])
def test_meter_change_rejects_print(metered, review_db, monkeypatch, change):
    def read(url, headers):
        if change == "during_read" and meter.call_count == 2:
            review_db.execute(text("UPDATE printers SET plug_host='https://other.invalid' WHERE id=9"))
            review_db.commit()
        return 200, json.dumps({"state": str(10 + meter.call_count)})

    meter = Mock(side_effect=read)
    monkeypatch.setattr(plug, "_http_request", meter)
    review_db.execute(text("UPDATE printers SET plug_type='homeassistant',plug_host='http://meter.invalid',"
                           "plug_entity_id='switch.workshop' WHERE id=9"))
    review_db.commit()
    plug.record_energy_start(9, 993)
    assert pending(review_db) == [993]
    host = {"host": "http://other.invalid", "port": "http://meter.invalid:8123",
            "scheme": "https://meter.invalid"}.get(change, "http://meter.invalid")
    review_db.execute(text("UPDATE printers SET plug_type=:kind,plug_host=:host,plug_entity_id=:entity WHERE id=9"),
                      {"kind": {"removed": None, "mqtt": "mqtt"}.get(change, "homeassistant"), "host": host,
                       "entity": "switch.other" if change == "entity" else "switch.workshop"})
    _archive(review_db)
    assert plug.record_energy_for_print(9, 993) is None
    assert pending(review_db) == [] and _energy(review_db) == ((None, None), 0)


def test_home_assistant_credential_rotation_keeps_same_meter(metered, review_db, monkeypatch):
    meter = Mock(side_effect=[(200, '{"state":"5.25"}'), (200, '{"state":"6.0"}')])
    monkeypatch.setattr(plug, "_http_request", meter)
    review_db.execute(text("UPDATE printers SET plug_type='homeassistant',plug_host='https://meter.invalid',"
                           "plug_entity_id='switch.workshop' WHERE id=9"))
    review_db.commit()
    plug.record_energy_start(9, 993)
    review_db.execute(text("UPDATE printers SET plug_host='https://meter.invalid:443/',"
                           "plug_auth_token='replacement' WHERE id=9"))
    _archive(review_db)
    assert plug.record_energy_for_print(9, 993) == .75
    assert _energy(review_db) == ((.75, .15), .75)
    assert all(call.args[0].endswith("/api/states/sensor.workshop_energy") for call in meter.call_args_list)
    assert pending(review_db) == []


@pytest.mark.parametrize("epoch,reply,expected", [
    (None, status8(11), 1), ("first", status8(11), 1), (None, status8(11, "first"), 1),
    ("first", status8(11, "first"), 1), ("first", status8(11, "second"), None),
    (None, status8(9), None), (None, (503, ""), None), (None, (200, "{}"), None),
    (None, status8(10), 0),
])
def test_meter_continuity(metered, review_db, monkeypatch, epoch, reply, expected):
    meter = Mock(side_effect=[status8(10, epoch), reply])
    monkeypatch.setattr(plug, "_http_request", meter)
    plug.record_energy_start(9, 993)
    assert review_db.execute(text("SELECT meter_epoch FROM plug_energy_open")).scalar_one() == epoch
    review_db.execute(text("UPDATE printers SET plug_host='OWNED.invalid:80' WHERE id=9"))
    _archive(review_db)
    assert plug.record_energy_for_print(9, 993) == expected
    assert _energy(review_db)[0] == (expected, None if expected is None else expected * .2)
    assert pending(review_db) == [] and meter.call_count == 2


def test_reset_marker_is_private_and_missing_total_cannot_start(metered, review_db, monkeypatch):
    monkeypatch.setattr(plug, "_http_request", Mock(side_effect=[status8(10, "first"), (200, "{}")]))
    assert set(plug.get_energy(9)) == {"total_kwh", "power_w", "voltage", "current"}
    plug.record_energy_start(9, 993)
    assert pending(review_db) == []


def test_start_and_identity_use_the_same_snapshot(metered, review_db, monkeypatch):
    def read(url):
        assert url == "http://owned.invalid/cm?cmnd=Status%208"
        review_db.execute(text("UPDATE printers SET plug_host='other.invalid' WHERE id=9"))
        review_db.commit()
        return status8(10)

    monkeypatch.setattr(plug, "_http_request", read)
    plug.record_energy_start(9, 993)
    assert pending(review_db) == [993]
    _archive(review_db)
    monkeypatch.setattr(plug, "_http_request", Mock(return_value=status8(11)))
    assert plug.record_energy_for_print(9, 993) is None
    assert pending(review_db) == [] and _energy(review_db) == ((None, None), 0)


def test_existing_archive_measurement_is_never_replaced(metered, review_db):
    plug.record_energy_start(9, 993)
    metered[1]["total"] += 1
    _archive(review_db)
    review_db.execute(text("UPDATE print_archives SET energy_kwh=2,energy_cost=.4 WHERE print_job_id=993"))
    review_db.commit()
    assert plug.record_energy_for_print(9, 993) is None
    assert pending(review_db) == [] and _energy(review_db) == ((2, .4), 0)


@pytest.mark.parametrize("reading", [True, False])
def test_new_print_retires_old_reading_even_if_meter_fails(metered, review_db, monkeypatch, reading):
    plug.record_energy_start(9, 993)
    review_db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE id=993"))
    review_db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(994,9,'running',CURRENT_TIMESTAMP)"))
    _archive(review_db)
    if not reading:
        monkeypatch.setattr(plug, "_http_request", Mock(return_value=(503, "")))
    plug.record_energy_start(9, 994)
    assert plug.record_energy_for_print(9, 993) is None
    assert pending(review_db) == ([994] if reading else [])
    assert _energy(review_db) == ((None, None), 0)


@pytest.mark.parametrize("case", ["timeout", "new_print", "meter_changed", "ready"])
def test_archive_retry_never_reads_again(metered, review_db, monkeypatch, case):
    meter = Mock(side_effect=[status8(10), status8(11)])
    monkeypatch.setattr(plug, "_http_request", meter)
    monkeypatch.setattr(plug, "_ENERGY_APPLY_ATTEMPTS", 2)
    timer = Mock()
    monkeypatch.setattr(plug.threading, "Timer", timer)
    plug.record_energy_start(9, 993)
    plug.record_energy_for_print(9, 993)
    assert pending(review_db) == [993]
    if case == "new_print":
        review_db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(994,9,'running',CURRENT_TIMESTAMP)"))
    if case == "meter_changed":
        review_db.execute(text("UPDATE printers SET plug_host='other.invalid' WHERE id=9"))
    if case != "timeout":
        _archive(review_db)
    _, callback, args = timer.call_args.args
    callback(*args)
    if case == "timeout":
        _archive(review_db)
    assert pending(review_db) == [] and meter.call_count == 2 and timer.call_count == 1
    assert _energy(review_db) == (((1, .2), 1) if case == "ready" else ((None, None), 0))


@pytest.mark.parametrize("startup", [True, False])
def test_sweep_only_discards_orphans_and_stale_ends(metered, review_db, monkeypatch, startup):
    review_db.execute(text("INSERT INTO printers(id,name) VALUES(11,'Third'),(12,'Fourth')"))
    review_db.execute(text("""INSERT INTO print_jobs(id,printer_id,status,started_at,ended_at) VALUES
        (994,10,'completed','2000-01-01',datetime('now','-11 minutes')),
        (995,11,'failed','2000-01-01',datetime('now','-9 minutes'))"""))
    for pid, job in [(9, 993), (10, 994), (11, 995), (12, 996), (13, 997)]:
        review_db.execute(text("INSERT INTO plug_energy_open(printer_id,print_job_id,plug_fingerprint,start_kwh,started_at) "
                               "VALUES(:pid,:job,'old',1,'2000-01-01')"), {"pid": pid, "job": job})
    review_db.commit()
    if startup:
        monkeypatch.setattr(plug, "_http_request", Mock())
        monkeypatch.setattr(event_bus, "_bus", event_bus.InMemoryEventBus())
        bootstrap_monitor_authority()
        plug._http_request.assert_not_called()
    else:
        plug.record_energy_start(9, 993)
    assert pending(review_db) == [993, 995]


@pytest.mark.parametrize("kind", [None, "mqtt"])
def test_unmetered_printer_only_reads_config(metered, review_db, monkeypatch, kind):
    review_db.execute(text("UPDATE printers SET plug_type=:kind WHERE id=9"), {"kind": kind})
    review_db.commit()
    statements = []
    monkeypatch.setattr(plug, "_http_request", Mock())
    engine = review_db.get_bind()
    def capture(conn, cursor, statement, *args):
        statements.append(statement)
    event.listen(engine, "before_cursor_execute", capture)
    try:
        plug.record_energy_start(9, 993)
        plug.record_energy_for_print(9, 993)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(statements) == 2 and all("plug_type" in s for s in statements)
    plug._http_request.assert_not_called()
    assert pending(review_db) == []


def _terminal_worker(url, barrier, result):
    from core.schema.bootstrap import configure_orm
    configure_orm()
    engine = create_engine(url)
    writes = []

    @event.listens_for(engine, "after_cursor_execute")
    def count(conn, cursor, statement, *args):
        if statement.startswith("UPDATE print_archives SET energy_kwh"):
            writes.append(cursor.rowcount)

    snapshot = plug._energy_snapshot

    def simultaneous_snapshot(printer_id):
        row = snapshot(printer_id)
        barrier.wait(timeout=30)
        return row

    meter = Mock(return_value=status8(11))
    with patch.object(plug, "engine", engine), patch.object(plug, "_http_request", meter), \
            patch.object(plug, "_energy_snapshot", simultaneous_snapshot), \
            patch.object(plug, "_in_background", lambda callback, *args: callback(*args)):
        bus = event_bus.InMemoryEventBus()
        plug.register_subscribers(bus)
        bus.publish(Event(events.JOB_CANCELLED, "notifications", {"printer_id": 9, "print_job_id": 993}))
        result.put((writes, meter.call_count))
    engine.dispose()


@both_databases
def test_two_processes_claim_one_start(native_engine, monkeypatch):
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    monkeypatch.setattr(plug, "engine", native_engine)
    monkeypatch.setattr(plug, "_http_request", Mock(return_value=status8(10)))
    with review_session(native_engine) as db:
        db.execute(text("UPDATE printers SET plug_type='tasmota',plug_host='meter.invalid' WHERE id=9"))
        db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(993,9,'running',CURRENT_TIMESTAMP)"))
        db.commit()
        plug.record_energy_start(9, 993)
        db.execute(text("UPDATE print_jobs SET status='cancelled',ended_at=CURRENT_TIMESTAMP WHERE id=993"))
        _archive(db, "cancelled")
        ctx = multiprocessing.get_context("spawn")
        barrier, result = ctx.Barrier(2), ctx.Queue()
        workers = [ctx.Process(target=_terminal_worker, args=(native_engine.url, barrier, result)) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(45)
            assert worker.exitcode == 0
        assert sorted(result.get(timeout=2) for _ in workers) == [([], 0), ([1], 1)]
        assert pending(db) == [] and _energy(db) == ((1, .12), 1)
