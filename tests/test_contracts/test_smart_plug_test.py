"""Read-only plug checks through the real route, with device I/O replaced."""
import secrets
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from tests.test_contracts.test_printer_control_behavior import control_client, token_client, review_db

URL = '/printers/299/plug/test'
SAVED = text('SELECT plug_type, plug_host, plug_entity_id, plug_auth_token, plug_power_state, '
             'plug_auto_on, plug_auto_off, plug_cooldown_minutes FROM printers WHERE id=299')


@pytest.fixture
def probe(control_client, review_db, monkeypatch, caplog):
    from core import webhook_utils
    from modules.printers import routes_smart_plug as routes, smart_plug

    client, issue, _ = control_client
    client.app.include_router(routes.router)
    token = secrets.token_urlsafe()
    review_db.execute(text("UPDATE printers SET plug_type='homeassistant', plug_host='http://192.0.2.15', "
                           "plug_entity_id='switch.original', plug_auth_token=:token, plug_power_state=1 "
                           "WHERE id=299"), {'token': token})
    review_db.commit()
    monkeypatch.setattr(webhook_utils, '_real_getaddrinfo',
                        lambda host, port, **kw: [(2, 1, 6, '', (host, port))])
    monkeypatch.setattr(smart_plug.crypto, 'decrypt', lambda value: value)
    http = Mock(return_value=(200, '{"state":"off"}'))
    monkeypatch.setattr(smart_plug, '_http_request', http)
    forbidden = Mock(side_effect=AssertionError('A test cannot switch or store power'))
    for name in ('power_on', 'power_off', 'power_toggle', 'ha_switch', 'mqtt_power', '_update_power_state'):
        monkeypatch.setattr(smart_plug, name, forbidden)

    def post(*, scope='write:printers', **kwargs):
        before = review_db.execute(SAVED).one()
        review_db.rollback()
        response = client.post(URL, headers=issue([scope]), **kwargs)
        assert token not in response.text + caplog.text
        assert review_db.execute(SAVED).one() == before
        forbidden.assert_not_called()
        return response

    return post, http, token


def test_saved_token_and_read_only_home_assistant(probe):
    post, http, token = probe
    assert post().json() == dict(ok=True, power_state='off', reason=None)
    http.assert_called_once_with('http://192.0.2.15/api/states/switch.original',
                                 headers={'Authorization': f'Bearer {token}'})


def test_unsaved_connection_and_token_are_private(probe, caplog):
    post, http, _ = probe
    token = secrets.token_urlsafe()
    http.return_value = 200, '{"state":"on"}'
    response = post(json=dict(host='https://192.0.2.16', entity_id='switch.new', auth_token=token))
    assert response.json() == dict(ok=True, power_state='on', reason=None)
    assert token not in response.text + caplog.text
    http.assert_called_once_with('https://192.0.2.16/api/states/switch.new',
                                 headers={'Authorization': f'Bearer {token}'})


def test_saved_token_never_follows_changed_host(probe):
    post, http, _ = probe
    assert post(json={'host': 'http://192.0.2.16'}).json()['reason'] == 'refused'
    http.assert_not_called()


@pytest.mark.parametrize('host', [' HTTP://192.0.2.15. ', 'http://192.0.2.15/'])
def test_saved_token_matches_normalized_home_assistant_host(probe, review_db, host):
    post, http, token = probe
    review_db.execute(text("UPDATE printers SET plug_host=:host WHERE id=299"), {'host': host})
    review_db.commit()
    assert post(json={'host': 'http://192.0.2.15'}).json() == dict(ok=True, power_state='off', reason=None)
    http.assert_called_once_with('http://192.0.2.15/api/states/switch.original',
                                 headers={'Authorization': f'Bearer {token}'})


@pytest.mark.parametrize('host', ['http://[broken', 'http://user@192.0.2.15', 'http://192.0.2.15:bad'])
def test_invalid_saved_host_cannot_supply_token(probe, review_db, host):
    post, http, _ = probe
    review_db.execute(text("UPDATE printers SET plug_host=:host WHERE id=299"), {'host': host})
    review_db.commit()
    assert post(json={'host': 'http://192.0.2.15'}).json()['reason'] == 'refused'
    http.assert_not_called()


def test_tasmota_only_sends_empty_power_query(probe):
    post, http, _ = probe
    http.return_value = 200, '{"POWER":"ON"}'
    response = post(json={'type': 'tasmota', 'host': '192.0.2.17'})
    assert response.json() == dict(ok=True, power_state='on', reason=None)
    http.assert_called_once_with('http://192.0.2.17/cm?cmnd=Power%20')


@pytest.mark.parametrize('status,body,reason', [
    (0, 'HTTP request failed', 'unreachable'), (401, '', 'refused'), (403, '', 'refused'),
    (200, '{"state":"unavailable"}', 'bad_response'), (200, 'invalid', 'bad_response'),
    (502, '', 'bad_response'), (0, 'HTTP response exceeds limit', 'bad_response'),
    (0, 'Destination blocked by local policy', 'blocked'),
])
def test_diagnostic_codes(probe, status, body, reason, caplog):
    post, http, _ = probe
    token = secrets.token_urlsafe()
    http.return_value = status, body or token
    response = post(json=dict(auth_token=token))
    assert response.json() == dict(ok=False, power_state=None, reason=reason)
    assert token not in response.text + caplog.text
    http.assert_called_once()


def test_blocked_address_never_reaches_http(probe):
    post, http, _ = probe
    assert post(json={'host': 'http://127.0.0.1'}).json() == dict(ok=False, power_state=None, reason='blocked')
    http.assert_not_called()


def test_unresolved_host_is_unreachable(probe, monkeypatch):
    from core import webhook_utils
    post, http, _ = probe
    monkeypatch.setattr(webhook_utils, '_real_getaddrinfo', Mock(side_effect=OSError))
    assert post(json={'host': 'http://missing.invalid'}).json()['reason'] == 'unreachable'
    http.assert_not_called()


def test_unresolved_host_during_http_pinning_is_unreachable(probe, monkeypatch):
    from core import webhook_utils
    from modules.printers import plug_http_protocol, smart_plug
    post, _, _ = probe
    monkeypatch.setattr(smart_plug, '_http_request', plug_http_protocol.http_request)
    monkeypatch.setattr(webhook_utils, 'pinned_device_destination',
                        Mock(side_effect=webhook_utils.DeviceHostUnresolved))
    assert post().json()['reason'] == 'unreachable'


@pytest.mark.parametrize('body', [
    {'type': None}, {'type': 'unknown'}, {'host': None}, {'host': ' '},
    {'type': 'mqtt', 'entity_id': None}, {'type': 'mqtt', 'entity_id': ' '},
    {'type': 'tasmota', 'host': '192.0.2.1/cm?cmnd=Power%20ON'},
    {'type': 'tasmota', 'host': 'http://192.0.2.1'}, {'type': 'tasmota', 'host': '192.0.2.1:bad'},
    {'entity_id': '../services/switch/turn_on'}, {'entity_id': None}, {'entity_id': 'switch'},
    {'host': 'http://192.0.2.15:bad'}, {'host': '192.0.2.15'},
])
def test_invalid_settings_never_reach_http(probe, body):
    post, http, _ = probe
    assert post(json=body).json() == dict(ok=False, power_state=None, reason='invalid')
    http.assert_not_called()


@pytest.mark.parametrize('host', [
    'http://192.0.2.15/api', 'http://192.0.2.15?command=on',
    'http://192.0.2.15#plug', 'http://user@192.0.2.15',
])
def test_home_assistant_requires_base_url_before_http(probe, host):
    post, http, token = probe
    response = post(json={'host': host, 'auth_token': token})
    http.assert_not_called()
    assert response.json() == dict(ok=False, power_state=None, reason='invalid')


def test_mqtt_cache_ignores_leftover_http_host(probe, review_db):
    post, http, _ = probe
    review_db.execute(text("UPDATE printers SET plug_type='mqtt', plug_entity_id='same' WHERE id=299"))
    review_db.commit()
    assert post(json={'type': 'mqtt', 'host': None, 'entity_id': 'same'}).json() == dict(
        ok=False, power_state='on', reason='not_supported')
    http.assert_not_called()


@pytest.mark.parametrize('state,topic,expected', [(1, 'same', 'on'), (0, 'same', 'off'),
                                                   (None, 'same', None), (1, 'new', None)])
def test_mqtt_reports_only_matching_cache(probe, review_db, state, topic, expected):
    post, http, _ = probe
    review_db.execute(text("UPDATE printers SET plug_type='mqtt', plug_host=NULL, plug_entity_id='same', "
                           "plug_power_state=:state WHERE id=299"), {'state': state})
    review_db.commit()
    assert post(json={'entity_id': topic}).json() == dict(ok=False, power_state=expected, reason='not_supported')
    http.assert_not_called()


@pytest.mark.parametrize('denial,code', [('scope', 403), ('viewer', 403), ('foreign', 404), ('hardware', 423)])
def test_access_before_device(probe, review_db, monkeypatch, denial, code):
    from modules.printers import routes_smart_plug as routes
    post, http, _ = probe
    if denial == 'viewer':
        review_db.execute(text("UPDATE users SET role='viewer' WHERE id=3"))
    if denial == 'foreign':
        review_db.execute(text('UPDATE printers SET org_id=2, shared=1 WHERE id=299'))
    review_db.commit()
    hardware = Mock(side_effect=HTTPException(423))
    monkeypatch.setattr(routes, 'require_hardware', hardware)
    response = post(scope='read:printers' if denial == 'scope' else 'write:printers')
    assert response.status_code == code
    if denial == 'foreign':
        assert response.json()['detail'] == 'Printer not found'
    assert hardware.call_count == int(denial == 'hardware')
    http.assert_not_called()


def test_validation_never_echoes_token(probe, caplog):
    post, http, token = probe
    response = post(json={'auth_token': [token]})
    assert response.status_code == 422
    assert token not in response.text + caplog.text
    http.assert_not_called()
