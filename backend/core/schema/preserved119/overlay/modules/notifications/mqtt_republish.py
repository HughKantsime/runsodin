"""
MQTT Republish Module — Publishes O.D.I.N. events to an external MQTT broker.

Used by printer_events.py and mqtt_monitor.py to forward telemetry,
job events, and alerts to Home Assistant, Node-RED, Ignition, etc.

Usage:
    from mqtt_republish import republish_telemetry, republish_job, republish_alert

Configuration stored in system_config table:
    mqtt_republish_enabled (bool)
    mqtt_republish_host (str)
    mqtt_republish_port (int, default 1883)
    mqtt_republish_username (str, optional)
    mqtt_republish_password (str, optional)
    mqtt_republish_topic_prefix (str, default "odin")
    mqtt_republish_use_tls (bool, default false)
"""

import json
import time
import logging
import threading
from typing import Optional, Dict, Any
from uuid import uuid4

from sqlalchemy import text

# Resolved at use time: never a stale engine bound at import.
from core.db import live_engine as engine

log = logging.getLogger("mqtt_republish")

# Lazy-loaded paho client
_client = None
_client_started = 0.0
_client_lock = threading.Lock()
# A new client is not connected until the broker's CONNACK arrives; retiring it
# during that window would drop whatever was just published.
_CONNECT_GRACE_SECONDS = 5
_STOP_CONNACK_WAIT_SECONDS = 1
# How long Test connection waits for a broker's CONNACK.
_CONNACK_WAIT_SECONDS = 5
_config_cache = None
_config_ts = 0
CONFIG_TTL = 30  # seconds — reload config every 30s
# A disabled config is cached for the same TTL as an enabled one (it was re-read on
# every event); a failed read is never cached.
_DISABLED = object()


def _get_config() -> Optional[Dict[str, Any]]:
    """Load republish config from system_config table, cached."""
    global _config_cache, _config_ts

    now = time.time()
    if _config_cache is not None and (now - _config_ts) < CONFIG_TTL:
        return None if _config_cache is _DISABLED else _config_cache

    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT key, value FROM system_config WHERE key LIKE 'mqtt_republish_%'"))
            from core.system_config_values import config_text
            rows = {r._mapping["key"]: config_text(r._mapping["value"]) for r in result.fetchall()}

        if rows.get("mqtt_republish_enabled", "").lower() not in ("true", "1", "yes"):
            _config_cache = _DISABLED
            _config_ts = now
            return None

        raw_password = rows.get("mqtt_republish_password", "")
        # Decrypt password — migration-safe: crypto.decrypt() falls back to raw on failure
        if raw_password:
            try:
                import core.crypto as crypto
                raw_password = crypto.decrypt(raw_password)
            except Exception:
                log.debug("MQTT credentials could not be decoded")

        _config_cache = {
            "host": rows.get("mqtt_republish_host", ""),
            "port": int(rows.get("mqtt_republish_port", "1883")),
            "username": rows.get("mqtt_republish_username", ""),
            "password": raw_password,
            "topic_prefix": rows.get("mqtt_republish_topic_prefix", "odin"),
            "use_tls": rows.get("mqtt_republish_use_tls", "").lower() in ("true", "1"),
        }
        _config_ts = now

        if not _config_cache["host"]:
            _config_cache = None
            return None

        return _config_cache

    except Exception as e:
        log.debug(f"Failed to load republish config: {e}")
        _config_cache = None
        _config_ts = now
        return None


def get_power_connection_snapshot(*, connection=None):
    """Read current broker inputs once, without the telemetry cache or client.

    The snapshot stays in memory. Changed credentials, TLS or destination must
    be compared again by the parent before dispatch.
    """
    from contextlib import nullcontext
    from core.mqtt_connection_snapshot import MqttConnectionSnapshot
    import ipaddress
    import re
    try:
        with (nullcontext(connection) if connection is not None else engine.connect()) as conn:
            from core.system_config_values import config_text
            # JSON column: raw SQLite text, quoted JSON strings, or PostgreSQL-decoded scalars.
            rows = {row[0]: config_text(row[1]) for row in conn.execute(text(
                "SELECT key,value FROM system_config WHERE key LIKE 'mqtt_republish_%'"))}
        def boolean(value):
            if not isinstance(value, str):
                raise ValueError('Invalid boolean')
            normalized = value.strip().lower()
            if normalized in ('true', '1', 'yes', 'on'):
                return True
            if normalized in ('false', '0', 'no', 'off', ''):
                return False
            raise ValueError('Invalid boolean')
        if not boolean(rows.get('mqtt_republish_enabled', '')):
            return None
        host = rows.get('mqtt_republish_host', '')
        if not isinstance(host, str) or not host or host != host.strip() or len(host) > 253:
            return None
        try:
            ipaddress.ip_address(host)
        except ValueError:
            labels = host.rstrip('.').split('.')
            if any(not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label) for label in labels):
                return None
        raw_port = rows.get('mqtt_republish_port', '1883')
        if type(raw_port) is int:
            port = raw_port  # SQLite JSON affinity and native JSON scalar ports.
        elif type(raw_port) is str and re.fullmatch(r'[0-9]{1,5}', raw_port):
            port = int(raw_port)
        else:
            return None
        if not 1 <= port <= 65535:
            return None
        username = rows.get('mqtt_republish_username', '')
        password = rows.get('mqtt_republish_password', '')
        if not isinstance(username, str) or not isinstance(password, str) or '\x00' in username or '\x00' in password:
            return None
        if password:
            import core.crypto as crypto
            decoded = crypto.decrypt(password)
            # Preserve legacy plaintext, but never send an undecoded Fernet token.
            if not isinstance(decoded, str) or crypto.is_encrypted(password) and decoded == password:
                return None
            password = decoded
        return MqttConnectionSnapshot(host, port, username, password,
                                      boolean(rows.get('mqtt_republish_use_tls', '')))
    except Exception:
        log.warning('MQTT power connection settings could not be verified')
        return None


def _stop_client(client, *, wait_for_connack=True):
    """Let the network loop read CONNACK and send DISCONNECT before stopping it."""
    if client is None:
        return
    if wait_for_connack:
        try:
            deadline = time.monotonic() + _STOP_CONNACK_WAIT_SECONDS
            while not client.is_connected():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.01, remaining))
        except Exception:
            log.debug("MQTT client connection check failed during cleanup")
    for operation in ("disconnect", "loop_stop"):
        try:
            getattr(client, operation)()
        except Exception:
            log.debug("MQTT client cleanup failed")


def _get_client():
    """Get or create MQTT client for external broker."""
    global _client, _client_started

    previous = failed = None
    with _client_lock:
        # Read the settings under the lock: a save detaches the client under this same lock, so a
        # publisher that read them earlier could cache a client for the broker just replaced.
        config = _get_config()
        if not config:
            return None
        if _client is not None:
            try:
                if _client.is_connected() or time.monotonic() - _client_started < _CONNECT_GRACE_SECONDS:
                    return _client
            except Exception:
                log.debug("MQTT client connection check failed")
            previous = _client
            _client = None

        client = None
        try:
            import paho.mqtt.client as mqtt
            from core.itar_connect import mqtt_client

            # ITAR mode: mqtt_client looks the broker up once, refuses a public answer and
            # fixes every socket this client opens (reconnects too) to the checked address.
            client = mqtt_client(
                config["host"], config["port"],
                mqtt.CallbackAPIVersion.VERSION2,
                # A replacement can overlap the retiring client on the same broker.
                client_id=f"odin-republish-{uuid4().hex[:8]}",
                protocol=mqtt.MQTTv311
            )

            if config["username"]:
                client.username_pw_set(config["username"], config["password"])

            if config["use_tls"]:
                client.tls_set()

            if client.connect(config["host"], config["port"], keepalive=60) != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError("MQTT connection refused")
            if client.loop_start() != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError("MQTT network loop failed to start")

            _client = client
            _client_started = time.monotonic()
            log.info(f"Connected to external MQTT broker: {config['host']}:{config['port']}")
        except Exception:
            failed = client
            client = None
            log.warning("Failed to connect to external MQTT broker")

    # A failed setup has no running loop to receive CONNACK, and a client retired here has
    # already had its whole connect grace: neither is worth holding a publisher for.
    _stop_client(failed, wait_for_connack=False)
    _stop_client(previous, wait_for_connack=False)
    return client


def _publish(topic_suffix: str, payload: dict, *, job_id: int = None):
    """Publish a message to the external broker."""
    # Event republishing is an Enterprise entitlement. The broker settings stay
    # configurable on every tier because MQTT smart-plug commands
    # (publish_power_command) use the same connection.
    from license_manager import get_license
    if not get_license().has_feature("mqtt_republish"):
        return
    client = _get_client()
    if not client:
        return

    config = _get_config()
    if not config:
        return

    prefix = config["topic_prefix"].rstrip("/")
    topic = f"{prefix}/{topic_suffix}"

    try:
        from core.controlled_mqtt import redact_payload
        payload = redact_payload(engine, payload, job_id=job_id)
    except Exception as error:
        from core.controlled_warnings import warn_failure
        warn_failure('MQTT republish', error)
        return
    try:
        msg = json.dumps(payload, default=str)
        client.publish(topic, msg, qos=0, retain=False)
    except Exception as e:
        log.debug(f"Failed to publish to {topic}: {e}")



def publish_power_command(topic: str, action: str, *, before_publish=None) -> str:
    """Publish exact plug command; ACK confirms broker receipt, not device state."""
    if (not isinstance(topic, str) or not topic or len(topic) > 512
            or topic != topic.strip() or any(ord(char) < 32 or ord(char) == 127 or char in "+#" for char in topic)
            or action not in ("ON", "OFF", "TOGGLE")):
        return "rejected"
    attempted = False
    try:
        client = _get_client()
        if client is None:
            return "rejected"
        # Retirement uses this same lock; bounded ACK wait cannot change clients.
        with _client_lock:
            if _client is not client:
                return "rejected"
            # Connection setup and waiting for the publisher can outlast a cooldown check.
            if before_publish is not None and not before_publish():
                return "rejected"
            attempted = True
            receipt = client.publish(topic, action, qos=1, retain=False)
            if not isinstance(receipt.rc, int) or isinstance(receipt.rc, bool) or receipt.rc != 0:
                return "unconfirmed"
            receipt.wait_for_publish(timeout=5)
            return "accepted" if receipt.is_published() is True else "unconfirmed"
    except Exception:
        log.warning("MQTT plug command could not be confirmed")
        return "unconfirmed" if attempted else "rejected"

def _sanitize_name(name: str) -> str:
    """Make a printer name safe for MQTT topics."""
    return name.lower().replace(" ", "_").replace("/", "_").replace("#", "_").replace("+", "_")


# ========== Public API ==========

def republish_telemetry(printer_id: int, printer_name: str, data: dict):
    """Republish printer telemetry. Called from mqtt_monitor on every status update."""
    safe_name = _sanitize_name(printer_name)
    _publish(f"{safe_name}/status", {
        "printer_id": printer_id,
        "name": printer_name,
        "timestamp": time.time(),
        **data,
    })


def republish_job(printer_id: int, printer_name: str, event: str, data: dict):
    """Republish job events (started, completed, failed)."""
    safe_name = _sanitize_name(printer_name)
    _publish(f"{safe_name}/job", {
        "printer_id": printer_id,
        "name": printer_name,
        "event": event,
        "timestamp": time.time(),
        **data,
    })


def republish_alert(alert_type: str, severity: str, title: str, message: str,
                     printer_id: int = None, printer_name: str = None, job_id: int = None):
    """Republish alerts."""
    _publish("alerts", {
        "type": alert_type,
        "severity": severity,
        "title": title,
        "message": message,
        "printer_id": printer_id,
        "printer_name": printer_name,
        "timestamp": time.time(),
    }, job_id=job_id)


def republish_fleet(online: int, total: int, printing: int, idle: int):
    """Republish fleet summary (called periodically)."""
    _publish("fleet", {
        "online": online,
        "total": total,
        "printing": printing,
        "idle": idle,
        "timestamp": time.time(),
    })


def disconnect():
    """Clean shutdown."""
    global _client
    with _client_lock:
        previous = _client
        _client = None
    _stop_client(previous)


def test_connection(host: str, port: int, username: str = "", password: str = "",
                     use_tls: bool = False, topic_prefix: str = "odin") -> dict:
    """Test connection to an external broker. Returns {success, message}."""
    client = None
    try:
        import paho.mqtt.client as mqtt
        from core.itar_connect import mqtt_client

        # ITAR mode: one lookup, public refused, connected to the checked address.
        client = mqtt_client(
            host, port,
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"odin-test-{int(time.time())}",
            protocol=mqtt.MQTTv311
        )

        if username:
            client.username_pw_set(username, password)
        if use_tls:
            client.tls_set()

        # connect() only opens the socket; the broker answers in CONNACK.
        answered = threading.Event()
        outcome = {}
        def on_connect(_client_, _userdata, _flags, reason_code, _properties=None):
            outcome["refused"] = reason_code.is_failure
            answered.set()
        client.on_connect = on_connect
        if client.connect(host, port, keepalive=10) != mqtt.MQTT_ERR_SUCCESS:
            return {"success": False, "message": "MQTT connection could not be established"}
        client.loop_start()
        if not answered.wait(timeout=_CONNACK_WAIT_SECONDS):
            return {"success": False, "message": "MQTT broker did not answer"}
        if outcome["refused"]:
            return {"success": False, "message": "MQTT broker refused the connection"}

        # Publish a test message
        topic = f"{topic_prefix.rstrip('/')}/test"
        result = client.publish(topic, json.dumps({
            "source": "odin",
            "message": "Connection test successful",
            "timestamp": time.time(),
        }), qos=0)

        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            return {"success": False, "message": "MQTT test publication failed"}
        result.wait_for_publish(timeout=5)
        if not result.is_published():
            return {"success": False, "message": "MQTT test publication timed out"}

        return {"success": True, "message": f"Connected and published test to {topic}"}

    except Exception:
        return {"success": False, "message": "MQTT connection test failed. Check broker settings and connectivity."}
    finally:
        # The diagnostic already waited for the broker, or setup failed.
        _stop_client(client, wait_for_connack=False)


def invalidate_cache():
    """Force config reload on next publish."""
    global _config_cache, _config_ts
    _config_cache = None
    _config_ts = 0
    # Also disconnect so next publish reconnects with new settings
    disconnect()


# ---------------------------------------------------------------------------
# Event bus integration
# ---------------------------------------------------------------------------

def _on_printer_state_changed(event) -> None:
    """Republish printer telemetry when state changes."""
    data = event.data
    printer_id = data.get("printer_id")
    printer_name = data.get("printer_name", f"printer_{printer_id}")
    if printer_id is not None:
        telemetry = {k: v for k, v in data.items() if k not in ("printer_id", "printer_name")}
        republish_telemetry(printer_id, printer_name, telemetry)


def _printer_topic_name(printer_id):
    """printers.name — the same name the monitors publish status under."""
    if printer_id is None:
        return None
    try:
        with engine.connect() as conn:
            return conn.execute(text("SELECT name FROM printers WHERE id = :id"), {"id": printer_id}).scalar()
    except Exception:
        log.debug("Printer name lookup for MQTT job topic failed")
        return None


def _on_job_event(event) -> None:
    """Republish job lifecycle events under the printer's status topic name."""
    if _get_config() is None:
        return  # republish disabled: no printer-name lookup
    data = event.data
    printer_id = data.get("printer_id")
    printer_name = data.get("printer_name") or _printer_topic_name(printer_id) or f"printer_{printer_id}"
    job_event_name = event.event_type.split(".")[-1]  # "started", "completed", "failed"
    republish_job(printer_id, printer_name, job_event_name, data)


def _on_alert_dispatched(event) -> None:
    """Republish alert notifications."""
    from modules.notifications.alert_policy import OPT_IN_TYPES
    if event.data.get("alert_type") in OPT_IN_TYPES or event.data.get("_skip_mqtt") or _get_config() is None:
        return  # republish disabled: no alert-scope or quiet-hours reads
    data = event.data
    # Alert MQTT is external delivery; in-app events remain live during quiet hours.
    try:
        from sqlalchemy.orm import Session
        from core.db import concrete_engine
        from modules.notifications.recipient_policy import resolve_alert_scope
        from modules.notifications.quiet_hours import critical_bypasses_quiet_hours, should_suppress_notification
        with Session(bind=concrete_engine(engine)) as db:
            _, org_id = resolve_alert_scope(db, printer_id=data.get("printer_id"),
                                           job_id=data.get("job_id"), spool_id=data.get("spool_id"))
            if data.get("printer_ids"):
                from core.recipient_policy import outage_available
                if not outage_available(db, data["printer_ids"], org_id):
                    return
            if should_suppress_notification(org_id=org_id, db=db) and not critical_bypasses_quiet_hours(data.get("severity"), org_id, db):
                return
    except Exception:
        log.warning("MQTT alert scope or suppression check failed; delivery refused")
        return
    republish_alert(
        alert_type=data.get("alert_type", ""),
        severity=data.get("severity", "info"),
        title=data.get("title", ""),
        message=data.get("message", ""),
        printer_id=data.get("printer_id"),
        printer_name=data.get("printer_name"),
        job_id=data.get("job_id"),
    )


def register_subscribers(bus) -> None:
    """
    Register mqtt_republish handlers on the event bus.

    Called from modules/notifications/__init__.py register_subscribers().
    """
    from core import events as ev

    bus.subscribe(ev.PRINTER_STATE_CHANGED, _on_printer_state_changed)
    bus.subscribe(ev.PRINTER_CONNECTED, _on_printer_state_changed)
    bus.subscribe(ev.PRINTER_DISCONNECTED, _on_printer_state_changed)
    bus.subscribe(ev.JOB_STARTED, _on_job_event)
    bus.subscribe(ev.JOB_COMPLETED, _on_job_event)
    bus.subscribe(ev.JOB_FAILED, _on_job_event)
    bus.subscribe("notifications.alert_dispatched", _on_alert_dispatched)
    log.debug("mqtt_republish subscribed to event bus")
