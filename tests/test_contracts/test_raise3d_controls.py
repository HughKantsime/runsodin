"""Exercise the shared monitor-only guard and the final device boundary."""
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from modules.printers import route_utils, support_levels
from tests.test_contracts.test_cert_A_harness import fernet_env
from tests.test_contracts.test_printer_support_levels import (
    CONTROL_ACTIONS, CONTROL_BODIES, SAFETY_ACTIONS, experimental_app, make_superadmin, review_db, token_client,
)


@pytest.mark.parametrize('action', [a for a in CONTROL_ACTIONS + SAFETY_ACTIONS if a != 'clear-errors'])
def test_no_http_control_reaches_the_printer(experimental_app, review_db, action):
    client, headers, sent = experimental_app
    review_db.execute(text("UPDATE printers SET api_type='raise3d',gcode_state='PRINTING' WHERE id=9"))
    review_db.commit()
    response = client.post(f'/printers/9/{action}', headers=headers, json=CONTROL_BODIES.get(action))
    assert response.status_code == 409
    assert response.json()['detail'] == {'code': support_levels.MONITOR_ONLY_NOT_AVAILABLE,
                                         'message': support_levels.MONITOR_ONLY_DETAIL}
    assert not sent


@pytest.mark.parametrize('action', ['pause_print', 'stop_print', 'cancel_print', 'resume_print', 'lights',
                                    'set_print_speed', 'fan', 'skip_objects', 'unknown'])
def test_command_and_bambu_fallback_are_blocked(action, monkeypatch):
    printer = SimpleNamespace(id=9, api_type=' Raise3D ', api_host='192.0.2.60', api_key=None)
    monkeypatch.setattr(route_utils, '_bambu_command', lambda *args: pytest.fail('Bambu fallback'))
    assert support_levels.command_refusal(printer, action) == support_levels.MONITOR_ONLY_REFUSAL
    assert not route_utils._send_printer_command(printer, action)
    assert not route_utils._bambu_command_direct(printer, action)


def test_cannot_opt_in(experimental_app, review_db):
    client, headers, sent = experimental_app
    review_db.execute(text("UPDATE printers SET api_type='raise3d' WHERE id=9"))
    make_superadmin(review_db)
    for capability in ('enabled', 'send_jobs'):
        response = client.put('/printers/9/experimental-actions', headers=headers, json={capability: True})
        assert response.status_code == 409
    assert not support_levels.opt_in_applies('raise3d') and not sent


def test_password_required_encrypted_and_cleared_on_type_change(experimental_app, review_db, fernet_env):
    from core import crypto
    client, headers, _ = experimental_app
    payload = {'api_type': 'raise3d', 'api_host': '192.0.2.60'}
    assert client.post('/printers', headers=headers, json={**payload, 'name': 'print-test'}).status_code == 400
    assert client.patch('/printers/9', headers=headers, json=payload).status_code == 400
    result = client.patch('/printers/9', headers=headers, json={**payload, 'api_key': 'fixture-only'})
    assert result.status_code == 200 and result.json()['support_level'] == 'experimental'
    assert result.json()['has_api_key'] and 'fixture-only' not in result.text

    def stored():
        return review_db.scalar(text('SELECT api_key FROM printers WHERE id=9'))
    encrypted = stored()
    assert 'fixture-only' not in encrypted and crypto.decrypt(encrypted) == 'fixture-only'
    assert client.patch('/printers/9', headers=headers, json={'nickname': 'test'}).status_code == 200
    assert stored() == encrypted
    assert client.patch('/printers/9', headers=headers, json={'api_key': ''}).status_code == 400
    assert client.patch('/printers/9', headers=headers, json={'api_type': 'moonraker'}).status_code == 200
    assert stored() is None


def test_add_and_read_raise3d_without_revealing_password(experimental_app, review_db, fernet_env):
    client, headers, _ = experimental_app
    # Other rows in the review fixture predate the required slot count.
    review_db.execute(text("UPDATE printers SET slot_count=4 WHERE slot_count IS NULL"))
    review_db.commit()
    data = {'name': 'RaiseTest', 'api_type': 'raise3d', 'api_key': 'synthetic-test-only'}
    assert client.post('/printers', headers=headers, json=data).status_code == 400
    response = client.post('/printers', headers=headers, json={**data, 'api_host': '192.0.2.60'})
    assert response.status_code == 201
    pid = response.json()['id']
    detail = client.get(f'/printers/{pid}', headers=headers)
    listing = client.get('/printers', headers=headers)
    assert detail.status_code == listing.status_code == 200
    for item in (response.json(), detail.json(), next(p for p in listing.json() if p['id'] == pid)):
        assert item['support_level'] == 'experimental' and 'api_key' not in item
    assert 'synthetic-test-only' not in response.text + detail.text + listing.text
    assert 'synthetic-test-only' not in str(review_db.scalars(text("SELECT details FROM audit_logs WHERE entity_id=:id"), {'id': pid}).all())
