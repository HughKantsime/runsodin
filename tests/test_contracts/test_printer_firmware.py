"""Observation, retention, visibility and monitor wiring without a printer."""
import json
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import event, text

from core.schema import bootstrap_database
from modules.printers import firmware
from modules.printers.routes_crud import get_printer
from modules.printers.schemas import PrinterDetailResponse
from tests.test_contracts.test_cert_A_harness import (
    bind_engine, broker_socket, fernet_env, load_frames, review_db, wire_monitor,
)
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_temperature_alerts import BASE


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_version_history(native_engine):
    bootstrap_database(native_engine)
    with native_engine.begin() as db:
        db.execute(text("INSERT INTO printers(id,name) VALUES(1,'Orion')"))
        writes = []

        @event.listens_for(db, "before_cursor_execute")
        def changes(conn, cursor, statement, *_):
            if statement.split()[0] in ("INSERT", "UPDATE", "DELETE"):
                writes.append(statement.split()[0])

        for value in (None, {}, [], True, 1, "   ", "1\n", "a" * 65, "1\x00", "a\u200b"):
            firmware.record(db, 1, value, now=BASE)
        assert not writes
        firmware.record(db, 1, "1", "2", now=BASE)
        firmware.record(db, 1, "1", "2", now=BASE + timedelta(hours=23))
        firmware.record(db, 1, "1", "2\n", now=BASE + timedelta(hours=23))
        assert writes == ["INSERT"]
        firmware.record(db, 1, "1", "2", now=BASE + timedelta(days=1))
        assert writes == ["INSERT", "UPDATE"]
        current = db.execute(firmware.latest(1)).one()
        assert current.new_version == "2" and current.last_seen_at - current.first_seen_at == timedelta(days=1)
        firmware.record(db, 1, "1", now=BASE + timedelta(days=1))
        assert db.execute(firmware.latest(1)).one().new_version is None
        for i in range(2, 24):
            firmware.record(db, 1, str(i), now=BASE + timedelta(days=i))
        firmware.record(db, 1, "4", now=BASE + timedelta(days=24))
        assert [r.version for r in db.execute(firmware.latest(1))] == ["4", *map(str, range(23, 4, -1))]


def test_firmware_detail_and_visibility(review_db):
    db = review_db
    viewer = dict(id=1, role="viewer", group_id=1)
    db.execute(text("UPDATE printers SET shared=false, org_id=1, tags='[]', slot_count=4, timelapse_enabled=false WHERE id=9"))

    def detail():
        return PrinterDetailResponse.model_validate(get_printer(9, viewer, viewer, db)).model_dump(mode="json")

    assert detail()["firmware_version"] is None
    firmware.record(db.connection(), 9, "1.2", "1.3", now=BASE - timedelta(days=2))
    row = detail()
    assert row["firmware_version"] == "1.2" and row["firmware_update"] == "1.3" and row["firmware_since"] is None
    firmware.record(db.connection(), 9, "1.3", now=BASE)
    row = detail()
    assert row["firmware_version"] == "1.3" and row["firmware_update"] is None
    assert row["firmware_since"] == "2026-11-12T10:00:00Z"
    viewer["group_id"] = 2
    with pytest.raises(HTTPException) as exc:
        detail()
    assert exc.value.status_code == 404


def test_legacy_bambu_ota_only(wire_monitor, review_db):
    monitor, socket, clock, _ = wire_monitor
    info = next(payload["info"] for _, payload in load_frames("bambu-h2d-recovery") if "info" in payload)
    ota = next(m for m in info["module"] if m["name"] == "ota")
    ota["new_ver"] = "01.03.01.00"
    socket.deliver({"info": info})
    assert not review_db.execute(firmware.latest(301)).first()
    monitor._reset_live_connection(monitor._connection_generation)
    socket.deliver({"print": {"gcode_state": "IDLE"}})
    assert not review_db.execute(firmware.latest(301)).first()
    socket.deliver({"info": info})
    ota["sw_ver"] = "stale"
    socket.deliver({"info": info}, retain=True)
    clock[0] += 11
    socket.deliver({"print": {"gcode_state": "IDLE"}})
    row = review_db.execute(firmware.latest(301)).one()
    assert (row.version, row.new_version) == ("01.03.00.00", "01.03.01.00")


@pytest.fixture
def monitor_db(review_db, monkeypatch):
    bind_engine(monkeypatch, review_db.get_bind())
    return review_db


def test_anycubic_info(monitor_db, monkeypatch):
    from modules.printers.monitors import anycubic_lan_monitor as lan
    from modules.printers.parsing.anycubic_lan import parse_report
    from tests.test_contracts.test_anycubic_lan import FIXTURES
    worker = lan.AnycubicLANMonitorThread(9, "Printer", "192.0.2.9")
    monkeypatch.setattr(lan, "sync_slots", lambda *_: None)
    for line in (FIXTURES / "smoke-40s/messages.jsonl").read_text().splitlines():
        msg = json.loads(line)
        if msg["dir"] == "in":
            worker.client._state = parse_report(msg["topic"], msg["payload"], worker.client._state)
    worker._last_state = "IDLE"
    worker._process_status(worker.client.get_status())
    assert monitor_db.execute(firmware.latest(9)).one().version == "2.7.2.7"


def test_server_version_is_not_firmware():
    from types import SimpleNamespace
    assert firmware.status_version(SimpleNamespace(raw_data={"version": "1.2", "server": "1.10.0"})) is None


def test_observation_failure_does_not_roll_back_heartbeat(monitor_db, monkeypatch):
    engine = monitor_db.get_bind()

    def fail(conn, *args, **kwargs):
        conn.execute(text("UPDATE printers SET name='Partial' WHERE id=9"))
        raise RuntimeError("observation failed")

    monkeypatch.setattr(firmware, "record", fail)
    with engine.begin() as db:
        db.execute(text("UPDATE printers SET name='Orion',gcode_state='IDLE' WHERE id=9"))
        firmware.observe(db, 9, "1.0")
    assert tuple(monitor_db.execute(text("SELECT name,gcode_state FROM printers WHERE id=9")).one()) == ("Orion", "IDLE")


both = pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)],
                               indirect=True)


@both
def test_delete_route_cascades_history_with_product_engine(native_engine, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session
    from core.database_config import create_database_engine
    from core.db import get_db
    from core.dependencies import get_current_user
    from core.registry import registry
    from modules.organizations.services import EducationPolicyService
    from modules.printers.routes_crud import router

    from core import db_compat
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    monkeypatch.setattr(db_compat, "IS_POSTGRES", native_engine.dialect.name == "postgresql")
    # The test host has no restore marker directory; the gate has its own tests.
    from core import database_config
    monkeypatch.setattr(database_config, "assert_postgres_restore_ready", lambda *a, **k: None)
    engine = create_database_engine(native_engine.url)
    try:
        bootstrap_database(engine)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO users(id,username,password_hash,role,is_active) VALUES(1,'op','x','admin',true)"))
            conn.execute(text("INSERT INTO printers(id,name) VALUES(9,'Old')"))
            firmware.record(conn, 9, "1", now=BASE)
            firmware.record(conn, 9, "2", "3", now=BASE + timedelta(days=1))
        monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
        app = FastAPI()
        app.include_router(router)

        def session():
            with Session(engine) as db:
                yield db

        app.dependency_overrides[get_db] = session
        app.dependency_overrides[get_current_user] = lambda: dict(id=1, role="admin", group_id=None)
        with TestClient(app) as client:
            response = client.delete("/printers/9")
            assert response.status_code == 204, response.text
            with engine.begin() as conn:
                assert conn.execute(firmware.latest(9)).first() is None
                conn.execute(text("INSERT INTO printers(id,name,is_active,shared,tags,slot_count,timelapse_enabled) "
                                  "VALUES(9,'Replacement',true,false,'[]',4,false)"))
            detail = client.get("/printers/9")
            assert detail.status_code == 200, detail.text
            assert all(detail.json()[field] is None for field in ("firmware_version", "firmware_since", "firmware_update"))
    finally:
        engine.dispose()


@both
def test_locked_at_identity_then_heartbeat_retries_until_commit(native_engine, monkeypatch, caplog):
    from core import db_compat
    from modules.printers.adapters.elegoo import ElegooStatus
    from modules.printers.monitors import elegoo_monitor as module

    bootstrap_database(native_engine)
    with native_engine.begin() as db:
        db.execute(text("INSERT INTO printers(id,name) VALUES(9,'Printer')"))
    bind_engine(monkeypatch, native_engine)
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    monkeypatch.setattr(db_compat, "IS_POSTGRES", native_engine.dialect.name == "postgresql")
    monkeypatch.setattr(module, "_mqtt_republish", None)
    monkeypatch.setattr(module, "ws_push", lambda *a, **kw: None)
    monitor = module.ElegooMonitorThread(9, "Printer", "192.0.2.9")
    monitor._last_state = "IDLE"
    status = ElegooStatus(internal_state="IDLE")

    with native_engine.begin() as busy:
        busy.execute(text("UPDATE printers SET name='Busy' WHERE id=9"))
        with monkeypatch.context() as patch:
            patch.setattr(native_engine, "connect", lambda: pytest.fail("identity opened a connection"))
            monitor._on_firmware("1")
        assert not busy.execute(firmware.latest(9)).first()
    monitor._process_status(status)
    with native_engine.connect() as db:
        assert db.execute(firmware.latest(9)).one().version == "1"

    def pulse():
        monitor._last_heartbeat = 0
        monitor._process_status(status)

    def fail(*args, **kwargs):
        raise RuntimeError("observation failed")

    monitor._on_firmware("2")
    with monkeypatch.context() as patch:
        patch.setattr(firmware, "record", fail)
        pulse()
        pulse()
        assert caplog.text.count("Could not save firmware") == 1
        monitor._reset_firmware()
        monitor._on_firmware("2")
        pulse()
        assert caplog.text.count("Could not save firmware") == 2
    with native_engine.connect() as db:
        assert db.execute(firmware.latest(9)).one().version == "1"
    event.listen(native_engine, "commit", fail, once=True)
    pulse()
    with native_engine.connect() as db:
        assert db.execute(firmware.latest(9)).one().version == "1"
    pulse()
    with native_engine.connect() as db:
        assert [r.version for r in db.execute(firmware.latest(9))] == ["2", "1"]


@both
def test_mqtt_heartbeat_uses_same_transaction_and_caches_version_offer_day(native_engine, monkeypatch):
    from types import SimpleNamespace
    from core.db_utils import _ConnectionAdapter

    bootstrap_database(native_engine)
    with native_engine.begin() as db:
        db.execute(text("INSERT INTO printers(id,name) VALUES(9,'Printer')"))
    clock = [BASE]
    monkeypatch.setattr(firmware, "datetime", SimpleNamespace(now=lambda zone: clock[0]))
    monitor = SimpleNamespace(printer_id=9)
    calls = []
    original = firmware.record

    def record(*args, **kwargs):
        calls.append(True)
        original(*args, **kwargs)

    monkeypatch.setattr(firmware, "record", record)

    def pulse():
        raw = native_engine.raw_connection()
        try:
            conn = _ConnectionAdapter(raw, native_engine.dialect.name == "postgresql")
            conn.execute("UPDATE printers SET gcode_state='IDLE' WHERE id=?", (9,))
            marker = firmware.heartbeat(conn, monitor)
            conn.commit()
            monitor._last_firmware = marker
        finally:
            raw.close()

    firmware.identity(monitor, "1", "2")
    pulse()
    pulse()
    firmware.identity(monitor, "1", "3")
    pulse()
    firmware.identity(monitor, "2", "3")
    pulse()
    clock[0] += timedelta(days=1, seconds=1)
    pulse()
    pulse()
    assert len(calls) == 4
    with native_engine.connect() as db:
        current, older = db.execute(firmware.latest(9)).all()
        assert (current.version, current.new_version, older.new_version) == ("2", "3", "3")
        assert current.last_seen_at == clock[0].replace(tzinfo=None)
