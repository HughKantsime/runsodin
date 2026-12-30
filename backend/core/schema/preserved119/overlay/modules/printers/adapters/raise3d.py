"""Experimental RaiseTouch Remote Access API. GET only, based on hass-raise3d and walldisplay."""
import hashlib
import logging
import time

import requests

from modules.printers.adapters.octoprint import _origin
from modules.printers.adapters.prusalink import _PinnedRequests
from modules.printers.adapters.ultimaker import _BodyReadError, _close, _json_object
from modules.printers.elegoo_cc2_store import RequestSlot
from modules.printers.connection_reasons import AUTH, NOT_THIS_TYPE, UNKNOWN, UNREACHABLE, failed
from modules.printers.parsing.raise3d import (
    Raise3DState, Raise3DStatus, echoes_credentials, parse_status, parse_system, read_shape,
)

log = logging.getLogger(__name__)
_http = _PinnedRequests()


class _LoginSlot(RequestSlot):
    # Only a lease id and expiry are stored, even on a failed login.
    LEASE_SECONDS = 30
    KEY_PREFIX = "raise3d_login:"


class _TestSlot(_LoginSlot):
    # Let an owner try a new password while the monitor still has the old one.
    KEY_PREFIX = "raise3d_test:"


def login_signature(password, timestamp):
    # Raise3D mandates this sign-in signature: MD5 of the lowercase hexadecimal SHA-1 string.
    # ODIN cannot choose the algorithms; they protect nothing ODIN stores.
    message = f"password={password}&timestamp={timestamp}".encode()
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 -- the Raise3D printer API mandates SHA-1 inside its sign-in signature; no other algorithm is accepted by the printer; the weakness is stated in docs/printers/raise3d.md
    inner = hashlib.sha1(message, usedforsecurity=False).hexdigest()
    return hashlib.md5(inner.encode("ascii"), usedforsecurity=False).hexdigest()


class _Failure(Exception):
    def __init__(self, reason):
        self.reason = reason


class Raise3DPrinter:
    def __init__(self, host, port=10800, api_key=""):
        self.base_url = _origin(host, port)
        self._password = api_key
        self._token = None
        self._dual = False
        self.last_failure = None

    def _get(self, path, params, reads=None):
        from core.itar import enforce_request_destination
        url = self.base_url + "/v1" + path
        try:
            # Pass the query separately so no guard diagnostic can include credentials.
            enforce_request_destination(url)
            reply = _http.get(url, params=params, headers={"Accept": "application/json"},
                              timeout=5, stream=True)
            if reply.status_code != 200 and reads is None:
                _close(reply)
                body = None
            else:
                # Same 64 KiB limit and 10 second socket watchdog as Ultimaker.
                body = _json_object(reply, report_read_failure=True)
        except (requests.RequestException, _BodyReadError, OSError) as exc:
            log.debug("Raise3D read failed (%s)", type(exc).__name__)
            raise _Failure(UNREACHABLE) from None
        except Exception as exc:
            log.warning("Raise3D request failed (%s)", type(exc).__name__)
            raise _Failure(UNKNOWN) from None
        if reads is not None:
            reads[path] = read_shape(path, reply.status_code, body, self._token, password=self._password)
        if reply.status_code == 401:
            raise _Failure(AUTH)
        if reply.status_code == 404 and path == "/job/currentjob":
            return None
        if reply.status_code != 200:
            raise _Failure(NOT_THIS_TYPE if reply.status_code == 404 else UNKNOWN)
        if not body or type(body.get("status")) is not int:
            raise _Failure(NOT_THIS_TYPE)
        if body["status"] != 1:
            error = body.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            if path == "/login" or code == "401" or (type(code) is int and code == 401):
                raise _Failure(AUTH)
            if path == "/job/currentjob" and (code == "404" or (type(code) is int and code == 404)):
                return None
            raise _Failure(UNKNOWN)
        if "data" not in body or not (isinstance(body["data"], dict)
                                     or path == "/job/currentjob" and body["data"] is None):
            raise _Failure(NOT_THIS_TYPE)
        return body["data"]

    def _login(self, slot_type, *, retry=False):
        if not self.base_url or not self._password:
            raise _Failure(UNREACHABLE)
        try:
            slot = slot_type(self.base_url)
            allowed = slot.acquire()
        except Exception as exc:
            log.warning("Raise3D login check failed (%s)", type(exc).__name__)
            raise _Failure(UNKNOWN) from None
        if not allowed:
            raise _Failure(AUTH if retry else UNKNOWN)
        timestamp = int(time.time() * 1000)
        data = self._get("/login", {"sign": login_signature(self._password, timestamp), "timestamp": timestamp})
        token = data.get("token")
        if not isinstance(token, str) or not token.strip() or not token.isprintable():
            raise _Failure(NOT_THIS_TYPE)
        self._token = token
        try:
            slot.release(0)
        except Exception as exc:
            log.warning("Raise3D login release failed (%s)", type(exc).__name__)
        return slot

    def _read(self, path, reads=None, *, slot_type=_LoginSlot):
        for attempt in range(2):
            fresh = None
            if self._token is None:
                fresh = self._login(slot_type, retry=bool(attempt))
            try:
                if reads is not None and attempt:
                    reads[path] = read_shape(path, "no answer", None, self._token, password=self._password)
                data = self._get(path, {"token": self._token}, reads)
                if echoes_credentials(data, self._token, self._password):
                    raise _Failure(NOT_THIS_TYPE)
                return data
            except _Failure as exc:
                if exc.reason != AUTH:
                    raise
                self._token = None
                # Retry a cached session once. A newly issued session that is
                # refused on its first read counts as a failed sign-in.
                if fresh is not None:
                    try:
                        fresh.acquire()
                    except Exception as error:
                        log.warning("Raise3D login check failed (%s)", type(error).__name__)
                    raise

    def _system(self, *, slot_type=_LoginSlot):
        data = self._read("/printer/system", slot_type=slot_type)
        info = parse_system(data)
        if not info:
            raise _Failure(NOT_THIS_TYPE)
        self._dual = data.get("nozzies_num") == 2
        return info

    def get_system(self):
        self._dual = False
        self.last_failure = None
        try:
            return self._system()
        except _Failure as exc:
            self.last_failure = exc.reason
            return None

    def get_diagnostics(self):
        paths = ("/printer/system", "/printer/runningstatus", "/job/currentjob",
                 "/printer/basic", "/printer/nozzle1")
        reads = {path: read_shape(path, "no answer", None, self._token, password=self._password) for path in paths}
        result = {"success": True, "reads": reads}
        for path in paths:
            try:
                data = self._read(path, reads, slot_type=_TestSlot)
                if path == "/printer/system" and not parse_system(data):
                    raise _Failure(NOT_THIS_TYPE)
            except _Failure as exc:
                # Missing optional readings are useful evidence. A silent printer
                # or a failed sign-in must not cost another timeout per path.
                stop = self._token is None or exc.reason == UNREACHABLE or reads[path]["http"] == "no answer"
                if stop or path == "/printer/system":
                    result.update(_connection_failure(exc.reason))
                if stop:
                    break
            except Exception:
                result.update(_connection_failure(UNKNOWN))
                break
        return result

    def _temperature(self, path):
        try:
            return self._read(path)
        except _Failure as exc:
            if exc.reason in (AUTH, UNREACHABLE):
                raise
            return {}

    def get_status(self):
        running = None
        self.last_failure = None
        try:
            running = self._read("/printer/runningstatus")
            return parse_status(
                running, self._read("/job/currentjob"),
                self._temperature("/printer/basic"), self._temperature("/printer/nozzle1"),
                self._temperature("/printer/nozzle2") if self._dual else None,
            )
        except _Failure as exc:
            self.last_failure = exc.reason
            if exc.reason == NOT_THIS_TYPE or (running is not None and exc.reason != AUTH):
                return Raise3DStatus(state=Raise3DState.UNKNOWN, internal_state="UNKNOWN")
            return Raise3DStatus()


def _connection_failure(reason):
    if reason == AUTH:
        return failed(AUTH, "Raise3D rejected the access password. Check Developer > Access password on the printer.")
    if reason == NOT_THIS_TYPE:
        return failed(NOT_THIS_TYPE, "This address answered, but not like a Raise3D printer. Check the address and that Remote Access API is enabled.")
    if reason == UNREACHABLE:
        return failed(UNREACHABLE, "ODIN could not reach the printer. Check its address and network connection.")
    return failed(UNKNOWN, "The connection test failed. Wait 30 seconds and try again.")


def test_connection(host, api_key):
    if not api_key:
        return failed(AUTH, "Enter the access password from the printer.")
    try:
        info = Raise3DPrinter(host, api_key=api_key)._system(slot_type=_TestSlot)
    except _Failure as exc:
        return _connection_failure(exc.reason)
    return {"success": True, "state": "connected", **info, "detail": ", ".join(filter(None, info.values()))}
