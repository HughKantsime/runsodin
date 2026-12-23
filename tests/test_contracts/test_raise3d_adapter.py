import logging
from types import SimpleNamespace

import pytest
import requests

from modules.printers.adapters import raise3d
from tests.support.octoprint_http import Reply
from tests.support.raise3d_http import HOST, JOB, LOGIN, STATE, SYSTEM, raise_http  # noqa: F401

BASIC = '/v1/printer/basic'
NOZZLE1 = '/v1/printer/nozzle1'
NOZZLE2 = '/v1/printer/nozzle2'


def printer(host=HOST):
    return raise3d.Raise3DPrinter(host, api_key='abc')


def test_signature_vector_pinning_and_get_only(raise_http, monkeypatch):
    from core import webhook_utils
    pinned = []
    request = webhook_utils.device_request

    def record(method, url, **kwargs):
        assert raise_http.checked[-1] == url
        pinned.append((method, url))
        return request(method, url, **kwargs)

    monkeypatch.setattr(webhook_utils, 'device_request', record)
    client = printer()
    assert client.get_system() == {'machine_name': 'Test printer', 'model': 'Pro3', 'firmware_version': '1.2'}
    for _ in range(2):
        status = client.get_status()
        assert status.internal_state == 'PRINTING' and status.nozzle_temp == 214
        assert len(status.extruders) == 2 and status.remaining_minutes == 14
        assert 'synthetic-session-value' not in repr(status)
    first, *reads = raise_http.requests
    assert first.url == f'http://{HOST}:10800/v1/login'
    assert first.kwargs['params'] == {'timestamp': 1700000000000, 'sign': 'e60d188c1d0e099b295544aaf6248211'}
    assert len(reads) == 11 and all(r.kwargs['params'] == {'token': 'synthetic-session-value'} for r in reads)
    assert all(r.kwargs['timeout'] == 5 and r.kwargs['stream'] for r in raise_http.requests)
    assert pinned == [('GET', url) for url in raise_http.checked] == [(r.method, r.url) for r in raise_http.requests]


def test_one_nozzle_and_custom_port(raise_http):
    raise_http.routes['GET', SYSTEM] = Reply(200, {'status': 1, 'data': {'machine_name': 'One'}})
    client = printer(HOST + ':12345')
    assert client.get_system()['model'] == ''
    assert len(client.get_status().extruders) == 1
    assert all(':12345/' in r.url and 'nozzle2' not in r.url for r in raise_http.requests)


@pytest.mark.parametrize('again', [True, False])
@pytest.mark.parametrize('expired', [Reply(401, {}), Reply(200, {'status': 0, 'error': {'code': 401}}),
                                     Reply(200, {'status': 0, 'error': {'code': '401'}})])
def test_one_login_retry_on_expired_session(raise_http, again, expired):
    client = printer()
    assert client.get_system()
    replies = iter([expired, expired if again else raise_http.routes['GET', STATE]])
    raise_http.routes['GET', STATE] = lambda request: next(replies)
    raise_http.routes['GET', LOGIN] = Reply(200, {'status': 1, 'data': {'token': 'replacement'}})
    assert client.get_status().state.value == ('DISCONNECTED' if again else 'PRINTING')
    assert [r.path for r in raise_http.requests][:5] == [LOGIN, SYSTEM, STATE, LOGIN, STATE]
    assert raise_http.requests[4].kwargs['params'] == {'token': 'replacement'}
    if again:
        assert len(raise_http.requests) == 5
        assert client.get_status().state.value == 'DISCONNECTED'
        assert len(raise_http.requests) == 5


def test_successful_login_releases_slot_for_next_client(raise_http):
    assert printer().get_system() and printer(HOST + ':10800').get_system()
    assert [r.path for r in raise_http.requests] == [LOGIN, SYSTEM, LOGIN, SYSTEM]


def test_interactive_sign_in_is_independent_of_monitor_failures(raise_http):
    accepted = raise_http.routes['GET', LOGIN]

    def sign_in(request):
        params = request.kwargs['params']
        return accepted if params['sign'] == raise3d.login_signature('new', params['timestamp']) else Reply(401, {})

    raise_http.routes['GET', LOGIN] = sign_in
    assert printer().get_system() is None
    assert raise3d.test_connection(HOST, 'new')['success']
    assert raise3d.Raise3DPrinter(HOST, api_key='new').get_diagnostics()['success']
    assert printer().get_system() is None
    assert [r.path for r in raise_http.requests].count(LOGIN) == 3

    result = raise3d.test_connection(HOST, 'wrong')
    assert result['reason'] == 'auth' and 'rejected the access password' in result['error']
    count = len(raise_http.requests)
    raise_http.now += 29
    assert 'Wait 30 seconds' in raise3d.test_connection(HOST, 'wrong')['error']
    assert printer().get_diagnostics()['reason'] == 'unknown'
    assert len(raise_http.requests) == count
    raise_http.now += 1
    assert raise3d.test_connection(HOST, 'wrong')['reason'] == 'auth'
    assert len(raise_http.requests) == count + 1


def test_refused_fresh_session_delays_tests_but_not_the_monitor(raise_http):
    raise_http.routes['GET', SYSTEM] = Reply(200, {'status': 0, 'error': {'code': '401'}})
    assert raise3d.test_connection(HOST, 'abc')['reason'] == 'auth'
    assert printer().get_diagnostics()['reason'] == 'unknown'
    assert [r.path for r in raise_http.requests] == [LOGIN, SYSTEM]
    assert printer().get_status().internal_state == 'PRINTING'


@pytest.mark.parametrize('failure', [Reply(200, {'status': 0, 'error': {'msg': 'rejected'}}),
                                     Reply(200, {'status': 1, 'data': {'token': ' '}}), TimeoutError()])
def test_login_throttle_includes_failed_attempts_and_new_clients(raise_http, failure):
    raise_http.routes['GET', LOGIN] = failure
    assert printer().get_system() is None
    raise_http.now += 29
    assert printer(HOST + ':10800').get_system() is None
    assert len(raise_http.requests) == 1
    raise_http.now += 1
    assert printer().get_system() is None
    assert len(raise_http.requests) == 2


@pytest.mark.parametrize('running,expected', [('idle', 'IDLE'), ('completed', 'IDLE'), ('error', 'ERROR'),
                                               ('busy', 'UNKNOWN'), ('running', 'UNKNOWN'), ('paused', 'UNKNOWN')])
@pytest.mark.parametrize('missing', [Reply(404, {}), Reply(200, {'status': 0, 'error': {'code': 404}}),
                                     Reply(200, {'status': -1, 'error': {'code': '404'}})])
def test_unavailable_job_is_no_job(raise_http, running, expected, missing):
    raise_http.routes['GET', STATE] = Reply(200, {'status': 1, 'data': {'running_status': running}})
    raise_http.routes['GET', JOB] = missing
    assert printer().get_status().state.value == expected
    assert [r.path for r in raise_http.requests] == [LOGIN, STATE, JOB, BASIC, NOZZLE1]


@pytest.mark.parametrize('job,expected', [({}, 'IDLE'), ({'job_status': None}, 'UNKNOWN'),
                                          ({'job_status': 'future'}, 'UNKNOWN')])
def test_idle_with_partial_job(raise_http, job, expected):
    raise_http.routes['GET', STATE] = Reply(200, {'status': 1, 'data': {'running_status': 'idle'}})
    raise_http.routes['GET', JOB] = Reply(200, {'status': 1, 'data': job})
    assert printer().get_status().state.value == expected


@pytest.mark.parametrize('failure', [
    Reply(500, {}), Reply(200, {}), Reply(200, {'status': 1, 'data': []}), Reply(200, {'status': 0}),
    Reply(200, {'status': -1, 'error': {'code': '500'}}), Reply(200, {'status': 0, 'error': {'code': 404.0}}),
])
def test_invalid_job_reply_is_not_evidence_of_idle(raise_http, failure):
    raise_http.routes['GET', STATE] = Reply(200, {'status': 1, 'data': {'running_status': 'idle'}})
    raise_http.routes['GET', JOB] = failure
    assert printer().get_status().state.value == 'UNKNOWN'


@pytest.mark.parametrize('path', [BASIC, NOZZLE1, NOZZLE2])
@pytest.mark.parametrize('failure', [Reply(404, {}), Reply(500, {}), Reply(200, {'status': 0}), Reply(200, {})])
def test_missing_temperature_preserves_other_readings(raise_http, path, failure):
    client = printer()
    assert client.get_system()
    raise_http.routes['GET', path] = failure
    status = client.get_status()
    assert status.internal_state == 'PRINTING' and status.progress_percent == 42
    assert status.bed_temp == (None if path == BASIC else 59)
    assert [n['temp'] for n in status.extruders] == [None if path == NOZZLE1 else 214, None if path == NOZZLE2 else 189]


@pytest.mark.parametrize('path', [STATE, JOB, BASIC, NOZZLE1, NOZZLE2])
def test_only_first_transport_failure_disconnects(raise_http, path):
    client = printer()
    assert client.get_system()
    raise_http.routes['GET', path] = TimeoutError()
    assert client.get_status().state.value == ('DISCONNECTED' if path == STATE else 'UNKNOWN')
    assert raise_http.requests[-1].path == path


@pytest.mark.parametrize('path', [JOB, BASIC, NOZZLE1, NOZZLE2])
def test_later_auth_failure_still_retries_once(raise_http, path):
    client = printer()
    assert client.get_system()
    raise_http.routes['GET', path] = Reply(200, {'status': 0, 'error': {'code': '401'}})
    assert client.get_status().state.value == 'DISCONNECTED'
    assert [r.path for r in raise_http.requests][-3:] == [path, LOGIN, path]


@pytest.mark.parametrize('silent', [False, True])
def test_diagnostics_describe_the_final_read_after_reauthentication(raise_http, silent):
    retry = TimeoutError() if silent else raise_http.routes['GET', STATE]
    replies = iter([Reply(200, {'status': 0, 'error': {'code': '401'}}), retry])
    raise_http.routes['GET', STATE] = lambda request: next(replies)
    result = printer().get_diagnostics()
    assert result['success'] == (not silent)
    reading = result['reads']['/printer/runningstatus']
    assert reading['http'] == ('no answer' if silent else 200)
    assert 'error_code' not in reading
    paths = [LOGIN, SYSTEM, STATE, LOGIN, STATE]
    assert [r.path for r in raise_http.requests] == (paths if silent else paths + [JOB, BASIC, NOZZLE1])


@pytest.mark.parametrize('raw', [b'not json', b'{"status":1,', b'[]', b'{}', b'{"status":true,"data":{}}',
                                 b'{"status":1,"data":{"model":"X"}}' + b' ' * 65536])
def test_bad_or_oversized_body_is_rejected(raise_http, raw):
    raise_http.routes['GET', SYSTEM] = Reply(200, {}, raw=raw)
    assert printer().get_system() is None


def test_whole_body_deadline(raise_http, monkeypatch):
    from modules.printers.adapters import ultimaker
    clock = iter([0, 1, 2, 3, 14])
    monkeypatch.setattr(ultimaker, 'time', SimpleNamespace(monotonic=lambda: next(clock, 14)))
    assert printer().get_system() is None
    assert [r.path for r in raise_http.requests] == [LOGIN, SYSTEM]


def test_blocked_before_transport(raise_http, monkeypatch):
    from core.itar import ItarOutboundBlocked

    def deny(url):
        raise ItarOutboundBlocked('blocked')
    monkeypatch.setattr('core.itar.enforce_request_destination', deny)
    assert printer().get_system() is None
    assert printer('user@host').get_system() is None
    assert not raise_http.requests


def test_transport_exception_and_peer_text_never_reach_logs(raise_http, caplog):
    caplog.set_level(logging.DEBUG)
    raise_http.routes['GET', SYSTEM] = requests.ConnectionError('http://example/?token=synthetic-session-value&sign=private')
    result = raise3d.test_connection(HOST, 'fixture-password')
    assert result['reason'] == 'unreachable'
    assert any('ConnectionError' in r.getMessage() for r in caplog.records)
    for word in ('http://', 'synthetic-session-value', 'sign=', 'fixture-password', 'token='):
        assert word not in caplog.text + repr(result)


def test_never_forward_a_session_echoed_as_identity_or_job_name(raise_http):
    client = printer()
    raise_http.routes['GET', SYSTEM] = Reply(200, {'status': 1, 'data': {'model': 'synthetic-session-value'}})
    assert client.get_system() is None
    raise_http.routes['GET', JOB] = Reply(200, {'status': 1, 'data': {
        'job_status': 'running', 'file_name': 'job-synthetic-session-value'}})
    status = client.get_status()
    assert status.internal_state == 'UNKNOWN' and 'synthetic-session-value' not in repr(status)


def test_nested_password_echo_invalidates_identity(raise_http):
    raise_http.routes['GET', SYSTEM] = Reply(200, {'status': 1, 'data': {
        'model': 'Pro3', 'extra': [{'text': 'echo-abc'}]}})
    assert printer().get_system() is None
