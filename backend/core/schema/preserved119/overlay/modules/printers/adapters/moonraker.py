"""
O.D.I.N. — Moonraker Adapter

Connects to Klipper printers via Moonraker REST API for:
- Status monitoring (idle, printing, error, paused)
- Print progress (%, layers, time remaining)
- Temperature monitoring (bed, extruder, chamber)
- Fan speed, speed/flow factors
- MMU/ACE filament slot state
- Filament runout sensor detection
- Nozzle diameter from config
- Job control (start, pause, resume, cancel)
- Webcam URL discovery

Tested with:
- Anycubic Kobra S1 running Rinkhals (Moonraker on port 80)

Works with any Moonraker-compatible printer:
- Voron, Creality K1/K2, modded Enders, etc.

Usage:
    from moonraker_adapter import MoonrakerPrinter

    printer = MoonrakerPrinter(host="YOUR_PRINTER_IP", port=80)
    if printer.connect():
        status = printer.get_status()
        print(status)
        printer.disconnect()
"""

import json
import os
import time
import logging
from typing import Optional, Dict, Any, List, Literal
from dataclasses import dataclass, field
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from urllib.request import Request
# Moonraker API transport validates and pins device requests, without redirects or proxies.
from core.webhook_utils import device_urlopen as urlopen
from urllib.error import URLError, HTTPError
from urllib.parse import urlencode, urlsplit

import anyio
import httpcore
from fastapi import HTTPException
from core.webhook_utils import DeviceDestinationBlocked, DeviceHostUnresolved
from modules.printers.camera_relay import _allowed_content_type
from modules.printers.camera_urls import DifferentCameraHost, validated_discovery_url
from modules.printers.connection_reasons import reason_for_exception, reason_for_http_status
from modules.printers.moonraker_webcam import WebcamResult, choose_webcam, webcam_candidates
from modules.printers.services import camera_address_refusal
from modules.printers.parsing.moonraker import parse_status as parse_moonraker_status

log = logging.getLogger("moonraker_adapter")


# A socket timeout is per read. A slow status response or name lookup must
# still let the command return pending at its wall-clock deadline.
STATUS_POLL_INTERVAL = 3  # seconds between status queries
_control_reads = ThreadPoolExecutor(max_workers=8, thread_name_prefix="moonraker-confirm")


class _WebcamBackend(httpcore.AnyIOBackend):
    """Keep the listed HTTP authority and TLS name while dialing the Moonraker peer."""

    def __init__(self, answering_ip):
        self.answering_ip = answering_ip

    async def connect_tcp(self, host, port, **kwargs):
        return await super().connect_tcp(self.answering_ip, port, **kwargs)


async def _probe_webcam(url, authority, answering_ip):
    from core.itar import enforce_request_destination

    def validate():
        cleaned = validated_discovery_url(url, authority, answering_ip=answering_ip)
        if cleaned.startswith(("http://", "https://")):
            # urllib also requires non-ASCII request targets to be percent-encoded.
            cleaned.encode("ascii")
            enforce_request_destination(cleaned)
        return cleaned

    with anyio.fail_after(3):
        # DNS can block. A late policy result cannot start a connection after cancellation.
        cleaned = await anyio.to_thread.run_sync(validate, abandon_on_cancel=True)
        if cleaned.startswith(("rtsp://", "rtsps://")):
            return cleaned
        async with httpcore.AsyncConnectionPool(network_backend=_WebcamBackend(answering_ip)) as pool:
            async with pool.stream("GET", cleaned) as response:
                content_type = next((v.decode("latin-1") for k, v in response.headers if k.lower() == b"content-type"), "")
                if response.status == 200 and _allowed_content_type(content_type):
                    return cleaned
    return None


@dataclass(frozen=True)
class ControlReply:
    outcome: Literal["accepted", "rejected", "unreachable", "no_reply"]
    status: Optional[int] = None
    error: str = ""


def control_confirmed(action, status):
    state = status.raw_print_state
    if action == "pause":
        return state == "paused"
    if action == "resume":
        return state == "printing"
    if action != "stop" or state not in ("cancelled", "standby", "complete", "error"):
        return False
    # Moonraker retains the last filename after cancel. An active SD file is
    # different from that historical name. An error alone need not end a file.
    disk = status.raw_data.get("virtual_sdcard") or {}
    if disk.get("is_active") is True:
        return False
    return state != "error" or disk.get("is_active") is False or not status.filename


class MoonrakerState(str, Enum):
    """Printer state from Moonraker."""
    READY = "ready"
    PRINTING = "printing"
    PAUSED = "paused"
    ERROR = "error"
    STANDBY = "standby"
    STARTUP = "startup"
    SHUTDOWN = "shutdown"
    DISCONNECTED = "disconnected"
    UNKNOWN = "unknown"


# Map Moonraker states to our internal states used by the dashboard/monitor
MOONRAKER_TO_INTERNAL_STATE = {
    MoonrakerState.READY: "IDLE",
    MoonrakerState.PRINTING: "RUNNING",
    MoonrakerState.PAUSED: "PAUSE",
    MoonrakerState.ERROR: "FAILED",
    MoonrakerState.STANDBY: "IDLE",
    MoonrakerState.STARTUP: "IDLE",
    MoonrakerState.SHUTDOWN: "IDLE",
    MoonrakerState.DISCONNECTED: "OFFLINE",
    MoonrakerState.UNKNOWN: "UNKNOWN",
}


@dataclass
class MoonrakerFilamentSlot:
    """Single filament slot (MMU gate)."""
    gate: int
    material: str = ""
    color_hex: str = ""
    loaded: bool = False
    # Raw Happy Hare gate_status: -1 unknown, 0 empty, 1 available, 2 from buffer.
    gate_status: Optional[int] = None
    name: str = ""
    temperature: int = 0


@dataclass
class MoonrakerStatus:
    """Complete printer status snapshot."""
    state: MoonrakerState = MoonrakerState.DISCONNECTED
    internal_state: str = "OFFLINE"

    # Temperatures
    bed_temp: float = 0.0
    bed_target: float = 0.0
    nozzle_temp: float = 0.0
    nozzle_target: float = 0.0
    chamber_temp: Optional[float] = None

    # Fan & motion
    fan_speed: int = 0           # 0-100 (converted from Klipper's 0.0-1.0)
    speed_factor: float = 1.0   # gcode_move speed multiplier
    extrude_factor: float = 1.0 # gcode_move extrusion multiplier

    # Nozzle config (cached from configfile)
    nozzle_diameter: Optional[float] = None

    # Filament sensor
    filament_detected: Optional[bool] = None  # None = no sensor

    # Print progress
    filename: str = ""
    progress_percent: float = 0.0
    current_layer: int = 0
    total_layers: int = 0
    print_duration: float = 0.0
    total_duration: Optional[float] = None  # wall time since the printer started this print, pauses included
    filament_used_mm: float = 0.0

    # Error message (from webhooks.state_message on error)
    error_message: str = ""
    raw_print_state: str = "unknown"

    # Printer info
    device_type: str = ""
    klippy_state: str = ""

    # Filament slots (MMU/ACE)
    filament_slots: List[MoonrakerFilamentSlot] = field(default_factory=list)
    feeding_slot: Optional[int] = None
    feeding_slot_known: bool = False

    # Environment sensors (temp sensors associated with MMU/enclosure)
    environment_sensors: Dict[str, float] = field(default_factory=dict)

    # Webcam
    webcam_stream_url: str = ""
    webcam_snapshot_url: str = ""

    ace_status: Optional[Dict[str, Any]] = None

    # Raw data for debugging
    raw_data: Dict[str, Any] = field(default_factory=dict)


class MoonrakerPrinter:
    """
    Client for Moonraker REST API.
    
    Handles all communication with a single Moonraker-based printer.
    No persistent connection needed — each call is a simple HTTP request.
    """
    
    # Sensor name patterns that indicate MMU/enclosure environment
    _ENV_SENSOR_KEYWORDS = ("ace", "mmu", "dryer", "drybox", "enclosure", "chamber", "filament_box")

    def __init__(self, host: str, port: int = 80, api_key: str = "", *, model=None, machine_type=None):
        from modules.printers.dispatch_support import is_kobra_s1
        self.is_kobra_s1 = is_kobra_s1(dict(api_type='moonraker', model=model, machine_type=machine_type))
        self.last_upload_busy = False
        self.last_failure = None
        self.host = host
        self.port = port
        self.api_key = api_key
        authority = host if ":" not in host or host.startswith("[") else f"[{host}]"
        self.authority = f"{authority}:{port}" if port != 80 else authority
        self.base_url = f"http://{self.authority}"
        self._connected = False
        self._device_type = ""
        self.webcam = WebcamResult()
        self._nozzle_diameter: Optional[float] = None
        # Discovered optional objects (populated on connect)
        self._temperature_sensors: List[str] = []   # e.g. ["temperature_sensor chamber"]
        self._env_sensors: List[str] = []            # subset of above matching enclosure keywords
        self._filament_sensors: List[str] = []       # filament_switch_sensor / filament_motion_sensor
        self._has_fan: bool = False
    
    # ==================== Connection ====================
    
    def connect(self) -> bool:
        """Test connection to Moonraker and cache printer info."""
        try:
            info = self._get("/server/info")
            if not info or "result" not in info:
                log.error(f"Invalid response from {self.host}")
                return False
            
            result = info["result"]
            if not result.get("klippy_connected"):
                log.warning(f"{self.host}: Klippy not connected")
                return False
            
            self.refresh_printer_info()

            # Discover available objects (sensors, fans, etc.)
            self._discover_objects()

            # Cache nozzle diameter from config (one-time)
            self._cache_nozzle_diameter()

            # Cache webcam URLs
            self._discover_webcam()

            self._connected = True
            log.info(f"Connected to {self._device_type or 'Moonraker'} at {self.host}")
            return True
            
        except Exception as e:
            log.error(f"Failed to connect to {self.host}: {e}")
            return False
    
    def refresh_printer_info(self):
        """Klipper's version is distinct from Moonraker's /server/info."""
        self.firmware_version = None
        reply = self._get("/printer/info")
        info = reply.get("result") if isinstance(reply, dict) else None
        if isinstance(info, dict):
            self._device_type = info.get("device_type", self._device_type)
            self.firmware_version = info.get("software_version")

    def disconnect(self):
        """No persistent connection to close, just mark disconnected."""
        self._connected = False
        log.info(f"Disconnected from {self.host}")
    
    @property
    def connected(self) -> bool:
        return self._connected
    
    # ==================== Object Discovery ====================

    def _discover_objects(self):
        """Query available Klipper objects and cache sensor/fan names."""
        try:
            data = self._get("/printer/objects/list")
            if not data or "result" not in data:
                return
            objects = data["result"].get("objects", [])

            self._has_fan = "fan" in objects
            self._temperature_sensors = [o for o in objects if o.startswith("temperature_sensor ")]
            self._filament_sensors = [
                o for o in objects
                if o.startswith("filament_switch_sensor ") or o.startswith("filament_motion_sensor ")
            ]

            # Identify environment sensors (MMU/enclosure/dryer)
            self._env_sensors = [
                s for s in self._temperature_sensors
                if any(kw in s.lower() for kw in self._ENV_SENSOR_KEYWORDS)
            ]

            discovered = []
            if self._has_fan:
                discovered.append("fan")
            if self._temperature_sensors:
                discovered.append(f"{len(self._temperature_sensors)} temp sensor(s)")
            if self._env_sensors:
                discovered.append(f"env: {', '.join(s.split(' ', 1)[1] for s in self._env_sensors)}")
            if self._filament_sensors:
                discovered.append(f"{len(self._filament_sensors)} filament sensor(s)")
            if discovered:
                log.info(f"Discovered objects on {self.host}: {', '.join(discovered)}")
        except Exception as e:
            log.warning(f"Object discovery failed on {self.host}: {e}")

    def _cache_nozzle_diameter(self):
        """Read nozzle diameter from Klipper config (one-time on connect)."""
        try:
            data = self._get("/printer/objects/query?configfile")
            if data and "result" in data:
                cfg = data["result"].get("status", {}).get("configfile", {})
                settings = cfg.get("settings", {})
                extruder_cfg = settings.get("extruder", {})
                nozzle = extruder_cfg.get("nozzle_diameter")
                if nozzle is not None:
                    self._nozzle_diameter = float(nozzle)
                    log.info(f"Nozzle diameter from config: {self._nozzle_diameter}mm")
        except Exception as e:
            log.debug(f"Could not read nozzle diameter: {e}")

    # ==================== Status ====================
    
    def get_status(self, *, timeout=None) -> MoonrakerStatus:
        """Get complete printer status in one call."""
        status = MoonrakerStatus()
        status.device_type = self._device_type
        status.webcam_stream_url = self.webcam.stream
        status.webcam_snapshot_url = self.webcam.snapshot
        objects = [
            "heater_bed",
            "extruder",
            "print_stats",
            "display_status",
            "idle_timeout",
            "mmu",
            "virtual_sdcard",
            "gcode_move",
            "webhooks",
        ]
        if self.is_kobra_s1:
            objects.append("filament_hub")
        if self._has_fan:
            objects.append("fan")
        objects.extend(self._temperature_sensors)
        objects.extend(self._filament_sensors)
        from urllib.parse import quote
        query = "&".join(quote(obj, safe="") for obj in objects)
        try:
            path = f"/printer/objects/query?{query}"
            data = self._get(path) if timeout is None else self._get(path, timeout=timeout)
            if not data or "result" not in data:
                return status
            result = data["result"]["status"]
            parsed = parse_moonraker_status(
                result,
                temperature_sensors=self._temperature_sensors,
                environment_sensors=self._env_sensors,
                filament_sensors=self._filament_sensors,
            )
            for name, value in parsed.items():
                if name == "state":
                    status.state = MoonrakerState(value)
                elif hasattr(status, name):
                    setattr(status, name, value)
            mmu = result.get("mmu", {})
            if self.is_kobra_s1:
                from modules.printers.kobra_s1 import normalize_print_stats
                stats = result.get('print_stats') if isinstance(result.get('print_stats'), dict) else {}
                status.internal_state, status.filename = normalize_print_stats(stats.get('state'), status.filename, status.internal_state)
            hub = result.get('filament_hub')
            if self.is_kobra_s1 and isinstance(hub, dict) and hub.get('filament_hubs'):
                from modules.printers.kobra_s1 import ace_feeding_slot, parse_ace
                status.ace_status = parse_ace(hub)
                status.feeding_slot = ace_feeding_slot(status.ace_status)
                status.feeding_slot_known = status.ace_status['current_filament'] is not None
                status.filament_slots = [MoonrakerFilamentSlot(gate=s['index'], material=s['type'],
                    color_hex=s['color_hex'] or '', loaded=s['usable'], gate_status=1 if s['usable'] else -1)
                    for s in status.ace_status['slots']]
                if status.ace_status['temperature'] is not None:
                    status.environment_sensors['ACE'] = status.ace_status['temperature']
            elif self.is_kobra_s1:
                pass  # No ACE report this poll: nothing is known, so nothing is written or usable.
            elif mmu and mmu.get("enabled"):
                status.filament_slots = self._parse_mmu_slots(mmu)
                gate, filament = mmu.get("gate"), mmu.get("filament")
                if type(gate) is int and isinstance(filament, str):
                    status.feeding_slot_known = True
                    if filament == "Loaded" and 0 <= gate < len(status.filament_slots):
                        status.feeding_slot = gate + 1
            status.nozzle_diameter = self._nozzle_diameter
        except Exception as e:
            log.error(f"Failed to get status from {self.host}: {e}")
            status.state = MoonrakerState.DISCONNECTED
            status.internal_state = "OFFLINE"
        return status
    
    def _parse_mmu_slots(self, mmu: Dict) -> List[MoonrakerFilamentSlot]:
        """Parse MMU/ACE gate data into filament slots."""
        slots = []
        num_gates = mmu.get("num_gates", 0)
        # Malformed telemetry must never drive an unbounded loop/allocation.
        if type(num_gates) is not int or not 0 <= num_gates <= 64:
            return []
        
        gate_status = mmu.get("gate_status", [])
        gate_material = mmu.get("gate_material", [])
        gate_color = mmu.get("gate_color", [])
        gate_names = mmu.get("gate_filament_name", [])
        gate_temps = mmu.get("gate_temperature", [])
        
        for i in range(num_gates):
            slot = MoonrakerFilamentSlot(
                gate=i,
                material=gate_material[i] if i < len(gate_material) else "",
                color_hex=gate_color[i] if i < len(gate_color) else "",
                loaded=gate_status[i] == 1 if i < len(gate_status) else False,
                gate_status=gate_status[i] if i < len(gate_status) and type(gate_status[i]) is int else None,
                name=gate_names[i] if i < len(gate_names) else "",
                temperature=gate_temps[i] if i < len(gate_temps) else 0,
            )
            slots.append(slot)
        
        return slots
    
    # ==================== Job Control ====================
    
    def upload_file(self, local_path: str, remote_filename: str = None) -> bool:
        """Upload a .gcode file to Moonraker's gcodes folder via multipart POST.

        Args:
            local_path: Absolute path to the local .gcode file.
            remote_filename: Name to store on the printer (default: basename).

        Returns:
            True if the upload completed successfully (HTTP 201).
        """
        from core.webhook_utils import device_request

        self.last_upload_busy = False
        if remote_filename is None:
            remote_filename = os.path.basename(local_path)

        url = f"{self.base_url}/server/files/upload"
        headers = {}
        if self.api_key:
            headers["X-Api-Key"] = self.api_key

        try:
            from modules.printers.adapters.multipart_stream import MultipartFileStream
            with open(local_path, "rb") as f:
                stream = MultipartFileStream(
                    fields=(("root", "gcodes"),),
                    file_field="file",
                    filename=remote_filename,
                    fileobj=f,
                    file_content_type="application/octet-stream",
                )
                resp = device_request(
                    "POST", url,
                    data=stream,
                    headers={**headers, "Content-Type": stream.content_type},
                    timeout=120,
                )
            if resp.status_code in (200, 201):
                log.info(f"Uploaded {remote_filename} to Moonraker at {self.host}")
                return True
            if resp.status_code == 409:
                self.last_upload_busy = True
                return False
            log.error(f"Moonraker upload returned {resp.status_code}: {resp.text[:200]}")
            return False
        except Exception as e:
            log.error(f"Moonraker upload failed ({self.host}): {e}")
            return False

    def device_file_identity(self, filename):
        """Hash the complete device copy, including Rinkhals' upload edits."""
        import hashlib
        from urllib.parse import quote
        from modules.printers.kobra_s1 import S1Refusal, safe_path, parse_header, require_start_metadata
        from core.itar import enforce_request_destination
        url = self.base_url + '/server/files/gcodes/' + quote(safe_path(filename))
        enforce_request_destination(url)
        headers = {'X-Api-Key': self.api_key} if self.api_key else {}
        def read():
            digest, size, prefix = hashlib.md5(usedforsecurity=False), 0, b''
            with urlopen(Request(url, headers=headers), timeout=120) as response:
                declared = response.headers.get('Content-Length')
                for block in iter(lambda: response.read(128 * 1024), b''):
                    digest.update(block)
                    size += len(block)
                    if len(prefix) < 256 * 1024:
                        prefix += block[:256 * 1024 - len(prefix)]
            # http.client returns a short read without an error when a server closes early.
            if declared is None or not str(declared).isdigit() or int(declared) != size:
                raise S1Refusal('s1_device_file_incomplete', 'Device file read did not match its declared size')
            return digest.hexdigest(), size, prefix
        md5, size, prefix = read()
        # Rinkhals patches uploads. A file still changing would start with a stale md5.
        if read()[:2] != (md5, size):
            raise S1Refusal('s1_device_file_changed', 'Device file changed while it was being read')
        text = prefix.decode('utf-8', 'replace')
        require_start_metadata(text)
        return dict(path=filename, md5=md5, size=size, filaments=parse_header(text))

    def start_print(self, filename: str) -> bool:
        """Start printing a file already on the printer."""
        from modules.printers.dispatch_support import is_kobra_s1
        if self.is_kobra_s1 or is_kobra_s1(dict(api_type='moonraker', model=self._device_type)):
            return False
        # Identity can be unset (generic Klipper printers often have no model), so
        # Rinkhals' ACE object also forbids a plain start; an unreadable answer refuses.
        probe = self._get("/printer/objects/query?filament_hub")
        status = probe.get("result", {}).get("status") if isinstance(probe, dict) else None
        if not isinstance(status, dict) or "filament_hub" in status:
            return False
        try:
            resp = self._post(f"/printer/print/start?filename={filename}")
            return resp is not None
        except Exception as e:
            log.error(f"Failed to start print: {e}")
            return False
    
    def post_control(self, action: str) -> ControlReply:
        """Send once. Only a proven pre-send failure is safe to retry."""
        from core.itar import ItarOutboundBlocked, enforce_request_destination
        from core.webhook_utils import DeviceConnectFailed, DeviceDestinationBlocked
        from http.client import HTTPException, InvalidURL
        path = {"pause": "pause", "resume": "resume", "stop": "cancel"}[action]
        url = f"{self.base_url}/printer/print/{path}"
        try:
            enforce_request_destination(url)
            req = Request(url, data=b"", method="POST", headers={"Content-Type": "application/json"})
            if self.api_key:
                req.add_header("X-Api-Key", self.api_key)
            with urlopen(req, timeout=5, classify_connect=True) as response:  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- policy-validated and pinned device opener
                return ControlReply("accepted", response.status)
        except HTTPError as exc:
            with exc:
                try:
                    error = exc.read(1024).decode("utf-8", errors="replace")
                    try:
                        error = json.loads(error)["error"]["message"]
                    except (KeyError, TypeError, ValueError):
                        pass
                except (OSError, HTTPException):
                    error = ""
                from core.log_redaction import redact_text
                error = str(error or exc.reason)
                if self.api_key:
                    error = error.replace(self.api_key, "[redacted]")
                return ControlReply("rejected", exc.code, redact_text(error)[:256])
        except (DeviceConnectFailed, DeviceDestinationBlocked, ItarOutboundBlocked, InvalidURL):
            return ControlReply("unreachable")
        except (OSError, HTTPException, ValueError):
            # Includes URLError from writing headers and disconnects while
            # reading the status line. The peer may already have acted.
            return ControlReply("no_reply")

    def run_control(self, action):
        reply = self.post_control(action)
        confirmed = False
        self.resume_paused_at = None
        if reply.outcome in ("accepted", "no_reply"):
            deadline = time.monotonic() + (8 if action == "pause" else 3)
            while (remaining := deadline - time.monotonic()) > 0:
                read = _control_reads.submit(self.get_status, timeout=min(5, remaining))
                try:
                    status = read.result(timeout=remaining)
                except TimeoutError:
                    read.cancel()  # Only status reads go through the pool.
                    break
                if action == "resume" and status.raw_print_state == "paused":
                    self.resume_paused_at = datetime.now(timezone.utc)
                if time.monotonic() <= deadline and control_confirmed(action, status):
                    confirmed = True
                    break
                time.sleep(min(STATUS_POLL_INTERVAL, max(0, deadline - time.monotonic())))
        self.last_control = (reply, confirmed)
        return reply.outcome == "accepted" or confirmed

    def pause_print(self) -> bool:
        return self.run_control("pause")

    def resume_print(self) -> bool:
        return self.run_control("resume")

    def cancel_print(self) -> bool:
        return self.run_control("stop")

    # ==================== Webcam ====================
    
    def _discover_webcam(self):
        self.webcam = self.discover_webcam()
        return self.webcam

    def discover_webcam(self):
        """Read the webcam list and prove the HTTP stream before offering it."""
        from core.itar import ItarOutboundBlocked

        try:
            data, answering_ip = self._get("/server/webcams/list", include_peer=True)
            cams = data["result"]["webcams"]
            if not isinstance(cams, list):
                raise ValueError
        except DeviceHostUnresolved:
            return WebcamResult(reason="printer_unreachable")
        except (DeviceDestinationBlocked, ItarOutboundBlocked):
            return WebcamResult(reason="blocked_by_policy")
        except (OSError, ValueError, KeyError, TypeError):
            return WebcamResult(reason="printer_unreachable")
        cam = choose_webcam(cams)
        if cam is None:
            return WebcamResult(reason="no_mjpeg_webcam" if cams else "no_webcam_listed")
        if not answering_ip:
            return WebcamResult(reason="not_same_host")
        listed = cam.get("stream_url")
        try:
            candidates = webcam_candidates(listed, self.host, self.port)
        except ValueError as exc:
            return WebcamResult(reason="blocked_by_policy", pickup_reason=camera_address_refusal(exc))
        try:
            snapshots = webcam_candidates(cam.get("snapshot_url"), self.host, self.port)
        except ValueError:
            snapshots = []
        legacy = None
        if self.port != 80 and isinstance(listed, str) and listed.startswith("/") and not listed.startswith("//"):
            legacy = self.base_url + listed
        reason = "no_answer"
        pickup_reason = None
        for index, url in enumerate(candidates):
            try:
                url = anyio.run(_probe_webcam, url, self.authority, answering_ip)
                if not url:
                    continue
                snapshot = snapshots[min(index, len(snapshots) - 1)] if snapshots else ""
                return WebcamResult(url, snapshot, legacy if legacy != url else None, answering_ip=answering_ip)
            except DifferentCameraHost as exc:
                return WebcamResult(reason="not_same_host", refused_host=urlsplit(url).hostname,
                                    pickup_reason=camera_address_refusal(exc))
            except DeviceHostUnresolved:
                continue
            except ValueError as exc:
                reason = "blocked_by_policy"
                pickup_reason = camera_address_refusal(exc)
            except (ItarOutboundBlocked, DeviceDestinationBlocked, HTTPException):
                reason = "blocked_by_policy"
            except (OSError, httpcore.NetworkError, httpcore.ProtocolError, httpcore.TimeoutException):
                continue
        return WebcamResult(snapshot=snapshots[0] if snapshots else "", reason=reason, pickup_reason=pickup_reason)

    def get_webcam_urls(self) -> Dict[str, str]:
        """Return cached webcam URLs."""
        return {
            "stream_url": self.webcam.stream,
            "snapshot_url": self.webcam.snapshot,
        }
    
    # ==================== G-code ====================
    
    def send_gcode(self, gcode: str) -> bool:
        """Send a G-code command to the printer."""
        try:
            resp = self._post("/printer/gcode/script", {"script": gcode})
            return resp is not None
        except Exception as e:
            log.error("Failed to send gcode: %s", type(e).__name__)
            return False
    
    # ==================== Job History ====================
    
    def get_job_history(self, limit: int = 20) -> List[Dict]:
        """Get print job history from Moonraker."""
        try:
            data = self._get(f"/server/history/list?limit={limit}")
            if data and "result" in data:
                return data["result"].get("jobs", [])
            return []
        except Exception as e:
            log.warning(f"Failed to get job history: {e}")
            return []
    
    # ==================== HTTP Helpers ====================
    
    def _get(self, path: str, timeout: int = 5, *, include_peer=False):
        from core.itar import ItarOutboundBlocked
        self.last_failure = None
        try:
            return self._read_json(path, timeout, include_peer=include_peer)
        except (DeviceDestinationBlocked, ItarOutboundBlocked) as exc:
            self.last_failure = reason_for_exception(exc)
            # Discovery distinguishes a policy refusal from an offline printer.
            if path == "/server/webcams/list":
                raise
        except HTTPError as exc:
            self.last_failure = reason_for_http_status(exc.code)
            exc.close()
        except Exception as exc:
            self.last_failure = reason_for_exception(exc.reason if isinstance(exc, URLError) else exc)
        log.warning("Moonraker request failed")
        return None

    def _read_json(self, path, timeout, *, include_peer=False):
        from core.itar import enforce_request_destination
        url = self.base_url + path
        enforce_request_destination(url)
        req = Request(url)
        if self.api_key:
            req.add_header("X-Api-Key", self.api_key)
        with urlopen(req, timeout=timeout) as resp:
            if include_peer:
                # urllib closes the response file after the final body byte.
                try:
                    peer = resp.fp.raw._sock.getpeername()[0]
                except (AttributeError, OSError):
                    peer = None
            payload = resp.read(2 * 1024 * 1024 + 1)
            if len(payload) > 2 * 1024 * 1024:
                raise ValueError("Moonraker response exceeds 2 MiB")
            data = json.loads(payload.decode())
            return (data, peer) if include_peer else data

    def _post(self, path: str, data: Dict = None, timeout: int = 10) -> Optional[Dict]:
        """POST request to Moonraker API."""
        url = f"{self.base_url}{path}"
        # v1.8.9 (codex pass 20): ITAR guard — same rationale as _get.
        try:
            from core.itar import enforce_request_destination, ItarOutboundBlocked
            enforce_request_destination(url)
        except ItarOutboundBlocked as exc:
            log.warning("moonraker: ITAR blocked %s: %s", url, exc)
            return None
        try:
            body = json.dumps(data).encode() if data else b""
            req = Request(url, data=body, method="POST")
            req.add_header("Content-Type", "application/json")
            if self.api_key:
                req.add_header("X-Api-Key", self.api_key)
            # urlopen is core.webhook_utils.device_urlopen: policy-validated,
            # pinned (no DNS rebinding), no redirects, no environment proxies.
            with urlopen(req, timeout=timeout) as resp:  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- verified safe — destination policy checked and pinned per request
                payload = resp.read(2 * 1024 * 1024 + 1)
                if len(payload) > 2 * 1024 * 1024:
                    raise ValueError("Moonraker response exceeds 2 MiB")
                return json.loads(payload.decode())
        except HTTPError as e:
            log.warning(f"HTTP {e.code} from {url}")
            return None
        except URLError as e:
            log.warning("Connection failed to %s: %s", url,
                        type(e).__name__ if path == "/printer/gcode/script" else e.reason)
            return None
        except Exception as e:
            log.warning("POST failed: %s - %s", url,
                        type(e).__name__ if path == "/printer/gcode/script" else e)
            return None
