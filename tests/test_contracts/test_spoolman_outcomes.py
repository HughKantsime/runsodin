"""D1 covers both the pure policy and requests over real local connections."""
from concurrent.futures import ThreadPoolExecutor
import socket
import ssl
import subprocess
from threading import Event

import pytest
from requests import exceptions as errors
from urllib3.exceptions import ConnectTimeoutError, MaxRetryError, NewConnectionError, ProtocolError

from core.spoolman_client import SpoolmanURLRefused
from modules.inventory.spoolman_delivery import classify_delivery, usage_request


@pytest.mark.parametrize("case,state,reason", [
    (dict(error=SpoolmanURLRefused()), "pending", "not_sent: destination"),
    (dict(error=socket.gaierror(), entered=False), "pending", "not_sent: destination"),
    (dict(error=OSError(), entered=False), "pending", "not_sent: destination"),
    (dict(error=errors.ConnectTimeout()), "pending", "not_sent: no connection"),
    (dict(error=errors.ConnectionError(MaxRetryError(None, "/", NewConnectionError(None, "closed")))),
     "pending", "not_sent: no connection"),
    (dict(error=errors.ConnectionError(ConnectTimeoutError())), "pending", "not_sent: no connection"),
    (dict(error=errors.SSLError(ssl.SSLCertVerificationError())), "pending", "not_sent: tls"),
    *[(dict(error=error), "outcome_unknown", "Spoolman did not confirm delivery") for error in (
        errors.ReadTimeout(), errors.SSLError("TLS read failed"), errors.ConnectionError(ProtocolError("reset")),
        errors.ChunkedEncodingError(), errors.ContentDecodingError(), errors.RequestException(),
        ConnectionResetError(), RuntimeError(), socket.gaierror())],
    (dict(status=204), "sent", None),
    (dict(status=404), "failed", "spool missing in Spoolman"),
    (dict(status=429, retry_after=7200), "pending", "not_sent: busy"),
    (dict(status=403), "failed", "refused: HTTP 403"),
    (dict(status=307), "failed", "refused: HTTP 307"),
    (dict(status=500), "outcome_unknown", "HTTP 500"),
    (dict(status=503), "outcome_unknown", "HTTP 503"),
    (dict(status=503, reading=True), "pending", "not_sent: could not read Spoolman weight"),
])
def test_outcome_by_phase(case, state, reason):
    outcome = classify_delivery(**case)
    assert (outcome.state, outcome.reason) == (state, reason)
    assert outcome.retry_after == (3600 if case.get("status") == 429 else 0)


@pytest.mark.parametrize("scenario", ["certificate", "close", "silent", "closed_port"])
def test_real_local_usage_socket(tmp_path, scenario):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        if scenario == "closed_port":
            listener.close()
            result, _ = usage_request(base, 42, grams=2)
            assert (result.state, result.reason) == ("pending", "not_sent: no connection")
            return
        listener.listen()
        listener.settimeout(8)
        _exercise_peer(tmp_path, scenario, base, lambda: listener.accept()[0])


@pytest.mark.parametrize("scenario", ["certificate", "close", "silent"])
def test_connected_socket_pair(tmp_path, scenario, monkeypatch):
    # Exercise the actual urllib3 TLS and HTTP stack even without bind permission.
    from urllib3 import connection
    client, peer = socket.socketpair()
    with client, peer:
        monkeypatch.setattr(connection.HTTPConnection, "_new_conn", lambda self: client)
        _exercise_peer(tmp_path, scenario, "http://127.0.0.1:7912", lambda: peer)


def _exercise_peer(tmp_path, scenario, base, accept):
    release = Event()
    if scenario == "certificate":
        base = base.replace("http:", "https:")
        cert, key = tmp_path / "test.crt", tmp_path / "test.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-out", str(cert), "-keyout", str(key)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
    def server():
        peer = accept()
        with peer:
            peer.settimeout(8)
            if scenario == "certificate":
                # TLS fails in the handshake itself, before any HTTP data.
                with pytest.raises(ssl.SSLError):
                    context.wrap_socket(peer, server_side=True)
                return
            with peer.makefile("rb") as stream:
                assert stream.readline().startswith(b"PUT /api/v1/spool/42/use ")
                from http.client import parse_headers
                headers = parse_headers(stream)
                assert b"use_weight" in stream.read(int(headers["Content-Length"]))
                if scenario == "silent":
                    assert release.wait(8)
    with ThreadPoolExecutor(1) as pool:
        peer = pool.submit(server)
        try:
            result, _ = usage_request(base, 42, grams=2)
        finally:
            release.set()
        peer.result(timeout=10)
    if scenario == "certificate":
        assert (result.state, result.reason) == ("pending", "not_sent: tls")
    else:
        assert result.state == "outcome_unknown"
