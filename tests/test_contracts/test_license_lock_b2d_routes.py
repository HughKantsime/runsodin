"""B2d hardware boundary. All transports are local doubles."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from core import license_lock as policy
from tests.test_contracts.test_controlled_postgres import native_pg
from tests.test_contracts.test_education_review_workflow import review_db, review_session
from tests.test_contracts.test_license_user_limits import signed_license
from tests.test_contracts.test_license_policy_b1 import policy_db, pick, status
from tests.test_contracts.test_license_lock_b2a_admission import _count_queries
from tests.test_contracts.test_license_lock_b2b_exempt_attempt import _attempt, _telemetry

FLAG = 'ODIN_LICENSE_FLEET_LOCK_ENABLED'
STARTED = 'license_lock_enforcement_started'
HOST = '192.0.2.10'
COMMANDS = {
    'speed': {'speed': 2}, 'fan': {'fan': 'chamber', 'speed': 5}, 'clear-errors': None,
    'lights': None, 'skip-objects': {'print_job_id': 1, 'object_ids': [1]},
    'sync-ams': None, 'bambu/sync-ams': None, 'ams/refresh': None,
    'ams/0/slots/0': dict(preset_id='PLA', material='PLA', color='FFFFFF',
                          nozzle_temp_min=190, nozzle_temp_max=225),
    'plug/on': None, 'plug/off': None, 'plug/toggle': None, 'plug/energy': None, 'plug/state': None,
    'plug/mqtt-energy': None,
    '/printers/test-connection': dict(api_host=HOST, api_type='bambu', serial='test', access_code='test'),
    '/bambu/test-connection': dict(ip_address=HOST, serial_number='test', access_code='test'),
    '/system/troubleshooting/printer': {'printer_id': 10},
    'pause': None, 'resume': None, 'stop': None,
    'camera/rediscover': None, '/profiles/101/apply': {'printer_id': 10},
}
READS = ('live-status', '/printers/live-status', 'telemetry', 'hms-history', 'plug', 'ams/presets',
         'nozzle-status', 'slots', 'ams/current', 'ams/environment', 'timelapse-status')


def request(client, name, **kwargs):
    method = 'GET' if name in (*READS, 'plug/energy', 'plug/mqtt-energy', 'plug/state') else 'PUT' if name == 'ams/0/slots/0' else 'POST'
    path = name if name.startswith('/') else '/printers/10/' + name
    return client.request(method, path, json=COMMANDS.get(name), **kwargs)


def setup_routes(db, monkeypatch, *, real_senders=False):
    from core import crypto
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.printers import (routes_controls, routes_crud, routes_status, routes_ams, routes_ams_env,
                                  routes_bambu, routes_discovery, routes_smart_plug, routes_timelapse_status, smart_plug,
                                  monitor_commands, print_objects, route_utils)
    from modules.printers.telemetry.bambu import session, tray_setting, ams_configuration
    from modules.system import troubleshooting, profile_routes, routes_license_selection
    app = FastAPI()
    for module in (routes_crud, routes_controls, routes_status, routes_ams, routes_ams_env, routes_bambu,
                   routes_smart_plug, routes_discovery, routes_timelapse_status, troubleshooting, profile_routes, routes_license_selection):
        app.include_router(module.router)
    actor = dict(id=3, role='admin', group_id=None)
    engine = db.get_bind()

    def session_db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = session_db
    app.dependency_overrides[get_current_user] = lambda: actor
    db.execute(text("UPDATE printers SET api_host=:h, api_key='test', plug_type='mqtt', "
                    "gcode_state='IDLE', last_seen=CURRENT_TIMESTAMP WHERE id=10"), {'h': HOST})
    db.execute(text("INSERT INTO printer_profiles(id,created_by,org_id,name,slicer,category,file_format,raw_content) "
                    "VALUES(101,3,1,'Test','klipper','temperature','json',:body)"),
               {'body': '{"nozzle_temp":205,"bed_temp":60}'})
    db.commit()
    calls = []

    def transport(name, result):
        def send(*args, **kwargs):
            calls.append(name)
            return result
        return send

    monkeypatch.setenv('ODIN_TELEMETRY_V2', '1')
    monkeypatch.setattr(crypto, 'decrypt', lambda value: 'test|test')
    monkeypatch.setattr(route_utils, '_check_ssrf_blocklist', lambda host: [HOST] if host == 'alias.test' else [])
    monkeypatch.setattr(routes_crud, '_check_ssrf_blocklist', lambda host: [HOST] if host == 'alias.test' else [])
    monkeypatch.setattr(routes_bambu, 'BAMBU_AVAILABLE', True)
    monkeypatch.setattr(routes_bambu, 'test_bambu_connection', transport('probe', {'success': True}))
    if not real_senders:
        monkeypatch.setattr(routes_controls, '_send_printer_command', transport('control', True))
        monkeypatch.setattr(monitor_commands, 'request_command', transport('monitor', 'accepted'))
    monkeypatch.setattr(routes_controls, '_bambu_command_direct', transport('direct', True))
    monkeypatch.setattr(tray_setting, 'read_tags', transport('rfid', [TAG_SLOT]))
    monkeypatch.setattr(print_objects, 'running_print_objects', lambda *a: dict(
        supported=True, objects=[dict(id=str(i), state='printing') for i in (1, 2)],
        print=dict(print_job_id=1, job_id=2), source='test'))
    monkeypatch.setattr(session, 'read_status_once', transport('mqtt', SimpleNamespace(
        success=False, error='Offline', reason='unknown')))
    monkeypatch.setattr(ams_configuration, 'load_ams_configuration', lambda *a: SimpleNamespace(transport=None))
    monkeypatch.setattr(tray_setting, 'set_tray', transport('tray', {'result': 'success'}))
    monkeypatch.setattr(troubleshooting, 'printer_checks', transport('checks', {'ok': True}))
    for method in ('power_on', 'power_off', 'power_toggle', 'get_power_state', 'get_energy'):
        monkeypatch.setattr(smart_plug, method, transport(method, {'watts': 2} if method == 'get_energy' else True))
    camera = routes_discovery.MoonrakerPrinter
    monkeypatch.setattr(camera, 'discover_webcam', transport('camera', routes_discovery.WebcamResult(reason='missing')))
    monkeypatch.setattr(camera, 'send_gcode', transport('profile', True))
    return TestClient(app), calls, actor


def use_klipper(db):
    db.execute(text("UPDATE printers SET api_type='moonraker',model='Klipper',machine_type=NULL WHERE id=10"))
    db.commit()


TAG_SLOT = dict(slot_number=1, result='accepted', reason=None)

# Recorded before adding the checks. SQL statement count, HTTP status, body, transport calls.
BASELINE = {
    'live-status': (3, 200, {'error': 'Offline'}, ['mqtt']),
    '/printers/live-status': (3, 200, [{'printer_id': 10, 'printer_name': 'P1S-10', 'last_seen': 'now', 'gcode_state': 'IDLE', 'bed_temp': None, 'bed_target': None, 'nozzle_temp': None, 'nozzle_target': None, 'progress': None, 'time_remaining': None, 'layer': None, 'total_layers': None, 'job_name': None, 'wifi_signal': None}], []),
    'telemetry': (2, 200, [], []),
    'hms-history': (2, 200, {'entries': [], 'frequency': {}, 'total': 0}, []),
    'plug': (3, 200, {'type': 'mqtt', 'host': None, 'entity_id': None, 'auto_on': True, 'auto_off': True, 'cooldown_minutes': 5, 'power_state': None, 'energy_kwh': 0, 'energy_source': None, 'configured': True, 'last_skip': None, 'power_mismatch': False}, []),
    'ams/presets': (2, 200, [], []),
    'nozzle-status': (1, 200, {'nozzle_count': 1, 'installed_nozzles': [],
                               'nozzle_0': {'temp': None, 'target': None, 'type': None, 'diameter': 0.6},
                               'nozzle_1': None}, []),
    'slots': (3, 200, [{'slot_number': 1, 'filament_type': 'PLA', 'color': None, 'color_hex': None,
                        'spoolman_spool_id': None, 'assigned_spool_id': None, 'spool_confirmed': None, 'reported_by_printer': True,
                        'catalogue_name': None, 'catalogue_choices': [], 'do_not_feed': False, 'do_not_feed_note': None,
                        'id': 2, 'printer_id': 10, 'loaded_at': 'now', 'remaining': None, 'remaining_weight': None,
                        'spool_change_pending': False, 'observed_state': None, 'externally_fed': False,
                        'rack_filament': None, 'preset': None, 'brand': None, 'material_type': 'PLA',
                        'display_name': None, 'mapping_status': None, 'external_spool_id': None}], []),
    # Stop availability includes the rack check even before the first AMS sample.
    'ams/current': (4, 200, {'printer_id': 10, 'units': [], 'can_stop_drying': True}, []),
    'ams/environment': (3, 200, {'printer_id': 10, 'hours': 24, 'units': {}, 'humidity_unit': 'level'}, []),
    'timelapse-status': (2, 200, {'enabled': False, 'capturing': False, 'print_job_id': None,
                                   'started_at': None, 'frames_captured': 0, 'last_frame_at': None,
                                   'last_error': None, 'will_capture_external_prints': False}, []),
    'plate-cleared': (7, 200, {'success': True, 'message': 'No jobs waiting for plate clear'}, []),
    'speed': (1, 200, {'success': True, 'message': 'Speed set to Standard'}, ['direct']),
    'fan': (1, 200, {'success': True, 'message': 'chamber fan set to 5/255'}, ['direct']),
    'clear-errors': (6, 200, {'success': True, 'stored_error_cleared': False, 'command_sent': True, 'message': 'There was no stored error to clear. Clear command sent to the printer.'}, ['direct']),
    'lights': (2, 200, {'lights_on': True, 'outcome': 'accepted', 'message': 'Lights on'}, ['monitor']),
    'skip-objects': (5, 200, {'success': True, 'outcome': 'accepted', 'sent': ['1'], 'already_skipped': [], 'message': 'Skip sent for 1 object. It shows as skipped in the list once the printer confirms.'}, ['monitor']),
    'sync-ams': (2, 503, {'detail': 'Offline'}, ['mqtt']),
    'bambu/sync-ams': (2, 503, {'detail': 'Offline'}, ['mqtt']),
    # One more lookup for rack printers sharing a host or serial before opening the connection.
    'ams/refresh': (8, 200, {'success': True, 'slots': [TAG_SLOT],
                             'message': 'The printer is reading slot 1 again. The spool details update when it reports back.'}, ['rfid']),
    # The eighth statement reads the slot again after the monitor saved what it held.
    'ams/0/slots/0': (8, 200, {'success': True, 'result': 'success'}, ['tray']),
    'plug/on': (1, 200, {'power_state': True}, ['power_on']),
    'plug/off': (2, 200, {'power_state': True}, ['power_off']),
    'plug/toggle': (1, 200, {'power_state': True}, ['power_toggle']),
    'plug/energy': (1, 200, {'watts': 2}, ['get_energy']),
    # Two reads: the printer, then its stored reading. The broker is asked only when a reading exists.
    'plug/mqtt-energy': (2, 200, {'topic_set': False, 'reading': None}, []),
    'plug/state': (1, 200, {'power_state': True}, ['get_power_state']),
    '/printers/test-connection': (0, 200, {'success': False, 'error': 'Offline', 'reason': 'unknown'}, ['mqtt']),
    '/bambu/test-connection': (0, 200, {'success': True}, ['probe']),
    '/system/troubleshooting/printer': (1, 200, {'ok': True}, ['checks']),
    'pause': (6, 200, {'success': True, 'message': 'Print paused', 'state': 'PAUSED', 'printer_id': 10, 'next_actions': [{'tool': 'get_printer', 'args': {'printer_id': 10}, 'reason': 'confirm paused state'}, {'tool': 'resume_printer', 'args': {'printer_id': 10}, 'reason': 'when ready to continue'}]}, ['control']),
    'resume': (6, 200, {'success': True, 'message': 'Print resumed', 'state': 'RUNNING', 'printer_id': 10, 'next_actions': [{'tool': 'get_printer', 'args': {'printer_id': 10}, 'reason': 'confirm running state'}, {'tool': 'pause_printer', 'args': {'printer_id': 10}, 'reason': 'if intervention needed'}]}, ['control']),
    'stop': (6, 200, {'success': True, 'message': 'Print stopped'}, ['control']),
    'camera/rediscover': (5, 200, {'found': False, 'camera_url': None, 'camera_enabled': False, 'reason': 'missing'}, ['camera']),
    # The dispatch guard also checks the 096 and 098 checksums and the observation table shape.
    '/profiles/101/apply': (51, 200, {'applied': True, 'outcome': 'applied', 'commands_sent': 2, 'commands_failed': 0}, ['profile', 'profile']),
}


def recorded_body(name, response):
    body = response.json()
    timestamps = {'/printers/live-status': 'last_seen', 'slots': 'loaded_at'}
    if name in timestamps:
        key = timestamps[name]
        assert body[0][key]
        body[0][key] = 'now'
    return body


def test_t1_disabled_baseline(review_db, monkeypatch, tier_license):
    from core.models import AuditLog
    from core.schema.bootstrap import schema_fingerprint, POST027_MIGRATIONS
    monkeypatch.delenv(FLAG, raising=False)
    tier_license('enterprise', max_printers=1)
    db = review_db
    client, calls, actor = setup_routes(db, monkeypatch)
    assert POST027_MIGRATIONS[-19][0] == 'python:105-pctg'
    assert POST027_MIGRATIONS[-18][0] == 'python:106-printer-availability'
    assert POST027_MIGRATIONS[-17][0] == 'python:107-plug-energy-source'
    assert POST027_MIGRATIONS[-16][0] == 'python:108-system-alert-type'
    assert POST027_MIGRATIONS[-15][0] == 'python:109-printer-pause-log'
    assert POST027_MIGRATIONS[-14][0] == 'python:110-slot-reports'
    assert POST027_MIGRATIONS[-13][0] == 'python:111-traceability-fields'
    assert POST027_MIGRATIONS[-12][0] == 'python:112-filament-corrections'
    assert POST027_MIGRATIONS[-11][0] == 'python:113-plate-plans'
    assert POST027_MIGRATIONS[-10][0] == 'python:114-ams-evidence-v2'
    assert POST027_MIGRATIONS[-9][0] == 'python:115-drop-folders'
    assert POST027_MIGRATIONS[-8][0] == 'python:116-job-name-match'
    assert POST027_MIGRATIONS[-7][0] == 'python:117-restricted-print-names'
    assert POST027_MIGRATIONS[-6][0] == 'python:118-power-circuits'
    assert POST027_MIGRATIONS[-5][0] == 'python:119-printer-connection-issue'
    assert POST027_MIGRATIONS[-4][0] == 'python:120-plug-wake-failed'
    assert POST027_MIGRATIONS[-3][0] == 'python:121-file-print-record'
    assert POST027_MIGRATIONS[-2][0] == 'python:122-library-list-indexes'
    assert POST027_MIGRATIONS[-1][0] == 'python:123-archive-deleted'
    fingerprint = schema_fingerprint(db.connection())
    assert fingerprint == '9a0b3763b2351d6366f1542a2b96c91247006257bc751cff1e5d8a6f6962006d'
    db.rollback()
    for name in (*READS, 'plate-cleared', *COMMANDS):
        if name == 'camera/rediscover':
            use_klipper(db)
        seen, stop = _count_queries(db.get_bind())
        try:
            response = request(client, name)
        finally:
            stop()
        assert 'license_state' not in response.text and 'X-ODIN-License-Lock' not in response.headers
        assert (len(seen), response.status_code, recorded_body(name, response), calls) == BASELINE[name], name
        calls.clear()
    assert policy._read(db, STARTED) is None
    assert not db.scalar(text("SELECT count(*) FROM audit_logs WHERE action LIKE 'license.%'"))
    rows = db.query(AuditLog).filter_by(entity_type='printer').order_by(AuditLog.id).all()
    assert [(r.action, r.entity_id, r.details) for r in rows] == [
        ('printer.errors_cleared', 10, {'error_code': None}),
        ('printer.skip_objects_requested', 10, dict(print_job_id=1, job_id=2, source='test', object_ids=['1'],
                                                    object_ids_not_sent=[], already_skipped=[], outcome='accepted',
                                                    actor_token_id=None)),
        ('printer.ams_reread_requested', 10, {'actor_token_id': None, 'slots': [TAG_SLOT]}),
        ('printer.tray_set_requested', 10, dict(printer_id=10, ams_id=0, slot_id=0, preset_id='PLA',
                                                outcome={'result': 'success'})),
        ('printer.pause_requested', 10, {'actor_token_id': None}),
        ('printer.resume_requested', 10, {'actor_token_id': None}),
        ('printer.stop_requested', 10, {'actor_token_id': None}),
        ('printer.camera_rediscovered', 10, {'reason': 'missing'}),
    ]
    assert schema_fingerprint(db.connection()) == fingerprint


def test_t1_disabled_real_senders(review_db, monkeypatch, tier_license):
    import json
    from unittest.mock import MagicMock
    from core.models import AuditLog
    from modules.printers import monitor_commands
    from modules.printers.telemetry.bambu import session
    from tests.test_contracts.test_monitor_command_channel import monitor

    monkeypatch.delenv(FLAG, raising=False)
    tier_license('enterprise', max_printers=1)
    client, calls, _ = setup_routes(review_db, monkeypatch, real_senders=True)
    monkeypatch.setattr(session, 'run_command', lambda config, action: calls.append(action) or True)
    owner, published = monitor()
    conn = MagicMock()
    conn.recv.side_effect = lambda size: json.dumps(monitor_commands.execute(
        {10: owner}, json.loads(conn.sendall.call_args.args[0]))).encode() + b'\n'
    socket = MagicMock()
    socket.socket.return_value.__enter__.return_value = conn
    monkeypatch.setattr(monitor_commands, 'socket', socket)
    monkeypatch.setattr('core.db.engine', review_db.get_bind())
    for name in ('pause', 'resume', 'stop', 'lights'):
        seen, stop = _count_queries(review_db.get_bind())
        try:
            response = request(client, name)
        finally:
            stop()
        count, code, body, _ = BASELINE[name]
        # The monitor reads the printer model once before publishing.
        assert (len(seen), response.status_code, response.json()) == (count + int(name == 'lights'), code, body)
        assert 'X-ODIN-License-Lock' not in response.headers
    assert calls == ['pause_print', 'resume_print', 'stop_print']
    assert len(published) == 1 and json.loads(published[0][0][1])['system']['led_mode'] == 'on'
    rows = review_db.query(AuditLog).order_by(AuditLog.id).all()
    assert [(r.action, r.entity_type, r.entity_id, r.details) for r in rows] == [
        (f'printer.{name}_requested', 'printer', 10, {'actor_token_id': None})
        for name in ('pause', 'resume', 'stop')]


def first_enforcement(db, monkeypatch, signed_license, preselected=False):
    from datetime import datetime, timedelta, timezone
    monkeypatch.delenv(FLAG, raising=False)
    lapse = datetime.now(timezone.utc) - timedelta(days=30)
    _, info = signed_license(expires_at=lapse.isoformat())
    assert info.verification_state == 'verified_expired'
    db.execute(text("INSERT INTO printers(id,name,is_active) VALUES "
                    "(1,'A',TRUE),(2,'B',TRUE),(3,'C',TRUE),(4,'D',TRUE),(5,'E',TRUE)"))
    db.commit()
    if preselected:
        status(db)
    row = _attempt(db, 10, started_ago=86400)
    _telemetry(db, 10)
    assert policy._read(db, STARTED) is None
    monkeypatch.setenv(FLAG, 'true')
    first = status(db)
    assert first['exempt_attempts']['10']['print_job_id'] == row['id']
    assert policy._read(db, STARTED)
    _attempt(db, 9)
    _telemetry(db, 9)
    assert status(db)['exempt_attempts'] == first['exempt_attempts']


@pytest.mark.parametrize('preselected', [False, True])
def test_t8_first_enforcement(review_db, monkeypatch, signed_license, preselected):
    first_enforcement(review_db, monkeypatch, signed_license, preselected)


@pytest.fixture(params=['sqlite', 'postgres'])
def engines(request, tier_license, monkeypatch):
    if request.param == 'sqlite':
        yield request.getfixturevalue('policy_db')
    else:
        from core import db as db_module, db_compat

        # policy_db swaps the engine, but db_compat copied the dialect flags at import.
        for module in (db_module, db_compat):
            monkeypatch.setattr(module, 'IS_SQLITE', False)
            monkeypatch.setattr(module, 'IS_POSTGRES', True)
        with review_session(request.getfixturevalue('native_pg')) as db:
            yield from policy_db.__wrapped__(db, tier_license, monkeypatch)


LOCKED = ('This printer is locked because the license covers 1 printer and it is not the one chosen. '
          'An administrator can change the choice under Settings > License, or renew the license to unlock every printer.')
FINISHING = ('This printer is locked by the license. Its current print may finish: '
             'pause, resume and stop still work; nothing else does.')


def refused(response, message=LOCKED):
    assert response.status_code == 403, response.text
    assert response.headers['X-ODIN-License-Lock'] == 'license_printer_locked'
    detail = response.json()['detail']
    assert detail['code'] == 'license_printer_locked' and detail['message'] == message
    fields = {'code', 'message', 'reason', 'policy_revision', 'resource_type'}
    if not response.request.url.path.endswith('/test-connection'):
        assert detail['resource_id'] == 10
        fields.add('resource_id')
    assert set(detail) == fields


def test_t2_locked(engines, monkeypatch):
    db = engines
    client, calls, actor = setup_routes(db, monkeypatch)
    for name in (*READS[2:], 'plate-cleared'):
        # Includes can_stop_drying: a lock never blocks stopping a heater.
        assert recorded_body(name, request(client, name)) == BASELINE[name][2]
    for name in COMMANDS:
        if name == 'camera/rediscover':
            use_klipper(db)
        refused(request(client, name))
    refused(request(client, 'pause', headers={'X-Dry-Run': 'true'}))
    assert not db.scalar(text("SELECT count(*) FROM audit_logs WHERE action LIKE 'printer.%'"))
    actor.update(group_id=2)
    assert request(client, 'speed').status_code == 404
    actor.update(role='viewer', group_id=1)
    assert request(client, 'speed').json() == {'detail': 'Insufficient permissions'}
    assert calls == []


def test_t3_selected(policy_db, monkeypatch):
    client, calls, _ = setup_routes(policy_db, monkeypatch)
    pick(policy_db, [3], [10])
    for name in COMMANDS:
        if name == 'camera/rediscover':
            use_klipper(policy_db)
        response = request(client, name)
        assert (response.status_code, response.json(), calls) == BASELINE[name][1:], name
        calls.clear()


def finishing(db, monkeypatch):
    client, calls, _ = setup_routes(db, monkeypatch)
    pick(db, [3], [10])
    _attempt(db, 10)
    _telemetry(db, 10)
    pick(db, [3], [9])
    return client, calls


def test_t4_one_print(engines, monkeypatch):
    db = engines
    client, calls = finishing(db, monkeypatch)
    for name in ('lights', 'speed', 'fan', 'sync-ams', 'ams/refresh', 'plug/on'):
        refused(request(client, name), FINISHING)
    assert not calls
    for name in ('pause', 'resume', 'stop'):
        assert request(client, name).status_code == 200
    db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE printer_id=10"))
    db.commit()
    refused(request(client, 'pause'))
    _attempt(db, 10)
    _telemetry(db, 10)
    refused(request(client, 'pause'))
    assert calls == ['control'] * 3


def test_t5_adapter_boundary(policy_db, monkeypatch):
    from modules.printers import route_utils, elegoo_cc2_controls, moonraker_controls, monitor_commands
    from modules.printers.adapters import moonraker
    calls = []

    def sent(*args, **kw):
        calls.append('pause')
        return True

    for method in ('_bambu_command_v2', '_bambu_command_legacy', '_prusalink_command', '_octoprint_command', '_elegoo_command'):
        monkeypatch.setattr(route_utils, method, sent)
    monkeypatch.setattr(moonraker.MoonrakerPrinter, 'pause_print', sent)
    monkeypatch.setattr(elegoo_cc2_controls, 'send', sent)
    monkeypatch.setattr('modules.printers.support_levels.command_refusal', lambda *a: None)
    printer = SimpleNamespace(api_host=HOST, api_key='', model='Test', machine_type=None, installed_nozzles=1)
    for protocol in ('bambu', 'bambu-v2', 'moonraker', 'prusalink', 'octoprint', 'elegoo', 'elegoo_cc2',
                     'ultimaker', 'raise3d', 'anycubic_lan'):
        printer.api_type = protocol.split('-')[0]
        monkeypatch.setenv('ODIN_TELEMETRY_V2', '1' if protocol == 'bambu-v2' else '0')
        printer.id = 10
        with pytest.raises(policy.LicenseLockError):
            route_utils._send_printer_command(printer, 'pause_print')
        assert not calls
        printer.id = 9
        supported = protocol not in ('ultimaker', 'raise3d', 'anycubic_lan')
        assert route_utils._send_printer_command(printer, 'pause_print') is supported
        assert calls == (['pause'] if supported else [])
        calls.clear()
    printer.id = 10
    with pytest.raises(policy.LicenseLockError):
        moonraker_controls.send_control(policy_db, printer, 'pause', {})
    with pytest.raises(policy.LicenseLockError):
        monitor_commands.request_command(10, 'light', on=True)
    with pytest.raises(policy.LicenseLockError):
        route_utils._bambu_command_direct(printer, 'clear_print_errors')


def test_t6_profile_stops_after_pick(policy_db, monkeypatch):
    from modules.printers.adapters.moonraker import MoonrakerPrinter
    client, calls, _ = setup_routes(policy_db, monkeypatch)
    use_klipper(policy_db)
    pick(policy_db, [3], [10])

    def command(self, gcode):
        calls.append(gcode)
        pick(policy_db, [3], [9])
        return True

    monkeypatch.setattr(MoonrakerPrinter, 'send_gcode', command)
    refused(request(client, '/profiles/101/apply'))
    assert calls == ['SET_HEATER_TEMPERATURE HEATER=extruder TARGET=205']
    assert policy_db.scalar(text('SELECT last_applied_at FROM printer_profiles WHERE id=101')) is None


def test_t7_live_status(policy_db, monkeypatch):
    client, calls = finishing(policy_db, monkeypatch)
    assert request(client, 'live-status').json() == {'error': 'Offline'}
    assert calls == ['mqtt']
    assert request(client, '/printers/live-status').json()[0]['license_state'] == 'finishing'
    policy_db.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE printer_id=10"))
    policy_db.commit()
    assert request(client, '/printers/live-status').json()[0]['license_state'] == 'locked'
    body = request(client, 'live-status').json()
    assert body['license_state'] == 'locked' and body['gcode_state'] == 'RUNNING'
    pick(policy_db, [3], [10])
    assert request(client, '/printers/live-status').json()[0]['license_state'] == 'active'
    assert calls == ['mqtt']


def test_t8_postgres(native_pg, monkeypatch, signed_license):
    with review_session(native_pg) as db:
        first_enforcement(db, monkeypatch, signed_license, True)


def test_t9_audit(engines, monkeypatch, tier_license):
    from core.models import AuditLog
    db = engines
    client, _, _ = setup_routes(db, monkeypatch)
    p = status(db)
    response = client.put('/license/selection', json=dict(printers=[10], users=[3], expected_revision=p['revision']))
    assert response.status_code == 200
    selected = response.json()
    tier_license('enterprise', max_printers=2, max_users=2)
    changed = status(db)
    assert status(db)['revision'] == changed['revision']
    rows = db.query(AuditLog).filter(AuditLog.action.like('license.%')).order_by(AuditLog.id).all()
    assert [r.action for r in rows] == ['license.lock_changed', 'license.selection', 'license.lock_changed']
    assert rows[1].details == dict(revision=selected['revision'], printers=1, users=1, locked_printers=1, locked_users=4)
    assert rows[2].details == dict(revision=changed['revision'], printers=2, users=2, locked_printers=0,
                                   locked_users=3, reason='verified_current')


@pytest.mark.parametrize('code,reason,phrase', [
    ('license_user_locked', 'expired', 'Ask an administrator'),
    ('license_policy_unavailable', None, 'O.D.I.N. could not check the license just now. Nothing was sent to the printer. Try again in a few seconds.'),
    ('license_selection_stale', None, 'latest choices'),
    ('license_verification_unavailable', None, 'previous choices'),
    ('license_selection_invalid', None, 'license limits'),
    ('license_selection_invalid', 'ineligible_recovery', 'local password'),
    ('license_selection_invalid', 'recovery_seat_required', 'recovery administrator'),
    ('license_selection_invalid', 'last_local_recovery_principal', 'at least one'),
])
def test_t10_wording(monkeypatch, code, reason, phrase):
    monkeypatch.setenv(FLAG, '1')
    error = policy.LicenseLockError(code, reason=reason, resource_id=124)
    assert phrase in error.detail['message']
    assert '124' not in error.detail['message']
    assert {k for k in error.detail if k.endswith('_id')} == {'resource_id'}


def test_t11_signed_limits(policy_db, tier_license):
    info = tier_license('pro', max_printers=20, features=['job_approval'])
    policy_db.execute(text('INSERT INTO printers(id,name,is_active) VALUES(:id,:name,TRUE)'),
                      [dict(id=i, name=f'Extra {i}') for i in range(11, 29)])
    p = status(policy_db)
    assert p['allowance']['printers'] == len(p['printers']) == 20
    assert not any(p['locked_counts'].values())
    assert 'job_approval' in info.features


def test_t12_class_reservation(policy_db, tier_license):
    from modules.printers.routes_reservations import ReservationInput, create_reservation, list_reservations
    tier_license('education')
    assert status(policy_db)['allowance'] == dict(printers=None, users=None)
    body = ReservationInput(starts_at='2090-01-01T10:00:00Z', ends_at='2090-01-01T11:00:00Z', org_id=1)
    teacher = dict(role='admin', id=3, group_id=None)
    booked = create_reservation(10, body, policy_db, teacher)
    tier_license('education', max_printers=1)
    assert status(policy_db)['printers'] == [9]
    assert list_reservations(body.starts_at, body.ends_at, policy_db, teacher) == [booked]


def test_t12_itar(policy_db, monkeypatch):
    import socket
    from core.webhook_utils import ITAR_DEVICE_REFUSAL
    from modules.printers import routes_crud, route_utils
    check = route_utils._check_ssrf_blocklist
    client, calls, _ = setup_routes(policy_db, monkeypatch)
    monkeypatch.setenv('ODIN_ITAR_MODE', '1')
    monkeypatch.setattr(routes_crud, '_check_ssrf_blocklist', check)
    monkeypatch.setattr(route_utils, '_check_ssrf_blocklist', check)
    monkeypatch.setattr(socket.socket, 'connect', lambda *a: pytest.fail('unexpected network'))
    for path in ('/printers/test-connection', '/bambu/test-connection'):
        response = request(client, path)
        assert response.status_code == 400 and response.json()['detail'] == ITAR_DEVICE_REFUSAL
    refused(request(client, 'speed'))
    assert calls == []


def test_pick_commits_before_send(engines, monkeypatch):
    from modules.printers import route_utils, routes_controls
    db = engines
    sender = route_utils._bambu_command_direct
    client, calls, _ = setup_routes(db, monkeypatch)
    pick(db, [3], [10])

    def interleave(printer, method, *args):
        with Session(db.get_bind()) as writer:
            pick(writer, [3], [9])
        return sender(printer, method, *args)

    monkeypatch.setattr(routes_controls, '_bambu_command_direct', interleave)
    monkeypatch.setattr('modules.printers.telemetry.bambu.session.run_command', lambda *a: pytest.fail('sent'))
    refused(request(client, 'speed'))
    assert not calls


def test_unsaved_probes_and_normalized_names(policy_db, monkeypatch):
    from core import webhook_utils
    monkeypatch.setattr(webhook_utils, '_real_getaddrinfo', lambda *a, **kw: [])
    client, calls, actor = setup_routes(policy_db, monkeypatch)
    refused(client.post('/bambu/test-connection', json={**COMMANDS['/bambu/test-connection'], 'ip_address': 'alias.test'}))
    policy_db.execute(text("UPDATE printers SET api_host='printer.test:8883' WHERE id=10"))
    policy_db.commit()
    for path, field in [('/bambu/test-connection', 'ip_address'), ('/printers/test-connection', 'api_host')]:
        refused(client.post(path, json={**COMMANDS[path], field: 'Printer.Test.'}))
        assert request(client, path).status_code == 200
    assert calls == ['probe', 'mqtt']
    actor.update(group_id=2)
    refused(client.post(path, json={**COMMANDS[path], field: 'printer.test'}))


@pytest.mark.parametrize('path', ['/bambu/test-connection', '/printers/test-connection'])
def test_probe_saved_hostname_by_ip(policy_db, monkeypatch, path):
    from core import webhook_utils
    client, calls, actor = setup_routes(policy_db, monkeypatch)
    actor.update(group_id=2)
    policy_db.execute(text("UPDATE printers SET api_host='saved.test' WHERE id=10"))
    policy_db.commit()
    monkeypatch.setattr(webhook_utils, '_real_getaddrinfo', lambda host, port, **kw: [
        (2, 1, 6, '', (ip, port)) for ip in ('192.0.2.11', HOST)])
    refused(request(client, path))
    assert not calls


@pytest.mark.parametrize('path', ['/bambu/test-connection', '/printers/test-connection'])
@pytest.mark.parametrize('reason', ['inactive', 'unlocked_other_org'])
def test_probe_ignores_unavailable_records(policy_db, monkeypatch, path, reason):
    from core import webhook_utils
    client, calls, actor = setup_routes(policy_db, monkeypatch)
    if reason == 'inactive':
        policy_db.execute(text('UPDATE printers SET is_active=FALSE WHERE id=10'))
        policy_db.commit()
    else:
        actor.update(group_id=2)
        pick(policy_db, [3], [10])
    response = request(client, path)
    assert (response.status_code, response.json(), calls) == BASELINE[path][1:]
    policy_db.execute(text("UPDATE printers SET api_host='ignored.test' WHERE id=10"))
    policy_db.commit()
    monkeypatch.setattr(webhook_utils, '_real_getaddrinfo', lambda *a, **kw: pytest.fail('unrelated lookup'))
    assert request(client, path).json() == BASELINE[path][2]


@pytest.mark.parametrize('path', ['/bambu/test-connection', '/printers/test-connection'])
def test_probe_locked_other_org_is_anonymous(policy_db, monkeypatch, path):
    client, calls, actor = setup_routes(policy_db, monkeypatch)
    actor.update(group_id=2)
    response = request(client, path)
    refused(response)
    actor.update(group_id=1)
    assert request(client, path).json() == response.json()
    assert not calls


def test_probe_skips_unlocked_hostname(policy_db, monkeypatch):
    from threading import Event
    from core import webhook_utils
    client, calls, _ = setup_routes(policy_db, monkeypatch)
    policy_db.execute(text("UPDATE printers SET api_host='dead.test' WHERE id=9"))
    policy_db.commit()
    release = Event()
    lookups = []

    def stalled(host, *args, **kwargs):
        lookups.append(host)
        release.wait(2)
        return []

    monkeypatch.setattr(webhook_utils, '_real_getaddrinfo', stalled)
    try:
        path = '/bambu/test-connection'
        response = client.post(path, json={**COMMANDS[path], 'ip_address': '192.0.2.11'})
        assert not lookups
        assert response.status_code == 200 and calls == ['probe']
    finally:
        release.set()


def test_probe_has_one_deadline_for_locked_names(policy_db, monkeypatch):
    import time
    from threading import Event
    from core import webhook_utils
    client, calls, _ = setup_routes(policy_db, monkeypatch)
    policy_db.execute(text("UPDATE printers SET api_host='slow.test' WHERE id=10"))
    policy_db.execute(text("INSERT INTO printers(id,name,is_active,api_type,api_host) VALUES "
                           "(11,'Second',TRUE,'bambu','second.test'), (12,'Third',TRUE,'bambu','third.test')"))
    policy_db.commit()
    release = Event()
    started = Event()

    def stalled(*args, **kwargs):
        started.set()
        release.wait(2)
        return []

    monkeypatch.setattr(webhook_utils, '_real_getaddrinfo', stalled)
    try:
        before = time.monotonic()
        response = request(client, '/bambu/test-connection')
        assert started.is_set() and time.monotonic() - before < 1
        assert response.status_code == 200 and calls == ['probe']
    finally:
        release.set()


def test_probe_distinguishes_ports(policy_db, monkeypatch):
    from modules.printers import route_utils
    client, calls, _ = setup_routes(policy_db, monkeypatch)
    policy_db.execute(text("UPDATE printers SET api_type='moonraker', api_host=:host WHERE id=:id"),
                      [dict(id=9, host=HOST + ':7125'), dict(id=10, host=HOST + ':7126')])
    policy_db.commit()

    def get(client, url, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=503)

    def probe(port):
        return client.post('/printers/test-connection', json=dict(api_type='moonraker', api_host=f'{HOST}:{port}'))

    monkeypatch.setattr(route_utils, 'pinned_device_get', get)
    refused(probe(7126))
    assert probe(7125).status_code == 200
    assert calls == [f'http://{HOST}:7125/printer/info']


def test_troubleshooting_rechecks_after_lock_acquisition(policy_db, monkeypatch):
    from contextlib import contextmanager
    from modules.system import troubleshooting
    client, calls, _ = setup_routes(policy_db, monkeypatch)
    pick(policy_db, [3], [10])

    @contextmanager
    def acquire(printer_id):
        with Session(policy_db.get_bind()) as writer:
            pick(writer, [3], [9])
        yield

    monkeypatch.setattr(troubleshooting, 'printer_lock', acquire)
    refused(request(client, '/system/troubleshooting/printer'))
    assert not calls


@pytest.mark.parametrize('extras', [{}, {'confirmed_printers': None}, {'confirmed_printers': [10]},
                                    {'confirmed_printers': 'ignored'}])
def test_t1_disabled_save_needs_no_confirmation(policy_db, monkeypatch, extras):
    from unittest.mock import ANY
    client, _, _ = setup_routes(policy_db, monkeypatch)
    pick(policy_db, [3], [10])
    _telemetry(policy_db, 10)
    monkeypatch.delenv(FLAG)
    before = client.get('/license/selection').json()
    body = dict(printers=[9], users=[3], expected_revision=before['revision'])
    saved = client.put('/license/selection', json={**body, **extras})
    assert saved.status_code == 200
    # Pre-B2d PUT response, apart from per-write times and the transition UUID.
    assert saved.json() == dict(before, printers=[9], revision=before['revision'] + 1,
                                effective_at=ANY, set_at=ANY, transition_id=ANY)


@pytest.mark.parametrize('activity', ['RUNNING', 'PAUSED', 'PREPARE', 'job'])
def test_save_checks_new_print_before_unpick(policy_db, monkeypatch, activity):
    client, _, _ = setup_routes(policy_db, monkeypatch)
    pick(policy_db, [3], [10])
    revision = client.get('/license/selection').json()['revision']
    if activity == 'job':
        _attempt(policy_db, 10)
    else:
        _telemetry(policy_db, 10, activity)
    body = dict(printers=[9], users=[3], expected_revision=revision)
    assert client.put('/license/selection', json={**body, 'confirmed_printers': ['10']}).status_code == 422
    for extras in ({}, {'confirmed_printers': None}, {'confirmed_printers': [9]}):
        result = client.put('/license/selection', json={**body, **extras})
        assert result.status_code == 422
        assert result.json()['detail']['code'] == 'license_print_confirmation_required'
        assert result.json()['detail']['resource_id'] == 10
        assert client.get('/license/selection').json()['revision'] == revision
    saved = client.put('/license/selection', json={**body, 'confirmed_printers': [10]})
    assert saved.status_code == 200 and saved.json()['printers'] == [9]


def test_monitor_rechecks_before_publish(policy_db):
    import time
    from modules.printers.monitor_commands import execute
    from tests.test_contracts.test_monitor_command_channel import monitor
    owner, calls = monitor()
    reply = execute({10: owner}, dict(printer_id=10, action='light', on=True, deadline=time.monotonic() + 3))
    assert reply['license_error']['code'] == 'license_printer_locked'
    assert not calls


def test_cc2_rechecks_before_delivery(policy_db):
    import time
    from modules.printers import elegoo_cc2_controls as controls
    from modules.printers.elegoo_cc2_store import get, put
    key = 'cc2_command:10'
    put(policy_db, key, dict(session='local', id='test', phase='pending', action='pause', claim_by=time.time() + 5))
    policy_db.commit()
    session = SimpleNamespace(client_id='local', control=lambda *a: pytest.fail('sent'))
    controls.deliver(10, session, 'test')
    reply = get(policy_db, key)
    assert reply['phase'] == 'done' and reply['license_error']['code'] == 'license_printer_locked'


def test_t10_five_printer_message_and_policy_outage(policy_db, monkeypatch, tier_license):
    client, calls, _ = setup_routes(policy_db, monkeypatch)
    tier_license('enterprise', max_printers=5)
    policy_db.execute(text("INSERT INTO printers(id,name,is_active) VALUES "
                           "(1,'A',TRUE),(2,'B',TRUE),(3,'C',TRUE),(4,'D',TRUE)"))
    policy_db.commit()
    refused(request(client, 'speed'), 'This printer is locked because the license covers 5 printers and it is '
            'not one of the 5 chosen. An administrator can change the choice under Settings > License, '
            'or renew the license to unlock every printer.')

    def unavailable(*args, **kwargs):
        raise RuntimeError()

    monkeypatch.setattr(policy, 'snapshot', unavailable)
    response = request(client, 'pause')
    assert response.status_code == 503 and response.headers['X-ODIN-License-Lock'] == 'license_policy_unavailable'
    assert not calls


def test_t9_rollback_keeps_policy_and_audit_together(policy_db, tier_license):
    from core.models import AuditLog
    db = policy_db
    initial = status(db)
    tier_license('education')
    changed = policy.reconcile(db)
    db.flush()
    assert db.query(AuditLog).filter_by(action='license.lock_changed').count() == 2
    db.rollback()
    assert changed['revision'] != initial['revision']
    assert policy._read(db, policy.POLICY_KEY)['revision'] == initial['revision']
    assert db.query(AuditLog).filter_by(action='license.lock_changed').count() == 1


@pytest.mark.parametrize('saved,probe', [('', ':10800'), (':10800', '')])
def test_raise3d_lock_matches_default_port(policy_db, monkeypatch, saved, probe):
    client, calls, _ = setup_routes(policy_db, monkeypatch)
    policy_db.execute(text("UPDATE printers SET api_type='raise3d', api_host=:host WHERE id=10"), {'host': HOST + saved})
    policy_db.commit()
    monkeypatch.setattr('modules.printers.adapters.raise3d.test_connection', lambda *args: calls.append('probe'))
    refused(client.post('/printers/test-connection', json=dict(api_type='raise3d', api_host=HOST + probe)))
    assert not calls
