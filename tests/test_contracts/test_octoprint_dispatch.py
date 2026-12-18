"""OctoPrint dispatch: refused without the Experimental opt-in, allowed with it, explicit routing
(never the PrusaLink fallthrough), and both HTTP adapters that can check again between upload and start."""
from contextlib import nullcontext
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

import pytest
import requests
from sqlalchemy import text

from modules.printers import dispatch, idle_start, support_levels
from modules.printers.adapters import octoprint, prusalink
from modules.printers.models import Printer
from tests.support.device_http import route_device_requests
from tests.support.octoprint_http import Octo, Reply, upload_body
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


# Independent reference for monitor and dispatch resolution at c23278c6.
def _old_origin(host, port):
    """http://host:port from a configured host (optionally host:port or [v6]:port), else None."""
    raw = str(host or "").strip()
    if not raw or any(ord(c) <= 32 or ord(c) == 127 for c in raw):
        return None
    if raw.count(":") > 1 and not raw.startswith("["):
        raw = f"[{raw}]"
    try:
        parts = urlsplit("//" + raw)
        hostname, parsed_port = parts.hostname, parts.port
    except ValueError:
        return None
    if not hostname or parts.username is not None or parts.password is not None \
            or parts.path or parts.query or parts.fragment:
        return None
    use_port = parsed_port if parsed_port is not None else port
    if type(use_port) is not int or not 1 <= use_port <= 65535:
        return None
    if ":" in hostname:
        hostname = f"[{hostname}]"
    return f"http://{hostname}:{use_port}"


def _old_dispatch_origin(address):
    host, port = address, 80
    if ":" in address:
        h, p = address.rsplit(":", 1)
        try:
            host, port = h, int(p)
        except ValueError:
            pass
    return _old_origin(host, port)


@pytest.mark.parametrize('address', [
    'octopi.local', 'octopi.local:5000', 'octopi.local: 5000', 'octopi.local/',
    'http://octopi.local', 'http://octopi.local:5000', '[::1]:5000', '::1', '10.0.0.5',
    'OctoPi.LOCAL:5000', '[fd00::5]', 'octopi.local:65536',
])
def test_monitor_matches_dispatch_address(review_db, tmp_path, monkeypatch, address):
    from core.license_monitor import connection_fingerprint
    from modules.printers.monitors.live_state import stage_idle
    configure_dispatch(review_db, tmp_path, monkeypatch, protocol='octoprint')
    review_db.execute(text('UPDATE printers SET api_host=:host WHERE id=59'), {'host': address})
    review_db.commit()
    info = dispatch._get_printer_info(59)
    sent_to = octoprint.OctoPrintPrinter(info['ip'], info['port']).base_url if info else None
    owner = SimpleNamespace(host=address, client=octoprint.OctoPrintPrinter(address))
    assert owner.client.base_url == _old_origin(address, 80)
    assert sent_to == _old_dispatch_origin(address)
    status = SimpleNamespace(raw_data={'state': {'flags': {'operational': True, 'ready': True}}})
    stage_idle(owner, status, 'octoprint')
    if owner.client.base_url is None:
        assert owner._idle_target is None
    elif sent_to:
        assert owner.client.base_url == sent_to
        assert owner._idle_target == connection_fingerprint(info['api_type'], info['ip'], info['port'], None)


def test_bare_ipv6_cannot_authorize_a_different_dispatch_target(review_db, tmp_path, monkeypatch):
    from core.license_monitor import connection_fingerprint
    from modules.printers.monitors.live_state import stage_idle
    configure_dispatch(review_db, tmp_path, monkeypatch, protocol='octoprint')
    # The old dispatch splitter could mistake the last group for a port.
    address = '2001:db8::1:5000'
    review_db.execute(text('UPDATE printers SET api_host=:host WHERE id=59'), {'host': address})
    review_db.commit()
    info = dispatch._get_printer_info(59)
    owner = SimpleNamespace(host=address, client=octoprint.OctoPrintPrinter(address))
    assert owner.client.base_url == _old_origin(address, 80) == 'http://[2001:db8::1:5000]:80'
    assert _old_dispatch_origin(address) == 'http://[2001:db8::1]:5000'
    assert (info['ip'], info['port']) == ('2001:db8::1', 5000)
    stage_idle(owner, SimpleNamespace(raw_data={'state': {'flags': {'operational': True, 'ready': True}}}),
               'octoprint')
    assert owner._idle_target != connection_fingerprint('octoprint', info['ip'], info['port'], None)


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
def test_split_upload_then_single_use_gate_then_start(device, kind, caplog):
    caplog.set_level('INFO', logger='odin.dispatch')
    caplog.set_level('INFO', logger=prusalink.__name__)
    name = 'part #1+é.gcode'
    encoded = 'part%20%231%2B%C3%A9.gcode'
    events = []
    path = '/api/files/local/' + encoded if kind == 'octoprint' else '/api/v1/files/usb/' + encoded

    def upload(request):
        events.append('upload')
        body = request.kwargs['data']
        if kind == 'octoprint':
            assert body.filename == name and body.fields == (('select', 'false'), ('print', 'false'))
            return Reply(201, upload_body(name))
        assert request.headers == {'X-Api-Key': 'k', 'Content-Length': '4', 'Print-After-Upload': '?0',
                                   'Overwrite': '?1', 'Content-Type': 'application/octet-stream'}
        assert body.read() == b'G28\n' and body.seekable()
        return Reply(201)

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
        return allowed and events == ['upload', 'prepare', 'gate']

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
    if kind == 'prusalink':
        assert caplog.text.count(f'printer 59: uploading {name} with overwrite enabled') == 2


@pytest.mark.parametrize('kind', ['octoprint', 'prusalink'])
def test_inner_pre_upload_refusal_sends_nothing(device, kind, monkeypatch):
    from modules.printers import dispatch_acquisition
    from modules.printers.dispatch_ams_gate import record_refusal
    monkeypatch.setattr(dispatch_acquisition, 'bounded_status_is_idle', lambda *a: True)
    monkeypatch.setattr(idle_start, 'refusal', lambda *a, **kw: None)
    engine = SimpleNamespace(connect=nullcontext)
    attempt = idle_start.IdleAttempt()

    def inner():
        pytest.fail('Must not consume the command gate')

    inner.prepare = lambda: pytest.fail('Must not prepare the command')
    inner.before_upload = lambda: record_refusal(inner, 'busy', 'The printer is busy.')
    creds = {**device.creds, 'api_type': kind}
    gate = idle_start.start_gate(engine, 59, inner, creds, attempt)
    token = dispatch._automatic.set(attempt)
    try:
        ok, message = getattr(dispatch, '_dispatch_' + kind)(1, device.path, 'job.gcode', creds,
                                                            before_start=gate)
    finally:
        dispatch._automatic.reset(token)
    assert not ok and isinstance(message, dispatch.NoStartMessage)
    assert message == 'The printer is busy.' and attempt.reason == 'busy'
    assert not device.requests


def test_idle_gate_leaves_command_only_inner_gate_for_start(monkeypatch):
    from core import auto_start_gap
    from modules.printers import dispatch_acquisition

    monkeypatch.setattr(dispatch_acquisition, 'bounded_status_is_idle', lambda *a: True)
    monkeypatch.setattr(idle_start, 'refusal', lambda *a, **kw: None)
    monkeypatch.setattr(auto_start_gap, 'record_start', lambda *a, **kw: None)
    calls = []

    def inner():
        calls.append('command')
        return True

    gate = idle_start.start_gate(SimpleNamespace(connect=nullcontext), 59, inner,
                                 {'api_type': 'octoprint'}, idle_start.IdleAttempt())
    assert gate.before_upload() is True
    assert calls == []
    assert gate() is True
    assert calls == ['command']


@pytest.mark.parametrize('locked', [True, False])
def test_license_check_before_upload_preserves_single_use_admission(device, monkeypatch, locked):
    from core import license_lock
    from modules.printers.license_start_gate import create_license_gate
    events = []
    monkeypatch.setattr(license_lock, 'enabled', lambda: True)
    def snapshot(engine, pid):
        events.append('check')
        return SimpleNamespace(detail={'message': 'Printer locked.'}) if locked else None
    monkeypatch.setattr(license_lock, 'printer_refusal', snapshot)
    monkeypatch.setattr(license_lock, 'admit_start', lambda *a, **k: events.append('admit'))
    gate = create_license_gate(None, job={'id': 1, 'printer_id': 59}, claim_token='example')
    device.routes['POST', '/api/files/local'] = lambda r: events.append('upload') or Reply(201, upload_body('job.gcode'))
    device.routes['POST', '/api/files/local/job.gcode'] = lambda r: events.append('start') or Reply(204)
    ok, _ = dispatch._dispatch_octoprint(1, device.path, 'job.gcode', device.creds, before_start=gate)
    assert ok is not locked
    assert events == (['check'] if locked else ['check', 'upload', 'admit', 'start'])
    assert len(device.requests) == (0 if locked else 2)


@pytest.mark.parametrize('original,local,saved', [
    ('.hidden.gcode', {'name': 'hidden.gcode'}, 'hidden.gcode'),
    ('two parts.gcode', {'path': 'two_parts.gcode'}, 'two_parts.gcode'),
    ('two parts.gcode', {'name': 'two parts.gcode', 'path': 'two_parts.gcode'}, 'two_parts.gcode'),
    ('part.gcode', {'name': 'part.gcode', 'path': 'part.gcode'}, 'part.gcode'),
    ('part.gcode', {'name': 'new #1.gcode', 'path': 'new #1.gcode'}, 'new #1.gcode'),
])
def test_selects_saved_filename(device, original, local, saved):
    path = '/api/files/local/' + quote(saved, safe='')
    device.routes['POST', '/api/files/local'] = Reply(201, {'done': True, 'files': {'local': {'origin': 'local', **local}}})
    device.routes['POST', path] = Reply(204)
    assert dispatch._dispatch_octoprint(1, device.path, original, device.creds) == (True, 'Print started')
    assert [r.path for r in device.requests] == ['/api/files/local', path]
    assert device.requests[0].kwargs['data'].filename == original


@pytest.mark.parametrize('local', [
    {'name': 'file.gcode', 'path': 'sub/file.gcode'}, {'name': r'sub\file.gcode'},
    None, {}, {'name': 'file.gcode', 'path': None}, {'name': ''}, {'name': '..'},
    {'name': 'bad\n.gcode'}, {'path': 'bad\x85.gcode'}, {'path': 'x' * 256},
])
def test_invalid_saved_filename_never_selects_original(device, local, caplog):
    device.routes['POST', '/api/files/local'] = Reply(201, {'done': True, 'files': {'local': local}})
    ok, message = dispatch._dispatch_octoprint(1, device.path, 'part.gcode', device.creds)
    assert not ok and isinstance(message, dispatch.NoStartMessage)
    assert message == 'The file was uploaded, but ODIN cannot identify the saved file and will not start the print.'
    assert any(r.levelname == 'WARNING' and message in r.getMessage() for r in caplog.records)
    assert len(device.requests) == 1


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


@pytest.mark.parametrize('change', [
    {'ip': '192.0.2.61'}, {'port': 80}, {'api_key': 'changed'}, {'printer_id': 60},
])
def test_prusalink_storage_refusal_is_per_connection(device, monkeypatch, change):
    assert {**device.creds, **change} != device.creds
    monkeypatch.setattr(prusalink, '_no_storage', {})
    checks = []

    def gate():
        pytest.fail('No storage for a start')

    gate.prepare = gate
    gate.before_upload = lambda: checks.append('check') or True

    def attempt(creds):
        idle = idle_start.IdleAttempt()
        token = dispatch._automatic.set(idle)
        try:
            ok, message = dispatch._dispatch_prusalink(1, device.path, 'job.gcode', creds, before_start=gate)
        finally:
            dispatch._automatic.reset(token)
        assert not ok and isinstance(message, dispatch.NoStartMessage)
        assert idle.reason == 'starts_with_the_upload'

    device.routes['GET', '/api/v1/storage'] = Reply(503)
    attempt(device.creds)
    device.routes['GET', '/api/v1/storage'] = Reply(404)
    attempt(device.creds)
    attempt(device.creds)
    assert len(device.requests) == len(checks) == 2
    attempt({**device.creds, **change})
    assert len(device.requests) == len(checks) == 3
    attempt(device.creds)
    assert len(device.requests) == len(checks) == (3 if 'printer_id' in change else 4)
    assert all(r.method == 'GET' and r.path == '/api/v1/storage' for r in device.requests)


def test_prusalink_digest_and_exact_success_codes(device):
    printer = prusalink.PrusaLinkPrinter(HOST)
    device.routes['GET', '/api/v1/storage'] = Reply(200, [{'available': True, 'path': '/local'}])
    storage = printer.writable_storage()
    assert storage == '/local'
    path = '/api/v1/files/local/example.gcode'
    device.routes['PUT', path] = Reply(200)
    assert printer.upload_file(device.path, 'dir/example.gcode', storage=storage) is False
    device.routes['POST', path] = Reply(201)
    with pytest.raises(prusalink.PrusaLinkOutcomeUnknown):
        printer.start_print(r'dir\example.gcode', storage=storage)
    assert [r.path for r in device.requests] == ['/api/v1/storage', path, path]
    for request in device.requests:
        assert isinstance(request.kwargs['auth'], requests.auth.HTTPDigestAuth)
        assert 'X-Api-Key' not in (request.headers or {})
    device.routes['POST', path] = requests.Timeout()
    with pytest.raises(prusalink.PrusaLinkOutcomeUnknown):
        printer.start_print('example.gcode', storage=storage)


@pytest.mark.parametrize('status', [401, 403, 404, 409])
def test_prusalink_explicit_refusal(device, status):
    device.routes['POST', '/api/v1/files/local/example.gcode'] = Reply(status)
    printer = prusalink.PrusaLinkPrinter(HOST, api_key='k')
    assert printer.start_print('example.gcode', storage='/local') is False
    assert len(device.requests) == 1


@pytest.mark.parametrize('flags', [{}, {'read_only': None}, {'read_only': False}])
def test_prusalink_accepts_available_storage_unless_read_only(device, flags):
    device.routes['GET', '/api/v1/storage'] = Reply(200, [
        {'path': '/locked', 'available': True, 'read_only': True},
        {'path': '/usb', 'available': True, **flags},
    ])
    assert prusalink.PrusaLinkPrinter(HOST, api_key='k').writable_storage() == '/usb'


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
