"""Local TLS mosquitto and a connected printer peer for Bambu contracts."""
import json
import secrets
import shutil
import socket
import ssl
import subprocess
import threading
import time
from contextlib import contextmanager

import paho.mqtt.client as mqtt
import pytest


SYNTHETIC_ACCESS_CODE = secrets.token_urlsafe(24)


@contextmanager
def mqtt_peer(tmp_path, serial):
    binary = shutil.which("mosquitto")
    assert binary, "Connected TLS MQTT checks require the existing mosquitto runtime"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", str(tmp_path / "key.pem"), "-out", str(tmp_path / "cert.pem"),
                    "-days", "1", "-subj", "/CN=localhost"], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    password_binary = shutil.which("mosquitto_passwd")
    assert password_binary, "Existing mosquitto authentication utility is required"
    subprocess.run([password_binary, "-b", "-c", str(tmp_path / "passwords"), "bblp", SYNTHETIC_ACCESS_CODE], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    config = tmp_path / "mosquitto.conf"
    config.write_text(f"listener {port} 127.0.0.1\nallow_anonymous false\n"
                      f"password_file {tmp_path / 'passwords'}\ncertfile {tmp_path / 'cert.pem'}\nkeyfile {tmp_path / 'key.pem'}\n")
    ready = threading.Event()
    commands = []
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set("bblp", SYNTHETIC_ACCESS_CODE)
    client.tls_set(cert_reqs=ssl.CERT_NONE)
    client.tls_insecure_set(True)
    client.on_connect = lambda c, *args: c.subscribe(f"device/{serial}/request")
    client.on_subscribe = lambda *args: ready.set()
    client.on_message = lambda c, u, m: commands.append(json.loads(m.payload))
    with (tmp_path / "broker.log").open("w") as log:
        process = subprocess.Popen([binary, "-c", str(config)], stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 5
            while True:
                assert process.poll() is None, "Local TLS MQTT broker failed to start"
                try:
                    client.connect("127.0.0.1", port, keepalive=5)
                    break
                except OSError:
                    assert time.monotonic() < deadline
                    time.sleep(0.05)
            client.loop_start()
            assert ready.wait(3), "Synthetic printer subscription not ready"
            yield port, commands, client
        finally:
            client.disconnect()
            client.loop_stop()
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)


@pytest.fixture
def tls_mqtt(tmp_path):
    with mqtt_peer(tmp_path, "synthetic-printer") as (port, commands, _):
        yield port, commands
