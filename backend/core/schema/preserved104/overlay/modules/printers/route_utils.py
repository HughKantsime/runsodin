"""Shared utilities for printer route files.

These helpers are used by multiple printer route split files and by
external modules (e.g. system/routes.py imports _check_ssrf_blocklist).
"""

import fcntl
import logging
import os
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from urllib.parse import quote as urlquote

import yaml
from fastapi import HTTPException
from pydantic import BaseModel as PydanticBaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session
from typing import Optional

from core import license_lock
import core.crypto as crypto
from modules.printers.printer_models import identified_h3c, is_print_safety_command, rack_printer_refusal
from modules.printers.bambu_chamber_camera import (
    BAMBU_CHAMBER_CAMERA_MODELS, SOURCE as CHAMBER_CAMERA_SOURCE, chamber_source,
)

log = logging.getLogger("odin.api")

GO2RTC_CONFIG = os.environ.get("GO2RTC_CONFIG", "/app/go2rtc/go2rtc.yaml")

# go2rtc restart protection — prevents restart storms when multiple
# cameras trigger sync simultaneously (e.g. control room page load).
# Uses a file lock so it works across processes (monitors + backend).
_go2rtc_thread_lock = threading.Lock()
_GO2RTC_MIN_RESTART_INTERVAL = 10.0  # seconds
_GO2RTC_LOCKFILE = os.environ.get("GO2RTC_LOCKFILE", "/tmp/go2rtc_sync.lock")

# ====================================================================
# Inline Pydantic models shared across route files
# ====================================================================

class TestConnectionRequest(PydanticBaseModel):
    """Request body for testing printer connection."""
    api_type: str
    api_host: str
    serial: Optional[str] = None
    access_code: Optional[str] = None
    api_key: Optional[str] = None

# ====================================================================
# SSRF / URL Validation
# ====================================================================

_PROBE_DNS_SECONDS = 0.5
_PROBE_DNS_WORKERS = 4
_probe_dns = ThreadPoolExecutor(max_workers=_PROBE_DNS_WORKERS, thread_name_prefix='saved-printer-dns')


def check_saved_probe(db, host, resolved, api_type='bambu'):
    """Match locked endpoints across organizations without identifying the saved printer."""
    # Best effort: DNS can rotate before connect, and an unresolved saved name
    # cannot match a raw IP. Commands enforce the license on the saved record.
    if not license_lock.enabled():
        return
    from core.itar import _literal_address
    from core.webhook_utils import DeviceDestinationBlocked, device_destination_ips, normalize_hostname, split_device_host
    from modules.printers.models import Printer

    policy = license_lock.snapshot(db)
    if not policy.enforcing:
        return

    def refuse():
        log.warning('Printer command refused: license_printer_locked')
        raise license_lock.printer_lock_error(policy)

    def endpoint(value, protocol):
        name, port = split_device_host(value)
        # The MQTT and discovery clients use fixed ports even for host:port input.
        fixed = {'bambu': 8883, 'elegoo_cc2': 1883, 'anycubic_lan': 18910, 'elegoo': 3030}
        return normalize_hostname(name), fixed.get((protocol or 'bambu').lower(), port or 80)

    name, port = endpoint(host, api_type)
    targets = {name, *(normalize_hostname(ip) for ip in resolved)}
    rows = db.query(Printer.id, Printer.api_host, Printer.api_type).filter(
        Printer.is_active.is_(True), Printer.api_host.isnot(None))
    names = set()
    for row in rows:
        if license_lock.printer_allowed(policy, row.id):
            continue
        try:
            saved, saved_port = endpoint(row.api_host, row.api_type)
        except DeviceDestinationBlocked:
            continue
        if port != saved_port:
            continue
        address = _literal_address(saved)
        if saved in targets or (address is not None and str(address) in targets):
            refuse()
        if address is None:
            names.add(saved)

    # Check exact matches first. A slow lookup must not hide a faster match
    # or give each saved name a separate timeout.
    deadline = time.monotonic() + _PROBE_DNS_SECONDS
    pending = set()
    try:
        while (names or pending) and time.monotonic() < deadline:
            while names and len(pending) < _PROBE_DNS_WORKERS:
                pending.add(_probe_dns.submit(device_destination_ips, names.pop(), port))
            done, pending = wait(pending, timeout=deadline - time.monotonic(), return_when=FIRST_COMPLETED)
            for lookup in done:
                try:
                    if not targets.isdisjoint(normalize_hostname(ip) for ip in lookup.result()):
                        refuse()
                except DeviceDestinationBlocked:
                    continue
    finally:
        for lookup in pending:
            lookup.cancel()


def _check_ssrf_blocklist(host: str) -> list[str]:
    """Config-time device destination policy (printers, plugs, cameras).

    Delegates to core.webhook_utils.device_destination_ips: parses brackets
    and ports, resolves hostnames and numeric IPv4 forms, and rejects
    loopback, link-local, unspecified, multicast, metadata and IPv4-mapped
    forms of those. Private LAN ranges are allowed. Resolver errors are 400.
    """
    from core.webhook_utils import DeviceDestinationBlocked, ITAR_DEVICE_REFUSAL, device_destination_ips
    try:
        return device_destination_ips(host)
    except DeviceDestinationBlocked as exc:
        # Under ITAR mode say why; every other refusal keeps the generic message.
        # `from exc`: the connection test reads __cause__ to say why (blocked vs. unresolved).
        detail = ITAR_DEVICE_REFUSAL if str(exc) == ITAR_DEVICE_REFUSAL else "Invalid printer host"
        raise HTTPException(status_code=400, detail=detail) from exc

def pinned_device_get(client, url: str, **kwargs):
    """GET a device URL through the destination policy, pinned to its validated address.

    `client` is the httpx module or client; env proxies are bypassed so the
    pin cannot be sidestepped. A blocked destination raises
    core.webhook_utils.DeviceDestinationBlocked.
    """
    from core.webhook_utils import pinned_device_destination
    with pinned_device_destination(url):
        return client.get(url, trust_env=False, follow_redirects=False, **kwargs)

def prusalink_test_get(host: str, credential: Optional[str]):
    """Use the monitor's API-key / username|password convention, pinned to policy."""
    import httpx
    if credential and "|" in credential:
        username, password = credential.split("|", 1)
        options = {"auth": httpx.DigestAuth(username, password)}
    else:
        options = {"headers": {"X-Api-Key": credential}} if credential else {
            "auth": httpx.DigestAuth("maker", "")}
    return pinned_device_get(httpx, f"http://{host}/api/version", timeout=5, **options)

def octoprint_test_get(host: str, credential: Optional[str]):
    """GET /api/version with the application key, pinned to the device destination policy."""
    import httpx
    from modules.printers.adapters.octoprint import _origin
    origin = _origin(host, 80)  # the adapter's own parsing: host:port and bare IPv6 hosts
    if origin is None:
        raise ValueError("Invalid OctoPrint host")
    options = {"headers": {"X-Api-Key": credential}} if credential else {}
    return pinned_device_get(httpx, origin + "/api/version", timeout=5, **options)

from modules.printers.camera_urls import (
    _url_endpoint, _validate_camera_url, get_camera_url, effective_camera_url, split_url_userinfo,
    camera_url_has_credentials, sanitize_camera_url, masked_camera_url,
    camera_url_is_masked, resolve_masked_camera_url, CAMERA_CREDENTIAL_MASK,
    BAMBU_RTSPS_CAMERA_MODELS, _CAMERA_DIRECTIVE_RE, _CAMERA_SHELL_METACHAR_RE,
)

def _get_lan_ip():
    """Auto-detect LAN IP for WebRTC ICE candidates."""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None

GO2RTC_RTSP_SCHEMES = ("rtsp", "rtsps")

def go2rtc_stream_source(url, printer_id=None):
    """go2rtc source for a camera URL, or None when it must not be streamed.

    - RTSP/RTSPS: the camera host is resolved and validated with the device
      destination policy, and the validated IP literal replaces it, so go2rtc
      never resolves a name itself (no rebinding). Userinfo, port, path and
      query are kept. go2rtc does not verify RTSPS certificates (Bambu printers
      and most cameras are self-signed), so no hostname is needed for TLS.
    - HTTP(S) (MJPEG/snapshot): native JPEG bytes through ODIN's loopback
      relay (modules.printers.camera_relay), without an H.264 transcode.
      The relay fetches the camera pinned, without redirects or proxies,
      and rechecks its source per request. Needs printer_id.
    - Chamber marker: the same relay, with policy checked on every upstream connection.
    - UniFi Protect rtsps :7441 becomes rtspx without enableSrtp, as before.
    """
    import urllib.parse
    from core.webhook_utils import DeviceDestinationBlocked, device_connect_ip
    from modules.printers.camera_relay import RelayUrlRefused, relay_url
    if not isinstance(url, str) or not url.strip():
        return None
    if url == CHAMBER_CAMERA_SOURCE:
        if printer_id is None:
            return None
        try:
            return relay_url(printer_id)
        except RelayUrlRefused:
            return None  # ITAR mode: the relay address is not local; camera_relay logged why
    prefix, userinfo, rest = split_url_userinfo(url.strip())
    if prefix is not None and prefix[:-3].lower() in ("http", "https"):
        if printer_id is None:
            return None
        try:
            parsed = urllib.parse.urlsplit(url.strip())
            device_connect_ip(parsed.hostname or "", parsed.port)
        except (DeviceDestinationBlocked, ValueError):
            log.warning("Camera source host blocked by device policy; stream omitted")
            return None
        try:
            return relay_url(printer_id)
        except RelayUrlRefused:
            return None
    if prefix is None or prefix[:-3].lower() not in GO2RTC_RTSP_SCHEMES:
        return None
    scheme = prefix[:-3].lower()
    end = min([i for i in (rest.find('/'), rest.find('?'), rest.find('#')) if i >= 0] or [len(rest)])
    try:
        parsed = urllib.parse.urlsplit(f"{scheme}://{rest[:end]}")
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if not host:
        return None
    try:
        address = device_connect_ip(host, port or (322 if scheme == "rtsps" else 554))
    except DeviceDestinationBlocked:
        log.warning("Camera source host blocked by device policy; stream omitted")
        return None
    shown = f"[{address}]" if ":" in address else address
    source = f"{scheme}://" + (f"{userinfo}@" if userinfo is not None else "") + shown + (f":{port}" if port else "") + rest[end:]
    if scheme == "rtsps" and port == 7441:
        source = "rtspx://" + source[len("rtsps://"):]
        source = source.split("?enableSrtp")[0].split("&enableSrtp")[0]
    return source

def mjpeg_stream_name(printer_id: int) -> str:
    """go2rtc stream that serves a printer camera as MJPEG."""
    return f"printer_{printer_id}_mjpeg"

GO2RTC_RTSP_LISTEN = "127.0.0.1:8554"

def go2rtc_rtsp_credentials():
    """Per-boot go2rtc RTSP credentials, derived from the camera relay's per-boot secret
    (shared by every process that writes the go2rtc config)."""
    import hashlib
    import hmac
    from modules.printers.camera_relay import relay_secret
    password = hmac.new(relay_secret().encode(), b"go2rtc-rtsp", hashlib.sha256).hexdigest()
    return "odin", password

def go2rtc_rtsp_url(stream_name: str) -> str:
    """ODIN's own authenticated loopback URL for a go2rtc stream."""
    user, password = go2rtc_rtsp_credentials()
    return f"rtsp://{user}:{password}@{GO2RTC_RTSP_LISTEN}/{stream_name}"

def go2rtc_config_for(printers, lan_ip) -> dict:
    """The one go2rtc config builder. ``printers`` are active, camera-enabled rows
    (ORM objects or anything with id/api_type/api_host/api_key/camera_url/model).

    Every source comes from go2rtc_stream_source (validated IP literal for RTSP,
    the pinned loopback relay for HTTP), so go2rtc and ffmpeg never resolve or
    fetch a camera name themselves. The MJPEG variant for <img> consumers (OBS
    overlay) is the relay itself for HTTP cameras (it passes multipart/image
    bodies through) and an on-demand ffmpeg transcode of the main stream for RTSP.
    """
    from modules.printers.go2rtc_access import go2rtc_api_credentials, go2rtc_api_listen, go2rtc_is_remote
    rtsp_user, rtsp_password = go2rtc_rtsp_credentials()
    api_user, api_password = go2rtc_api_credentials()
    streams = {}
    for p in printers:
        source = go2rtc_stream_source(get_camera_url(p), p.id)
        if not source:
            continue
        streams[f"printer_{p.id}"] = source
        if source.startswith(("http://", "https://")):
            # The relay URL go2rtc_stream_source returned: one check of the relay address.
            streams[mjpeg_stream_name(p.id)] = source
        else:
            # go2rtc does not transcode H.264 for stream.mjpeg; an on-demand
            # ffmpeg variant (runs only while a consumer is attached) reads the
            # main stream from go2rtc's own loopback RTSP server, with its
            # per-boot credentials.
            streams[mjpeg_stream_name(p.id)] = f"ffmpeg:{go2rtc_rtsp_url(f'printer_{p.id}')}#video=mjpeg"
    if not lan_ip and not go2rtc_is_remote():
        # Beside go2rtc, this container's outbound address is go2rtc's. When go2rtc is its
        # own service it never is, and each writer (api, monitors) would advertise its own
        # address: only ODIN_HOST_IP / system_config host_ip is used then.
        lan_ip = _get_lan_ip()
    # An absent ice_servers key enables go2rtc's built-in public Google STUN.
    # Explicitly disable it in every mode, including ITAR.
    webrtc_config = {"listen": "0.0.0.0:8555", "ice_servers": []}
    if lan_ip:
        webrtc_config["candidates"] = [f"{lan_ip}:8555"]
    from core.remote_access import add_tailnet_candidate
    add_tailnet_candidate(webrtc_config)
    return {
        # Loopback beside the API (single container); the compose network when go2rtc is
        # its own service (ODIN_GO2RTC_API_URL), never published. Off loopback go2rtc
        # requires these per-boot credentials, so no other container can read a stream.
        "api": {"listen": go2rtc_api_listen(), "username": api_user, "password": api_password},
        # go2rtc's RTSP server re-serves every printer stream: loopback only, and
        # authenticated with per-boot credentials only ODIN's own sources carry.
        "rtsp": {"listen": GO2RTC_RTSP_LISTEN, "username": rtsp_user, "password": rtsp_password},
        "webrtc": webrtc_config,
        "streams": streams,
    }

def _build_go2rtc_config(db: Session) -> dict:
    """Build go2rtc config dict from current printer state."""
    from modules.printers.models import Printer
    printers = db.query(Printer).filter(Printer.is_active.is_(True), Printer.camera_enabled.is_(True)).all()
    lan_ip = os.environ.get("ODIN_HOST_IP")
    if not lan_ip:
        row = db.execute(text("SELECT value FROM system_config WHERE key = 'host_ip'")).fetchone()
        if row:
            lan_ip = row[0]
    config = go2rtc_config_for(printers, lan_ip)
    db.commit()
    return config

_go2rtc_retry_lock = threading.Lock()
_go2rtc_retry_timers = {}
_go2rtc_pending_configs = {}
_go2rtc_retry_workers = {}

def _go2rtc_read_state(path):
    import json
    try:
        with open(path + '.sync-state.json') as stream:
            state = json.load(stream)
        return state if isinstance(state, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}

def _go2rtc_revision(state):
    value = state.get('intent_revision', 0)
    return value if type(value) is int and value >= 0 else 0

def _go2rtc_atomic_write(path: str, content: str):
    """Replace sensitive configuration/state without exposing a partial file."""
    import tempfile
    fd, temporary = tempfile.mkstemp(prefix='.go2rtc-', dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

def _go2rtc_schedule_retry(path: str, lock_path: str, delay: float):
    """Coalesce local work; every worker reads latest disk state under flock."""
    with _go2rtc_retry_lock:
        if path in _go2rtc_retry_timers:
            return
        def retry():
            with _go2rtc_retry_lock:
                _go2rtc_retry_timers.pop(path, None)
                _go2rtc_retry_workers.setdefault(path, set()).add(threading.current_thread())
            try:
                _go2rtc_restart_with_lock(None, _path=path, _lock_path=lock_path)
            except Exception:
                log.warning('go2rtc deferred configuration sync failed')
                _go2rtc_schedule_retry(path, lock_path, max(_GO2RTC_MIN_RESTART_INTERVAL, 1.0))
            finally:
                with _go2rtc_retry_lock:
                    _go2rtc_retry_workers.get(path, set()).discard(threading.current_thread())
        timer = threading.Timer(max(delay, 0.01), retry)
        timer.daemon = True
        _go2rtc_retry_timers[path] = timer
        timer.start()

def _go2rtc_restart_with_lock(config: Optional[dict], *, force: bool = False, _path=None, _lock_path=None):
    """Persist desired configuration and eventually restart the latest version.

    A credential-free sidecar tracks the last successful fingerprint and restart
    attempt. Startup sync reconciles unfinished work after process replacement.
    """
    import hashlib
    import json
    import math
    path = _path or GO2RTC_CONFIG
    lock_path = _lock_path or _GO2RTC_LOCKFILE
    lockfd = None
    registered = False
    initial_revision = None
    try:
        initial_revision = _go2rtc_revision(_go2rtc_read_state(path))
        lockfd = open(lock_path, 'a')
        fcntl.flock(lockfd, fcntl.LOCK_EX)
        state_path = path + '.sync-state.json'
        state = _go2rtc_read_state(path)
        revision = _go2rtc_revision(state)
        with _go2rtc_retry_lock:
            if config is not None:
                _go2rtc_pending_configs[path] = (config, revision)
                registered = True
        if config is not None:
            # Every explicit request advances intent, including unchanged/ABA values.
            state['intent_revision'] = revision + 1
            _go2rtc_atomic_write(state_path, json.dumps(state))
            revision += 1
            with _go2rtc_retry_lock:
                _go2rtc_pending_configs[path] = (config, revision)
        with _go2rtc_retry_lock:
            pending = _go2rtc_pending_configs.get(path)
        try:
            with open(path) as stream:
                desired = yaml.safe_load(stream)
        except (FileNotFoundError, yaml.YAMLError):
            desired = None
        if pending is not None and pending[1] != revision:
            # Another process accepted a newer request after our failed write.
            with _go2rtc_retry_lock:
                _go2rtc_pending_configs.pop(path, None)
            pending = None
        if pending is not None:
            pending = pending[0]
            if desired != pending:
                _go2rtc_atomic_write(path, yaml.safe_dump(pending))
            desired = pending
            with _go2rtc_retry_lock:
                _go2rtc_pending_configs.pop(path, None)
        if desired is None:
            return
        os.chmod(path, 0o600)
        fingerprint = hashlib.sha256(yaml.safe_dump(desired, sort_keys=True).encode()).hexdigest()
        if state.get('applied') == fingerprint and not force:
            return
        last_attempt = state.get('last_attempt')
        if isinstance(last_attempt, bool) or not isinstance(last_attempt, (int, float)) or not math.isfinite(last_attempt):
            last_attempt = None
        now = time.time()
        if last_attempt is not None and last_attempt > now:
            last_attempt = now
            state['last_attempt'] = now
            _go2rtc_atomic_write(state_path, json.dumps(state))
        remaining = 0 if last_attempt is None else min(_GO2RTC_MIN_RESTART_INTERVAL, max(0, _GO2RTC_MIN_RESTART_INTERVAL - (now - last_attempt)))
        if remaining and not force:
            _go2rtc_schedule_retry(path, lock_path, remaining)
            return
        state['last_attempt'] = now
        _go2rtc_atomic_write(state_path, json.dumps(state))
        succeeded = _go2rtc_reload()
        if succeeded:
            state['applied'] = fingerprint
            _go2rtc_atomic_write(state_path, json.dumps(state))
            log.info('go2rtc restarted with current configuration')
        else:
            log.warning('go2rtc restart failed; configuration remains pending')
            _go2rtc_schedule_retry(path, lock_path, max(_GO2RTC_MIN_RESTART_INTERVAL, 0.01))
    except Exception:
        # A one-shot request must survive transient config/state persistence failure.
        if config is not None and not registered:
            with _go2rtc_retry_lock:
                _go2rtc_pending_configs.setdefault(path, (config, initial_revision))
        log.warning('go2rtc configuration sync remains pending')
        _go2rtc_schedule_retry(path, lock_path, max(_GO2RTC_MIN_RESTART_INTERVAL, 0.01))
    finally:
        if lockfd is not None:
            fcntl.flock(lockfd, fcntl.LOCK_UN)
            lockfd.close()

def _go2rtc_reload() -> bool:
    """Make go2rtc load the config file: supervisord beside the API, otherwise go2rtc's
    own POST /api/restart (reloads in place) with the credentials it is running with."""
    import subprocess
    from modules.printers.go2rtc_access import go2rtc_restart_credential_candidates, go2rtc_target
    go2rtc = go2rtc_target()  # one address check; refused under ITAR mode if not local
    if not go2rtc.remote:
        try:
            result = subprocess.run(['supervisorctl', 'restart', 'go2rtc'], capture_output=True, timeout=5)
            return result.returncode == 0
        except Exception:
            return False
    import httpx
    for auth in go2rtc_restart_credential_candidates():
        try:
            response = httpx.post(f"{go2rtc.url}/api/restart", **{**go2rtc.client_kwargs, "auth": auth}, timeout=5)
        except httpx.HTTPError:
            return False
        if response.status_code == 200:
            return True
        if response.status_code != 401:
            return False
    log.warning('go2rtc refused every ODIN credential; restart the go2rtc service to load the current configuration')
    return False

def write_go2rtc_config_before_start(config: dict, *, _path=None) -> None:
    """Container start, before supervisord: write the config. In the single container it
    is recorded as applied, so go2rtc boots with this boot's credentials and relay tokens
    and the API's start-up sync finds nothing to restart."""
    import hashlib
    import json
    path = _path or GO2RTC_CONFIG
    content = yaml.safe_dump(config)
    _go2rtc_atomic_write(path, content)
    os.chmod(path, 0o600)
    from modules.printers.go2rtc_access import go2rtc_is_remote
    if go2rtc_is_remote():
        # A separate go2rtc service may already be running an older config: leave it
        # pending so the API's start-up sync reloads it.
        return
    state = _go2rtc_read_state(path)
    state['applied'] = hashlib.sha256(yaml.safe_dump(config, sort_keys=True).encode()).hexdigest()
    _go2rtc_atomic_write(path + '.sync-state.json', json.dumps(state))

def sync_go2rtc_config(db: Session, *, force: bool = False):
    """Regenerate go2rtc config from printer camera URLs.

    Only restarts go2rtc if the config actually changed or if force=True.
    Protected by a cross-process file lock and cooldown to prevent
    restart storms when multiple cameras trigger sync simultaneously.
    """
    config = _build_go2rtc_config(db)
    with _go2rtc_thread_lock:
        _go2rtc_restart_with_lock(config, force=force)

def sync_go2rtc_config_standalone():
    """Regenerate go2rtc config (callable without a DB session)."""
    from core.db import SessionLocal
    db = SessionLocal()
    try:
        sync_go2rtc_config(db)
    finally:
        db.close()

def sync_go2rtc_config_raw():
    """Regenerate go2rtc config using raw SQL (safe to call from monitors)."""
    from types import SimpleNamespace
    from core.db_utils import get_db
    try:
        with get_db() as conn:
            cur = conn.cursor()
            rows = cur.execute(
                "SELECT id, api_type, api_host, api_key, camera_url, model "
                "FROM printers WHERE is_active IS TRUE AND camera_enabled IS TRUE ORDER BY id"
            ).fetchall()
            printers = [SimpleNamespace(id=r[0], api_type=r[1], api_host=r[2], api_key=r[3], camera_url=r[4], model=r[5])
                        for r in rows]
            lan_ip = os.environ.get("ODIN_HOST_IP")
            if not lan_ip:
                r = cur.execute("SELECT value FROM system_config WHERE key = 'host_ip'").fetchone()
                if r:
                    lan_ip = r[0]
    except Exception as e:
        log.error(f"go2rtc raw sync DB error: {e}")
        return
    from modules.printers.camera_relay import RelaySecretUnavailable
    try:
        config = go2rtc_config_for(printers, lan_ip)
    except RelaySecretUnavailable:
        log.error("go2rtc raw sync skipped: the camera relay secret has not been created by the API yet")
        return
    _go2rtc_restart_with_lock(config)

# ====================================================================
# Printer command helpers
# ====================================================================

_ALLOWED_COMMANDS = frozenset({"pause_print", "resume_print", "stop_print", "cancel_print"})

def _call_adapter_method(adapter, action: str, *args):
    """Dispatch an allowed command to an adapter via explicit allowlist."""
    if action not in _ALLOWED_COMMANDS:
        raise ValueError(f"Unknown printer command: {action}")
    method = getattr(adapter, action, None)
    if method is None:
        raise ValueError(f"Adapter {type(adapter).__name__} does not support '{action}'")
    return method(*args)

def _bambu_command(printer, action: str) -> bool:
    """Send a command to a Bambu printer via a short-lived MQTT connection."""
    from modules.printers.telemetry.feature_flag import is_v2_enabled

    if is_v2_enabled():
        return _bambu_command_v2(printer, action)
    return _bambu_command_legacy(printer, action)

def _bambu_command_v2(printer, action: str) -> bool:
    from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
    from modules.printers.telemetry.bambu.broker_policy import resolve_bambu_broker_config
    from modules.printers.telemetry.bambu.session import run_command
    try:
        creds = crypto.decrypt(printer.api_key)
        serial, access_code = creds.split("|", 1)
        endpoint = resolve_bambu_broker_config(
            printer.api_host, printer_id=f"cmd-{printer.id}",
        )
        config = BambuAdapterConfig(
            printer_id=f"cmd-{printer.id}", printer_row_id=printer.id, h3c=identified_h3c(printer),
            serial=serial,
            host=endpoint.host,
            port=endpoint.port,
            use_tls=endpoint.use_tls,
            access_code=access_code,
        )
        # V2's command adapter supports the same allowlisted methods.
        return run_command(config, action)
    except Exception as e:
        log.error(f"Bambu V2 {action} failed for printer {printer.id}: {e}")
        return False

def _bambu_command_legacy(printer, action: str) -> bool:
    from modules.printers.adapters.bambu import BambuPrinter
    import time as _time
    try:
        creds = crypto.decrypt(printer.api_key)
        serial, access_code = creds.split("|", 1)
        adapter = BambuPrinter(
            printer.api_host, serial, access_code,
            printer_id=printer.id, h3c=identified_h3c(printer),
            client_id=f"odin_cmd_{printer.id}_{int(_time.time())}"
        )
        if adapter.connect():
            try:
                success = _call_adapter_method(adapter, action)
                _time.sleep(0.3)
                return success
            finally:
                adapter.disconnect()
    except Exception as e:
        log.error(f"Bambu {action} failed for printer {printer.id}: {e}")
    return False

def _prusalink_command(printer, action: str) -> bool:
    """Send a command to a PrusaLink printer."""
    from modules.printers.adapters.prusalink import PrusaLinkPrinter
    try:
        decrypted = crypto.decrypt(printer.api_key) if printer.api_key else ""
        if "|" in decrypted:
            username, password = decrypted.split("|", 1)
            adapter = PrusaLinkPrinter(printer.api_host, username=username, password=password)
        else:
            adapter = PrusaLinkPrinter(printer.api_host, api_key=decrypted)
        status = adapter.get_status()
        if not status or not status.job_id:
            log.error(f"PrusaLink {action}: no active job_id for printer {printer.id}")
            return False
        return _call_adapter_method(adapter, action, status.job_id)
    except Exception as e:
        log.error(f"PrusaLink {action} failed for printer {printer.id}: {e}")
    return False

def _octoprint_command(printer, action: str) -> bool:
    """Send pause, resume or stop to an OctoPrint server (POST /api/job; success only on 204)."""
    from modules.printers.adapters.octoprint import OctoPrintPrinter
    try:
        try:
            key = crypto.decrypt(printer.api_key) if printer.api_key else ""
        except Exception:
            key = printer.api_key  # not encrypted or decrypt failed: use the stored value, as dispatch does
        adapter = OctoPrintPrinter(printer.api_host, api_key=key)
        return _call_adapter_method(adapter, action)
    except Exception as e:
        log.error(f"OctoPrint {action} failed for printer {printer.id}: {type(e).__name__}")
    return False

def _elegoo_command(printer, action: str) -> bool:
    """Send a command to an Elegoo printer."""
    from modules.printers.adapters.elegoo import ElegooPrinter
    try:
        mainboard_id = crypto.decrypt(printer.api_key) if printer.api_key else ""
        adapter = ElegooPrinter(printer.api_host, mainboard_id=mainboard_id)
        if adapter.connect():
            success = _call_adapter_method(adapter, action)
            adapter.disconnect()
            return success
    except Exception as e:
        log.error(f"Elegoo {action} failed for printer {printer.id}: {e}")
    return False

def _send_printer_command(printer, action: str) -> bool:
    """Route a command to the correct adapter based on printer type."""
    if action not in _ALLOWED_COMMANDS:
        log.error(f"Rejected unknown printer command: {action}")
        return False
    if license_lock.enabled():
        license_lock.require_send(printer.id, 'C')
    from modules.printers.support_levels import command_refusal, normalize
    # Pausing or stopping a print is always allowed (Vigil auto-pause, operator stop): refusing a
    # safety action on an Experimental printer would leave its print uncontrollable.
    api_type = getattr(printer, 'api_type', None)
    if normalize(api_type) == 'elegoo_cc2':
        from modules.printers.elegoo_cc2_controls import Refusal, send
        if command_refusal(printer, action):
            return False
        try:
            command = 'stop' if action == 'cancel_print' else action.removesuffix('_print')
            send(printer.id, printer.api_host, printer.api_key, command)
            return True
        except Refusal:
            return False
    safety = is_print_safety_command(action)
    if not safety and command_refusal(printer, action):
        log.warning("Printer command %s refused: Experimental printer without opt-in", action)
        return False
    if api_type == "anycubic_lan":
        return False  # Monitor-only: never fall through to the Bambu command path.
    if normalize(api_type) == "ultimaker":
        return False  # Part 1 is monitoring only: no write of any kind (pause and stop included) is sent; never the Bambu fallback.
    if api_type == "moonraker":
        from modules.printers.moonraker_webcam import moonraker_for_printer
        adapter = moonraker_for_printer(printer)
        return adapter is not None and _call_adapter_method(adapter, action)
    elif api_type == "prusalink":
        return _prusalink_command(printer, action)
    elif api_type == "octoprint":
        return _octoprint_command(printer, action)
    elif api_type == "elegoo":
        return _elegoo_command(printer, action)
    else:
        from modules.printers.printer_models import stored_rack_refusal
        if api_type is None and not safety and stored_rack_refusal(printer.id):
            return False
        if action == "cancel_print" and (rack_printer_refusal(printer)
                                         or (api_type is None and stored_rack_refusal(printer.id))):
            # Preserve ordinary Bambu behavior. Only an unidentified rack needs this alias.
            action = "stop_print"
        return _bambu_command(printer, action)

def _bambu_command_direct(printer, method_name: str, *args, **kwargs) -> bool:
    """Call a BambuPrinter method directly (for commands not in the generic allowlist)."""
    if license_lock.enabled():
        license_lock.require_send(printer.id)
    from modules.printers.support_levels import normalize
    if not is_print_safety_command(method_name, direct=True) and rack_printer_refusal(printer):
        return False
    if normalize(getattr(printer, 'api_type', None)) == 'elegoo_cc2':
        return False
    from modules.printers.telemetry.feature_flag import is_v2_enabled

    if is_v2_enabled():
        from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
        from modules.printers.telemetry.bambu.broker_policy import resolve_bambu_broker_config
        from modules.printers.telemetry.bambu.session import run_command
        try:
            creds = crypto.decrypt(printer.api_key)
            serial, access_code = creds.split("|", 1)
            endpoint = resolve_bambu_broker_config(
                printer.api_host, printer_id=f"cmd-direct-{printer.id}",
            )
            config = BambuAdapterConfig(
                printer_id=f"cmd-direct-{printer.id}", printer_row_id=printer.id, h3c=identified_h3c(printer),
                serial=serial,
                host=endpoint.host,
                port=endpoint.port,
                use_tls=endpoint.use_tls,
                access_code=access_code,
            )
            return run_command(config, method_name, *args, **kwargs)
        except Exception as e:
            log.error(f"Bambu V2 {method_name} failed for printer {printer.id}: {e}")
            return False

    from modules.printers.adapters.bambu import BambuPrinter
    import time as _time
    try:
        creds = crypto.decrypt(printer.api_key)
        serial, access_code = creds.split("|", 1)
        adapter = BambuPrinter(
            printer.api_host, serial, access_code,
            printer_id=printer.id, h3c=identified_h3c(printer),
            client_id=f"odin_cmd_{printer.id}_{int(_time.time())}"
        )
        if adapter.connect():
            try:
                method = getattr(adapter, method_name, None)
                if method is None:
                    return False
                success = method(*args, **kwargs)
                _time.sleep(0.3)
                return success
            finally:
                adapter.disconnect()
    except Exception as e:
        log.error(f"Bambu {method_name} failed for printer {printer.id}: {e}")
    return False

def test_anycubic_lan_connection(host):
    """Safe, credential-free response for the authenticated/setup connection probe.

    The adapter reports every failure (handshake, broker, TLS, login) as False,
    so the reason is always "unknown": it cannot be told apart here.
    """
    from modules.printers.adapters.anycubic_lan import AnycubicLANPrinter
    from modules.printers.printer_models import normalize_model_name
    client = AnycubicLANPrinter(host)
    try:
        if not client.connect():
            return {"success": False, "error": "Connection failed. Check IP and enable LAN mode.", "reason": "unknown"}
        if not client.poll():
            return {"success": False, "error": "Anycubic LAN query failed.", "reason": "unknown"}
        deadline = time.monotonic() + 5
        while not client.last_info and time.monotonic() < deadline:
            time.sleep(0.1)
        if not client.last_info:
            return {"success": False, "error": "No Anycubic LAN info report received.", "reason": "unknown"}
        status = client.get_status()
        from modules.printers.parsing.anycubic_lan import filament_slots
        return {"success": True, "state": status.internal_state,
                "bed_temp": status.bed_temp, "nozzle_temp": status.nozzle_temp,
                "ams_slots": len(filament_slots(status.boxes)),
                "model": normalize_model_name("anycubic_lan", client.model_id)}
    except Exception:
        return {"success": False, "error": "Anycubic LAN connection failed.", "reason": "unknown"}
    finally:
        client.disconnect()
