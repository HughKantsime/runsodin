"""Passive MQTT meters. Only the API starts the listener, all processes read the database."""
import hashlib
import json
import logging
import math
import re
import threading
from types import SimpleNamespace
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import DateTime, text

from core.db import live_engine
from modules.notifications.services import recovery_power_connection, stop_mqtt_client

log = logging.getLogger(__name__)
MAX_AGE = timedelta(minutes=10)
WRITE_INTERVAL = timedelta(seconds=15)


def valid_source(value):
    return (isinstance(value, str) and 0 < len(value) <= 255 and value == value.strip()
            and not value.startswith("$") and not re.search(r"[+#\x00-\x1f\x7f-\x9f\ud800-\udfff]", value))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def parse_report(payload: bytes):
    if len(payload) > 64 * 1024:
        return None
    try:
        raw = payload.decode("utf-8").strip()
        try:
            # Parse long integers without Python's digit limit. Out-of-range values
            # (including overflow to infinity) are rejected field by field.
            data = json.loads(raw, parse_int=float)
        except json.JSONDecodeError:
            # Plain decimal sensor states may have a leading +, zeroes or no integer part.
            if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", raw):
                return None
            data = float(raw)
        total, power, epoch = data, None, None
        if isinstance(data, dict):
            energy = data.get("ENERGY")
            energy = energy if isinstance(energy, dict) else {}
            if "Total" in energy:
                total = energy["Total"]
                epoch = energy.get("TotalStartTime")
            elif "energy" in data:
                total = data["energy"]
            elif isinstance(data.get("aenergy"), dict):
                total = data["aenergy"].get("total")
                if _number(total):
                    total /= 1000
            power = next((w for w in (energy.get("Power"), data.get("power"), data.get("apower"))
                          if _number(w) and -1_000_000 <= w <= 1_000_000), None)
        if not _number(total) or not 0 <= total <= 10_000_000:
            return None
        if not isinstance(epoch, str) or not epoch or "\x00" in epoch:
            epoch = None
        else:
            epoch.encode("utf-8")  # Reject unpaired surrogates before storing the marker.
        return {"total_kwh": total, "power_w": power, "meter_epoch": epoch}
    except (ValueError, OverflowError, RecursionError):
        return None


def _broker_id(broker):
    if broker is None:
        return None
    address = json.dumps([broker.host, broker.port], separators=(",", ":"))
    return hashlib.sha256(address.encode()).hexdigest()


def meter_report(conn, printer_id):
    """Read settings and matching sample together, including printers awaiting their first report."""
    now = datetime.utcnow()
    row = conn.execute(text("""
        SELECT p.plug_energy_source, r.broker, r.total_kwh, r.power_w, r.meter_epoch
        FROM printers p LEFT JOIN plug_energy_reading r
          ON r.printer_id=p.id AND r.source=p.plug_energy_source
          AND r.observed_at BETWEEN :since AND :now
        WHERE p.id=:pid AND p.plug_type='mqtt' AND p.plug_energy_source IS NOT NULL
    """), {"pid": printer_id, "since": now - MAX_AGE, "now": now}).first()
    # Ask which broker is set only after reading the sample: a report written late for a broker that
    # was just replaced is then either not there yet or no longer matches.
    if row is not None and row.total_kwh is not None and row.broker != _broker_id(recovery_power_connection(conn)):
        return SimpleNamespace(plug_energy_source=row.plug_energy_source, total_kwh=None, power_w=None,
                               meter_epoch=None)
    return row


def reading(row, *, include_epoch=False):
    if row is None or row.total_kwh is None:
        return None
    result = dict(total_kwh=row.total_kwh, power_w=row.power_w, voltage=0, current=0)
    if include_epoch and row.meter_epoch:
        result["meter_epoch"] = row.meter_epoch
    return result


class EnergyListener:
    def __init__(self, engine):
        self.engine = engine
        self.changed = threading.Event()
        self.stopping = threading.Event()
        self.worker = threading.Thread(target=self._run, name="plug-energy", daemon=True)
        self.lock = threading.Lock()
        self.client = self.broker = None
        self.topics = {}
        self.subscribed = set()
        self.pending = {}
        self.refused = set()
        self.last_write = {}

    def start(self):
        self.worker.start()

    def stop(self):
        self.stopping.set()
        self.changed.set()
        self.worker.join()

    def _run(self):
        try:
            while True:
                self.changed.clear()
                if self.stopping.is_set():
                    break
                try:
                    self.refresh()
                except Exception:
                    log.warning("Could not refresh MQTT energy reports")
                self.changed.wait(60)
        finally:
            self._retire()

    def _retire(self):
        with self.lock:
            previous = self.client
            self.client = self.broker = None
            self.subscribed.clear()
            self.pending.clear()
            self.refused.clear()
        stop_mqtt_client(previous)

    def refresh(self):
        topics, last_write = {}, {}
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT p.id, p.plug_energy_source, r.broker, r.observed_at
                FROM printers p LEFT JOIN plug_energy_reading r ON r.printer_id=p.id
                  AND r.source=p.plug_energy_source
                WHERE p.plug_type='mqtt' AND p.plug_energy_source IS NOT NULL
            """).columns(observed_at=DateTime)).all()
            broker = recovery_power_connection(conn) if rows else None
        broker_id = _broker_id(broker)
        for pid, source, stored_broker, stamp in rows:
            if valid_source(source):
                topics.setdefault(source, []).append(pid)
                if stamp is not None and stored_broker == broker_id:
                    last_write[pid, source] = stamp
        if not topics:
            broker = None
        if self.broker != broker:
            self._retire()
        with self.lock:
            self.topics = topics
            self.last_write = last_write
            if self.client is not None:
                if self.client.is_connected():
                    self._subscribe(self.client)
                return
        if broker is None or self.stopping.is_set():
            return

        import paho.mqtt.client as mqtt
        from core.itar_connect import mqtt_client
        client = mqtt_client(broker.host, broker.port, mqtt.CallbackAPIVersion.VERSION2,
                             client_id=f"odin-energy-{uuid4().hex[:8]}", protocol=mqtt.MQTTv311)
        try:
            if broker.username:
                client.username_pw_set(broker.username, broker.password)
            if broker.use_tls:
                client.tls_set()
            client.on_connect = self._connected
            client.on_subscribe = self._suback
            client.on_message = self._message
            client.connect_async(broker.host, broker.port, keepalive=60)
            with self.lock:
                self.client, self.broker = client, broker
            if client.loop_start() != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError("Could not start MQTT energy listener")
        except Exception:
            with self.lock:
                self.client = self.broker = None
            stop_mqtt_client(client, wait_for_connack=False)
            raise

    def _connected(self, client, userdata, flags, reason_code, properties):
        with self.lock:
            if client is self.client and reason_code == 0:
                self.subscribed.clear()
                self.pending.clear()
                self._subscribe(client)

    def _subscribe(self, client):
        self.refused.intersection_update(self.topics)
        for source in self.subscribed - self.topics.keys():
            if client.unsubscribe(source)[0] == 0:
                self.subscribed.remove(source)
        self.pending = {mid: source for mid, source in self.pending.items() if source in self.subscribed}
        for source in self.topics.keys() - self.subscribed:
            result, mid = client.subscribe(source, qos=0)
            if result == 0:
                self.pending[mid] = source
                self.subscribed.add(source)

    def _suback(self, client, userdata, mid, reason_codes, properties):
        with self.lock:
            if client is not self.client:
                return
            source = self.pending.pop(mid, None)
            if source is None:
                return
            if any(code >= 0x80 for code in reason_codes):
                self.subscribed.discard(source)
                if source not in self.refused:
                    log.warning("The MQTT broker refused an energy topic")
                    self.refused.add(source)
            else:
                self.refused.discard(source)

    def _message(self, client, userdata, message):
        if message.retain:
            return
        try:
            source = message.topic
            now = datetime.utcnow()
            cutoff = now - WRITE_INTERVAL
            with self.lock:
                if client is not self.client:
                    return
                broker = self.broker
                ids = [pid for pid in self.topics.get(source, ())
                       if not cutoff < self.last_write.get((pid, source), datetime.min) <= now]
            if not ids or not (report := parse_report(message.payload)):
                return
            # Check the saved topic again in case a settings change overtook the callback.
            # The database also enforces the write interval across restarts.
            with self.engine.begin() as conn:
                if recovery_power_connection(conn) != broker:
                    self.changed.set()
                    return
                broker_id = _broker_id(broker)
                conn.execute(text("""
                    INSERT INTO plug_energy_reading(printer_id, source, broker, total_kwh, power_w, meter_epoch, observed_at)
                    SELECT id, plug_energy_source, :broker, :total_kwh, :power_w, :meter_epoch, :now
                    FROM printers WHERE id=:pid AND plug_type='mqtt' AND plug_energy_source=:source
                    ON CONFLICT(printer_id) DO UPDATE SET
                        source=excluded.source, broker=excluded.broker,
                        total_kwh=excluded.total_kwh, power_w=excluded.power_w,
                        meter_epoch=excluded.meter_epoch, observed_at=excluded.observed_at
                    WHERE plug_energy_reading.observed_at <= :cutoff
                       OR plug_energy_reading.observed_at > excluded.observed_at
                       OR plug_energy_reading.source <> excluded.source
                       OR plug_energy_reading.broker <> excluded.broker
                """), [dict(report, pid=pid, source=source, broker=broker_id, now=now, cutoff=cutoff) for pid in ids])
            with self.lock:
                if client is self.client:
                    self.last_write.update({(pid, source): now for pid in ids})
        except Exception:
            log.warning("Could not save an MQTT energy report")


_listener = None


def start_listener():
    global _listener
    if _listener is None or not _listener.worker.is_alive():
        _listener = EnergyListener(live_engine)
        _listener.start()
    return _listener.stop


def settings_changed():
    if _listener is not None:
        _listener.changed.set()
