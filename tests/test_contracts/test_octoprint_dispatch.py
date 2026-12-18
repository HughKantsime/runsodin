"""OctoPrint dispatch: refused without the Experimental opt-in, allowed with it, explicit routing
(never the PrusaLink fallthrough), and both HTTP adapters that can check again between upload and start."""
from contextlib import nullcontext

import pytest
import requests
from sqlalchemy import text

from modules.printers import dispatch, idle_start, support_levels
from modules.printers.adapters import octoprint, prusalink
from modules.printers.models import Printer
from tests.support.device_http import route_device_requests
from tests.support.octoprint_http import Octo, Reply
from tests.test_contracts.dispatch_test_support import configure_dispatch
from tests.test_contracts.test_spool_slot_prevention import graph, review_db  # noqa: F401

HOST = '192.0.2.60'


def opt_in(db, printer_id=59, enabled=True):
    support_levels.set_experimental_enabled(db, db.get(Printer, printer_id), enabled, 3)
    db.commit()


def test_octoprint_is_experimental_with_its_source():
    assert support_levels.support_level('octoprint') == support_levels.EXPERIMENTAL
    assert 'docs.octoprint.org' in support_levels.support_source('octoprint')


def test_dispatch_refused_without_opt_in_and_reaches_the_pipeline_with_it(review_db, tmp_path, monkeypatch):
    from modules.printers import dispatch, dispatch_acquisition, dispatch_orchestration, smart_plug
    configure_dispatch(review_db, tmp_path, monkeypatch, protocol='octoprint')
    review_db.execute(text("UPDATE jobs SET status='pending' WHERE id=53")); review_db.commit()

    def forbidden(*a, **kw):
        pytest.fail('An unopted Experimental printer must not reach device I/O')
    monkeypatch.setattr(dispatch, '_dispatch_octoprint', forbidden)
    monkeypatch.setattr(dispatch_acquisition, 'bounded_status_is_idle', forbidden)
    monkeypatch.setattr(smart_plug, 'prepare_bounded_dispatch_power', forbidden)
    assert dispatch.dispatch_job(59, 53) == (False, support_levels.EXPERIMENTAL_REFUSAL)

    opt_in(review_db)
    reached = []
    monkeypatch.setattr(dispatch_orchestration, 'dispatch_prepared',
                        lambda job, creds, *a, **k: reached.append(creds['api_type']) or (True, 'reached'))
    result = dispatch.dispatch_job(59, 53)
    assert reached == ['octoprint'], result
    assert result == (True, 'reached')

    opt_in(review_db, enabled=False)
    monkeypatch.setattr(dispatch_orchestration, 'dispatch_prepared', forbidden)
    assert dispatch.dispatch_job(59, 53) == (False, support_levels.EXPERIMENTAL_REFUSAL)


def test_application_key_loads_from_the_stored_credential(review_db, tmp_path, monkeypatch):
    from core import crypto
    from modules.printers import dispatch
    configure_dispatch(review_db, tmp_path, monkeypatch, protocol='octoprint')
    review_db.execute(text('UPDATE printers SET api_key=:k, api_host=:h WHERE id=59'),
                      {'k': crypto.encrypt('synthetic-application-key'), 'h': HOST + ':5000'})
    review_db.commit()
    info = dispatch._get_printer_info(59)
    assert (info['api_type'], info['ip'], info['port'], info['api_key']) == ('octoprint', HOST, 5000, 'synthetic-application-key')
    assert 'username' not in info and 'password' not in info


@pytest.mark.parametrize('api_type', ['octoprint', 'prusalink', 'moonraker', 'bambu'])
def test_routing_is_explicit_per_type(monkeypatch, api_type):
    from modules.printers import dispatch
    calls = []
    for name in ('bambu', 'moonraker', 'prusalink', 'octoprint'):
        monkeypatch.setattr(dispatch, f'_dispatch_{name}',
                            (lambda n: lambda *a, **k: calls.append(n) or (False, 'stub'))(name))
    monkeypatch.setattr(dispatch, '_ws', lambda *a: None)
    monkeypatch.setattr(dispatch, '_notify_start_outcome', lambda *a, **k: None)
    job = {'id': 1, 'printer_id': 2, 'item_name': 'x'}
    result = dispatch._run_admitted_dispatch(job, {'api_type': api_type, 'ip': HOST}, '/tmp/x.gcode', 'x.gcode', {}, None, None)
    assert result == (False, 'stub') and calls == [api_type]


def test_an_unknown_type_reaches_no_adapter(monkeypatch):
    from modules.printers import dispatch
    for name in ('bambu', 'moonraker', 'prusalink', 'octoprint'):
        monkeypatch.setattr(dispatch, f'_dispatch_{name}', lambda *a, **k: pytest.fail('no adapter for an unknown type'))
    monkeypatch.setattr(dispatch, '_ws', lambda *a: None)
    monkeypatch.setattr(dispatch, '_notify_start_outcome', lambda *a, **k: None)
    job = {'id': 1, 'printer_id': 2, 'item_name': 'x'}
    ok, message = dispatch._run_admitted_dispatch(job, {'api_type': 'made_up', 'ip': HOST}, '/tmp/x.gcode', 'x.gcode', {}, None, None)
    assert ok is False and 'not supported' in message


@pytest.fixture
def device(monkeypatch, tmp_path):
    fake = Octo()
    monkeypatch.setattr('core.itar.enforce_request_destination', lambda url: None)
    monkeypatch.setattr('core.webhook_utils.pinned_device_destination', lambda url: nullcontext())
    monkeypatch.setattr(dispatch, '_ws', lambda *args: None)
    route_device_requests(monkeypatch, **{verb.lower(): fake.verb(verb) for verb in ('GET', 'PUT', 'POST', 'DELETE')})
    fake.path = str(tmp_path / 'stored.gcode')
    (tmp_path / 'stored.gcode').write_bytes(b'G28\n')
    fake.creds = {'ip': HOST, 'port': 5000, 'api_key': 'k', 'printer_id': 59}
    return fake


@pytest.mark.parametrize('kind', ['octoprint', 'prusalink'])
def test_split_upload_then_gate_then_start(device, kind, caplog):
    caplog.set_level('INFO', logger='odin.dispatch')
    name = 'part #1+é.gcode'
    encoded = 'part%20%231%2B%C3%A9.gcode'
    events = []
    path = '/api/files/local/' + encoded if kind == 'octoprint' else '/api/v1/files/usb/' + encoded

    def upload(request):
        events.append('upload')
        body = request.kwargs['data']
        if kind == 'octoprint':
            assert body.filename == name and body.fields == (('select', 'false'), ('print', 'false'))
        else:
            assert request.headers == {'X-Api-Key': 'k', 'Content-Length': '4', 'Print-After-Upload': '?0',
                                       'Overwrite': '?1', 'Content-Type': 'application/octet-stream'}
            assert body.read() == b'G28\n' and body.seekable()
        return Reply(201, {'done': True})

    def start(request):
        events.append('start')
        assert request.headers == {'X-Api-Key': 'k'}
        assert 'data' not in request.kwargs
        if kind == 'octoprint':
            assert request.kwargs['json'] == {'command': 'select', 'print': True}
        else:
            assert 'json' not in request.kwargs
        return Reply(204)

    device.routes['GET', '/api/v1/storage'] = Reply(200, {'storage_list': [
        {'path': '/full', 'available': False}, {'path': '/locked', 'available': True, 'read_only': True},
        {'path': '/usb/', 'available': True, 'read_only': False}, {'path': '/local', 'available': True}]})
    device.routes[('POST', '/api/files/local') if kind == 'octoprint' else ('PUT', path)] = upload
    device.routes['POST', path] = start
    send = dispatch._dispatch_octoprint if kind == 'octoprint' else dispatch._dispatch_prusalink

    def gate():
        events.append('gate')
        return allowed

    gate.prepare = lambda: events.append('prepare') or True
    for allowed in (True, False):
        events.clear()
        device.requests.clear()
        token = dispatch._automatic.set(idle_start.IdleAttempt() if kind == 'prusalink' else None)
        try:
            ok, message = send(1, device.path, name, device.creds, before_start=gate)
        finally:
            dispatch._automatic.reset(token)
        assert ok is allowed
        assert events == ['upload', 'prepare', 'gate'] + (['start'] if allowed else [])
        assert [r.method for r in device.requests] == (
            ['POST'] if kind == 'octoprint' else ['GET', 'PUT']) + (['POST'] if allowed else [])
    assert 'no print command was sent' in message
    assert caplog.text.count('uploaded file remains') == 1


@pytest.mark.parametrize('send', [dispatch._dispatch_octoprint, dispatch._dispatch_prusalink])
@pytest.mark.parametrize('gate', [None, lambda: True])
def test_idle_start_cannot_skip_renewal(device, send, gate):
    device.routes['GET', '/api/v1/storage'] = Reply(200, [{'path': '/usb', 'available': True}])
    attempt = idle_start.IdleAttempt()
    token = dispatch._automatic.set(attempt)
    try:
        ok, message = send(1, device.path, 'part.gcode', device.creds, before_start=gate)
    finally:
        dispatch._automatic.reset(token)
    assert not ok and isinstance(message, dispatch.NoStartMessage)
    assert attempt.reason == 'missing_idle_check'
    assert all(request.method == 'GET' for request in device.requests)


@pytest.mark.parametrize('source', [None, 'idle', 'plate_clear'])
def test_ordinary_prusalink_send_is_one_combined_request(device, source):
    device.routes['POST', '/api/files/local'] = Reply(201)
    token = dispatch._automatic.set(source)
    try:
        assert dispatch._dispatch_prusalink(1, device.path, 'part.gcode', device.creds) == (True, 'Print started')
    finally:
        dispatch._automatic.reset(token)
    request, = device.requests
    assert (request.method, request.url) == ('POST', f'http://{HOST}:5000/api/files/local')
    stream = request.kwargs['data']
    assert request.headers == {'X-Api-Key': 'k', 'Content-Type': stream.content_type}
    assert stream.filename == 'part.gcode' and stream.file_field == 'file'
    assert stream.fields == (('select', 'true'), ('print', 'true'))


def test_prusalink_digest_and_exact_success_codes(device):
    printer = prusalink.PrusaLinkPrinter(HOST)
    device.routes['GET', '/api/v1/storage'] = Reply(200, [{'available': True, 'path': '/local'}])
    storage = printer.writable_storage()
    assert storage == '/local'
    path = '/api/v1/files/local/example.gcode'
    device.routes['PUT', path] = Reply(200)
    assert printer.upload_file(device.path, 'dir/example.gcode', storage=storage) is False
    device.routes['POST', path] = Reply(201)
    assert printer.start_print(r'dir\example.gcode', storage=storage) is False
    assert [r.path for r in device.requests] == ['/api/v1/storage', path, path]
    for request in device.requests:
        assert isinstance(request.kwargs['auth'], requests.auth.HTTPDigestAuth)
        assert 'X-Api-Key' not in (request.headers or {})
    device.routes['POST', path] = requests.Timeout()
    with pytest.raises(prusalink.PrusaLinkOutcomeUnknown):
        printer.start_print('example.gcode', storage=storage)


@pytest.mark.parametrize('name', ['bad\n.gcode', 'bad\x7f.gcode', 'x' * 256, 'dir/', '..', ''])
def test_unusable_name_sends_neither_request(device, name):
    for printer, target in [(octoprint.OctoPrintPrinter(HOST, api_key='k'), {}),
                            (prusalink.PrusaLinkPrinter(HOST, api_key='k'), {'storage': '/usb'})]:
        assert printer.upload_file(device.path, name, **target) is False
        assert printer.start_print(name, **target) is False
    assert not device.requests


def test_octoprint_dispatch_refuses_non_gcode_and_unconfirmed_uploads(device):
    for name in ('a.3mf', 'a.bgcode'):
        ok, message = dispatch._dispatch_octoprint(1, device.path, name, device.creds)
        assert ok is False and '.gcode' in message
    assert not device.requests
    device.routes['POST', '/api/files/local'] = Reply(201, {'done': False})
    ok, message = dispatch._dispatch_octoprint(1, device.path, 'a.gcode', device.creds)
    assert ok is False and 'not confirmed' in message and isinstance(message, dispatch.NoStartMessage)
    assert len(device.requests) == 1


def test_resume_needs_the_opt_in_but_pause_and_stop_never_do(graph, monkeypatch):
    from modules.printers import route_utils
    printer = graph.get(Printer, 9)
    monkeypatch.setattr(printer, 'api_type', 'octoprint', raising=False)
    sent = []
    monkeypatch.setattr(route_utils, '_octoprint_command', lambda p, action: sent.append(action) or True)
    monkeypatch.setattr(route_utils, '_bambu_command', lambda *a: pytest.fail('octoprint must never reach the Bambu fallback'))
    assert route_utils._send_printer_command(printer, 'resume_print') is False
    for safety in ('pause_print', 'stop_print', 'cancel_print'):
        assert route_utils._send_printer_command(printer, safety) is True, safety
    support_levels.set_experimental_enabled(graph, printer, True, 3)
    graph.commit()
    assert route_utils._send_printer_command(printer, 'resume_print') is True
    assert sent == ['pause_print', 'stop_print', 'cancel_print', 'resume_print']
