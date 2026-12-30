"""Real MQTT monitor and API command client sharing a file-based SQLite database only."""
import json
import os
import socket
import tempfile
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from core import crypto
from modules.inventory.services import flush_bambu_inventory
from modules.printers.monitor_commands import request_inventory_flush
from tests.support.loopback_devices import allow_loopback_devices
from tests.support.monitor_child import MonitorChild
from tests.support.tls_mqtt import SYNTHETIC_ACCESS_CODE, mqtt_peer
from tests.test_contracts.test_spool_rfid_identity import identity_engine, rows, seed  # noqa: F401

SPOOL_A, SPOOL_B = 56, 57


@pytest.fixture
def command_dir(monkeypatch):
    with tempfile.TemporaryDirectory(prefix='odin-cmd-', dir='/tmp') as directory:
        monkeypatch.setenv('ODIN_MONITOR_COMMAND_DIR', directory)
        # The daemon catches bind errors and continues without the command channel.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(os.path.join(directory, 'probe.sock'))
            except PermissionError as error:
                if error.errno != 1:
                    raise
                pytest.skip(f"Host sandbox blocks AF_UNIX bind: {error}")
        yield Path(directory)


@pytest.fixture
def monitor(command_dir, identity_engine, tmp_path, monkeypatch):
    deadline = time.monotonic() + 50  # Leave time for a last command and teardown.
    allow_loopback_devices(monkeypatch)
    monkeypatch.setenv('ENCRYPTION_KEY', crypto.generate_key())
    with identity_engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO printers(id,name,model,machine_type,api_type,api_host,api_key,org_id,is_active)
            VALUES(1,'sample','X1C','X1C','bambu','127.0.0.1',:key,1,TRUE)
        """), {'key': crypto.encrypt('sample|' + SYNTHETIC_ACCESS_CODE)})
        conn.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(1,'sample','sample','PLA')"))
    seed(identity_engine, SPOOL_A, tag='sample-a', sealed=False)
    seed(identity_engine, SPOOL_B, tag='sample-b', sealed=False)

    with mqtt_peer(tmp_path, 'sample') as (port, commands, publisher):
        # Keep the legacy defaults and isolate camera sync from any host supervisorctl.
        env = dict(PYTHONPATH=os.environ['PYTHONPATH'], PATH=str(tmp_path),
                   DATABASE_URL=str(identity_engine.url), ENCRYPTION_KEY=os.environ['ENCRYPTION_KEY'],
                   JWT_SECRET_KEY=crypto.generate_key(), ODIN_MONITOR_COMMAND_DIR=str(command_dir),
                   SAMPLE_MQTT_PORT=str(port), GO2RTC_CONFIG=str(tmp_path / 'go2rtc.yaml'),
                   GO2RTC_LOCKFILE=str(tmp_path / 'go2rtc.lock'))
        script = Path(__file__).with_name('_inventory_flush_child.py')
        child = MonitorChild(script, env, tmp_path / 'monitor.out')
        try:
            assert child.wait_for(lambda: commands, 12), child.output()
            yield child, publisher, deadline
        finally:
            child.close()


def publish(publisher, tag, child):
    trays = [dict(id='0', tray_type='PLA', tray_color='111111FF', tag_uid=tag)]
    trays.extend(dict(id=str(i), tray_type='') for i in range(1, 4))
    packet = {'print': {'gcode_state': 'IDLE', 'ams': {'ams': [{'id': '0', 'tray': trays}]}}}
    info = publisher.publish('device/sample/report', json.dumps(packet), qos=1)
    info.wait_for_publish(timeout=3)
    assert info.is_published(), child.output()


@pytest.mark.parametrize('identity_engine', ['sqlite'], indirect=True)
def test_inventory_flush_two_processes(monitor, command_dir, identity_engine):
    child, publisher, deadline = monitor
    # The daemon starts its command server before subscribing and requesting status.
    assert (command_dir / 'mqtt.sock').is_socket(), child.output()

    def first_slot_has(spool):
        slots = rows(identity_engine, 'SELECT slot_number, assigned_spool_id FROM filament_slots '
                                      'WHERE printer_id=1 ORDER BY slot_number')
        return slots == [(1, spool), (2, None), (3, None), (4, None)]

    def ready():
        # connect() waits for the first status before adding the monitor to the command server.
        return first_slot_has(SPOOL_A) and 'Connected to 1/1 Bambu printers' in child.output()

    publish(publisher, 'sample-a', child)
    assert child.wait_for(ready, min(30, deadline - time.monotonic())), child.output()

    started = time.monotonic()
    publish(publisher, 'sample-b', child)

    def flushed():
        # A broker ACK doesn't prove receipt in the child. Even an empty flush is accepted.
        assert first_slot_has(SPOOL_A), child.output()
        assert request_inventory_flush(1) == 'accepted', child.output()
        return first_slot_has(SPOOL_B)

    assert child.wait_for(flushed, min(started + 20, deadline) - time.monotonic()), child.output()
    assert time.monotonic() - started < 30, child.output()
    flush_bambu_inventory({1: 'bambu'})
    assert child.proc.poll() is None, child.output()
    child.close()
    started = time.monotonic()
    assert request_inventory_flush(1) == 'unavailable', child.output()
    assert time.monotonic() - started < 3, child.output()
