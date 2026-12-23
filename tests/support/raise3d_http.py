"""Constructed RaiseTouch exchanges through the real pinned device request."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.device_http import route_device_requests
from tests.support.octoprint_http import Octo, Reply

HOST = '192.0.2.60'
LOGIN = '/v1/login'
SYSTEM = '/v1/printer/system'
STATE = '/v1/printer/runningstatus'
JOB = '/v1/job/currentjob'


def replay(http, name):
    data = json.loads((Path(__file__).parents[1] / 'test_contracts' / 'fixtures' / 'raise3d' / (name + '.json')).read_text())
    assert data.pop('source') == 'constructed from hass-raise3d field names, not a capture'
    for path, body in data.items():
        http.routes['GET', path] = Reply(200, body)


@pytest.fixture
def raise_http(monkeypatch):
    from sqlalchemy import create_engine
    from core.models import SystemConfig
    from modules.printers import elegoo_cc2_store
    from modules.printers.adapters import raise3d
    http = Octo()
    http.now = 1700000000
    http.checked = []
    monkeypatch.setattr(raise3d, 'time', SimpleNamespace(time=lambda: http.now, monotonic=lambda: http.now))
    engine = create_engine('sqlite://')
    SystemConfig.__table__.create(engine)
    monkeypatch.setattr(elegoo_cc2_store, 'engine', engine)
    monkeypatch.setattr(elegoo_cc2_store, 'time', raise3d.time)
    monkeypatch.setattr('core.itar.enforce_request_destination', http.checked.append)
    monkeypatch.setenv('ODIN_HOST_IP', '192.0.2.250')
    route_device_requests(monkeypatch, **{verb: http.verb(verb.upper())
                                         for verb in ('get', 'post', 'put', 'delete', 'head', 'patch')})
    replay(http, 'running')
    yield http
    engine.dispose()
