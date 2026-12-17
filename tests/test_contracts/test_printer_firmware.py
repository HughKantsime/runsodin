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
    _, socket, _, _ = wire_monitor
    info = next(payload["info"] for _, payload in load_frames("bambu-h2d-recovery") if "info" in payload)
    ota = next(m for m in info["module"] if m["name"] == "ota")
    ota["new_ver"] = "01.03.01.00"
    socket.deliver({"info": info})
    ota["sw_ver"] = "stale"
    socket.deliver({"info": info}, retain=True)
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

    def fail(conn, *args):
        conn.execute(text("UPDATE printers SET name='Partial' WHERE id=9"))
        raise RuntimeError("observation failed")

    monkeypatch.setattr(firmware, "record", fail)
    with engine.begin() as db:
        db.execute(text("UPDATE printers SET name='Orion',gcode_state='IDLE' WHERE id=9"))
        firmware.observe(db, 9, "1.0")
    assert tuple(monitor_db.execute(text("SELECT name,gcode_state FROM printers WHERE id=9")).one()) == ("Orion", "IDLE")
