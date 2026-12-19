"""Exercise the real command request builders against a synthetic Moonraker."""
import io
from urllib.error import HTTPError

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from core import crypto, itar
from core.errors import OdinError
from modules.printers.adapters import moonraker
from modules.printers.models import Printer
from modules.printers.moonraker_controls import send_control
from modules.printers.route_utils import _send_printer_command
from tests.test_contracts.test_profile_library_behavior import profile_client, review_db, token_client


REAL_ADAPTER = moonraker.MoonrakerPrinter


@pytest.fixture
def posts(monkeypatch, profile_client):
    # profile_client supplies the authorized route and two-command profile.
    monkeypatch.setattr(moonraker, "MoonrakerPrinter", REAL_ADAPTER)
    monkeypatch.setattr(crypto, "decrypt", lambda value: "decoded" if value == "stored" else value)
    monkeypatch.setattr(itar, "enforce_request_destination", lambda url: None)
    requests = []

    def server(request, **kwargs):
        header = request.get_header("X-api-key")
        requests.append((request.get_method(), request.full_url, header))
        if request.host == "keyed.test" and header != "decoded":
            raise HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO())
        response = io.BytesIO(b'{"result":"ok"}')
        response.status = 200
        return response

    def confirmed(adapter, **kwargs):
        if not requests:
            return moonraker.MoonrakerStatus()
        command = requests[-1][1].rsplit("/", 1)[-1]
        state = {"pause": "paused", "resume": "printing", "cancel": "cancelled"}[command]
        return moonraker.MoonrakerStatus(raw_print_state=state)

    monkeypatch.setattr(moonraker, "urlopen", server)
    monkeypatch.setattr(REAL_ADAPTER, "get_status", confirmed)
    return requests


def configure(db, host, key=None):
    db.execute(text("UPDATE printers SET api_host=:host, api_key=:key WHERE id=9"),
               {"host": host, "key": key})
    db.commit()
    return db.get(Printer, 9)


def apply_profile(profile_client):
    client, issue, _, _ = profile_client
    return client.post("/profiles/101/apply", headers=issue(["read:models", "write:printers"]),
                       json={"printer_id": 9})


@pytest.mark.parametrize("caller", ["control", "generic", "profile"])
@pytest.mark.parametrize("host,key", [
    ("printer.test", None),
    ("192.168.1.50:7125", None),
    ("[fd00::50]:7125", None),
    ("keyed.test", "stored"),
    ("keyed.test:7125", "stored"),
])
def test_command_endpoint(review_db, profile_client, posts, caller, host, key):
    printer = configure(review_db, host, key)
    header = "decoded" if key else None
    if caller == "profile":
        response = apply_profile(profile_client)
        assert posts == [("POST", f"http://{host}/printer/gcode/script", header)] * 2
        assert response.status_code == 200 and response.json()["applied"]
    else:
        if caller == "control":
            success = send_control(review_db, printer, "pause", {})["outcome"] == "confirmed"
        else:
            success = _send_printer_command(printer, "pause_print")
        assert posts == [("POST", f"http://{host}/printer/print/pause", header)]
        assert success


@pytest.mark.parametrize("action,path", [("pause", "pause"), ("resume", "resume"), ("stop", "cancel")])
def test_keyed_control_with_port(review_db, posts, action, path):
    printer = configure(review_db, "printer.test:7125", "stored")
    live_check = (lambda: True) if action == "pause" else None
    result = send_control(review_db, printer, action, {}, live_check=live_check)
    assert posts == [("POST", f"http://printer.test:7125/printer/print/{path}", "decoded")]
    assert result["success"]


@pytest.mark.parametrize("host", [
    "printer.test/unexpected",
    # Dispatch can split this as IPv6 and a port, but the command parser
    # refuses the unbracketed address. Exercise refusal after the profile lock.
    "fd00::50:10000",
])
def test_refused_address_sends_nothing(review_db, profile_client, posts, host):
    printer = configure(review_db, host, "stored")
    assert not _send_printer_command(printer, "pause_print")
    assert send_control(review_db, printer, "pause", {}, live_check=lambda: True) == {"outcome": "failed"}
    with pytest.raises(OdinError) as error:
        send_control(review_db, printer, "pause", {})
    assert error.value.status == 503 and error.value.extra["outcome"] == "unreachable"
    with pytest.raises(HTTPException) as stop:
        send_control(review_db, printer, "stop", {})
    assert stop.value.status_code == 503
    assert apply_profile(profile_client).status_code == 409
    assert posts == []
