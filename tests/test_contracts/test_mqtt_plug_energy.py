"""Passive plug meter formats, freshness and physical print attribution."""
import hashlib
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from modules.printers import mqtt_energy, smart_plug
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_energy_tariff import setting
from tests.test_contracts.test_telemetry_timelapse_energy_claim_acceptance import _archive, _energy, metered

BROKER = hashlib.sha256(b'["broker.invalid",1883]').hexdigest()


@pytest.mark.parametrize("payload,total,power,epoch", [
    (b'{"ENERGY":{"Total":2.5,"Power":35,"TotalStartTime":"epoch"},"energy":7}', 2.5, 35, "epoch"),
    (b'{"energy":0,"power":0,"aenergy":{"total":900}}', 0, 0, None),
    (b'{"aenergy":{"total":2500},"apower":4.5}', 2.5, 4.5, None),
    (b'{"energy":10,"power":false}', 10, None, None),
    (b'{"energy":10,"power":1000000}', 10, 1_000_000, None),
    (b'{"energy":10,"power":-1000000}', 10, -1_000_000, None),
    (b'{"energy":10,"power":-1000001}', 10, None, None),
    (b'{"energy":10,"power":1000001}', 10, None, None),
    (b'{"energy":10,"power":NaN}', 10, None, None),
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


@pytest.mark.parametrize("digits", [20, 400, 5000])
def test_huge_numbers_only_invalidate_their_field(digits):
    huge = b"9" * digits
    assert mqtt_energy.parse_report(b'{"energy":2,"power":' + huge + b'}') == {
        "total_kwh": 2, "power_w": None, "meter_epoch": None}
    assert mqtt_energy.parse_report(b'{"energy":' + huge + b'}') is None


@pytest.mark.parametrize("change", ["none", "stale", "old_topic", "topic", "host", "port", "reset", "backwards"])
def test_job_uses_only_the_same_fresh_meter(metered, review_db, change):
    db = review_db
    db.execute(text("UPDATE printers SET plug_type='mqtt',plug_host=NULL,plug_energy_source='meter' WHERE id=9"))
    db.execute(text("INSERT INTO plug_energy_reading(printer_id,source,broker,total_kwh,power_w,meter_epoch,observed_at) "
                    "VALUES(9,'meter',:broker,3,42,'first',CURRENT_TIMESTAMP)"), {"broker": BROKER})
    db.commit()
    config = smart_plug.get_plug_config(9)
    assert smart_plug._meter_fingerprint(config) is None
    assert smart_plug._read_energy(config) is None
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
    if change in ("stale", "old_topic", "host", "port"):
        assert smart_plug.get_energy(9) is None
    else:
        assert smart_plug.get_energy(9)
    assert smart_plug.record_energy_for_print(9, 993) == (.5 if change == "none" else None)
    assert _energy(db) == (((.5, .1), .5) if change == "none" else ((None, None), 0))


def test_broker_save_signals_and_invalidates_other_meters(review_db, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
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
        db.execute(text("INSERT INTO plug_energy_reading(printer_id,source,broker,total_kwh,observed_at) "
                        "VALUES(9,'meter',:broker,1,CURRENT_TIMESTAMP)"), {"broker": BROKER})
        db.commit()
        assert save(host="broker.invalid", use_tls=True) == 1
        assert save(**{key: value}) == 0
    assert signal.call_count == 4


@pytest.fixture
def configured_meter(review_db, monkeypatch):
    db = review_db
    setting(db, "mqtt_republish_host", "broker.invalid")
    setting(db, "mqtt_republish_enabled", "true")
    db.execute(text("UPDATE printers SET plug_type='mqtt',plug_energy_source='meter' WHERE id=9"))
    db.commit()

    def client_factory(*args, **kwargs):
        client = Mock(loop_start=Mock(return_value=0))
        client.subscribe.side_effect = [(0, mid) for mid in range(1, 10)]
        return client

    monkeypatch.setattr("core.itar_connect.mqtt_client", client_factory)
    return db.get_bind()


@pytest.fixture
def listener(configured_meter):
    listener = mqtt_energy.EnergyListener(configured_meter)
    listener.refresh()
    yield listener
    listener._retire()


def deliver(listener, payload, source="meter", retain=False):
    message = SimpleNamespace(topic=source, payload=payload, retain=retain)
    listener.client.on_message(listener.client, None, message)


def test_retained_report_cannot_start_a_meter(listener, review_db):
    deliver(listener, b"12", retain=True)
    assert review_db.scalar(text("SELECT count(*) FROM plug_energy_reading")) == 0
    deliver(listener, b"13")
    assert review_db.execute(text("SELECT broker,total_kwh FROM plug_energy_reading")).one() == (BROKER, 13)


def test_late_write_after_broker_change_cannot_start_a_print(metered, listener, review_db, monkeypatch):
    # The callback already checked its connection when the administrator changed brokers.
    snapshot = mqtt_energy.recovery_power_connection

    def change_after_check(conn):
        old = snapshot(conn)
        setting(review_db, "mqtt_republish_host", "other.invalid")
        return old

    with monkeypatch.context() as patch:
        patch.setattr(mqtt_energy, "recovery_power_connection", change_after_check)
        deliver(listener, b"8")
    assert review_db.scalar(text("SELECT broker FROM plug_energy_reading")) == BROKER
    smart_plug.record_energy_start(9, 993)
    assert review_db.scalar(text("SELECT count(*) FROM plug_energy_open")) == 0


def test_reader_asks_for_the_broker_after_the_sample(listener, review_db, monkeypatch):
    # PostgreSQL, READ COMMITTED: a reader that looked the broker up first could match a report that
    # landed late for a broker replaced in between. The sample is read first, the broker after it.
    deliver(listener, b"8")
    assert mqtt_energy.reading(mqtt_energy.meter_report(review_db, 9))["total_kwh"] == 8
    order = []

    class Reader:
        def execute(self, *args, **kwargs):
            order.append("sample")
            return review_db.execute(*args, **kwargs)

    def replaced_broker(conn):
        order.append("broker")
        return SimpleNamespace(host="other.invalid", port=1883)

    monkeypatch.setattr(mqtt_energy, "recovery_power_connection", replaced_broker)
    row = mqtt_energy.meter_report(Reader(), 9)
    assert order == ["sample", "broker"]
    assert row.plug_energy_source == "meter" and mqtt_energy.reading(row) is None


@pytest.mark.parametrize("change", ["clock", "source", "broker"])
def test_first_report_after_change_replaces_recent_row(listener, review_db, monkeypatch, change):
    clock = datetime.utcnow()
    monkeypatch.setattr(mqtt_energy, "datetime", SimpleNamespace(utcnow=lambda: clock, min=datetime.min))
    deliver(listener, b"1")
    source = "meter"
    if change == "clock":
        clock -= timedelta(hours=1)
    elif change == "source":
        source = "other"
        review_db.execute(text("UPDATE printers SET plug_energy_source='other' WHERE id=9"))
        review_db.commit()
    else:
        setting(review_db, "mqtt_republish_port", "1884")
    listener.refresh()
    assert mqtt_energy.reading(mqtt_energy.meter_report(review_db, 9)) is None
    deliver(listener, b"2", source)
    deliver(listener, b"3", source)
    assert mqtt_energy.meter_report(review_db, 9).total_kwh == 2


def test_refused_subscription_retries_and_warns_once_per_streak(listener, caplog):
    from paho.mqtt.reasoncodes import ReasonCode
    from paho.mqtt.packettypes import PacketTypes

    client = listener.client
    client.on_connect(client, None, {}, 0, None)
    for mid, code in enumerate([128, 128, 0], start=1):
        assert client.subscribe.call_count == mid
        client.on_subscribe(client, None, mid, [ReasonCode(PacketTypes.SUBACK, identifier=code)], None)
        listener.refresh()
    assert client.subscribe.call_count == 3
    warning = "The MQTT broker refused an energy topic"
    assert caplog.messages == [warning]
    client.on_connect(client, None, {}, 0, None)
    client.on_subscribe(client, None, 4, [0x87], None)
    assert caplog.messages == [warning, warning]


def test_write_limit_and_refresh_across_listener_restarts(configured_meter, review_db, monkeypatch):
    clock = datetime.utcnow()
    monkeypatch.setattr(mqtt_energy, "datetime", SimpleNamespace(utcnow=lambda: clock, min=datetime.min))

    def report(value):
        listener = mqtt_energy.EnergyListener(configured_meter)
        listener.refresh()
        deliver(listener, value)
        listener._retire()
        return review_db.execute(text("SELECT total_kwh, power_w FROM plug_energy_reading")).one()

    assert report(b'{"energy":3,"power":8}') == (3, 8)
    clock += timedelta(seconds=14)
    assert report(b"4") == (3, 8)
    clock += timedelta(seconds=1)
    assert report(b"5") == (5, None)
