"""Actual AMS HTTP/database isolation and command-boundary acceptance."""
from types import SimpleNamespace
import pytest

VALID = dict(preset_id="GFG02", material="PETG", color="#FF5500", nozzle_temp_min=230, nozzle_temp_max=260)
from sqlalchemy import text
from tests.test_contracts.test_api_token_delegation_behavior import token_client, review_db

@pytest.fixture
def ams_client(token_client, review_db, monkeypatch):
    from modules.printers import routes_ams_env, route_utils
    client, issue = token_client
    client.app.include_router(routes_ams_env.router)
    calls = []
    from modules.printers.telemetry.bambu import tray_setting, ams_configuration
    monkeypatch.setattr(ams_configuration, 'load_ams_configuration', lambda *args: SimpleNamespace(transport=None))
    monkeypatch.setattr(tray_setting, 'set_tray', lambda config, *args: (calls.append(('set_ams_filament', *args)) or {'result':'success', 'reason':None}))
    def read_tags(config, targets, recheck):
        assert not recheck()
        calls.append(('read_tags', targets))
        return [dict(slot_number=n, result='accepted', reason=None) for n in targets]
    monkeypatch.setattr(tray_setting, 'read_tags', read_tags)
    review_db.execute(text("INSERT INTO printers(id,name,api_type,org_id,shared) VALUES(199,'Synthetic foreign AMS','bambu',2,0)"))
    review_db.execute(text("INSERT INTO ams_telemetry(printer_id,ams_unit,humidity,temperature,humidity_percent) VALUES(199,0,3,24,38)"))
    review_db.execute(text("INSERT INTO filament_slots(id,printer_id,slot_number,filament_type,color) VALUES(199,199,1,'PLA','#000000')"))
    review_db.commit()
    return client, issue, calls

@pytest.mark.parametrize('endpoint', ['environment', 'current'])
def test_foreign_ams_read_is_hidden(ams_client, endpoint):
    client, issue, _ = ams_client
    assert client.get(f'/printers/199/ams/{endpoint}', headers=issue(['read:printers'])).status_code == 404

@pytest.mark.parametrize('endpoint', ['environment', 'current'])
def test_unrelated_scope_cannot_read_ams(ams_client, endpoint):
    client, issue, _ = ams_client
    assert client.get(f'/printers/199/ams/{endpoint}', headers=issue(['write:jobs'])).status_code == 403

@pytest.mark.parametrize('endpoint', ['environment', 'current'])
def test_missing_printer_is_not_an_empty_ams_success(ams_client, endpoint):
    client, issue, _ = ams_client
    assert client.get(f'/printers/9191/ams/{endpoint}', headers=issue(['read:printers'])).status_code == 404

@pytest.mark.parametrize('action', ['refresh', 'configure'])
def test_foreign_ams_commands_do_not_reach_transport(ams_client, review_db, action):
    client, issue, calls = ams_client
    review_db.execute(text("UPDATE users SET role='operator' WHERE id=3")); review_db.commit()
    headers = issue(['write:printers'])
    if action == 'refresh':
        result = client.post('/printers/199/ams/refresh', headers=headers)
    else:
        result = client.put('/printers/199/ams/0/slots/0', headers=headers, json={**VALID, 'material':'PLA','color':'#FFFFFF'})
    assert result.status_code == 404
    assert calls == []
    assert tuple(review_db.execute(text('SELECT filament_type,color,assigned_spool_id FROM filament_slots WHERE id=199')).one()) == ('PLA','#000000',None)

@pytest.mark.parametrize('endpoint', ['environment', 'current'])
@pytest.mark.parametrize('shared,expected', [(0,404),(1,200)])
def test_shared_foreign_ams_read_policy(ams_client, review_db, endpoint, shared, expected):
    client, issue, _ = ams_client
    review_db.execute(text('UPDATE printers SET shared=:shared WHERE id=199'), {'shared':shared}); review_db.commit()
    assert client.get(f'/printers/199/ams/{endpoint}', headers=issue(['read:printers'])).status_code == expected

@pytest.mark.parametrize('action', ['refresh', 'configure'])
def test_shared_foreign_ams_still_cannot_be_commanded(ams_client, review_db, action):
    client, issue, calls = ams_client
    review_db.execute(text("UPDATE users SET role='operator' WHERE id=3"))
    review_db.execute(text('UPDATE printers SET shared=1 WHERE id=199')); review_db.commit()
    headers = issue(['write:printers'])
    response = client.post('/printers/199/ams/refresh', headers=headers) if action == 'refresh' else client.put('/printers/199/ams/0/slots/0', headers=headers, json={**VALID, })
    assert response.status_code == 404 and calls == []
    assert tuple(review_db.execute(text('SELECT filament_type,color,assigned_spool_id FROM filament_slots WHERE id=199')).one()) == ('PLA','#000000',None)

@pytest.mark.parametrize('endpoint', ['environment', 'current'])
@pytest.mark.parametrize('percent,expected', [(37.75, 38), (None, None)])
def test_owned_ams_read_preserves_actual_measurements(ams_client, review_db, endpoint, percent, expected):
    client, issue, _ = ams_client
    review_db.execute(text('UPDATE printers SET org_id=1 WHERE id=199'))
    review_db.execute(text('UPDATE ams_telemetry SET humidity_percent=:percent WHERE printer_id=199'), {'percent': percent})
    review_db.commit()
    response = client.get(f'/printers/199/ams/{endpoint}', headers=issue(['read:printers']))
    assert response.status_code == 200
    payload = response.json()
    record = payload['units']['0'][0] if endpoint == 'environment' else payload['units'][0]
    assert record['humidity'] == 3 and record['temperature'] == 24 and record['humidity_percent'] == expected

@pytest.mark.parametrize('action', ['refresh', 'configure'])
@pytest.mark.parametrize('role,scope', [('viewer','write:printers'),('operator','write:jobs')])
def test_ams_command_role_and_scope_denial_preserves_slots(ams_client, review_db, action, role, scope):
    client, issue, calls = ams_client
    review_db.execute(text('UPDATE printers SET org_id=1 WHERE id=199'))
    review_db.execute(text('UPDATE users SET role=:role WHERE id=3'), {'role':role}); review_db.commit()
    response = client.post('/printers/199/ams/refresh', headers=issue([scope])) if action == 'refresh' else client.put('/printers/199/ams/0/slots/0', headers=issue([scope]), json={**VALID, })
    assert response.status_code == 403 and calls == []
    assert tuple(review_db.execute(text('SELECT filament_type,color,assigned_spool_id FROM filament_slots WHERE id=199')).one()) == ('PLA','#000000',None)

def test_current_ams_has_one_latest_reading_per_unit_on_timestamp_tie(ams_client, review_db):
    client, issue, _ = ams_client
    review_db.execute(text('UPDATE printers SET org_id=1 WHERE id=199'))
    review_db.execute(text("UPDATE ams_telemetry SET recorded_at=CURRENT_TIMESTAMP WHERE printer_id=199"))
    review_db.execute(text("INSERT INTO ams_telemetry(printer_id,ams_unit,humidity,temperature,recorded_at) SELECT 199,0,4,26,recorded_at FROM ams_telemetry WHERE printer_id=199 LIMIT 1")); review_db.commit()
    result = client.get('/printers/199/ams/current', headers=issue(['read:printers']))
    assert result.status_code == 200
    assert len(result.json()['units']) == 1
    assert result.json()['units'][0]['temperature'] == 26
    assert result.json()['units'][0]['humidity_percent'] is None

def test_configure_ams_command_failure_is_not_success(ams_client, review_db, monkeypatch):
    from modules.printers import route_utils
    client, issue, _ = ams_client
    review_db.execute(text('UPDATE printers SET org_id=1 WHERE id=199'))
    review_db.execute(text("UPDATE users SET role='operator' WHERE id=3")); review_db.commit()
    from modules.printers.telemetry.bambu import tray_setting
    monkeypatch.setattr(tray_setting, 'set_tray', lambda *args: {'result':None, 'reason':'reply_timeout'})
    result = client.put('/printers/199/ams/0/slots/0', headers=issue(['write:printers']), json={**VALID, })
    assert result.status_code == 503
    assert tuple(review_db.execute(text('SELECT filament_type,color,assigned_spool_id FROM filament_slots WHERE id=199')).one()) == ('PLA','#000000',None)

def test_missing_spool_rejected_before_ams_command(ams_client, review_db):
    client, issue, calls = ams_client
    review_db.execute(text('UPDATE printers SET org_id=1 WHERE id=199'))
    review_db.execute(text("UPDATE users SET role='operator' WHERE id=3")); review_db.commit()
    result = client.put('/printers/199/ams/0/slots/0', headers=issue(['write:printers']), json={**VALID, 'spool_id':9191})
    assert result.status_code == 404
    assert calls == []
    assert tuple(review_db.execute(text('SELECT filament_type,color,assigned_spool_id FROM filament_slots WHERE id=199')).one()) == ('PLA','#000000',None)

@pytest.fixture
def own_ams_operator(ams_client, review_db):
    client, issue, calls = ams_client
    review_db.execute(text("UPDATE printers SET org_id=1, gcode_state='IDLE', last_seen=CURRENT_TIMESTAMP WHERE id=199"))
    review_db.execute(text("UPDATE users SET role='operator' WHERE id=3"))
    review_db.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(199,'Synthetic','AMS acceptance','PLA')"))
    review_db.execute(text("INSERT INTO spools(id,filament_id,status,org_id,remaining_weight_g) VALUES(199,199,'active',1,500)"))
    review_db.commit()
    return client, issue(['write:printers']), calls

def test_successful_ams_configuration_persists_only_after_command(own_ams_operator, review_db):
    client, headers, calls = own_ams_operator
    response = client.put('/printers/199/ams/0/slots/0', headers=headers, json={**VALID, 'material':'PETG','color':'#FF5500','spool_id':199})
    assert response.status_code == 200
    assert calls == [('set_ams_filament',0,0,'GFG02','PETG','#FF5500',230,260)]
    assert tuple(review_db.execute(text('SELECT filament_type,color,assigned_spool_id FROM filament_slots WHERE id=199')).one()) == ('PETG','#FF5500',199)

@pytest.mark.parametrize('spool_org', [2])
def test_inaccessible_spool_cannot_be_assigned(own_ams_operator, review_db, spool_org):
    client, headers, calls = own_ams_operator
    review_db.execute(text('UPDATE spools SET org_id=:org WHERE id=199'), {'org':spool_org}); review_db.commit()
    response = client.put('/printers/199/ams/0/slots/0', headers=headers, json={**VALID, 'spool_id':199})
    assert response.status_code == 404 and calls == []
    assert review_db.execute(text('SELECT assigned_spool_id FROM filament_slots WHERE id=199')).scalar_one() is None

def test_missing_assignment_slot_is_rejected_before_command(own_ams_operator, review_db):
    client, headers, calls = own_ams_operator
    response = client.put('/printers/199/ams/0/slots/1', headers=headers, json={**VALID, 'spool_id':199})
    assert response.status_code == 404 and calls == []

def test_failed_assignment_command_preserves_slot_and_spool(own_ams_operator, review_db, monkeypatch):
    from modules.printers import route_utils
    client, headers, _ = own_ams_operator
    from modules.printers.telemetry.bambu import tray_setting
    monkeypatch.setattr(tray_setting, 'set_tray', lambda *args: {'result':None, 'reason':'reply_timeout'})
    response = client.put('/printers/199/ams/0/slots/0', headers=headers, json={**VALID, 'material':'PETG','color':'#FF5500','spool_id':199})
    assert response.status_code == 503
    assert tuple(review_db.execute(text('SELECT filament_type,color,assigned_spool_id FROM filament_slots WHERE id=199')).one()) == ('PLA','#000000',None)
    assert review_db.execute(text('SELECT remaining_weight_g FROM spools WHERE id=199')).scalar_one() == 500

def test_unscoped_spool_remains_assignable_under_existing_policy(own_ams_operator, review_db):
    client, headers, calls = own_ams_operator
    review_db.execute(text('UPDATE spools SET org_id=NULL WHERE id=199')); review_db.commit()
    response = client.put('/printers/199/ams/0/slots/0', headers=headers, json={**VALID, 'spool_id':199})
    assert response.status_code == 200 and len(calls) == 1
    assert review_db.execute(text('SELECT assigned_spool_id FROM filament_slots WHERE id=199')).scalar_one() == 199

@pytest.mark.parametrize('protocol,expected', [('bambu','level'),('moonraker','unknown'),(None,'unknown')])
def test_ams_humidity_units_are_explicit_not_guessed_from_numbers(ams_client, review_db, protocol, expected):
    client, issue, _ = ams_client
    review_db.execute(text('UPDATE printers SET org_id=1,api_type=:protocol WHERE id=199'), {'protocol':protocol}); review_db.commit()
    response = client.get('/printers/199/ams/environment', headers=issue(['read:printers']))
    assert response.status_code == 200
    assert response.json()['humidity_unit'] == expected
    assert response.json()['units']['0'][0]['humidity'] == 3


def test_owned_rfid_refresh_reports_only_confirmed_command_result(own_ams_operator, review_db):
    client, headers, calls = own_ams_operator
    response = client.post('/printers/199/ams/refresh', headers=headers)
    assert response.status_code == 200 and response.json()['success'] is True
    assert calls == [('read_tags', {1: (0, 0)})]
    import json
    details = review_db.execute(text("SELECT details FROM audit_logs WHERE action='printer.ams_reread_requested' AND entity_id=199")).scalar_one()
    assert json.loads(details)['actor_token_id'] == review_db.execute(text("SELECT id FROM api_tokens WHERE user_id=3")).scalar_one()


def test_printing_education_job_refuses_refresh_without_job_details(own_ams_operator, review_db):
    client, headers, calls = own_ams_operator
    review_db.execute(text(
        "UPDATE jobs SET printer_id=199, status='printing' "
        "WHERE id=(SELECT job_id FROM education_submissions WHERE id=14)"
    ))
    review_db.commit()

    response = client.post('/printers/199/ams/refresh', headers=headers)
    assert response.status_code == 409
    assert response.json()['detail'] == "Wait until the print has finished."
    assert response.json()['slots'] == [dict(slot_number=1, result='refused', reason=response.json()['detail'])]
    assert calls == []


def test_read_only_token_cannot_request_or_audit_refresh(ams_client, review_db):
    client, issue, calls = ams_client
    review_db.execute(text("UPDATE users SET role='operator' WHERE id=3"))
    review_db.execute(text("UPDATE printers SET org_id=1 WHERE id=199"))
    review_db.commit()
    response = client.post('/printers/199/ams/refresh', headers=issue(['read:printers']))
    assert response.status_code == 403 and calls == []
    assert review_db.execute(text("SELECT count(*) FROM audit_logs WHERE action LIKE 'printer.ams_reread%'")).scalar_one() == 0


def test_failed_rfid_refresh_is_service_unavailable(own_ams_operator, monkeypatch):
    from modules.printers.telemetry.bambu import tray_setting
    client, headers, calls = own_ams_operator
    monkeypatch.setattr(tray_setting, 'read_tags', lambda *args: [
        dict(slot_number=1, result='no_answer', reason='The printer did not answer.')])
    response = client.post('/printers/199/ams/refresh', headers=headers)
    assert response.status_code == 503 and calls == []


@pytest.mark.parametrize('ams_id,slot_id', [(-1,0),(4,0),(0,-1),(0,4)])
def test_invalid_ams_indices_never_send_a_command(own_ams_operator, review_db, ams_id, slot_id):
    client, headers, calls = own_ams_operator
    response = client.put(f'/printers/199/ams/{ams_id}/slots/{slot_id}', headers=headers, json={**VALID, })
    assert response.status_code == 400 and calls == []
    assert tuple(review_db.execute(text('SELECT filament_type,color,assigned_spool_id FROM filament_slots WHERE id=199')).one()) == ('PLA','#000000',None)


@pytest.mark.parametrize('action', ['refresh','configure'])
def test_non_bambu_ams_commands_rejected_before_transport(own_ams_operator, review_db, action):
    client, headers, calls = own_ams_operator
    review_db.execute(text("UPDATE printers SET api_type='moonraker' WHERE id=199")); review_db.commit()
    response = client.post('/printers/199/ams/refresh', headers=headers) if action == 'refresh' else client.put('/printers/199/ams/0/slots/0', headers=headers, json={**VALID, })
    assert response.status_code == 400 and calls == []


@pytest.mark.parametrize('invalid', [
    {'color':'not-a-color'}, {'color':'#12345'}, {'color':'#GG1122'},
    {'nozzle_temp_min':-1}, {'material':''}, {'material':'   '},
    {'nozzle_temp_min':True}, {'nozzle_temp_max':351}, {'material':123}, {'material':'P' * 65},
    {'color':'#123ABC\n'}, {'color':'123ABC80'}, {'preset_id':''}, {'preset_id':'bad preset'},
    {'nozzle_temp_min':261}, {'nozzle_temp_min':230.5}, {'nozzle_temp_max':'260'},
])
def test_malformed_ams_settings_rejected_before_command_or_slot_mutation(own_ams_operator, review_db, invalid):
    client, headers, calls = own_ams_operator
    body = {**VALID, 'material':'PLA','color':'#123ABC','spool_id':199, **invalid}
    response = client.put('/printers/199/ams/0/slots/0', headers=headers, json=body)
    assert response.status_code == 422
    assert calls == []
    assert tuple(review_db.execute(text('SELECT filament_type,color,assigned_spool_id FROM filament_slots WHERE id=199')).one()) == ('PLA','#000000',None)


@pytest.mark.parametrize('color', ['#12ab34','12ab34','12ab34FF','#12ab34FF'])
def test_valid_ams_settings_preserve_color_and_trim_material(own_ams_operator, color):
    client, headers, calls = own_ams_operator
    response = client.put('/printers/199/ams/0/slots/0', headers=headers, json={**VALID, 'material':' PETG ','color':color})
    assert response.status_code == 200
    assert calls == [('set_ams_filament',0,0,'GFG02','PETG',color,230,260)]


@pytest.mark.parametrize('missing', list(VALID))
def test_missing_explicit_setting_is_rejected(own_ams_operator, missing):
    client, headers, calls = own_ams_operator
    body = {key:value for key,value in VALID.items() if key != missing}
    response = client.put('/printers/199/ams/0/slots/0', headers=headers, json=body)
    assert response.status_code == 422 and calls == []


def test_empty_settings_are_rejected(own_ams_operator):
    client, headers, calls = own_ams_operator
    assert client.put('/printers/199/ams/0/slots/0', headers=headers, json={}).status_code == 422
    assert calls == []


def test_printer_rejection_is_returned_and_audited_without_assignment(own_ams_operator, review_db, monkeypatch):
    from modules.printers.telemetry.bambu import tray_setting
    client, headers, calls = own_ams_operator
    monkeypatch.setattr(tray_setting, 'set_tray', lambda *args: {'result':'fail','reason':'busy'})
    response = client.put('/printers/199/ams/0/slots/0', headers=headers, json={**VALID,'spool_id':199})
    assert response.status_code == 409
    assert response.json()['result'] == 'fail' and response.json()['reason'] == 'busy'
    assert review_db.execute(text('SELECT assigned_spool_id FROM filament_slots WHERE id=199')).scalar_one() is None
    assert review_db.execute(text("SELECT COUNT(*) FROM audit_logs WHERE action='printer.tray_set_requested'")).scalar_one() == 1


def test_reported_presets_require_real_reported_temperatures(own_ams_operator, review_db):
    import json
    client, headers, calls = own_ams_operator
    report = {'reported_preset': {'tray_info_idx':'GFG02','tray_type':'PETG','nozzle_temp_min':'230','nozzle_temp_max':'260'}}
    review_db.execute(text('UPDATE filament_slots SET tray_observation=:value WHERE id=199'), {'value':json.dumps(report)})
    review_db.commit()
    from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers
    assert client.get('/printers/199/ams/presets', headers=interactive_headers()).json() == [{key:value for key,value in VALID.items() if key != 'color'}]
    report['reported_preset'].pop('nozzle_temp_min')
    review_db.execute(text('UPDATE filament_slots SET tray_observation=:value WHERE id=199'), {'value':json.dumps(report)})
    review_db.commit()
    assert client.get('/printers/199/ams/presets', headers=interactive_headers()).json() == []


def test_absent_settings_body_is_rejected(own_ams_operator):
    client, headers, calls = own_ams_operator
    assert client.put('/printers/199/ams/0/slots/0', headers=headers).status_code == 422
    assert calls == []


@pytest.mark.parametrize('level,temperature,index,grade,label', [
    (1,24,5,'E','Wet'), (2,24,4,'D','High'), (3,24,3,'C','Moderate'),
    (4,24,2,'B','Low'), (5,24,1,'A','Dry'), (None,24,None,None,'N/A'),
    (9,24,None,None,'Unknown'), (0,24,None,None,'N/A'),
    (-1,24,None,None,'Unknown'), (5,0,None,None,'N/A'),
    (4,0,2,'B','Low'), (5,None,1,'A','Dry'),
])
def test_current_humidity_scale_matches_feed(ams_client, review_db, level, temperature, index, grade, label):
    from datetime import datetime, timezone
    from modules.printers.integration_floor import ams_environment
    client, issue, _ = ams_client
    now = datetime.now(timezone.utc).replace(microsecond=0)
    review_db.execute(text('UPDATE printers SET org_id=1 WHERE id=199'))
    review_db.execute(text('UPDATE ams_telemetry SET humidity=:level,temperature=:temperature,humidity_percent=NULL,recorded_at=:at WHERE printer_id=199'),
                      {'level':level, 'temperature':temperature, 'at':now.isoformat()})
    review_db.commit()
    response = client.get('/printers/199/ams/current', headers=issue(['read:printers']))
    assert response.status_code == 200
    unit = response.json()['units'][0]
    assert (unit['humidity'], unit['humidity_index'], unit['grade'], unit['humidity_label']) == (level,index,grade,label)
    assert unit['temperature'] == temperature
    feed = ams_environment(review_db, [199], now)[199][0]
    assert (unit['humidity_index'], unit['grade']) == (feed['humidity_index'], feed['grade'])
    assert feed == {'unit':0, 'humidity_index':index, 'grade':grade,
                    'bambu_level':level if index else None, 'humidity_percent':None,
                    'temperature_c':None if level == 5 and temperature == 0 else temperature,
                    'drying':None, 'recorded_at':now.isoformat().replace('+00:00','Z'),
                    'age_seconds':0}
