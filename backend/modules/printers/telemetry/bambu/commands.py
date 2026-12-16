"""Bambu command-plane adapter — publishes to `device/<serial>/request`.

Commands publish to the same topic and return broker acceptance. Tray
settings use explicit preset/temperature fields and local tray IDs; callers
that need printer acceptance use the bounded tray_setting reply session.

This adapter is **separate** from the telemetry adapter:
- Telemetry (read) → subscribe to `device/<serial>/report`, parse, emit events.
- Commands (write) → publish to `device/<serial>/request`, return ACK bool.

Separating them keeps each half simple. A printer uses both adapters,
each over its own paho client (Bambu's MQTT broker supports multiple
connections from the same credentials).

File-upload commands (FTPS-based `upload_file`) are NOT in scope of
this MQTT adapter — they use port 990 + FTP protocol. A separate
`BambuFileTransfer` helper lives elsewhere; this class is MQTT-only.
"""
from __future__ import annotations

import json
import logging
import ssl
import threading
import time
from typing import Any, Callable, Optional

import paho.mqtt.client as mqtt

from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig

logger = logging.getLogger(__name__)


class BambuCommandAdapter:
    """Sends control commands to a Bambu printer over MQTT.

    Lifecycle:
        cmd = BambuCommandAdapter(config)
        cmd.start()
        cmd.send_gcode("M105")
        cmd.pause_print()
        cmd.stop()
    """

    # Testing hook — tests inject a FakeMqttClient via monkeypatch.
    _client_factory: Callable[[], mqtt.Client] = staticmethod(
        lambda: mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            protocol=mqtt.MQTTv311,
        )
    )

    PUBLISH_TIMEOUT_SEC = 5.0

    def __init__(self, config: BambuAdapterConfig):
        self._config = config
        self._client: Optional[mqtt.Client] = None
        self._connected = False
        self._lock = threading.Lock()
        self.connect_refusal = None

    # ---- Lifecycle ----

    def start(self) -> None:
        if self._client is not None:
            raise RuntimeError("command adapter already started")
        client = self._client_factory()
        # Retain ownership before setup/connect can partially start a client.
        # The session's finally must be able to stop it on every exit path.
        self._client = client
        self.connect_refusal = None
        if self._config.access_code:
            client.username_pw_set(self._config.username, self._config.access_code)
        if self._config.use_tls:
            tls = ssl.create_default_context()
            tls.check_hostname = False
            tls.verify_mode = ssl.CERT_NONE
            client.tls_set_context(tls)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        if self._config.h3c:
            from modules.printers.telemetry.bambu.project_reply import ProjectReplies
            client.project_replies = ProjectReplies(client, self._lock)
        # Policy-validated IP literal (no rebinding on connect or reconnect).
        from core.webhook_utils import device_connect_ip
        client.connect(device_connect_ip(self._config.host, self._config.port), self._config.port, keepalive=60)
        client.loop_start()

    def stop(self) -> None:
        if self._client is None:
            return
        try:
            self._client.disconnect()
        finally:
            self._client.loop_stop()
            self._client = None
            self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code == 0 or (hasattr(reason_code, "value") and reason_code.value == 0):
            self._connected = True
            logger.info("bambu command adapter connected: printer=%s", self._config.printer_id)
        else:
            self.connect_refusal = getattr(reason_code, 'value', reason_code)
            logger.warning(
                "bambu command adapter connect failed: printer=%s rc=%s",
                self._config.printer_id, reason_code,
            )

    def _on_disconnect(self, client, userdata, *args, **kwargs):
        self._connected = False

    # ---- Publish core ----

    def _publish(self, payload: dict[str, Any]) -> bool:
        """Publish a command payload to `device/<serial>/request` and wait
        for broker ACK. Byte-identical in semantics to legacy's `_publish`.
        """
        if self._client is None or not self._connected:
            return False
        try:
            from modules.printers.printer_models import stored_rack_refusal
            row_id = self._config.printer_row_id
            if row_id is None and str(self._config.printer_id).isdecimal():
                row_id = int(self._config.printer_id)
            if stored_rack_refusal(row_id, host=self._config.host, serial=self._config.serial, payload=payload,
                                   known_h3c=self._config.h3c, allow_print_start=self._config.allow_print_start):
                return False
            return self._publish_checked(payload)
        except Exception:
            logger.exception("bambu command check failed: printer=%s", self._config.printer_id)
            return False

    def _publish_checked(self, payload: dict[str, Any]) -> bool:
        """Send after checking the printer model, once per command or tray batch."""
        if self._client is None or not self._connected:
            return False
        try:
            result = self._client.publish(
                self._config.topic_request,
                json.dumps(payload),
            )
            if result.rc != mqtt.MQTT_ERR_SUCCESS:
                return False
            result.wait_for_publish(timeout=self.PUBLISH_TIMEOUT_SEC)
            return result.is_published()
        except Exception:
            logger.exception("bambu command publish error: printer=%s", self._config.printer_id)
            return False

    # ---- Command surface — byte-equivalent to legacy ----

    def request_full_status(self) -> bool:
        """Request `pushall` state dump. Matches legacy payload."""
        return self._publish({
            "pushing": {"sequence_id": "0", "command": "pushall"}
        })

    def pause_print(self) -> bool:
        return self._publish({
            "print": {"sequence_id": "0", "command": "pause"}
        })

    def resume_print(self) -> bool:
        return self._publish({
            "print": {"sequence_id": "0", "command": "resume"}
        })

    def stop_print(self) -> bool:
        return self._publish({
            "print": {"sequence_id": "0", "command": "stop"}
        })

    def send_gcode(self, gcode: str) -> bool:
        """Send raw G-code. Matches legacy `_send_gcode` / `send_gcode`."""
        return self._publish({
            "print": {
                "sequence_id": "0",
                "command": "gcode_line",
                "param": gcode,
            }
        })

    def set_bed_temp(self, temp: int) -> bool:
        return self.send_gcode(f"M140 S{temp}")

    def set_nozzle_temp(self, temp: int) -> bool:
        return self.send_gcode(f"M104 S{temp}")

    def turn_light_on(self) -> bool:
        return self.send_gcode("M355 S1")

    def turn_light_off(self) -> bool:
        return self.send_gcode("M355 S0")

    def set_chamber_light(self, on: bool) -> bool:
        """Toggle the chamber light via Bambu's native `system.ledctrl`
        command — not via gcode. Used by the /printers/{id}/toggle-lights
        route; byte-equivalent to what legacy publishes there."""
        return self._publish({
            "system": {
                "sequence_id": "0",
                "command": "ledctrl",
                "led_node": "chamber_light",
                "led_mode": "on" if on else "off",
            }
        })

    def set_fan_speed(self, fan: str, speed: int) -> bool:
        """Set fan via M106. `fan` in {"part_cooling", "auxiliary", "chamber"}."""
        fan_map = {"part_cooling": 1, "auxiliary": 2, "chamber": 3}
        p = fan_map.get(fan)
        if p is None:
            return False
        speed = max(0, min(255, speed))
        return self.send_gcode(f"M106 P{p} S{speed}")

    def set_ams_filament(
        self,
        ams_id: int,
        slot_id: int,
        preset_id: str,
        material: str,
        color: str,
        nozzle_temp_min: int,
        nozzle_temp_max: int,
    ) -> bool:
        """Configure an AMS slot using the reported preset and opaque RGB colour."""
        color = color.lstrip("#")[:6] + "FF"
        tray_id = slot_id
        return self._publish({
            "print": {
                "sequence_id": "0",
                "command": "ams_filament_setting",
                "ams_id": ams_id,
                "tray_id": tray_id,
                "tray_info_idx": preset_id,
                "tray_color": color.upper(),
                "nozzle_temp_min": nozzle_temp_min,
                "nozzle_temp_max": nozzle_temp_max,
                "tray_type": material,
                "setting_id": "",
            }
        })

    def clear_print_errors(self) -> bool:
        return self._publish({
            "print": {"sequence_id": "0", "command": "clean_print_error"}
        })

    def skip_objects(self, object_ids: list[int]) -> bool:
        """Skip identify_id values from Metadata/slice_info.config."""
        return self._publish({
            "print": {
                "sequence_id": "0",
                "command": "skip_objects",
                "obj_list": [int(oid) for oid in object_ids],
            }
        })

    def set_print_speed(self, speed_level: int) -> bool:
        """1=Silent, 2=Standard, 3=Sport, 4=Ludicrous."""
        if speed_level not in (1, 2, 3, 4):
            return False
        return self._publish({
            "print": {
                "sequence_id": "0",
                "command": "print_speed",
                "param": str(speed_level),
            }
        })

    def start_print(
        self,
        remote_filename: str,
        plate_num: int = 1,
        use_ams: bool = True,
        bed_leveling: bool = True,
        timelapse: bool = False,
        ams_mapping: Optional[list[int]] = None,
        h3c: bool = False,
        external_feed_ids: Optional[dict] = None,
    ) -> bool:
        """Start a print of an already-uploaded .3mf file.

        `sequence_id` is dynamic (legacy uses `str(int(time.time()) % 100000)`).
        Matching that exactly keeps the payload byte-equivalent when tested
        at a fixed wall-clock moment.
        """
        subtask_name = remote_filename.replace(".3mf", "")
        payload = {
            "print": {
                "sequence_id": str(int(time.time()) % 100000),
                "command": "project_file",
                "param": f"Metadata/plate_{plate_num}.gcode",
                "subtask_name": subtask_name,
                "url": f"ftp:///{remote_filename}",
                "bed_type": "auto",
                "timelapse": timelapse,
                "bed_leveling": bed_leveling,
                "flow_cali": False,
                "vibration_cali": True,
                "layer_inspect": False,
                "use_ams": use_ams,
                "profile_id": "0",
                "project_id": "0",
                "subtask_id": "0",
                "task_id": "0",
            }
        }
        if ams_mapping is not None:
            from modules.printers.telemetry.bambu.ams_identity import print_mapping_fields
            # The start gate's accepted snapshot names each externally fed position's id.
            payload["print"].update(print_mapping_fields(ams_mapping, h3c=h3c, external_feed_ids=external_feed_ids))
        if h3c:
            from modules.printers.telemetry.bambu.project_reply import ProjectNotSent, publish_project
            if not self._connected or self._client is None:
                raise ProjectNotSent("MQTT disconnected before the H3C start command.")
            return publish_project(self._client, self._config.topic_report, self._publish, payload)
        return self._publish(payload)
