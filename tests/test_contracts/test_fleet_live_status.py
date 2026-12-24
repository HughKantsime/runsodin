"""Fleet polling reads monitor data. Only an individual Bambu request contacts a printer."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, text

from core.printer_live_values import save_snapshot
from modules.printers import routes_crud, routes_status
from modules.printers.telemetry.bambu import session
from tests.test_contracts.test_api_token_delegation_behavior import review_db, token_client  # noqa: F401


def unexpected_read(*args, **kwargs):
    pytest.fail("fleet status attempted a direct printer read")


def test_mixed_fleet_uses_stored_values(token_client, review_db, monkeypatch):
    client, issue = token_client
    client.app.include_router(routes_crud.router)
    monkeypatch.setattr(session, 'read_status_once', unexpected_read)
    monkeypatch.setattr(routes_status, '_fetch_live_status_legacy', unexpected_read)
    monkeypatch.setattr(routes_status, '_fetch_printer_live_status', unexpected_read)

    seen = datetime.now(timezone.utc) - timedelta(seconds=3)
    review_db.execute(text("UPDATE printers SET api_host='printer.invalid', api_key='fixture', gcode_state='RUNNING', "
                           "last_seen=:seen, bed_temp=52, bed_target_temp=55, nozzle_temp=207, nozzle_target_temp=210 "
                           "WHERE id=9"), {'seen': seen})
    review_db.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at) "
                           "VALUES(9,'Test plate.3mf','running',:seen)"), {'seen': seen})
    save_snapshot(review_db.connection(), {'printer_id': 9, 'telemetry_at': seen.isoformat(),
                                           'progress': 0, 'current_layer': 1, 'total_layers': 40, 'remaining_min': 19})
    review_db.execute(text("INSERT INTO printers(id,name,api_type,api_host,api_key,is_active,org_id,last_seen,gcode_state,fan_speed) "
                           "VALUES(71,'Klipper','moonraker','printer.invalid','fixture',TRUE,1,:seen,'PRINTING',NULL),"
                           "(72,'Kobra','anycubic_lan','printer.invalid',NULL,TRUE,1,:seen,'IDLE',75),"
                           "(73,'Other org','bambu','printer.invalid','fixture',TRUE,2,:seen,'IDLE',NULL)"), {'seen': seen})
    review_db.execute(text("INSERT INTO print_jobs(printer_id,filename,status,started_at,progress_percent,current_layer,total_layers,remaining_minutes) "
                           "VALUES(71,'Bracket','running',:seen,42,3,10,7)"), {'seen': seen})
    review_db.commit()

    response = client.get('/printers/live-status', headers=issue(['read:printers']))
    assert response.status_code == 200
    rows = {row['printer_id']: row for row in response.json()}
    assert rows.keys() == {9, 71, 72}
    assert rows[9] == {
        'printer_id': 9, 'printer_name': 'P1S-09', 'last_seen': seen.isoformat().replace('+00:00', 'Z'),
        'gcode_state': 'RUNNING', 'job_name': 'Test plate.3mf', 'progress': 0, 'layer': 1,
        'total_layers': 40, 'time_remaining': 19, 'bed_temp': 52, 'bed_target': 55,
        'nozzle_temp': 207, 'nozzle_target': 210, 'wifi_signal': None,
    }
    assert (rows[71]['job_name'], rows[71]['progress'], rows[71]['layer'],
            rows[71]['total_layers'], rows[71]['time_remaining']) == ('Bracket', 42, 3, 10, 7)
    assert rows[72] == {
        'printer_id': 72, 'printer_name': 'Kobra', 'last_seen': rows[9]['last_seen'],
        'gcode_state': 'IDLE', 'bed_temp': None, 'bed_target': None, 'nozzle_temp': None,
        'nozzle_target': None, 'fan_speed': 75,
    }


@pytest.mark.parametrize(('state', 'age'), [('RUNNING', 100), ('RUNNING', None), ('OFFLINE', 1)])
def test_disconnected_printer_only_returns_identity_and_heartbeat(token_client, review_db, state, age):
    client, issue = token_client
    client.app.include_router(routes_crud.router)
    seen = datetime.now(timezone.utc) - timedelta(seconds=age) if age is not None else None
    review_db.execute(text("UPDATE printers SET api_host='printer.invalid', api_key='fixture', gcode_state=:state, "
                           "last_seen=:seen, nozzle_temp=205 WHERE id=9"), {'state': state, 'seen': seen})
    review_db.commit()
    response = client.get('/printers/live-status', headers=issue(['read:printers']))
    assert response.status_code == 200
    assert response.json() == [{
        'printer_id': 9, 'printer_name': 'P1S-09', 'error': 'This printer is not connected to ODIN.',
        'last_seen': seen.isoformat().replace('+00:00', 'Z') if seen else None,
    }]


@pytest.mark.parametrize('api_type', ['bambu', 'BamBu', None])
def test_rack_preserves_slot_details_and_observed_feeding_position(token_client, review_db, api_type):
    import json
    from core.printer_display_facts import cache_key
    from modules.printers.models import Printer
    from modules.printers.schemas import FilamentSlotResponse

    client, issue = token_client
    client.app.include_router(routes_crud.router)
    printer = review_db.get(Printer, 9)
    printer.machine_type = 'H3C'
    printer.api_type = api_type
    printer.api_host = 'printer.invalid'
    setattr(printer, 'api_key', 'fixture')  # placeholder: the fleet route must never read it
    printer.last_seen = datetime.now(timezone.utc)
    expected_slots = [FilamentSlotResponse.model_validate(s).model_dump(mode='json') for s in printer.filament_slots]
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,:value)"), {
        'key': cache_key(9), 'value': json.dumps({'printer_created_at': str(printer.created_at),
            'facts': {'feeding_slot': {'value': 3, 'at': printer.last_seen.timestamp()}}})})
    review_db.commit()
    response = client.get('/printers/live-status', headers=issue(['read:printers']))
    assert response.status_code == 200
    row, = response.json()
    assert expected_slots and row['filament_slots'] == expected_slots
    assert row['feeding_slot'] == 3


def test_moonraker_feeding_slot_from_monitor_on_fleet_and_individual_routes(token_client, review_db, monkeypatch):
    from modules.printers.monitors import moonraker_monitor as mm
    client, issue = token_client
    client.app.include_router(routes_crud.router)
    client.app.include_router(routes_status.router)
    monkeypatch.setattr(mm, 'engine', review_db.get_bind())
    monkeypatch.setattr(routes_status, '_fetch_live_status_legacy', unexpected_read)
    monkeypatch.setattr(routes_status, '_fetch_live_status_v2', unexpected_read)
    now = datetime.now(timezone.utc)
    review_db.execute(text("UPDATE printers SET slot_count=4"))
    review_db.execute(text("UPDATE printers SET api_type='moonraker', model='Kobra S1', machine_type=NULL, "
                           "api_host='printer.invalid', gcode_state='PRINTING', last_seen=:now WHERE id=9"), {'now': now})
    review_db.commit()
    monitor = mm.MoonrakerMonitor(9, 'Fixture', '192.0.2.1')
    monitor._store_feeding_slot(1, now.timestamp())
    headers = issue(['read:printers'])
    for path in ('/printers/live-status', '/printers/9/live-status', '/printers', '/printers/9'):
        response = client.get(path, headers=headers)
        assert response.status_code == 200, path
        data = response.json()
        if isinstance(data, list):
            data = next(p for p in data if p.get('printer_id', p.get('id')) == 9)
        assert data['feeding_slot'] == 1, path


def test_individual_bambu_status_still_reads_the_printer(token_client, review_db, monkeypatch):
    from modules.printers.telemetry.bambu.raw import BambuPrintSection

    client, issue = token_client
    client.app.include_router(routes_status.router)
    review_db.execute(text("UPDATE printers SET api_host='printer.invalid', api_key='fixture', last_seen=NULL WHERE id=9"))
    review_db.commit()
    monkeypatch.setenv('ODIN_TELEMETRY_V2', '1')
    monkeypatch.setattr(routes_status.crypto, 'decrypt', lambda _: 'test-serial|test-code')
    calls = []

    def read(config, timeout):
        calls.append(config.host)
        return session.StatusReadResult(success=True, section=BambuPrintSection(mc_percent=57, wifi_signal='-50dBm'))

    monkeypatch.setattr(session, 'read_status_once', read)
    response = client.get('/printers/9/live-status', headers=issue(['read:printers']))
    assert response.status_code == 200
    assert calls == ['printer.invalid']
    assert (response.json()['progress'], response.json()['wifi_signal']) == (57, '-50dBm')


@pytest.mark.parametrize('api_type', ['prusalink', 'elegoo', 'octoprint', 'ultimaker', 'raise3d', 'elegoo_cc2'])
def test_other_protocols_return_observations_and_respect_cleared_values(token_client, review_db, api_type):
    client, issue = token_client
    client.app.include_router(routes_crud.router)
    now = datetime.now(timezone.utc)
    review_db.execute(text("UPDATE printers SET api_type=:type, api_host='printer.invalid', api_key='fixture', "
                           "gcode_state='PAUSED', last_seen=:now, bed_temp=60 WHERE id=9"),
                      {'type': api_type, 'now': now})
    review_db.execute(text("INSERT INTO print_jobs(printer_id,job_name,status,started_at,remaining_minutes) "
                           "VALUES(9,'Test run','running',:now,80)"), {'now': now})
    save_snapshot(review_db.connection(), {'printer_id': 9, 'telemetry_at': now.isoformat(),
                                           'progress': 36, 'remaining_min': None})
    review_db.commit()
    response = client.get('/printers/live-status', headers=issue(['read:printers']))
    assert response.status_code == 200
    row, = response.json()
    assert (row['job_name'], row['gcode_state'], row['bed_temp'], row['progress']) == ('Test run', 'PAUSED', 60, 36)
    assert all(row[key] is None for key in ('wifi_signal', 'time_remaining', 'layer', 'total_layers'))


def test_history_placeholders_are_not_reported_as_observed_layers(token_client, review_db):
    client, issue = token_client
    client.app.include_router(routes_crud.router)
    review_db.execute(text("UPDATE printers SET api_type='prusalink', api_host='printer.invalid', api_key='fixture', "
                           "gcode_state='RUNNING', last_seen=CURRENT_TIMESTAMP WHERE id=9"))
    review_db.execute(text("INSERT INTO print_jobs(printer_id,status,started_at,progress_percent,current_layer,total_layers) "
                           "VALUES(9,'running',CURRENT_TIMESTAMP,22,0,0)"))
    review_db.commit()
    row, = client.get('/printers/live-status', headers=issue(['read:printers'])).json()
    assert (row['progress'], row['layer'], row['total_layers']) == (22, None, None)


def test_new_print_uses_history_until_snapshot_catches_up(review_db):
    now = datetime.now(timezone.utc)
    start = now.astimezone(timezone(timedelta(hours=-5)))
    review_db.execute(text("UPDATE printers SET api_host='printer.invalid', api_key='fixture', "
                           "gcode_state='RUNNING', last_seen=:now WHERE id=9"), {'now': now})
    review_db.execute(text("INSERT INTO print_jobs(printer_id,status,started_at,progress_percent,current_layer,"
                           "total_layers,remaining_minutes) VALUES(9,'running',:start,3,1,40,70)"), {'start': start})
    for delta, progress, expected in [(-1, 98, (3, 1, 40, 70)), (0, 5, (5, None, 42, 60))]:
        stamp = (now + timedelta(microseconds=delta)).isoformat()
        save_snapshot(review_db.connection(), {'printer_id': 9, 'telemetry_at': stamp, 'progress': progress,
                                               'current_layer': None, 'total_layers': 42, 'remaining_min': 60})
        row, = routes_crud.get_all_printers_live_status_early({'role': 'admin'}, review_db)
        assert tuple(row[k] for k in ('progress', 'layer', 'total_layers', 'time_remaining')) == expected


def test_fleet_lists_rows_selected_by_the_monitor_loaders(review_db):
    known = ['moonraker', 'prusalink', 'elegoo', 'elegoo_cc2', 'octoprint', 'ultimaker', 'raise3d', 'anycubic_lan']
    host = 'printer.invalid'
    # Bambu alone accepts a NULL active flag and a NULL protocol. Its key must be nonempty.
    cases = [(kind, host, None, True, True) for kind in known]
    cases += [(None, host, 'fixture', None, True), ('BAMBU', host, 'fixture', True, True),
              ('bambu', host, None, True, False), (None, host, '', True, False),
              ('unknown', host, 'fixture', True, False), ('', host, 'fixture', True, False),
              ('Moonraker', host, 'fixture', True, False), (' bambu ', host, 'fixture', True, False),
              ('moonraker', None, None, True, False), ('moonraker', host, 'fixture', None, False),
              ('anycubic_lan', host, None, False, False)]
    expected = set()
    for pid, (kind, address, key, active, included) in enumerate(cases, 80):
        review_db.execute(text("INSERT INTO printers(id,name,api_type,api_host,api_key,is_active) "
                               "VALUES(:pid,:name,:kind,:host,:key,:active)"),
                          dict(pid=pid, name=f'Printer {pid}', kind=kind, host=address, key=key, active=active))
        if included:
            expected.add(pid)
    rows = routes_crud.get_all_printers_live_status_early({'role': 'admin'}, review_db)
    assert {row['printer_id'] for row in rows} == expected


def test_stored_anycubic_reading_normalizes_the_protocol(review_db):
    from modules.printers.fleet_status import stored_fleet_status
    from modules.printers.models import Printer

    printer = review_db.get(Printer, 9)
    printer.api_type, printer.fan_speed = ' Anycubic_LAN ', 77
    printer.last_seen = datetime.now(timezone.utc)
    row, = stored_fleet_status(review_db, [printer], {'role': 'admin'})
    assert row['fan_speed'] == 77 and 'progress' not in row


def test_rack_queries_are_constant_for_one_and_ten_printers(review_db):
    statements = []

    def count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    def measure(size):
        statements.clear()
        event.listen(review_db.get_bind(), 'before_cursor_execute', count)
        try:
            rows = routes_crud.get_all_printers_live_status_early({'role': 'admin'}, review_db)
        finally:
            event.remove(review_db.get_bind(), 'before_cursor_execute', count)
        assert len(rows) == size and all(len(row['filament_slots']) == 1 for row in rows)
        return len(statements)

    for pid in range(80, 90):
        review_db.execute(text("INSERT INTO printers(id,name,machine_type,api_type,api_host,api_key,is_active,"
                               "gcode_state,last_seen) VALUES(:pid,:name,'H3C','bambu','printer.invalid',"
                               "'fixture',TRUE,'RUNNING',CURRENT_TIMESTAMP)"), {'pid': pid, 'name': f'Rack {pid}'})
        review_db.execute(text("INSERT INTO filament_library(id,brand,name) VALUES(:pid,'Example','PLA')"), {'pid': pid})
        review_db.execute(text("INSERT INTO spools(id,filament_id) VALUES(:pid,:pid)"), {'pid': pid})
        review_db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,assigned_spool_id) "
                               "VALUES(:pid,1,'PLA',:pid)"), {'pid': pid})
        if pid == 80:
            small = measure(1)
    assert measure(10) == small == 6
