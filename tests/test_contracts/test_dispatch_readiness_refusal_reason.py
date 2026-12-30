"""Readiness refusals name why, without changing the decision."""
import time

import pytest

from modules.printers import dispatch_acquisition as acquisition
from modules.printers import dispatch_orchestration as orchestration


@pytest.mark.parametrize("creds,deadline,code", [
    ({"api_type": "anycubic_lan"}, lambda: time.monotonic() + 5, "unsupported_printer"),
    ({"api_type": "bambu"}, lambda: True, "invalid_deadline"),
    ({"api_type": "bambu"}, lambda: time.monotonic() - 1, "deadline_elapsed"),
])
def test_early_refusals_name_their_reason(creds, deadline, code):
    with acquisition.capture_refusal_reason() as reasons:
        assert acquisition.bounded_status_is_idle(creds, deadline()) is False
    assert reasons == [code]


def test_reason_outside_capture_is_not_recorded_and_capture_resets():
    assert acquisition.bounded_status_is_idle({"api_type": "x"}, 0) is False
    with acquisition.capture_refusal_reason() as outer:
        with acquisition.capture_refusal_reason() as inner:
            acquisition.bounded_status_is_idle({"api_type": "x"}, 0)
        acquisition.bounded_status_is_idle({"api_type": "bambu"}, True)
    assert inner == ["unsupported_printer"] and outer == ["invalid_deadline"]


class _NoReply:
    def __init__(self, result=None, poll=True):
        self.result, self._poll = result, poll
    def Pipe(self, duplex=False):
        context = self
        class End:
            def poll(self, timeout): return context._poll
            def recv(self): return context.result
            def close(self): pass
        return End(), End()
    def Process(self, target, args, daemon):
        class P:
            exitcode = 0
            def start(self): pass
            def join(self, timeout=None): pass
            def is_alive(self): return False
        return P()


@pytest.mark.parametrize("context,code", [
    (_NoReply(poll=False), "no_reply_before_deadline"),
    (_NoReply(result="read_error:TimeoutError"), "read_error:TimeoutError"),
    (_NoReply(result=False), "printer_not_ready"),
    (_NoReply(result="x" * 200), "printer_not_ready"),
])
def test_worker_outcomes_name_their_reason(monkeypatch, context, code):
    monkeypatch.setattr(acquisition, "_spawn_context", lambda: context)
    monkeypatch.setattr(acquisition, "_cleanup_owned_process", lambda p: True)
    with acquisition.capture_refusal_reason() as reasons:
        ok = acquisition.bounded_status_is_idle({"api_type": "bambu", "ip": "h"}, time.monotonic() + 5)
    assert ok is False and reasons == [code]


def test_a_reason_string_is_never_accepted_as_ready(monkeypatch):
    monkeypatch.setattr(acquisition, "_spawn_context", lambda: _NoReply(result="True"))
    monkeypatch.setattr(acquisition, "_cleanup_owned_process", lambda p: True)
    assert acquisition.bounded_status_is_idle({"api_type": "bambu", "ip": "h"}, time.monotonic() + 5) is False


def test_cleanup_failure_refuses_and_names_it(monkeypatch):
    monkeypatch.setattr(acquisition, "_spawn_context", lambda: _NoReply(result=True))
    monkeypatch.setattr(acquisition, "_cleanup_owned_process", lambda p: False)
    with acquisition.capture_refusal_reason() as reasons:
        assert acquisition.bounded_status_is_idle({"api_type": "bambu", "ip": "h"}, time.monotonic() + 5) is False
    assert reasons == ["reader_cleanup_unconfirmed"]


def test_orchestration_message_carries_the_reason(monkeypatch):
    def not_idle(creds, deadline):
        acquisition._refusal_reasons.get().append("not_ready_or_unreachable")
        return False
    monkeypatch.setattr(acquisition, "bounded_status_is_idle", not_idle)
    reasons = []
    assert orchestration._readiness_confirmed({}, 0, reasons) is False and reasons == ["not_ready_or_unreachable"]
    monkeypatch.setattr(acquisition, "bounded_status_is_idle", lambda *a: False)  # doubles without reasons
    reasons = []
    assert orchestration._readiness_confirmed({}, 0, reasons) is False and reasons == []


@pytest.mark.parametrize("raw", ["secret-marker-1234", "read_error:" + "A" * 80, "exception:Bad Name", "", None, 7])
def test_unknown_or_unbounded_reasons_are_replaced(raw):
    assert acquisition._safe_reason(raw) == "printer_not_ready"


def test_long_exception_type_names_are_not_echoed(monkeypatch):
    class AnExceptionClassWithAVeryLongNameThatKeepsGoingAndGoingAndGoingForever(Exception):
        pass
    def boom():
        raise AnExceptionClassWithAVeryLongNameThatKeepsGoingAndGoingAndGoingForever()
    monkeypatch.setattr(acquisition, "_spawn_context", boom)
    with acquisition.capture_refusal_reason() as reasons:
        assert acquisition.bounded_status_is_idle({"api_type": "bambu", "ip": "h"}, time.monotonic() + 5) is False
    assert reasons == ["printer_not_ready"]


@pytest.mark.parametrize("mode,expected", [
    ("busy", "not_ready_or_unreachable"), ("denied", "not_ready_or_unreachable"),
    ("timeout", "unreachable"), ("refused", "unreachable"),
])
def test_http_worker_distinguishes_silence_from_an_answer(monkeypatch, mode, expected):
    from contextlib import nullcontext
    from unittest.mock import Mock
    import requests
    from modules.printers.dispatch_readiness import fresh_http_status_is_idle

    monkeypatch.setattr("core.itar.enforce_request_destination", lambda url: None)
    monkeypatch.setattr("core.webhook_utils.pinned_device_destination", lambda url: nullcontext())
    response = Mock(status_code=401 if mode == "denied" else 200)
    response.iter_content.return_value = [b'{"printer":{"state":"PRINTING"},"job":{"id":1}}']
    get = Mock(return_value=nullcontext(response))
    if mode == "timeout":
        get.side_effect = requests.Timeout
    if mode == "refused":
        get.side_effect = requests.ConnectionError
    monkeypatch.setattr(requests.Session, "get", get)
    creds = {"api_type": "prusalink", "ip": "printer.test"}
    assert acquisition._read_idle(fresh_http_status_is_idle, creds, time.monotonic() + 30) == expected
    assert get.call_count == 1


@pytest.mark.parametrize("protocol,expected", [
    ("bambu", "unreachable"), ("elegoo", "unreachable"), ("local_error", "not_ready_or_unreachable"),
])
def test_socket_readers_identify_transport_errors(monkeypatch, protocol, expected):
    import errno
    from types import SimpleNamespace
    from unittest.mock import Mock
    import websocket
    from modules.printers.dispatch_bambu_readiness import fresh_bambu_status_is_idle
    from modules.printers.dispatch_readiness import fresh_sdcp_status_is_idle

    monkeypatch.setattr("core.webhook_utils.device_connect_ip", lambda host, port: "127.0.0.1")
    if protocol == "elegoo":
        reader = fresh_sdcp_status_is_idle
        connect = Mock(side_effect=websocket.WebSocketTimeoutException())
        monkeypatch.setattr(websocket, "create_connection", connect)
        creds = {"ip": "printer.test", "api_key": "board"}
    else:
        reader = fresh_bambu_status_is_idle
        error = errno.EHOSTUNREACH if protocol == "bambu" else errno.EMFILE
        connect = Mock(side_effect=OSError(error, "fixture"))
        monkeypatch.setattr("paho.mqtt.client.Client", Mock(return_value=Mock(connect=connect)))
        monkeypatch.setattr("core.itar.enforce_host_destination", Mock())
        monkeypatch.setattr("modules.printers.telemetry.bambu.broker_policy.resolve_bambu_broker_config",
                            lambda host: SimpleNamespace(host=host, port=1, use_tls=False))
        creds = {"ip": "printer.test", "serial": "synthetic", "access_code": ""}
    assert acquisition._read_idle(reader, creds, time.monotonic() + 30) == expected
    assert connect.call_count == 1


@pytest.mark.parametrize("mode,expected", [
    ("closed", "unreachable"), ("close_frame", "unreachable"), ("busy", "not_ready_or_unreachable"),
])
def test_sdcp_close_before_status(monkeypatch, mode, expected):
    from unittest.mock import Mock
    import websocket
    from modules.printers.dispatch_readiness import fresh_sdcp_status_is_idle

    monkeypatch.setattr("core.webhook_utils.device_connect_ip", lambda host, port: "127.0.0.1")
    conn = Mock()
    monkeypatch.setattr(websocket, "create_connection", Mock(return_value=conn))
    if mode == "closed":
        conn.recv.side_effect = websocket.WebSocketConnectionClosedException()
    elif mode == "close_frame":
        conn.recv.return_value = ""
    else:
        conn.recv.return_value = ('{"Topic":"sdcp/status/board","MainboardID":"board",'
                                  '"Status":{"CurrentStatus":[1],"PrintInfo":{"Status":1}}}')
    creds = {"ip": "printer.test", "api_key": "board"}
    assert acquisition._read_idle(fresh_sdcp_status_is_idle, creds, time.monotonic() + 30) == expected
    conn.recv.assert_called_once()
