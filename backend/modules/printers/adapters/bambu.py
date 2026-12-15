"""
Bambu Lab Printer Adapter — LEGACY, scheduled for deletion.

Replaced by `backend/modules/printers/telemetry/bambu/` (V2 pipeline):
- Telemetry reads → `BambuTelemetryAdapter` + `BambuV2StatusView`
- Commands → `BambuCommandAdapter`
- Short-lived sessions → `telemetry.bambu.session.read_status_once` /
  `run_command`

This file continues to run as the fallback when `ODIN_TELEMETRY_V2=0`
(the current default). All 10 historical callsites now have a
flag-gated branch. Once the operator flips the default to `1`, soaks in
staging, and validates on a live Bambu, follow
`backend/modules/printers/telemetry/CUTOVER.md` to delete this file.

Until then: DO NOT add new uses of `BambuPrinter`. Use the V2 module.

--- original docstring ---

Connects to Bambu printers via local MQTT for:
- Status monitoring (idle, printing, error)
- Print progress (%, time remaining)
- AMS filament state
- Starting/stopping prints

Works with X1C, X1, P1P, P1S, A1, A1 Mini (any printer with LAN access)

Usage:
    from bambu_adapter import BambuPrinter
    
    printer = BambuPrinter(
        ip="YOUR_PRINTER_IP",
        serial="YOUR_SERIAL_NUMBER",
        access_code="YOUR_ACCESS_CODE"
    )
    
    printer.connect()
    status = printer.get_status()
    print(status)
    printer.disconnect()
"""

import json
import logging
import warnings

# One-shot deprecation warning on first import. Fires in dev + CI
# but only appears once per process. Silences in production under
# pytest's -W filter or Python's `-W ignore::DeprecationWarning` if
# operators prefer. The underlying code still runs.
warnings.warn(
    "adapters.bambu.BambuPrinter is deprecated — V2 adapter "
    "(backend/modules/printers/telemetry/bambu/) replaces it. "
    "See telemetry/CUTOVER.md for the delete checklist.",
    DeprecationWarning,
    stacklevel=2,
)
import ssl
import time
import threading
from typing import Optional, Dict, Any, Callable
from datetime import datetime
from core.tray_grams import receipt_time, tray_grams
from dataclasses import dataclass, field
from enum import Enum
import paho.mqtt.client as mqtt


log = logging.getLogger("bambu_adapter")

class PrinterState(str, Enum):
    """Printer state enumeration."""
    IDLE = "idle"
    PRINTING = "printing"
    PAUSED = "paused"
    ERROR = "error"
    OFFLINE = "offline"
    UNKNOWN = "unknown"


@dataclass
class AMSSlot:
    """Represents a single AMS filament slot."""
    slot_number: int
    filament_type: str = ""
    color: str = ""
    color_hex: str = ""
    # RRGGBB, or None when the report carries no colour (see ams_identity.reported_color).
    reported_color_hex: Optional[str] = None
    remaining_percent: Optional[int] = None
    rfid_tag: str = ""  # Bambu RFID tag_uid
    tray_uuid: str = ""
    tray_id_name: str = ""
    sub_brand: str = ""  # e.g., "PLA Galaxy", "PETG HF"
    empty: bool = True
    exists: Optional[bool] = None
    preset: str = ""
    remain_g: Optional[int] = None
    tray_weight: Optional[int] = None
    grams_observed_at: Optional[datetime] = None


@dataclass 
class PrinterStatus:
    """Current printer status."""
    state: PrinterState = PrinterState.UNKNOWN
    print_progress: int = 0  # 0-100
    layer_current: int = 0
    layer_total: int = 0
    time_remaining_minutes: int = 0
    current_file: str = ""
    bed_temp: float = 0.0
    bed_target: float = 0.0
    nozzle_temp: float = 0.0
    nozzle_target: float = 0.0
    fan_speed: int = 0
    ams_slots: list = field(default_factory=list)
    error_message: str = ""
    raw_data: Dict = field(default_factory=dict)
    mqtt_retained: Optional[bool] = None
    printer_type: str = ""  # e.g. "X1C", "BL-P001" — raw value from MQTT printer_type field
    mqtt_received_at: Optional[float] = None
    # The latest packet may be unrelated to the cached trays or their model.
    ams_model_fresh: bool = False
    # Unit capacity survives intervening status deltas, including units with no tray details.
    ams_counts: dict = field(default_factory=lambda: {"ams_slots": 0, "ams_ht_slots": 0})


class BambuPrinter:
    """
    Bambu Lab printer interface via local MQTT.
    
    The printer runs an MQTT broker on port 8883 (TLS).
    Authentication uses the printer's serial number and access code.
    """
    
    MQTT_PORT = 8883
    MQTT_TIMEOUT = 10
    FTPS_PORT = 990
    
    def __init__(
        self,
        ip: str,
        serial: str,
        access_code: str,
        on_status_update: Optional[Callable[[PrinterStatus], None]] = None,
        client_id: Optional[str] = None,
        on_connection_change: Optional[Callable[[], None]] = None,
        on_product_name: Optional[Callable[[str, Optional[bool]], None]] = None,
        printer_id: Optional[int] = None,
        *, allow_print_start: bool = False, h3c: bool = False,
    ):
        """
        Initialize Bambu printer connection.

        Args:
            ip: Printer IP address
            serial: Printer serial number (e.g., "00M00A000000000")
            access_code: Access code from printer screen (e.g., "12345678")
            on_status_update: Optional callback for real-time status updates
            on_connection_change: Invalidate monitor evidence on connect/disconnect,
                       including automatic Paho reconnects of this adapter.
            client_id: MQTT client ID (default: printfarm_{serial}). Use a
                       unique value for command connections to avoid colliding
                       with the monitor daemon's persistent connection.
        """
        self.printer_id = printer_id
        self._allow_print_start = allow_print_start
        self._configured_h3c = h3c
        self.ip = ip
        self.serial = serial
        self.access_code = access_code
        self.on_status_update = on_status_update
        self.on_connection_change = on_connection_change
        self.on_product_name = on_product_name
        self._client_id = client_id or f"printfarm_{serial}"
        
        self._client: Optional[mqtt.Client] = None
        self._connected = False
        # Why the last connect() failed (modules.printers.connection_reasons), or None.
        self.connect_failure: Optional[str] = None
        self._status = PrinterStatus()
        self._model_fresh = False
        # Keep the tool reading across reconnects without carrying over model evidence for commands.
        self._p3c_tool = False
        self._lock = threading.Lock()
        
        # MQTT topics for this printer
        self._topic_report = f"device/{serial}/report"
        self._topic_request = f"device/{serial}/request"
    
    def connect(self) -> bool:
        """
        Connect to printer MQTT broker.
        
        Returns:
            True if connected successfully
        """
        self.connect_failure = None
        self.connect_detail = None
        try:
            # Create MQTT client
            self._client = mqtt.Client(
                client_id=self._client_id,
                protocol=mqtt.MQTTv311
            )
            
            # Set credentials (username is "bblp", password is access code)
            self._client.username_pw_set("bblp", self.access_code)
            
            # Configure TLS (Bambu uses self-signed certs)
            self._client.tls_set(cert_reqs=ssl.CERT_NONE)
            self._client.tls_insecure_set(True)
            
            # Set callbacks
            self._client.on_connect = self._on_connect
            self._client.on_message = self._on_message
            self._client.on_disconnect = self._on_disconnect
            if self._configured_h3c:
                from modules.printers.telemetry.bambu.project_reply import ProjectReplies
                self._client.project_replies = ProjectReplies(self._client, self._lock)
            
            # Connect
            # Policy-validated IP literal: no DNS rebinding on connect/reconnect.
            from core.webhook_utils import device_connect_ip
            self._client.connect(device_connect_ip(self.ip, self.MQTT_PORT), self.MQTT_PORT, keepalive=60)
            self._client.loop_start()
            
            # Wait for connection
            timeout = time.time() + self.MQTT_TIMEOUT
            while not self._connected and time.time() < timeout:
                time.sleep(0.1)
            
            if not self._connected:
                self._abandon_client()
                return False
            return True
            
        except Exception as e:
            print("Printer connection could not be established")
            from modules.printers.connection_reasons import reason_for_exception
            self.connect_failure = reason_for_exception(e)
            if self._configured_h3c:
                from modules.printers.connection_reasons import transport_error_detail
                self.connect_detail = transport_error_detail(e)
            self._abandon_client()
            self._status.state = PrinterState.OFFLINE
            return False

    def _abandon_client(self):
        """A failed connect must not leave paho's loop running.

        loop_start() reconnects on its own. Without this, every timed-out
        connect left a client retrying forever; enough of them fill a Bambu
        printer's few MQTT/TLS slots and every later handshake stalls.
        """
        client, self._client = self._client, None
        self._connected = False
        if client is None:
            return
        try:
            client.disconnect()
        except Exception:
            pass
        try:
            client.loop_stop()
        except Exception:
            pass
        # A reconnect can complete while loop_stop() joins; close what it made.
        try:
            sock = client.socket()
            if sock is not None:
                sock.close()
        except Exception:
            pass
        self._connected = False
    
    def disconnect(self):
        """Disconnect from printer."""
        if self._client:
            try:
                self._client.disconnect()
            finally:
                # Always stop/join the owned network loop, even if disconnect fails.
                # Propagate cleanup uncertainty rather than report a clean sender.
                self._client.loop_stop()
                self._connected = False
    
    def get_status(self) -> PrinterStatus:
        """Get current printer status."""
        with self._lock:
            return self._status
    
    def request_full_status(self) -> bool:
        """Request a full status update and the model identity from the printer.

        Called from paho's on_connect callback, so it must never wait for the
        broker: a blocking wait_for_publish there stalls the network loop and
        delays every command issued right after connect. Both requests are
        queued without waiting; rc failures are logged.
        """
        if not self._connected:
            return False
        # pushall: complete state. get_version: the model is only reported in
        # its reply (info.module[name=ota].product_name).
        pushed = self._publish_nowait({"pushing": {"sequence_id": "0", "command": "pushall"}})
        versioned = self._publish_nowait({"info": {"sequence_id": "0", "command": "get_version"}})
        return pushed and versioned
    
    def pause_print(self) -> bool:
        """Pause current print."""
        if not self._connected:
            return False
        payload = {
            "print": {
                "sequence_id": "0",
                "command": "pause"
            }
        }
        return self._publish(payload)

    def resume_print(self) -> bool:
        """Resume paused print."""
        if not self._connected:
            return False
        payload = {
            "print": {
                "sequence_id": "0",
                "command": "resume"
            }
        }
        return self._publish(payload)
    
    def stop_print(self) -> bool:
        """Stop/cancel current print."""
        if not self._connected:
            return False
        
        payload = {
            "print": {
                "sequence_id": "0",
                "command": "stop"
            }
        }
        return self._publish(payload)
    
    def send_gcode(self, gcode: str) -> bool:
        """
        Send raw G-code to printer.
        
        Args:
            gcode: G-code command(s), can be multiline
        """
        return self._send_gcode(gcode)
    
    def set_bed_temp(self, temp: int) -> bool:
        """Set bed temperature."""
        return self._send_gcode(f"M140 S{temp}")
    
    def set_nozzle_temp(self, temp: int) -> bool:
        """Set nozzle temperature."""
        return self._send_gcode(f"M104 S{temp}")
    
    def turn_light_on(self) -> bool:
        """Turn chamber light on."""
        return self._send_gcode("M355 S1")
    
    def turn_light_off(self) -> bool:
        """Turn chamber light off."""
        return self._send_gcode("M355 S0")

    def set_fan_speed(self, fan: str, speed: int) -> bool:
        """Set fan speed via G-code M106.

        Args:
            fan: 'part_cooling' (P1), 'auxiliary' (P2), or 'chamber' (P3)
            speed: 0-255
        """
        fan_map = {"part_cooling": 1, "auxiliary": 2, "chamber": 3}
        p = fan_map.get(fan)
        if p is None:
            return False
        speed = max(0, min(255, speed))
        return self._send_gcode(f"M106 P{p} S{speed}")

    def refresh_ams_rfid(self) -> bool:
        """Trigger AMS RFID re-read for all trays."""
        if not self._connected:
            return False
        payload = {
            "print": {
                "sequence_id": "0",
                "command": "ams_change_filament",
                "target": 255,  # 255 = trigger re-read without changing
                "curr_temp": 0,
                "tar_temp": 0
            }
        }
        return self._publish(payload)

    def set_ams_filament(self, ams_id: int, slot_id: int, material: str,
                         color: str, k_factor: float = 0.0) -> bool:
        """Configure an AMS slot's filament settings via MQTT.

        Args:
            ams_id: AMS unit index (0-based)
            slot_id: Tray index within the AMS (0-3)
            material: Filament type string (e.g., 'PLA', 'PETG')
            color: Hex color without # (e.g., 'FF5500FF')
            k_factor: Pressure advance K-factor
        """
        if not self._connected:
            return False
        # Pad color to 8 hex chars (RRGGBBAA) if needed
        color = color.lstrip("#")
        if len(color) == 6:
            color = color + "FF"
        tray_id = ams_id * 4 + slot_id
        payload = {
            "print": {
                "sequence_id": "0",
                "command": "ams_filament_setting",
                "ams_id": ams_id,
                "tray_id": tray_id,
                "tray_info_idx": material,
                "tray_color": color.upper(),
                "nozzle_temp_min": 190,
                "nozzle_temp_max": 240,
                "tray_type": material,
                "setting_id": "",
                "k": k_factor
            }
        }
        return self._publish(payload)

    def clear_print_errors(self) -> bool:
        """Clear HMS/print errors on the printer."""
        if not self._connected:
            return False
        payload = {
            "print": {
                "sequence_id": "0",
                "command": "clean_print_error"
            }
        }
        return self._publish(payload)

    def skip_objects(self, object_ids: list) -> bool:
        """Skip objects during an active print.

        Args:
            object_ids: identify_id values from Metadata/slice_info.config.
        """
        if not self._connected:
            return False
        payload = {
            "print": {
                "sequence_id": "0",
                "command": "skip_objects",
                "obj_list": [int(oid) for oid in object_ids]
            }
        }
        return self._publish(payload)

    def set_print_speed(self, speed_level: int) -> bool:
        """Set print speed profile.

        Args:
            speed_level: 1=Silent, 2=Standard, 3=Sport, 4=Ludicrous
        """
        if not self._connected:
            return False
        if speed_level not in (1, 2, 3, 4):
            return False
        payload = {
            "print": {
                "sequence_id": "0",
                "command": "print_speed",
                "param": str(speed_level)
            }
        }
        return self._publish(payload)

    def upload_file(self, local_path: str, remote_filename: str = None) -> "UploadResult":
        """Upload a .3mf file to the printer via implicit FTPS (port 990).

        The printer must be reachable at self.ip. No MQTT connection is required.
        Upload uses passive mode. The file lands in the printer's root FTP directory.

        Args:
            local_path: Absolute path to the local .3mf file.
            remote_filename: Name to store on the printer (default: basename of local_path).

        Returns:
            An UploadResult, truthy only if the upload completed without error.
        """
        from modules.printers.telemetry.bambu.ftp_upload import upload_file

        # A truthy UploadResult, so dispatch can tell where a failure happened.
        return upload_file(self.ip, self.access_code, local_path, remote_filename,
                           **({"detailed_errors": True} if getattr(self, "_configured_h3c", False) else {}))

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
        """Send MQTT command to start printing an uploaded .3mf file.

        The file must already exist on the printer (uploaded via upload_file).
        Requires an active MQTT connection (call connect() first).

        Args:
            remote_filename: Filename on the printer (as passed to upload_file).
            plate_num: Plate number inside the .3mf to print (default 1).
            use_ams: Whether to use the AMS for filament feeding (default True).
            bed_leveling: Whether to run auto bed leveling before print (default True).
            timelapse: Whether to record a timelapse (default False).

        Returns:
            True if the MQTT command was published and acknowledged.
        """
        if not self._connected:
            if h3c:
                from modules.printers.telemetry.bambu.project_reply import ProjectNotSent
                raise ProjectNotSent("MQTT disconnected before the H3C start command.")
            return False

        subtask_name = remote_filename.replace('.3mf', '')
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
            from modules.printers.telemetry.bambu.project_reply import publish_project
            return publish_project(self._client, self._topic_report, self._publish, payload)
        return self._publish(payload)

    # ============== Private Methods ==============
    
    def _on_connect(self, client, userdata, flags, rc):
        """MQTT connect callback."""
        if client is not self._client:
            return  # an abandoned client's late CONNACK
        if rc == 0:
            self._status.printer_type = ""  # Model evidence belongs to this MQTT connection.
            self._model_fresh = self._status.ams_model_fresh = False
            self._connected = True
            if self.on_connection_change:
                self.on_connection_change()
            # Subscribe to printer reports
            client.subscribe(self._topic_report)
            # Request initial status
            self.request_full_status()
        else:
            print(f"Connection failed with code: {rc}")
            from modules.printers.connection_reasons import reason_for_mqtt_refusal
            self.connect_failure = reason_for_mqtt_refusal(rc)
            self.connect_detail = f'MQTT CONNACK {rc}'
            self._status.state = PrinterState.OFFLINE
    
    def _on_disconnect(self, client, userdata, rc):
        """MQTT disconnect callback."""
        self._connected = False
        with self._lock:
            self._status.state = PrinterState.OFFLINE
        if self.on_connection_change:
            self.on_connection_change()
    
    def _on_message(self, client, userdata, msg):
        """MQTT message callback - parse printer status updates."""
        try:
            received_at = time.time()
            payload = json.loads(msg.payload.decode())
            retained = getattr(msg, "retain", None)
            self._parse_status(payload, received_at=received_at, mqtt_retained=retained if type(retained) is bool else None)
        except json.JSONDecodeError:
            pass
        except Exception as e:
            print(f"Error parsing message: {e}")
    
    def _parse_status(self, payload: Dict, *, mqtt_retained=None, received_at=None):
        """Parse printer status from MQTT payload."""
        with self._lock:
            self._status.raw_data = payload
            self._status.mqtt_received_at = received_at
            self._status.mqtt_retained = mqtt_retained if type(mqtt_retained) is bool else None
            
            # Model identity: real printers report it only in the get_version
            # reply (info.module[name=ota].product_name), never in print.
            from modules.printers.monitors.mqtt_telemetry import ota_product_name
            from modules.printers.printer_models import BAMBU_MODEL_IDS, bambu_model_name, p3c_serial
            product = ota_product_name(payload.get("info"))
            print_data = payload.get("print") or {}
            raw_pt = print_data.get("printer_type", "")
            if product or raw_pt:
                self._model_fresh = self._status.mqtt_retained is False
                model = bambu_model_name(raw_pt or product)
                if self._model_fresh and not p3c_serial(self.serial) and model in BAMBU_MODEL_IDS.values():
                    if self._p3c_tool and model != 'P3C':
                        self._status.nozzle_target = 0.0
                    self._p3c_tool = model == 'P3C'
            if product:
                self._status.printer_type = product
                if self.on_product_name:
                    self.on_product_name(product, self._status.mqtt_retained)

            # Get the print section if present
            if not print_data:
                return
            
            # Parse printer state
            gcode_state = print_data.get("gcode_state", "").upper()
            if gcode_state == "IDLE":
                self._status.state = PrinterState.IDLE
            elif gcode_state in ("RUNNING", "PREPARE"):
                self._status.state = PrinterState.PRINTING
            elif gcode_state == "PAUSE":
                self._status.state = PrinterState.PAUSED
            elif gcode_state in ("FAILED", "FINISH"):
                self._status.state = PrinterState.IDLE
            else:
                self._status.state = PrinterState.UNKNOWN
            
            # Parse progress
            self._status.print_progress = print_data.get("mc_percent", 0)
            self._status.layer_current = print_data.get("layer_num", 0)
            self._status.layer_total = print_data.get("total_layer_num", 0)
            self._status.time_remaining_minutes = print_data.get("mc_remaining_time", 0)
            self._status.current_file = print_data.get("gcode_file", "")
            
            # Parse temperatures
            self._status.bed_temp = print_data.get("bed_temper", 0.0)
            self._status.bed_target = print_data.get("bed_target_temper", 0.0)
            self._status.nozzle_temp = print_data.get("nozzle_temper", 0.0)
            if self._p3c_tool or p3c_serial(self.serial):
                from modules.printers.monitors.mqtt_telemetry import p3c_temperatures
                temperatures = p3c_temperatures(print_data)
                if temperatures:
                    self._status.nozzle_temp, target = temperatures
                    if target is not None:
                        self._status.nozzle_target = target
            else:
                self._status.nozzle_target = print_data.get("nozzle_target_temper", 0.0)

            # Parse fan
            self._status.fan_speed = print_data.get("cooling_fan_speed", 0)

            # Capture printer_type (model code) from MQTT
            if raw_pt:
                self._status.printer_type = raw_pt

            # Parse AMS state
            ams_data = print_data.get("ams", {})
            if ams_data:
                self._status.ams_model_fresh = self._model_fresh and self._status.mqtt_retained is False
                self._parse_ams(ams_data)

            # Check for errors
            if print_data.get("print_error", 0) != 0:
                self._status.state = PrinterState.ERROR
                self._status.error_message = str(print_data.get("print_error"))
            
            # Callback if registered
            if self.on_status_update:
                self.on_status_update(self._status)
    
    def _parse_ams(self, ams_data: Dict):
        """Parse AMS filament slot data."""
        self._status.ams_slots = []
        
        ams_units = ams_data.get("ams", [])
        from modules.printers.telemetry.bambu.ams_identity import (
            ams_connection_counts, ams_trays_by_slot, is_rfid_tag, reported_color, tray_exists,
        )
        
        from modules.printers.telemetry.validators import coerce_int_or_raise

        from modules.printers.printer_models import rack_layout
        layout = rack_layout(self._status.printer_type, getattr(self, 'serial', None))
        read_weight = not layout or layout.model != 'P3C'
        for slot_num, tray in ams_trays_by_slot(ams_units, layout=layout):
            remaining = None
            if read_weight and tray.get("remain") is not None:
                try:
                    remaining = coerce_int_or_raise(tray["remain"])
                except ValueError:
                    # Unknown telemetry is not a measured empty spool.
                    remaining = None
            if not (is_rfid_tag(tray.get('tag_uid')) or is_rfid_tag(tray.get('tray_uuid'))) or remaining is None or not 0 <= remaining <= 100:
                remaining = None
            exists = tray_exists(ams_data.get("tray_exist_bits"), slot_num, layout=layout)
            grams, nominal = tray_grams(tray) if read_weight and exists is not False else (None, None)
            slot = AMSSlot(
                slot_number=slot_num,
                filament_type=tray.get("tray_type", ""),
                color=tray.get("tray_color", ""),
                color_hex=tray.get("tray_color", "")[:6] if tray.get("tray_color") else "",
                reported_color_hex=reported_color(tray),
                remain_g=grams, tray_weight=nominal,
                grams_observed_at=receipt_time(self._status.mqtt_received_at) if grams is not None else None,
                remaining_percent=remaining,
                empty=tray.get("tray_type", "") == "" or exists is False,
                exists=exists,
                preset=tray.get("tray_info_idx") or "",
                rfid_tag=tray.get("tag_uid", ""),
                tray_uuid=tray.get("tray_uuid") or "",
                tray_id_name=tray.get("tray_id_name") or "",
                sub_brand=tray.get("tray_sub_brands", "")
            )
            self._status.ams_slots.append(slot)
        self._status.ams_counts = ams_connection_counts(
            ams_units, (slot.slot_number for slot in self._status.ams_slots), layout=layout)

    def _send_gcode(self, gcode: str) -> bool:
        """Send G-code command to printer."""
        if not self._connected:
            return False
        
        payload = {
            "print": {
                "sequence_id": "0",
                "command": "gcode_line",
                "param": gcode
            }
        }
        return self._publish(payload)
    
    def _known_h3c(self):
        from modules.printers.printer_models import identified_h3c
        return identified_h3c(dict(model='H3C' if self._configured_h3c else None,
                                   reported_model=self._status.printer_type, serial=self.serial))

    def _publish_nowait(self, payload: Dict) -> bool:
        """Queue a publish without waiting for the broker (safe in paho callbacks)."""
        if not self._client or not self._connected:
            return False
        try:
            from modules.printers.printer_models import stored_rack_refusal
            known_h3c = self._known_h3c()
            if stored_rack_refusal(self.printer_id, host=self.ip, serial=self.serial, known_h3c=known_h3c,
                                   reported_model=self._status.printer_type, payload=payload):
                return False
            result = self._client.publish(self._topic_request, json.dumps(payload))
        except Exception:
            log.warning("Bambu request could not be queued: %s", next(iter(payload), "?"), exc_info=True)
            return False
        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            log.warning("Bambu request was not queued (rc=%s): %s", result.rc, next(iter(payload), "?"))
            return False
        return True

    def _publish(self, payload: Dict) -> bool:
        """Publish message to printer and wait for broker acknowledgement."""
        if not self._client or not self._connected:
            return False

        try:
            from modules.printers.printer_models import stored_rack_refusal
            known_h3c = self._known_h3c()
            if stored_rack_refusal(self.printer_id, host=self.ip, serial=self.serial, known_h3c=known_h3c,
                                   reported_model=self._status.printer_type, payload=payload, allow_print_start=self._allow_print_start):
                return False
            result = self._client.publish(
                self._topic_request,
                json.dumps(payload)
            )
            if result.rc != mqtt.MQTT_ERR_SUCCESS:
                return False
            # Block until the broker ACKs delivery (up to 5s)
            result.wait_for_publish(timeout=5)
            return result.is_published()
        except Exception as e:
            print(f"Publish error: {e}")
            return False


# ============== Convenience Functions ==============

def test_connection(ip: str, serial: str, access_code: str) -> Dict[str, Any]:
    """
    Test connection to a Bambu printer.
    
    Returns dict with connection status and basic info.
    """
    printer = BambuPrinter(ip, serial, access_code)
    
    result = {
        "success": False,
        "ip": ip,
        "serial": serial,
        "state": "offline",
        "error": None
    }
    
    try:
        if printer.connect():
            time.sleep(2)  # Wait for status update
            status = printer.get_status()
            result["success"] = True
            result["state"] = status.state.value
            result["bed_temp"] = status.bed_temp
            result["nozzle_temp"] = status.nozzle_temp
            result["ams_slots"] = len(status.ams_slots)
        else:
            result["error"] = "Connection failed - check IP, serial, and access code"
    except Exception as e:
        result["error"] = str(e)
    finally:
        printer.disconnect()
    
    return result


# ============== CLI Test ==============

if __name__ == "__main__":
    # Test with your printer details
    PRINTER_IP = "YOUR_PRINTER_IP"
    SERIAL = "YOUR_SERIAL_NUMBER"
    ACCESS_CODE = "YOUR_ACCESS_CODE"
    
    print(f"Connecting to Bambu printer at {PRINTER_IP}...")
    
    result = test_connection(PRINTER_IP, SERIAL, ACCESS_CODE)
    
    if result["success"]:
        print(f"✓ Connected!")
        print(f"  State: {result['state']}")
        print(f"  Bed temp: {result['bed_temp']}°C")
        print(f"  Nozzle temp: {result['nozzle_temp']}°C")
        print(f"  AMS slots: {result['ams_slots']}")
    else:
        print(f"✗ Connection failed: {result['error']}")
