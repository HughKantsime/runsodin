"""Drying through scoped HTTP, SQLite and the fake MQTT client. No printer I/O."""
import json

import pytest
from sqlalchemy import event, text

from core.crypto import encrypt
from core.dispatch_identity import build_identity
from modules.printers import ams_drying, ams_drying_lease, routes_ams_env
from tests.test_contracts.test_api_token_delegation_behavior import review_db, token_client
from tests.test_contracts.test_scheduler_auto_plan import client as config_client
from tests.test_contracts.test_cert_A_bambu_controls import idle_slots, tray_broker
from tests.test_contracts.test_cert_A_harness import broker_socket, cert_app, cert_client, fernet_env
from tests.test_contracts.test_h3c_inventory import inventory
from tests.test_contracts.test_printer_offline_behavior import offline_store, v2_offline_monitor
from tests.test_telemetry.test_ams_drying_control import status, reply_to_command, commands
from tests.test_telemetry.test_tray_setting_reply import client, config, report, PUSHALL

BASE = '/printers/199/ams'
START = BASE + '/1/drying/start'
STOP = BASE + '/1/drying/stop'
BODY = {'temp_c': 45, 'hours': 12, 'hardware_id': 0}
KEY = 'allow_ams_drying_start'


def test_install_setting(review_db):
    admin = config_client(review_db)
    assert admin.get('/api/config').json()[KEY] is False
    for bad in (1, 'true', None):
        assert admin.put('/api/config', json={KEY: bad}).status_code == 422
    for denied in (config_client(review_db, 'viewer'), config_client(review_db, 'admin', 1)):
        assert denied.put('/api/config', json={KEY: True}).status_code == 403
    assert admin.put('/api/config', json={KEY: True}).status_code == 200
    assert KEY in review_db.scalar(text("SELECT details FROM audit_logs WHERE action='config.updated'"))
    assert admin.get('/api/config').json()[KEY] is True
    assert admin.put('/api/config', json={KEY: False}).status_code == 200
    assert admin.get('/api/config').json()[KEY] is False


@pytest.fixture
def farm(token_client, review_db, client, fernet_env):
    http, issue = token_client
    http.app.include_router(routes_ams_env.router)
    review_db.execute(text("UPDATE users SET role='operator' WHERE id=3"))
    review_db.execute(text("INSERT INTO printers(id,name,api_type,api_host,org_id,shared,is_active,gcode_state,last_seen,"
                           "ams_reported_units) VALUES(199,'Test','bambu','test.invalid',1,0,1,'IDLE',CURRENT_TIMESTAMP,"
                           " :roster)"), {'roster': json.dumps({'units': [0]})})
    review_db.execute(text("INSERT INTO filament_slots(id,printer_id,slot_number,filament_type) VALUES(199,199,1,'PLA')"))
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES('allow_ams_drying_start','true')"))
    review_db.execute(text("INSERT INTO ams_telemetry(printer_id,ams_unit,humidity,dry_status) VALUES(199,0,3,'off')"))
    review_db.execute(text("INSERT INTO system_config(key,value) SELECT 'ams.dryer.' || id || '.' || created_at,:hints "
                           "FROM printers WHERE id=199"),
                      {'hints': json.dumps({'0': {'id': 0, 'kind': 3, 'reason': None}})})
    review_db.execute(text("UPDATE printers SET api_key=:value WHERE id=199"),
                      {'value': encrypt('SYNTHETIC|test')})
    review_db.commit()
    client.answer_status = lambda: report(client, status())
    reply_to_command(client, lambda cmd: report(client, dict(cmd, result='success')))
    http.headers.update(issue(['write:printers', 'read:printers']))
    return http


def audit(db):
    return json.loads(db.scalar(text("SELECT details FROM audit_logs WHERE entity_id=199 AND "
                                     "action LIKE 'printer.ams_drying_%' ORDER BY id DESC LIMIT 1")))


def test_get_and_start_and_audit(farm, review_db, client):
    options = farm.get(BASE + '/current').json()['units'][0]['drying_control']
    assert options == dict(BODY, max_hours=12, filament='PLA', reason=None)
    response = farm.post(START, json=BODY)
    assert response.status_code == 200
    assert response.json()['message'] == ('The printer agreed to dry AMS 1 at 45 °C for 12 hours. '
                                          'The card shows it when the printer reports it.')
    assert len(commands(client)) == 2
    assert audit(review_db) == dict(temp_c=45, hours=12, outcome='accepted', unit=1, actor_token_id=review_db.scalar(
        text('SELECT id FROM api_tokens WHERE user_id=3')))
    assert review_db.execute(text('SELECT dry_status FROM ams_telemetry WHERE printer_id=199')).all() == [('off',)]


def test_off_hides_start_but_allows_stop_while_printing_in_fault(farm, review_db, client):
    review_db.execute(text("DELETE FROM system_config WHERE key='allow_ams_drying_start'"))
    review_db.execute(text("UPDATE printers SET gcode_state='RUNNING' WHERE id=199"))
    review_db.commit()
    assert 'drying_control' not in farm.get(BASE + '/current').json()['units'][0]
    assert farm.post(START, json=BODY).status_code == 403
    assert commands(client) == [] and audit(review_db)['outcome'] == 'refused'
    packet = status()
    packet['gcode_state'] = 'RUNNING'
    packet['ams']['ams'][0] = {'id': 0, 'info': '63'}
    client.answer_status = lambda: report(client, packet)
    assert farm.post(STOP).status_code == 200
    assert commands(client)[1]['print']['mode'] == 0
    assert audit(review_db)['temp_c'] == 0


@pytest.mark.parametrize('enabled', [True, False])
def test_unknown_state_still_offers_stop(farm, review_db, enabled):
    review_db.execute(text("UPDATE ams_telemetry SET dry_status=NULL WHERE printer_id=199"))
    if not enabled:
        review_db.execute(text("DELETE FROM system_config WHERE key='allow_ams_drying_start'"))
    review_db.commit()
    assert farm.get(BASE + '/current').json()['units'][0]['drying_control'] == {'stop': True, 'hardware_id': 0}
    review_db.execute(text("DELETE FROM system_config WHERE key LIKE 'ams.dryer.%'"))
    review_db.commit()  # Not known to be a dryer: nothing to offer.
    assert 'drying_control' not in farm.get(BASE + '/current').json()['units'][0]


@pytest.mark.parametrize('change', ['setting', 'job', 'sending', 'rack', 'config', 'user', 'token', 'roster', 'filament'])
def test_change_during_pushall(farm, review_db, client, change):
    def answer():
        report(client, status())
        if change == 'setting':
            review_db.execute(text("DELETE FROM system_config WHERE key='allow_ams_drying_start'"))
        elif change == 'job':
            review_db.execute(text("UPDATE jobs SET printer_id=199,status='printing' "
                                   "WHERE id=(SELECT job_id FROM education_submissions WHERE id=14)"))
        elif change == 'sending':
            review_db.execute(text("INSERT INTO printer_dispatch_claims(printer_id,job_id,physical_key,"
                                   "configuration_key,payload_sha256,token,state) VALUES(199,999,:k,:k,:k,:t,'preparing')"),
                              {'k': '0'*64, 't': '0'*32})
        elif change == 'rack':
            review_db.execute(text("UPDATE printers SET model='H3C' WHERE id=199"))
        elif change == 'config':
            review_db.execute(text("UPDATE printers SET api_host='new.invalid' WHERE id=199"))
        elif change == 'user':
            review_db.execute(text("UPDATE users SET role='viewer' WHERE id=3"))
        elif change == 'token':
            review_db.execute(text("DELETE FROM api_tokens WHERE user_id=3"))
        elif change == 'roster':
            review_db.execute(text("UPDATE printers SET ams_reported_units=:fact WHERE id=199"),
                              {'fact': json.dumps({'units': [1]})})
        else:
            review_db.execute(text("UPDATE filament_slots SET filament_type='empty' WHERE id=199"))
        review_db.commit()
    client.answer_status = answer
    result = farm.post(START, json=BODY)
    assert result.status_code in (401, 403, 409)
    assert audit(review_db)['outcome'] == 'refused'
    assert commands(client) == [PUSHALL]


def test_limits_and_validation(farm, review_db, client):
    assert farm.post(START, json={'temp_c': 45, 'hours': 12}).status_code == 422
    for key in BODY:
        for bad in (True, '12', 12.0, None):
            assert farm.post(START, json={**BODY, key: bad}).status_code == 422
    assert farm.post(START, json=dict(BODY, override=True)).status_code == 422
    assert audit(review_db)['outcome'] == 'refused'
    assert farm.post(STOP, json={}).status_code == 422
    assert audit(review_db)['temp_c'] == 0
    for unit in ('0', '1.0', '13'):
        assert farm.post(f'{BASE}/{unit}/drying/start', json=BODY).status_code == 422
    assert commands(client) == []
    for temp, hours in [(44, 12), (46, 12), (45, 0), (45, 13), (45, 25)]:
        response = farm.post(START, json=dict(BODY, temp_c=temp, hours=hours))
        assert response.status_code == 422 and ' to ' in response.json()['detail']
    review_db.execute(text("UPDATE filament_slots SET filament_type='empty' WHERE id=199"))
    review_db.commit()
    assert 'Set the filament' in farm.get(BASE + '/current').json()['units'][0]['drying_control']['reason']
    assert farm.post(START, json=BODY).status_code == 409
    assert all(p == PUSHALL for p in commands(client))


@pytest.mark.parametrize('mask', [True, False])
def test_live_slots_can_only_reduce_the_cap(farm, review_db, client, mask):
    review_db.execute(text("UPDATE filament_slots SET filament_type='PA' WHERE id=199"))
    review_db.commit()
    packet = status()
    if mask:
        packet['ams']['tray_exist_bits'] = '3'
    packet['ams']['ams'][0]['tray'] = [{'id': '0', 'tray_type': 'PA'}, {'id': '1'}]
    client.answer_status = lambda: report(client, packet)
    assert farm.post(START, json=dict(BODY, temp_c=65)).status_code == 422
    assert commands(client) == [PUSHALL]


@pytest.mark.parametrize('case', ['viewer', 'scope', 'org', 'protocol', 'H3C', 'P3C', 'flag', 'host', 'serial'])
def test_access_and_rack_guard(farm, review_db, client, token_client, case, monkeypatch):
    if case == 'viewer':
        review_db.execute(text("UPDATE users SET role='viewer' WHERE id=3"))
    elif case == 'scope':
        farm.headers.update(token_client[1](['read:printers']))
    elif case == 'org':
        review_db.execute(text('UPDATE printers SET org_id=2 WHERE id=199'))
    elif case == 'protocol':
        review_db.execute(text("UPDATE printers SET api_type='moonraker' WHERE id=199"))
    elif case == 'flag':
        review_db.execute(text('UPDATE printers SET installed_nozzles=:raw WHERE id=199'),
                          {'raw': json.dumps([{'id': n} for n in (16, 17, 18)])})
    elif case in ('host', 'serial'):
        review_db.execute(text("INSERT INTO printers(id,name,api_type,model,api_host,api_key) "
                               "VALUES(299,'Rack','bambu','P3C',:host,'test')"),
                          {'host': 'TEST.INVALID' if case == 'host' else 'elsewhere.invalid'})
        if case == 'serial':
            monkeypatch.setattr('core.printer_utils.get_printer_api_key', lambda p: 'SYNTHETIC|')
            monkeypatch.setattr('core.crypto.decrypt', lambda value: 'SYNTHETIC|' if value == 'test' else '')
    else:
        review_db.execute(text('UPDATE printers SET model=:model WHERE id=199'), {'model': case})
    review_db.commit()
    for path, kwargs in [(START, {'json': BODY}), (STOP, {})]:
        response = farm.post(path, **kwargs)
        assert response.status_code == {'viewer': 403, 'scope': 403, 'org': 404, 'protocol': 400}.get(case, 409)
        if response.status_code == 409:
            assert 'Use the printer' in response.json()['detail']
    assert commands(client) == []


def test_monitor_supplies_reason_and_sparse_ht_identity(inventory, offline_store):
    send, _, _ = inventory
    packet = status(128)
    packet['ams']['ams'] = [dict(packet['ams']['ams'][-1], humidity='2', dry_sf_reason=[8])]
    packet['ams']['ams_exist_bits'] = '10'
    send(packet)
    hint = routes_ams_env._dryer_hints(offline_store, 199)['0']
    assert hint['id'] == 128 and hint['kind'] == 4 and 'adapter' in hint['reason']
    send({'ams': {'ams': [{'id': '128', 'dry_sf_reason': []}]}}, 2001)
    assert routes_ams_env._dryer_hints(offline_store, 199)['0']['reason'] is None


def test_ht_is_the_only_unit_and_uses_slot_17(farm, review_db, client):
    review_db.execute(text('UPDATE printers SET ams_reported_units=:fact WHERE id=199'),
                      {'fact': json.dumps({'units': [128]})})
    review_db.execute(text("UPDATE system_config SET value=:data WHERE key LIKE 'ams.dryer.199.%'"),
                      {'data': json.dumps({'0': dict(id=128, kind=4, reason=None)})})
    review_db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(199,17,'PA')"))
    review_db.commit()
    packet = status(128)
    packet['ams']['ams'] = [packet['ams']['ams'][-1]]
    packet['ams']['ams_exist_bits'] = '10'
    client.answer_status = lambda: report(client, packet)
    options = farm.get(BASE + '/current').json()['units'][0]['drying_control']
    assert options['temp_c'] == 85 and options['hardware_id'] == 128
    assert farm.post(START, json=dict(BODY, temp_c=85, hardware_id=128)).status_code == 200
    command = commands(client)[-1]['print']
    assert command['ams_id'] == 128 and command['filament'] == 'PA' and command['cooling_temp'] == 60


def test_no_live_load_or_no_initial_identity_never_starts(farm, review_db, client):
    packet = status()
    packet['ams']['tray_exist_bits'] = '0'
    client.answer_status = lambda: report(client, packet)
    assert farm.post(START, json=BODY).status_code == 409
    review_db.execute(text('UPDATE printers SET ams_reported_units=NULL WHERE id=199'))
    review_db.execute(text("DELETE FROM system_config WHERE key LIKE 'ams.dryer.199.%'"))
    review_db.commit()
    client.answer_status = lambda: report(client, status())
    assert farm.post(START, json=BODY).status_code == 409
    assert commands(client) == [PUSHALL, PUSHALL]


@pytest.mark.parametrize('evidence', ['mask', 'state', 'neither'])
def test_stop_needs_no_loaded_filament_or_monitor_hints(farm, review_db, client, evidence):
    review_db.execute(text('UPDATE printers SET ams_reported_units=NULL WHERE id=199'))
    review_db.execute(text("DELETE FROM system_config WHERE key LIKE 'ams.dryer.199.%'"))
    review_db.execute(text("DELETE FROM filament_slots WHERE printer_id=199"))
    review_db.execute(text("UPDATE ams_telemetry SET dry_status='heat_out_of_control' WHERE printer_id=199"))
    review_db.commit()
    assert farm.get(BASE + '/current').json()['units'][0]['drying_control'] == {'stop': True}
    packet = {'fun2': '20', 'ams': {'ams': [{'id': '128', 'info': '64'}]}}
    if evidence == 'state':
        packet['gcode_state'] = 'RUNNING'
    if evidence == 'mask':
        packet['ams']['ams_exist_bits'] = '10'
    client.answer_status = lambda: report(client, packet)
    if evidence == 'neither':
        response = farm.post(STOP)
        assert response.status_code == 409 and response.json()['detail'] == ams_drying.MISMATCH
        assert commands(client) == [PUSHALL]
        return
    assert farm.post(STOP).status_code == 200
    assert commands(client)[-1]['print']['ams_id'] == 128


@pytest.mark.parametrize('action', ['start', 'stop'])
def test_operator_session_with_real_config_and_no_open_transactions(
        action, cert_app, tray_broker, review_db, monkeypatch):
    idle_slots(review_db, [1])
    review_db.execute(text("UPDATE printers SET ams_reported_units=:fact WHERE id=301"),
                      {'fact': json.dumps({'units': [0]})})
    if action == 'start':
        review_db.execute(text("INSERT INTO system_config(key,value) VALUES('allow_ams_drying_start','true')"))
    review_db.commit()
    active = set()
    engine = review_db.get_bind()
    event.listen(engine, 'begin', active.add)
    event.listen(engine, 'commit', active.discard)
    event.listen(engine, 'rollback', active.discard)
    seen = []

    def watch(method):
        original = getattr(tray_broker, method)

        def call(sock, *args, **kwargs):
            seen.append((method, len(active)))
            result = original(sock, *args, **kwargs)
            if method == 'publish':
                message = sock.published[-1][1]
                if message == PUSHALL:
                    sock.deliver({'print': status()})
                else:
                    sock.deliver({'print': dict(message['print'], result='success')})
            return result
        monkeypatch.setattr(tray_broker, method, call)

    for method in ('connect', 'subscribe', 'publish', 'disconnect'):
        watch(method)
    response = cert_app.post(f'/printers/301/ams/1/drying/{action}', headers=cert_app.roles['operator'],
                             **({'json': BODY} if action == 'start' else {}))
    assert response.status_code == 200
    assert seen == [(name, 0) for name in ('connect', 'subscribe', 'publish', 'publish', 'disconnect')]


@pytest.mark.parametrize('stored,live', [('PVA', 'ABS'), ('ABS', 'PVA')])
def test_hours_respect_both_loads(farm, review_db, client, stored, live):
    review_db.execute(text('UPDATE printers SET ams_reported_units=NULL WHERE id=199'))
    review_db.execute(text("UPDATE system_config SET value=:data WHERE key LIKE 'ams.dryer.199.%'"),
                      {'data': json.dumps({'0': dict(id=128, kind=4)})})
    review_db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(199,17,:label)"),
                      {'label': stored})
    review_db.commit()
    packet = status(128)
    unit = packet['ams']['ams'][-1]
    unit['tray'][0]['tray_type'] = live
    packet['ams']['ams'] = [unit]
    client.answer_status = lambda: report(client, packet)
    response = farm.post(START, json=dict(BODY, hardware_id=128, hours=9))
    assert response.status_code == 422 and '1 to 8 hours' in response.json()['detail']
    assert commands(client) == [PUSHALL]
    assert farm.post(START, json=dict(BODY, hardware_id=128, hours=8)).status_code == 200
    assert commands(client)[-1]['print']['cooling_temp'] == 40


def test_request_is_bound_to_original_unit(farm, client):
    for path, kwargs in [(START, {'json': dict(BODY, hardware_id=128)}), (STOP + '?hardware_id=128', {})]:
        response = farm.post(path, **kwargs)
        assert response.status_code == 409 and response.json()['detail'] == ams_drying.MISMATCH
    assert commands(client) == [PUSHALL, PUSHALL]
    assert farm.post(STOP + '?hardware_id=0').status_code == 200


@pytest.mark.parametrize('inactive,shared', [(0, 1), (1, 0)])
def test_editors_can_only_stop_shared_or_inactive_printer(farm, review_db, client, inactive, shared):
    review_db.execute(text("UPDATE printers SET is_active=:active,shared=:shared WHERE id=199"),
                      {'active': 1 - inactive, 'shared': shared})
    review_db.execute(text("DELETE FROM system_config WHERE key LIKE 'ams.dryer.%'"))
    review_db.execute(text("UPDATE ams_telemetry SET dry_status='drying' WHERE printer_id=199"))
    review_db.commit()
    assert farm.get(BASE + '/current').json()['units'][0]['drying_control'] == {'stop': True, 'hardware_id': 0}
    assert farm.post(START, json=BODY).status_code == 409
    assert commands(client) == []
    assert farm.post(STOP).status_code == 200


def physical_key():
    return build_identity(dict(api_type='bambu', serial='synthetic', ip='alias.invalid', is_active=True),
                          b'x' * 32).target_key


@pytest.mark.parametrize('busy', ['claim', 'scheduled', 'observed'])
def test_another_row_for_same_device_blocks_start(farm, review_db, client, busy):
    review_db.execute(text("INSERT INTO printers(id,name,api_type,api_key) VALUES(299,'Other','bambu',:value)"),
                      {'value': encrypt('synthetic|another')})
    if busy == 'claim':
        review_db.execute(text("INSERT INTO printer_dispatch_claims(printer_id,job_id,physical_key,"
                               "configuration_key,payload_sha256,token,state) VALUES(299,999,:k,:k,:k,:t,'preparing')"),
                          {'k': physical_key(), 't': '0'*32})
    elif busy == 'scheduled':
        review_db.execute(text("UPDATE jobs SET printer_id=299,status='paused' "
                               "WHERE id=(SELECT job_id FROM education_submissions WHERE id=14)"))
    else:
        review_db.execute(text("INSERT INTO print_jobs(printer_id,status,started_at) VALUES(299,'running',CURRENT_TIMESTAMP)"))
    review_db.commit()
    assert farm.get(BASE + '/current').json()['units'][0]['drying_control']['reason'] == ams_drying.BUSY
    assert farm.post(START, json=BODY).status_code == 409
    assert commands(client) == []


def test_lease_excludes_another_start_and_stop_cancels_before_connect(farm, review_db, client):
    key = 'ams.drying.start.' + physical_key()
    token = ams_drying_lease.acquire(review_db, key)
    review_db.commit()
    response = farm.post(START, json=BODY)
    assert response.status_code == 409 and response.json()['detail'] == 'Another request to start drying is being sent.'
    client.connect.assert_not_called()
    assert ams_drying_lease.held(review_db.get_bind(), key, token)
    seen = []
    client.connect.side_effect = lambda *a, **kw: seen.append(ams_drying_lease.held(review_db.get_bind(), key, token))
    assert farm.post(STOP).status_code == 200
    assert seen == [False]


def test_concurrent_workers_only_acquire_one_start_lease(review_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy.orm import Session

    key = 'ams.drying.start.' + physical_key()
    engine = review_db.get_bind()
    ready = Barrier(4)

    def attempt():
        with Session(engine) as session:
            ready.wait(timeout=5)
            token = ams_drying_lease.acquire(session, key)
            session.commit()
            return token

    with ThreadPoolExecutor(max_workers=4) as pool:
        attempts = [pool.submit(attempt) for _ in range(4)]
        tokens = [job.result() for job in attempts]
    assert tokens.count(None) == 3
    assert ams_drying_lease.held(engine, key, next(token for token in tokens if token))


def test_expired_lease_is_replaced_and_old_owner_cannot_release_it(review_db, monkeypatch):
    from types import SimpleNamespace
    now = [100.]
    monkeypatch.setattr(ams_drying_lease, 'time', SimpleNamespace(time=lambda: now[0]))
    key = 'ams.drying.start.' + physical_key()
    old = ams_drying_lease.acquire(review_db, key)
    review_db.commit()
    now[0] += 29
    assert ams_drying_lease.acquire(review_db, key) is None
    now[0] += 1
    new = ams_drying_lease.acquire(review_db, key)
    assert old and new and new != old
    ams_drying_lease.release(review_db, key, old)
    review_db.commit()
    assert ams_drying_lease.held(review_db.get_bind(), key, new)


def test_cancellation_after_db_recheck_prevents_publish(farm, review_db, client, monkeypatch):
    from modules.printers.telemetry.bambu.tray_setting import TraySettingAdapter
    exchange = TraySettingAdapter.exchange
    key = 'ams.drying.start.' + physical_key()

    def cancel(*args, **kwargs):
        ams_drying_lease.cancel(review_db, key)
        review_db.commit()
        return exchange(*args, **kwargs)

    monkeypatch.setattr(TraySettingAdapter, 'exchange', cancel)
    response = farm.post(START, json=BODY)
    assert response.status_code == 409 and response.json()['detail'] == 'Drying was stopped before it started.'
    assert commands(client) == [PUSHALL]
