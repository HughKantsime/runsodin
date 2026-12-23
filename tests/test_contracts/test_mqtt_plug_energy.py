"""Passive plug meter formats, freshness and physical print attribution."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from modules.printers import mqtt_energy, smart_plug
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_energy_tariff import setting
from tests.test_contracts.test_telemetry_timelapse_energy_claim_acceptance import _archive, _energy, metered


@pytest.mark.parametrize("payload,total,power,epoch", [
    (b'{"ENERGY":{"Total":2.5,"Power":35,"TotalStartTime":"epoch"},"energy":7}', 2.5, 35, "epoch"),
    (b'{"energy":0,"power":0,"aenergy":{"total":900}}', 0, 0, None),
    (b'{"aenergy":{"total":2500},"apower":4.5}', 2.5, 4.5, None),
    (b'{"energy":10,"power":false}', 10, None, None),
    (b'{"ENERGY":{"Total":2,"TotalStartTime":""}}', 2, None, None),
    (b'10000000', 10_000_000, None, None),
    (b' +012.50\n', 12.5, None, None),
    (b'5e-2', .05, None, None),
    (b'2' + b' ' * 65535, 2, None, None),
])
def test_meter_formats(payload, total, power, epoch):
    assert mqtt_energy.parse_report(payload) == {"total_kwh": total, "power_w": power, "meter_epoch": epoch}


@pytest.mark.parametrize("payload", [
    b"", b"true", b"false", b"-1", b"NaN", b"Infinity", b"1e500", b"10000001", b"null", b"[]", b"{}",
    b'"2"', b'{"energy":"1"}', b'{"energy":true}', b'{"ENERGY":{"Total":false}}',
    b'{"aenergy":{"total":true}}', b'{"aenergy":{"total":10000000001}}', b'{"energy":1',
    b"1\xff", b'1' + b' ' * (65 * 1024), b"9" * 400, b"[" * 1500, b"1_2",
])
def test_bad_meter_data(payload):
    assert mqtt_energy.parse_report(payload) is None


@pytest.mark.parametrize("change", ["none", "stale", "old_topic", "topic", "host", "port", "reset", "backwards"])
def test_job_uses_only_the_same_fresh_meter(metered, review_db, change):
    db = review_db
    db.execute(text("UPDATE printers SET plug_type='mqtt',plug_host=NULL,plug_energy_source='meter' WHERE id=9"))
    db.execute(text("INSERT INTO plug_energy_reading(printer_id,source,total_kwh,power_w,meter_epoch,observed_at) "
                    "VALUES(9,'meter',3,42,'first',CURRENT_TIMESTAMP)"))
    db.commit()
    config = smart_plug.get_plug_config(9)
    assert smart_plug._meter_fingerprint(config) is None
    setting(db, "mqtt_republish_enabled", "true")
    setting(db, "mqtt_republish_host", "broker.invalid")
    assert smart_plug._meter_fingerprint(config)
    assert smart_plug._meter_fingerprint(dict(config, energy_source=None)) is None
    assert smart_plug._read_energy(config) == dict(total_kwh=3, power_w=42, voltage=0, current=0, meter_epoch="first")
    assert "meter_epoch" not in smart_plug.get_energy(9)
    smart_plug.record_energy_start(9, 993)
    assert db.scalar(text("SELECT start_kwh FROM plug_energy_open")) == 3
    if change == "topic":
        db.execute(text("UPDATE printers SET plug_energy_source='new' WHERE id=9"))
    if change in ("host", "port"):
        setting(db, "mqtt_republish_" + change, "other.invalid" if change == "host" else "1884")
    db.execute(text("""UPDATE plug_energy_reading
                       SET total_kwh=:total, meter_epoch=:epoch, source=:source, observed_at=:stamp"""),
               dict(total=2 if change == "backwards" else 3.5, epoch="second" if change == "reset" else "first",
                    source="new" if change in ("topic", "old_topic") else "meter",
                    stamp=datetime.utcnow() - timedelta(minutes=11 if change == "stale" else 1)))
    _archive(db)
    if change in ("stale", "old_topic"):
        assert smart_plug.get_energy(9) is None
    else:
        assert smart_plug.get_energy(9)
    assert smart_plug.record_energy_for_print(9, 993) == (.5 if change == "none" else None)
    assert _energy(db) == (((.5, .1), .5) if change == "none" else ((None, None), 0))


def test_broker_save_signals_and_invalidates_other_meters(review_db, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, Mock
    from modules.printers import services
    from modules.system import routes_config

    db = review_db
    signal = Mock()
    monkeypatch.setattr(services, "refresh_plug_energy", signal)
    monkeypatch.setattr(routes_config.mqtt_republish, "invalidate_cache", Mock())
    setting(db, "mqtt_republish_host", "broker.invalid")

    def save(**changes):
        request = Mock(json=AsyncMock(return_value=changes))
        asyncio.run(routes_config.update_mqtt_republish_config(request, {"id": 3, "role": "admin"}, db))
        return db.scalar(text("SELECT count(*) FROM plug_energy_reading"))

    for key, value in (("port", 1884), ("host", "other.invalid")):
        db.execute(text("INSERT INTO plug_energy_reading(printer_id,source,total_kwh,observed_at) "
                        "VALUES(9,'meter',1,CURRENT_TIMESTAMP)"))
        db.commit()
        assert save(host="broker.invalid", use_tls=True) == 1
        assert save(**{key: value}) == 0
    assert signal.call_count == 4


def test_write_limit_and_refresh_across_listener_restarts(review_db, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    db = review_db
    setting(db, "mqtt_republish_host", "broker.invalid")
    setting(db, "mqtt_republish_enabled", "true")
    db.execute(text("UPDATE printers SET plug_type='mqtt',plug_energy_source='meter' WHERE id=9"))
    db.commit()
    clock = datetime.utcnow()
    monkeypatch.setattr(mqtt_energy, "datetime", SimpleNamespace(utcnow=lambda: clock, min=datetime.min))
    client = Mock(loop_start=Mock(return_value=0))
    monkeypatch.setattr("core.itar_connect.mqtt_client", Mock(return_value=client))

    def report(value):
        listener = mqtt_energy.EnergyListener(db.get_bind())
        listener.refresh()
        client.on_message(client, None, SimpleNamespace(topic="meter", payload=value))
        listener._retire()
        return db.execute(text("SELECT total_kwh, power_w FROM plug_energy_reading")).one()

    assert report(b'{"energy":3,"power":8}') == (3, 8)
    clock += timedelta(seconds=14)
    assert report(b"4") == (3, 8)
    clock += timedelta(seconds=1)
    assert report(b"5") == (5, None)
