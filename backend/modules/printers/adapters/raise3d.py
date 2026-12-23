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
from modules.printers.parsing.raise3d import Raise3DState, Raise3DStatus, parse_status, parse_system

log = logging.getLogger(__name__)
_http = _PinnedRequests()


class _LoginSlot(RequestSlot):
    # Share the existing database-backed device request spacing across the API
    # and monitor. Only a lease id and expiry are stored, even on a failed login.
    LEASE_SECONDS = 30


def login_signature(password, timestamp):
    # The printer specifies the digest of the lowercase hexadecimal SHA-1 string.
    message = f"password={password}&timestamp={timestamp}".encode()
    return hashlib.md5(hashlib.sha1(message).hexdigest().encode("ascii")).hexdigest()


class _Failure(Exception):
    def __init__(self, reason):
        self.reason = reason


class Raise3DPrinter:
    def __init__(self, host, port=10800, api_key=""):
        self.base_url = _origin(host, port)
        self._password = api_key
        self._token = None
        self._dual = False

    def _get(self, path, params):
        from core.itar import enforce_request_destination
        url = self.base_url + "/v1" + path
        try:
            # Pass the query separately so no guard diagnostic can include credentials.
            enforce_request_destination(url)
            reply = _http.get(url, params=params, headers={"Accept": "application/json"},
                              timeout=5, stream=True)
            if reply.status_code != 200:
                _close(reply)
                if reply.status_code == 401:
                    raise _Failure(AUTH)
                raise _Failure(NOT_THIS_TYPE if reply.status_code == 404 else UNKNOWN)
            # Same 64 KiB limit and 10 second socket watchdog as Ultimaker.
            body = _json_object(reply, report_read_failure=True)
        except _Failure:
            raise
        except (requests.RequestException, _BodyReadError, OSError) as exc:
            log.debug("Raise3D read failed (%s)", type(exc).__name__)
            raise _Failure(UNREACHABLE) from None
        except Exception as exc:
            log.warning("Raise3D request failed (%s)", type(exc).__name__)
            raise _Failure(UNKNOWN) from None
        if not body or type(body.get("status")) is not int:
            raise _Failure(NOT_THIS_TYPE)
        if body["status"] != 1:
            raise _Failure(AUTH if path == "/login" else UNKNOWN)
        if "data" not in body or not (isinstance(body["data"], dict)
                                     or path == "/job/currentjob" and body["data"] is None):
            raise _Failure(NOT_THIS_TYPE)
        return body["data"]

    def _login(self, *, retry=False):
        if not self.base_url or not self._password:
            raise _Failure(UNREACHABLE)
        try:
            allowed = _LoginSlot("raise3d:" + self.base_url).acquire()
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

    def _read(self, path):
        for attempt in range(2):
            if self._token is None:
                self._login(retry=bool(attempt))
            try:
                data = self._get(path, {"token": self._token})
                # Even a peer echoing its query in an identity or job field must
                # not put the session into a response, firmware history or print row.
                if data and any(self._token in value for value in data.values() if isinstance(value, str)):
                    raise _Failure(NOT_THIS_TYPE)
                return data
            except _Failure as exc:
                if exc.reason != AUTH:
                    raise
                self._token = None
                if attempt:
                    raise

    def _system(self):
        data = self._read("/printer/system")
        info = parse_system(data)
        if not info:
            raise _Failure(NOT_THIS_TYPE)
        self._dual = data.get("nozzies_num") == 2
        return info

    def get_system(self):
        self._dual = False
        try:
            return self._system()
        except _Failure:
            return None

    def get_status(self):
        try:
            return parse_status(
                self._read("/printer/runningstatus"), self._read("/job/currentjob"),
                self._read("/printer/basic"), self._read("/printer/nozzle1"),
                self._read("/printer/nozzle2") if self._dual else None,
            )
        except _Failure as exc:
            if exc.reason == NOT_THIS_TYPE:
                return Raise3DStatus(state=Raise3DState.UNKNOWN, internal_state="UNKNOWN")
            return Raise3DStatus()


def test_connection(host, api_key):
    if not api_key:
        return failed(AUTH, "Enter the access password from the printer.")
    try:
        info = Raise3DPrinter(host, api_key=api_key)._system()
    except _Failure as exc:
        if exc.reason == AUTH:
            return failed(AUTH, "Raise3D rejected the access password. Check Developer > Access password on the printer.")
        if exc.reason == NOT_THIS_TYPE:
            return failed(NOT_THIS_TYPE, "This address answered, but not like a Raise3D printer. Check the address and that Remote Access API is enabled.")
        if exc.reason == UNREACHABLE:
            return failed(UNREACHABLE, "ODIN could not reach the printer. Check its address and network connection.")
        return failed(UNKNOWN, "The connection test failed. Wait 30 seconds and try again.")
    return {"success": True, "state": "connected", **info, "detail": ", ".join(filter(None, info.values()))}
