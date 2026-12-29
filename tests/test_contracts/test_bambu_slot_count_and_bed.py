"""Creation, connection tests and conservative repair against the real printer schema."""
import json
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import event, text

from core.print_attempts import qmark_runner, sqlalchemy_runner
from tests.support.printer_probe import probe_unsaved_printer
from tests.test_contracts.test_monitor_restart_reconciliation_postgres import pg_server, review_db as pg_review_db
from modules.printers.bambu_slots import full_ams_slots, repair_phantom_slots
from tests.test_contracts.test_ams_sync_acceptance import ams_client, own_ams_operator, sync_client, token_client
from tests.test_contracts.test_cert_A_harness import (
    broker_socket, cert_app, cert_client, fernet_env, load_frames, review_db as sqlite_review_db, wire_monitor as connected_monitor,
)


@pytest.fixture
def wire_monitor(connected_monitor, monkeypatch):
    # The socket's arrival stamp and the monitor's heartbeat use the same test clock.
    from modules.printers.adapters import bambu
    from modules.printers.monitors import mqtt_printer
    monkeypatch.setattr(bambu, 'time', mqtt_printer.time)
    return connected_monitor


both_databases = pytest.mark.parametrize('review_db', [
    'sqlite_review_db', pytest.param('pg_review_db', marks=pytest.mark.postgresql),
], indirect=True, ids=['sqlite', 'postgresql'])


@pytest.fixture
def review_db(request):
    # The monitor opens and commits independent connections, so use an isolated database per case.
    return request.getfixturevalue(getattr(request, 'param', 'sqlite_review_db'))


def h2d_packet():
    return next(payload for _, payload in load_frames('bambu-h2d-recovery')
                if payload.get('print', {}).get('ams', {}).get('ams'))


def single_ams_and_ht():
    packet = h2d_packet()
    root = packet['print']['ams']
    root['ams'] = [unit for unit in root['ams'] if unit['id'] != '1']
    root.update(ams_exist_bits='11', ams_exist_bits_raw='11')
    return packet


def slots(db, pid):
    return db.execute(text('SELECT slot_number FROM filament_slots WHERE printer_id=:pid ORDER BY slot_number'),
                      {'pid': pid}).scalars().all()


def seed_extra(db, pid, number):
    db.execute(text("UPDATE printers SET slot_count=:n WHERE id=:pid"), {'n': number, 'pid': pid})
    db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,loaded_at) "
                    "SELECT id,:n,'empty',created_at FROM printers WHERE id=:pid"),
               {'n': number, 'pid': pid})
    db.commit()


def count_changes(db, pid):
    rows = db.execute(text("SELECT details FROM audit_logs WHERE entity_id=:pid AND entity_type='printer' "
                           "AND action='printer.observed_config_changed'"), {'pid': pid})
    return [d for raw, in rows if (d := json.loads(raw) if isinstance(raw, str) else raw).get('field') == 'slot_count']


def empty_repair(standard):
    return {'field': 'slot_count', 'old': standard + 1, 'new': standard, 'removed_slots': [
        {'slot_number': standard + 1, 'material': 'empty', 'color': None, 'color_hex': None}]}


def partial_ams():
    packet = single_ams_and_ht()
    packet['print']['ams']['ams'][0]['tray'] = [{'id': '0'}, {'id': '1'}]
    return packet


def unit_without_trays():
    packet = h2d_packet()
    packet['print']['ams']['ams'][1]['tray'] = []
    return packet


def no_units():
    packet = h2d_packet()
    del packet['print']['ams']['ams']
    return packet


@pytest.mark.parametrize('standard,packet', [(4, single_ams_and_ht), (8, h2d_packet), (4, partial_ams),
                                             (8, unit_without_trays), (0, no_units)])
@pytest.mark.parametrize('v2', [False, True], ids=['legacy', 'v2'])
def test_connection_routes_count_standard_and_ht(monkeypatch, v2, standard, packet):
    from modules.printers.adapters import bambu
    from modules.printers.route_utils import TestConnectionRequest
    from modules.printers.telemetry import feature_flag
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.system import routes_setup
    request = TestConnectionRequest(api_type='bambu', api_host='192.0.2.1', serial='test', access_code='test')
    monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: v2)
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    if v2:
        section = BambuPrintSection.model_validate(packet()['print'])
        view = SimpleNamespace(state='idle', bed_temp=0, nozzle_temp=0, printer_type='H2D')
        monkeypatch.setattr(session, 'read_status_once', lambda *a, **kw: session.StatusReadResult(True, view, section))
        setup_probe = routes_setup._test_bambu_v2
    else:
        printer = bambu.BambuPrinter(ip=request.api_host, serial='test', access_code='test')
        printer._parse_status(packet(), mqtt_retained=False)
        monkeypatch.setattr(bambu, 'BambuPrinter', lambda **kw: SimpleNamespace(
            connect=lambda: True, get_status=printer.get_status, disconnect=lambda: None))
        setup_probe = routes_setup._test_bambu_legacy
    for response in (probe_unsaved_printer(request, {}), setup_probe(request)):
        assert response['success']
        assert (response['ams_slots'], response['ams_ht_slots']) == (standard, 1 if standard else 0)


@pytest.mark.parametrize('route', ['crud', 'setup'])
def test_legacy_connection_counts_survive_temperature_delta(monkeypatch, route):
    from modules.printers.adapters import bambu
    from modules.printers.route_utils import TestConnectionRequest
    from modules.printers.telemetry import feature_flag
    from modules.system import routes_setup

    request = TestConnectionRequest(api_type='bambu', api_host='192.0.2.1', serial='test', access_code='test')
    printer = bambu.BambuPrinter(ip=request.api_host, serial='test', access_code='test')
    packet = h2d_packet()
    packet['print']['ams']['ams'].append(None)
    printer._parse_status(packet)
    printer._parse_status({'print': {'bed_temper': 42}})
    monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: False)
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    monkeypatch.setattr(bambu, 'BambuPrinter', lambda **kw: SimpleNamespace(
        connect=lambda: True, get_status=printer.get_status, disconnect=lambda: None))
    result = (probe_unsaved_printer(request, {}) if route == 'crud'
              else routes_setup._test_bambu_legacy(request))
    assert (result['ams_slots'], result['ams_ht_slots']) == (8, 1)


@pytest.mark.parametrize('setup', [False, True], ids=['api', 'setup'])
@pytest.mark.parametrize('api_type,number', [('bambu', n) for n in (1, 4, 5, 8, 9, 12, 16, 17)] + [('moonraker', 5)])
def test_creation_counts_and_model_bed(cert_app, review_db, setup, api_type, number):
    from modules.system.routes_setup import setup_create_printer, SetupPrinterRequest
    fields = dict(name='Fixture printer', api_type=api_type, model='H2D Pro', slot_count=number)
    invalid = api_type == 'bambu' and number in (5, 9, 17)
    if setup:
        if invalid:
            with pytest.raises(HTTPException) as exc:
                setup_create_printer(SetupPrinterRequest(**fields), {'role': 'admin'}, review_db)
            assert exc.value.status_code == 400 and 'AMS HT' in exc.value.detail
            return
        result = setup_create_printer(SetupPrinterRequest(**fields), {'role': 'admin'}, review_db)
    else:
        response = cert_app.post('/printers', headers=cert_app.roles['admin'], json=fields)
        if invalid:
            assert response.status_code == 400 and 'AMS HT' in response.json()['detail']
            return
        assert response.status_code == 201, response.text
        result = response.json()
    assert slots(review_db, result['id']) == list(range(1, number + 1))
    assert review_db.execute(text('SELECT bed_x_mm,bed_y_mm FROM printers WHERE id=:id'),
                             {'id': result['id']}).one() == ((350, 320) if api_type == 'bambu' else (None, None))


@pytest.mark.parametrize('standard,packet', [(4, single_ams_and_ht), (8, h2d_packet)])
@both_databases
def test_monitor_repairs_once_and_keeps_real_trays(wire_monitor, review_db, standard, packet):
    _, sock, clock, _ = wire_monitor
    seed_extra(review_db, 301, standard + 1)
    for _ in range(2):
        sock.deliver(packet())
        clock[0] += 61
    assert slots(review_db, 301) == [*range(1, standard + 1), 17]
    assert review_db.execute(text('SELECT slot_count FROM printers WHERE id=301')).scalar_one() == standard
    assert count_changes(review_db, 301) == [empty_repair(standard)]
    assert reported(review_db, 301)['units'] == [*range(standard // 4), 128]


@pytest.mark.parametrize('case', ['no-ht', 'delta', 'retained', 'mask-disagrees', 'no-mask', 'partial', 'equal',
                                  'above-range', 'non-bambu', 'sparse-units'])
def test_report_cannot_authorize_repair(wire_monitor, review_db, case):
    _, sock, _, _ = wire_monitor
    packet = single_ams_and_ht()
    root = packet['print']['ams']
    count = {'equal': 4, 'above-range': 6}.get(case, 5)
    seed_extra(review_db, 301, 5)
    review_db.execute(text("UPDATE printers SET slot_count=:n,api_type=:api WHERE id=301"),
                      {'n': count, 'api': 'moonraker' if case == 'non-bambu' else 'bambu'})
    review_db.commit()
    if case == 'no-ht':
        root.update(ams=root['ams'][:1], ams_exist_bits='1')
    elif case == 'delta':
        packet['print']['msg'] = 1
    elif case == 'mask-disagrees':
        root['ams_exist_bits'] = '13'
    elif case == 'no-mask':
        del root['ams_exist_bits']
    elif case == 'partial':
        root['ams'][0]['tray'].pop()
    elif case == 'sparse-units':
        root['ams'][0]['id'] = '1'
        root['ams_exist_bits'] = '12'
    sock.deliver(packet, retain=case == 'retained')
    assert 5 in slots(review_db, 301)
    assert review_db.execute(text('SELECT slot_count FROM printers WHERE id=301')).scalar_one() == count
    assert not count_changes(review_db, 301)
    if case in ('delta', 'retained', 'mask-disagrees', 'no-mask', 'partial', 'non-bambu'):
        assert reported(review_db, 301) is None


@pytest.mark.parametrize('v2,case', [(False, 'full'), (False, 'retained')] + [
    (True, case) for case in ('full', 'retained', 'delta', 'mask-disagrees', 'no-mask', 'partial', 'unknown-age', 'stale')
])
def test_manual_sync_requires_fresh_full_v2_section(sync_client, review_db, monkeypatch, v2, case):
    from modules.printers.adapters import bambu
    from modules.printers.telemetry import feature_flag
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    client, headers, _ = sync_client
    seed_extra(review_db, 199, 9)
    packet = h2d_packet()
    monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: v2)
    root = packet['print']['ams']
    retained = case == 'retained'
    if case == 'delta':
        packet['print']['msg'] = 1
    elif case == 'mask-disagrees':
        root['ams_exist_bits'] = '11'
    elif case == 'no-mask':
        del root['ams_exist_bits']
    elif case == 'partial':
        root['ams'][1]['tray'].pop()
    received = None if case == 'unknown-age' else time.time() - (120 if case == 'stale' else 0)
    if v2:
        response = session.StatusReadResult(True, section=BambuPrintSection.model_validate(packet['print']),
                                            mqtt_retained=retained, received_at=received)
        monkeypatch.setattr(session, 'read_status_once', lambda *a, **kw: response)
    else:
        printer = bambu.BambuPrinter(ip='192.0.2.1', serial='test', access_code='test')
        printer._parse_status(packet, mqtt_retained=retained, received_at=received)
        monkeypatch.setattr(bambu, 'BambuPrinter', lambda **kw: SimpleNamespace(
            connect=lambda: True, get_status=printer.get_status, disconnect=lambda: None))
        monkeypatch.setattr(time, 'sleep', lambda _: None)
    result = client.post('/printers/199/sync-ams', headers=headers)
    assert result.status_code == 200, result.text
    repaired = v2 and case == 'full'
    assert 17 in slots(review_db, 199) and (9 not in slots(review_db, 199)) == repaired
    assert count_changes(review_db, 199) == ([empty_repair(8)] if repaired else [])
    if case == 'full':
        assert reported(review_db, 199)['units'] == [0, 1, 128]
    else:
        assert reported(review_db, 199) is None


def test_unit_only_sync_handles_deleted_printer(sync_client, review_db, monkeypatch):
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    client, headers, _ = sync_client

    def acquire(*args, **kwargs):
        review_db.execute(text("DELETE FROM printers WHERE id=199"))
        review_db.commit()
        section = BambuPrintSection.model_validate({'ams': {'ams': [{'id': '128'}]}})
        return session.StatusReadResult(True, section=section, mqtt_retained=False, received_at=time.time())

    monkeypatch.setattr(session, 'read_status_once', acquire)
    assert client.post('/printers/199/sync-ams', headers=headers).status_code == 404


def test_legacy_sync_without_raw_data(sync_client, review_db, monkeypatch):
    from modules.printers.adapters import bambu
    from modules.printers.telemetry import feature_flag
    client, headers, _ = sync_client
    status = SimpleNamespace(ams_slots=[], mqtt_retained=False, raw_data=None, mqtt_received_at=time.time())
    monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: False)
    monkeypatch.setattr(bambu, 'BambuPrinter', lambda **kw: SimpleNamespace(
        connect=lambda: True, get_status=lambda: status, disconnect=lambda: None))
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    response = client.post('/printers/199/sync-ams', headers=headers)
    assert response.status_code == 200
    assert response.json()['slots_synced'] == 0
    assert reported(review_db, 199) is None


def test_removed_stored_mapping_names_slot_before_upload(review_db, tmp_path, monkeypatch):
    from modules.printers import dispatch
    from tests.test_contracts.test_multi_source_ams_dispatch import setup_multi, transport
    _, path, _ = setup_multi(review_db, tmp_path, monkeypatch, mapping=[4], ids=(0,), materials=('PLA',))
    review_db.execute(text("UPDATE printers SET slot_count=5 WHERE id=59"))
    review_db.execute(text("UPDATE filament_slots SET filament_type='empty' WHERE printer_id=59 AND slot_number=5"))
    review_db.execute(text("UPDATE filament_slots SET loaded_at=(SELECT created_at FROM printers WHERE id=59) "
                           "WHERE printer_id=59 AND slot_number=5"))
    repair_phantom_slots(sqlalchemy_runner(review_db), 59, full_ams_slots(single_ams_and_ht()['print']))
    review_db.commit()
    assert 5 not in slots(review_db, 59)
    events = []
    sent = transport(monkeypatch, path, 'legacy', events)
    ok, message = dispatch.dispatch_job(59, 53)
    assert not ok and 'slot 5' in message
    assert sent == events == []


@pytest.mark.parametrize('before,fields,expected', [
    ((None, None), [], (350, 320)), ((320, 320), ['name'], (350, 320)),
    ((None, None), ['bed_y_mm'], (None, None)), ((None, None), ['name'], (350, 320)),
    ((320, 320), ['bed_x_mm'], (320, 320)), ((320, 320), ['bed_y_mm'], (320, 320)),
    ((333, 300), [], (333, 300)), ((310, None), [], (310, None)),
])
def test_h2d_repairs_only_the_old_odin_bed(wire_monitor, review_db, before, fields, expected):
    _, sock, _, _ = wire_monitor
    review_db.execute(text('UPDATE printers SET bed_x_mm=:x,bed_y_mm=:y WHERE id=301'),
                      dict(x=before[0], y=before[1]))
    if fields:
        review_db.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) "
                               "VALUES('printer.updated','printer',301,:d)"), {'d': json.dumps({'fields': fields, 'fields_mean': 'changed'})})
    review_db.commit()
    info = next(payload for _, payload in load_frames('bambu-h2d-recovery')
                if any(m.get('name') == 'ota' for m in payload.get('info', {}).get('module', [])))
    sock.deliver(info)
    sock.deliver(h2d_packet())
    assert review_db.execute(text('SELECT model,bed_x_mm,bed_y_mm FROM printers WHERE id=301')).one() == ('H2D', *expected)


    changes = [json.loads(d) for d in review_db.execute(text("SELECT details FROM audit_logs WHERE entity_id=301 "
               "AND action='printer.observed_config_changed'")).scalars() if json.loads(d).get('field') == 'bed_size']
    old = list(before) if before != (None, None) else None
    assert changes == ([{'_writer': 'system', 'field': 'bed_size', 'old': old, 'new': list(expected)}] if before != expected else [])


@pytest.mark.parametrize('details', ['{', '[]', '{}', '{"fields":null}', '{"fields":[1]}', '{"fields":["name","bed_x_mm","bed_y_mm"]}'])
def test_unreadable_audit_protects_bed_but_valid_legacy_fields_allow_repair(wire_monitor, review_db, details):
    _, sock, _, _ = wire_monitor
    review_db.execute(text('UPDATE printers SET bed_x_mm=320,bed_y_mm=320 WHERE id=301'))
    review_db.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) "
                           "VALUES('printer.updated','printer',301,:details)"), {'details': details})
    review_db.commit()
    info = next(payload for _, payload in load_frames('bambu-h2d-recovery')
                if any(m.get('name') == 'ota' for m in payload.get('info', {}).get('module', [])))
    sock.deliver(info)
    sock.deliver(h2d_packet())
    assert review_db.execute(text('SELECT machine_type,bed_x_mm,bed_y_mm FROM printers WHERE id=301')).one() == (
        'H2D', 350 if 'bed_x_mm' in details else 320, 320)
    assert bool(review_db.execute(text("SELECT 1 FROM audit_logs WHERE entity_id=301 "
        "AND action='printer.observed_config_changed' AND details->>'field'='bed_size'")).first()) == ('bed_x_mm' in details)


def test_printer_edit_audits_only_changed_fields(cert_app, review_db):
    from tests.test_contracts.test_cert_A_harness import ACCESS, SERIAL
    review_db.execute(text('UPDATE printers SET bed_x_mm=320,bed_y_mm=320 WHERE id=301'))
    review_db.commit()
    form = {'name': 'Renamed', 'bed_x_mm': 320, 'bed_y_mm': 320, 'api_key': f'{SERIAL}|{ACCESS}'}
    for bed_x, expected in [(320, ['name']), (350, ['bed_x_mm']), (350, [])]:
        form['bed_x_mm'] = bed_x
        response = cert_app.patch('/printers/301', json=form, headers=cert_app.roles['admin'])
        assert response.status_code == 200, response.text
        audit = review_db.execute(text("SELECT details FROM audit_logs WHERE entity_id=301 "
            "AND action='printer.updated' ORDER BY id DESC LIMIT 1")).scalar_one()
        assert json.loads(audit) == {'fields': expected, 'fields_mean': 'changed', '_writer': 'system'}


def test_printer_update_service_distinguishes_rotated_and_reencrypted_values(fernet_env):
    from types import SimpleNamespace
    from core.crypto import encrypt
    from modules.printers.services import apply_printer_updates

    printer = SimpleNamespace(api_key=encrypt('old'), camera_url=encrypt('camera'))
    updates = {'api_key': encrypt('new'), 'camera_url': encrypt('camera')}
    assert printer.camera_url != updates['camera_url']
    assert apply_printer_updates(printer, updates) == ['api_key']
    assert vars(printer) == updates


def seed_legacy_slot(db, number=9):
    seed_extra(db, 301, number)
    db.execute(text("UPDATE filament_slots SET filament_type='PLA_SUPPORT',color='Support',color_hex='ABCDEF',"
                    "spool_confirmed=TRUE,loaded_at='2020-02-01' WHERE printer_id=301 AND slot_number=:n"),
               {'n': number})
    db.commit()


@pytest.mark.parametrize('printer_audit', ['sync', 'printer.created'])
@both_databases
def test_monitor_removes_legacy_material_and_audits_its_contents(wire_monitor, review_db, printer_audit):
    _, sock, clock, _ = wire_monitor
    review_db.execute(text("UPDATE printers SET created_at='2020-01-01' WHERE id=301"))
    seed_legacy_slot(review_db)
    # The Bambu sync in routes_ams and creation in routes_crud both audit the
    # printer. Neither writes a filament_slot creation/sync audit for the row.
    review_db.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id) VALUES(:action,'printer',301)"),
                      {'action': printer_audit})
    review_db.commit()
    for _ in range(2):
        sock.deliver(h2d_packet())
        clock[0] += 61
    assert slots(review_db, 301) == [*range(1, 9), 17]
    assert review_db.execute(text('SELECT slot_count FROM printers WHERE id=301')).scalar_one() == 8
    assert count_changes(review_db, 301) == [{
        'field': 'slot_count', 'old': 9, 'new': 8,
        'removed_slots': [{'slot_number': 9, 'material': 'PLA_SUPPORT', 'color': 'Support', 'color_hex': 'ABCDEF'}],
    }]


@both_databases
def test_empty_slot_loaded_after_creation_but_before_ht_cutoff_is_repaired(review_db):
    db = review_db
    db.execute(text("INSERT INTO printers(id,name,api_type,created_at) VALUES(301,'Fixture','bambu','2020-01-01')"))
    seed_extra(db, 301, 5)
    db.execute(text("UPDATE filament_slots SET loaded_at='2020-02-01' WHERE printer_id=301 AND slot_number=5"))
    repair_phantom_slots(sqlalchemy_runner(db), 301, {1, 2, 3, 4, 17})
    assert slots(db, 301) == []
    assert db.execute(text("SELECT slot_count FROM printers WHERE id=301")).scalar_one() == 4
    assert count_changes(db, 301) == [empty_repair(4)]


@pytest.mark.parametrize('printer_id,details,blocks', [
    (301, {'ams_id': 2, 'slot_id': 0}, True),   # slot 9
    (301, {'ams_id': 1, 'slot_id': 0}, False),  # slot 5 on this printer
    (302, {'ams_id': 2, 'slot_id': 0}, False),  # slot 9 on another printer
    (301, [], True),
    (301, {'ams_id': 2}, True),
    (301, {'ams_id': 2, 'slot_id': 4}, True),
])
@both_databases
def test_printer_tray_setting_audit_protects_legacy_slot(review_db, printer_id, details, blocks):
    db = review_db
    db.execute(text("INSERT INTO printers(id,name,api_type,created_at) VALUES(301,'Fixture','bambu','2020-01-01')"))
    seed_legacy_slot(db)
    db.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) "
                    "VALUES('printer.tray_set_requested','printer',:printer,:details)"),
               {'printer': printer_id, 'details': json.dumps(details)})
    repair_phantom_slots(sqlalchemy_runner(db), 301, {*range(1, 9), 17})
    assert slots(db, 301) == ([9] if blocks else [])
    assert db.execute(text('SELECT slot_count FROM printers WHERE id=301')).scalar_one() == (9 if blocks else 8)
    assert bool(count_changes(db, 301)) == (not blocks)


_SHARED_BLOCKERS = [
    'assigned', 'spoolman', 'feed-flag', 'feed-note', 'later-load', 'observation',
    'location', 'confirmation', 'reported', 'reported-missing', 'slot-audit', 'spool-audit', 'repair-history',
]


@pytest.mark.parametrize('history,legacy_material', [
    *((history, False) for history in [*_SHARED_BLOCKERS, 'material', 'color', 'color-hex', 'confirmed']),
    *((history, True) for history in [*_SHARED_BLOCKERS, 'no-cutoff', 'at-cutoff', 'no-load']),
])
@both_databases
def test_any_used_row_protects_whole_range(review_db, history, monkeypatch, caplog, legacy_material):
    # Slot 5 is eligible on its own. Finding history on 6 must also preserve 5.
    monkeypatch.setattr('modules.printers.bambu_slots._repair_warning_claims', {})
    db = review_db
    db.execute(text("INSERT INTO printers(id,name,api_type) VALUES(301,'Fixture','bambu')"))
    if legacy_material:
        db.execute(text("UPDATE printers SET created_at='2020-01-01' WHERE id=301"))
    for number in (5, 6):
        if legacy_material:
            seed_legacy_slot(db, number)
        else:
            seed_extra(db, 301, number)
    db.execute(text("INSERT INTO filament_library(id,brand,name) VALUES(980,'Test','Fixture')"))
    db.execute(text("INSERT INTO spools(id,filament_id,qr_code,org_id) VALUES(980,980,'fixture',1)"))
    slot = db.execute(text('SELECT id FROM filament_slots WHERE printer_id=301 AND slot_number=6')).scalar_one()
    edits = {
        'material': "filament_type='PLA'", 'color': "color='Blue'", 'color-hex': "color_hex='0000ff'",
        'assigned': 'assigned_spool_id=980', 'spoolman': 'spoolman_spool_id=1', 'confirmed': 'spool_confirmed=TRUE',
        'feed-flag': 'do_not_feed=TRUE', 'feed-note': "do_not_feed_note='Keep'", 'observation': "tray_observation='{}'",
        'later-load': "loaded_at='2099-01-01 00:00:00'",
    }
    if history in edits:
        db.execute(text('UPDATE filament_slots SET ' + edits[history] + ' WHERE id=:id'), {'id': slot})
    elif history == 'no-cutoff':
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id='python:027-power-target-operations'"))
    elif history in ('at-cutoff', 'no-load'):
        stamp = db.execute(text("SELECT applied_at FROM odin_schema_migrations WHERE migration_id='python:027-power-target-operations'")).scalar_one()
        db.execute(text('UPDATE filament_slots SET loaded_at=:stamp WHERE id=:id'),
                   {'stamp': stamp if history == 'at-cutoff' else None, 'id': slot})
    elif history == 'location':
        db.execute(text('UPDATE spools SET location_printer_id=301, location_slot=6 WHERE id=980'))
    elif history == 'confirmation':
        db.execute(text("INSERT INTO tray_confirmations(state_id,slot_id,decision,spool_id) "
                        "VALUES(:state,:slot,'keep',980)"), {'state': 'a' * 32, 'slot': slot})
    elif history in ('reported', 'reported-missing'):
        if history == 'reported-missing':
            db.execute(text('DELETE FROM filament_slots WHERE id=:id'), {'id': slot})
        db.execute(text("INSERT INTO ams_read_generations(generation_id,printer_id,configuration_key,runtime_incarnation,started_at,state) "
                        "VALUES(:gen,301,:key,:runtime,CURRENT_TIMESTAMP,'acquiring')"),
                   {'gen': '1' * 32, 'key': '2' * 64, 'runtime': '3' * 32})
        seq = db.execute(text("INSERT INTO ams_report_packets(packet_id,generation_id,received_at,receipt_provenance) "
                              "VALUES(:pid,:gen,CURRENT_TIMESTAMP,'db-clock-estimate-v1') RETURNING packet_sequence"),
                         {'pid': '4' * 32, 'gen': '1' * 32}).scalar_one()
        db.execute(text("INSERT INTO ams_report_trays(packet_sequence,slot_number,unit_id,tray_id,material_state) "
                        "VALUES(:seq,6,1,1,'unknown')"), {'seq': seq})
    elif history == 'slot-audit':
        db.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id) VALUES('filament_slot.feed_policy','filament_slot',:id)"),
                   {'id': slot})
    elif history == 'spool-audit':
        db.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) VALUES('scan_assign','spool',980,:d)"),
                   {'d': json.dumps({'printer_id': 301, 'slot': 6})})
    else:
        db.execute(text("INSERT INTO inventory_repairs(event_id,spool_id,action,before_json,after_json) "
                        "VALUES('old-repair',980,'stale-location.clear','[301, 6]','[null, null]')"))
    repair_phantom_slots(sqlalchemy_runner(db), 301, {1, 2, 3, 4, 17, 18})
    db.commit()
    assert slots(db, 301) == ([5] if history == 'reported-missing' else [5, 6])
    assert db.execute(text('SELECT slot_count FROM printers WHERE id=301')).scalar_one() == 6
    assert not count_changes(db, 301)
    assert 'Could not repair extra AMS slots' not in caplog.text


def test_deleted_printer_is_a_repair_noop(review_db):
    repair_phantom_slots(sqlalchemy_runner(review_db), 987654, {1, 2, 3, 4, 17})
    assert not count_changes(review_db, 987654)


def test_failed_repair_warns_once_per_printer_and_retries(review_db, caplog, monkeypatch):
    db = review_db
    monkeypatch.setattr('modules.printers.bambu_slots._repair_warning_claims', {})
    ids = (9001, 9002)
    for pid in ids:
        db.execute(text("INSERT INTO printers(id,name,api_type) VALUES(:pid,:name,'bambu')"),
                   {'pid': pid, 'name': f'Printer {pid}'})
        seed_extra(db, pid, 5)
    db.execute(text("INSERT INTO audit_logs(action,entity_type,details) VALUES('scan_assign','spool','{')"))
    for pid in (*ids, *ids):
        repair_phantom_slots(sqlalchemy_runner(db), pid, {1, 2, 3, 4, 17})
        assert slots(db, pid) == [5]
        assert not count_changes(db, pid)
    assert [r.getMessage() for r in caplog.records if r.name == 'modules.printers.bambu_slots'] == [
        f'Could not repair extra AMS slots on printer {pid}' for pid in ids]
    db.execute(text("DELETE FROM audit_logs WHERE action='scan_assign'"))
    for pid in ids:
        repair_phantom_slots(sqlalchemy_runner(db), pid, {1, 2, 3, 4, 17})
        assert slots(db, pid) == []
        assert count_changes(db, pid) == [empty_repair(4)]


@pytest.mark.parametrize('next_report,delay,repairs', [
    ({}, 11, True), ({}, 65, False), ({'ams': {'ams_exist_bits': '1'}}, 11, False),
])
def test_monitor_uses_only_fresh_matching_held_report(wire_monitor, review_db, next_report, delay, repairs):
    _, sock, clock, _ = wire_monitor
    seed_extra(review_db, 301, 5)
    sock.deliver({'print': {'gcode_state': 'IDLE'}})
    clock[0] += 1
    sock.deliver(single_ams_and_ht())
    assert 5 in slots(review_db, 301)
    clock[0] += delay
    sock.deliver({'print': {'gcode_state': 'IDLE', **next_report}})
    assert 17 in slots(review_db, 301)
    assert (5 not in slots(review_db, 301)) == repairs


def test_attention_update_keeps_next_regular_ams_repair_due(wire_monitor, review_db):
    _, sock, clock, events = wire_monitor
    seed_extra(review_db, 301, 5)
    sock.deliver({'print': {'gcode_state': 'IDLE'}})
    clock[0] += 9
    sock.deliver(single_ams_and_ht())
    telemetry = [payload for kind, payload in events if kind == 'printer_telemetry']
    assert telemetry[-1]['state'] == 'FAILED' and telemetry[-1]['state_needs_attention'] is False
    assert 5 in slots(review_db, 301)
    clock[0] += 1
    sock.deliver({'print': {'bed_temper': 32}})
    assert slots(review_db, 301) == [1, 2, 3, 4, 17]
    assert count_changes(review_db, 301) == [empty_repair(4)]


def test_v2_retained_flag_and_arrival_belong_to_returned_section(monkeypatch):
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.printers.telemetry.events import BambuReportEvent, ConnectionEvent
    fresh = BambuPrintSection.model_validate(h2d_packet()['print'])
    retained = BambuPrintSection.model_validate(single_ams_and_ht()['print'])

    def adapter(config, emitter):
        def start():
            emitter(ConnectionEvent('fixture', 10, 'connected'))
            emitter(BambuReportEvent('fixture', 11, fresh, False))
            emitter(BambuReportEvent('fixture', 12, retained, True))
        return SimpleNamespace(start=start, status=lambda: None, stop=lambda: None)

    monkeypatch.setattr(session, 'BambuTelemetryAdapter', adapter)
    result = session.read_status_once(object())
    assert result.section is retained and result.mqtt_retained is True and result.received_at == 12


@pytest.mark.parametrize('audit_fails', [False, True])
def test_h2d_pro_bed_audit_is_atomic_and_independent_of_machine_type(wire_monitor, review_db, audit_fails):
    _, sock, _, _ = wire_monitor
    review_db.execute(text('UPDATE printers SET bed_x_mm=320,bed_y_mm=320 WHERE id=301'))
    if audit_fails:
        review_db.execute(text("""CREATE TRIGGER fail_bed_audit BEFORE INSERT ON audit_logs
            WHEN NEW.action='printer.observed_config_changed' AND NEW.details->>'field'='bed_size'
            BEGIN SELECT RAISE(ABORT, 'fixture failure'); END"""))
    review_db.commit()
    sock.deliver({'print': {'printer_type': 'O1E', 'gcode_state': 'IDLE'}})
    assert review_db.execute(text('SELECT machine_type,bed_x_mm,bed_y_mm FROM printers WHERE id=301')).one() == (
        'H2D Pro', 320 if audit_fails else 350, 320)


def test_repair_audit_failure_preserves_slots_and_regular_sync(wire_monitor, review_db):
    _, sock, _, _ = wire_monitor
    seed_extra(review_db, 301, 5)
    review_db.execute(text("""CREATE TRIGGER fail_count_audit BEFORE INSERT ON audit_logs
        WHEN NEW.action='printer.observed_config_changed' AND NEW.details->>'field'='slot_count'
        BEGIN SELECT RAISE(ABORT, 'fixture failure'); END"""))
    review_db.commit()
    sock.deliver(single_ams_and_ht())
    assert slots(review_db, 301) == [1, 2, 3, 4, 5, 17]
    assert review_db.execute(text('SELECT slot_count FROM printers WHERE id=301')).scalar_one() == 5
    assert not count_changes(review_db, 301)


@pytest.mark.parametrize('uri', ['/setup/printer', '/printers'])
@pytest.mark.parametrize('invalid', [None, 'four', '4', 0, -4])
def test_invalid_bambu_count_is_a_plain_http_error(cert_app, uri, invalid):
    from core.dependencies import get_current_user
    from modules.system.routes_setup import router
    cert_app.app.include_router(router)
    cert_app.app.dependency_overrides[get_current_user] = lambda: {'id': 3, 'role': 'admin', 'group_id': None}
    response = cert_app.post(uri, json={'name': 'Fixture', 'api_type': 'bambu', 'slot_count': invalid},
                             headers=cert_app.roles['admin'])
    assert response.status_code == 400
    assert '4 slots per AMS' in response.json()['detail']


def test_valid_eight_survives_four_ht_units(cert_app, review_db):
    for number in range(5, 9):
        seed_extra(review_db, 301, number)
    repair_phantom_slots(sqlalchemy_runner(review_db), 301, {1, 2, 3, 4, 17, 18, 19, 20})
    assert slots(review_db, 301) == [5, 6, 7, 8]
    assert review_db.execute(text('SELECT slot_count FROM printers WHERE id=301')).scalar_one() == 8
    assert not count_changes(review_db, 301)


@pytest.mark.parametrize('action,before,after', [
    ('admin.resolve', '{}', '{}'),
    ('stale-location.clear', '{', '[null,null]'),
    ('telemetry.relocate', '{"printer_id":301,"slot":6}', '{'),
])
def test_unreadable_inventory_repair_keeps_count_quietly(cert_app, review_db, caplog, action, before, after):
    seed_extra(review_db, 301, 5)
    review_db.execute(text("INSERT INTO filament_library(id,brand,name) VALUES(980,'Test','Fixture')"))
    review_db.execute(text("INSERT INTO spools(id,filament_id) VALUES(980,980)"))
    review_db.execute(text("INSERT INTO inventory_repairs(event_id,spool_id,action,before_json,after_json) "
                           "VALUES('old',980,:action,:before,:after)"), dict(action=action, before=before, after=after))
    for _ in range(2):
        repair_phantom_slots(sqlalchemy_runner(review_db), 301, {1, 2, 3, 4, 17})
    assert slots(review_db, 301) == [5]
    assert review_db.execute(text('SELECT slot_count FROM printers WHERE id=301')).scalar_one() == 5
    assert not count_changes(review_db, 301)
    assert 'Could not repair' not in caplog.text


@pytest.mark.parametrize('reset', ['reconnect', 'new-connection', 'unknown-age'])
def test_monitor_drops_unusable_repair_evidence(wire_monitor, review_db, reset):
    monitor, sock, clock, _ = wire_monitor
    seed_extra(review_db, 301, 5)
    sock.deliver({'print': {'gcode_state': 'IDLE'}})
    clock[0] += 1
    if reset == 'unknown-age':
        monitor._bambu._parse_status(single_ams_and_ht(), mqtt_retained=False)
    else:
        sock.deliver(single_ams_and_ht())
        assert monitor._phantom_slot_evidence is not None
        if reset == 'reconnect':
            sock.on_connect(sock, None, {}, 0)
        else:
            monitor._begin_connection()
    assert monitor._phantom_slot_evidence is None
    clock[0] += 12
    sock.deliver({'print': {'gcode_state': 'IDLE'}})
    assert 5 in slots(review_db, 301)
    assert not count_changes(review_db, 301)


def test_machine_type_survives_bed_savepoint_failure(wire_monitor, review_db, monkeypatch):
    from core.db_utils import _ConnectionAdapter
    execute = _ConnectionAdapter.execute
    failed = []

    def refuse_savepoint(conn, sql, parameters=None):
        if sql == 'SAVEPOINT observed_bed':
            failed.append(sql)
            raise RuntimeError('Fixture savepoint failure')
        return execute(conn, sql, parameters)

    monkeypatch.setattr(_ConnectionAdapter, 'execute', refuse_savepoint)
    _, sock, _, _ = wire_monitor
    sock.deliver({'print': {'printer_type': 'O1E', 'gcode_state': 'IDLE'}})
    assert failed == ['SAVEPOINT observed_bed']
    assert review_db.execute(text('SELECT machine_type,bed_x_mm,bed_y_mm FROM printers WHERE id=301')).one() == (
        'H2D Pro', None, None)


@pytest.mark.parametrize('spool_audit', [False, True])
@both_databases
def test_created_slot_repair_respects_database_stamps_and_spool_audit(review_db, spool_audit):
    from core.db_compat import as_utc_datetime
    from core.db_utils import _ConnectionAdapter
    from modules.system.routes_setup import setup_create_printer, SetupPrinterRequest

    db = review_db
    engine = db.get_bind()
    sqlite = engine.dialect.name == 'sqlite'

    def cross_second(conn, cursor, statement, params, context, many):
        if statement.startswith('INSERT INTO filament_slots') and not getattr(context, 'delayed', False):
            context.delayed = True
            time.sleep(1.05)

    if sqlite:
        event.listen(engine, 'before_cursor_execute', cross_second)
    try:
        # An unconfigured five-slot printer uses the real creation defaults. Identify it
        # as Bambu afterwards to reproduce the state predating Bambu count validation.
        printer = setup_create_printer(SetupPrinterRequest(name='Fixture', slot_count=5), {'role': 'admin'}, db)
    finally:
        if sqlite:
            event.remove(engine, 'before_cursor_execute', cross_second)
    pid = printer['id']
    stamps = db.execute(text('SELECT p.created_at,s.loaded_at FROM printers p JOIN filament_slots s '
                             'ON p.id=s.printer_id WHERE p.id=:p AND s.slot_number=5'), {'p': pid}).one()
    age = (as_utc_datetime(stamps[1]) - as_utc_datetime(stamps[0])).total_seconds()
    assert (1 if sqlite else 0) <= age <= 5
    db.execute(text("UPDATE printers SET api_type='bambu' WHERE id=:p"), {'p': pid})
    db.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) VALUES('scan_assign','spool',1,:d)"),
               {'d': json.dumps({'printer_id': pid, 'slot': 5 if spool_audit else 4})})
    conn = _ConnectionAdapter(db.connection().connection, not sqlite)
    repair_phantom_slots(qmark_runner(conn), pid, {1, 2, 3, 4, 17})
    assert slots(db, pid) == list(range(1, 6 if spool_audit else 5))
    assert count_changes(db, pid) == ([] if spool_audit else [empty_repair(4)])


@pytest.mark.parametrize('fields', [['name'], ['bed_x_mm']])
@both_databases
def test_h2d_bed_respects_changed_fields_on_both_databases(review_db, fields):
    from core.db_utils import _ConnectionAdapter
    from modules.printers.monitors.mqtt_status import observe_bambu_bed
    db = review_db
    db.execute(text("INSERT INTO printers(id,name,bed_x_mm,bed_y_mm) VALUES(9000,'Fixture',320,320)"))
    db.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) "
                    "VALUES('printer.updated','printer',9000,:d)"),
               {'d': json.dumps({'fields_mean': 'changed', 'fields': fields})})
    conn = _ConnectionAdapter(db.connection().connection, db.get_bind().dialect.name == 'postgresql')
    observe_bambu_bed(conn, 9000, 'H2D', (350, 320))
    changed = fields == ['name']
    assert db.execute(text('SELECT bed_x_mm,bed_y_mm FROM printers WHERE id=9000')).one() == (
        350 if changed else 320, 320)
    assert db.execute(text("SELECT count(*) FROM audit_logs WHERE entity_id=9000 "
                           "AND action='printer.observed_config_changed'")).scalar_one() == int(changed)


@pytest.mark.parametrize('stamp,repaired', [
    (None, True), ('2026-11-19 12:00:05.250000', True),
    ('2026-11-19 12:00:05.250001', False), ('2026-11-19 12:00:00.249999', False),
])
@both_databases
def test_creation_stamp_window(review_db, stamp, repaired):
    # Use a post-cutover printer so only the five-second creation rule applies.
    review_db.execute(text("UPDATE odin_schema_migrations SET applied_at='2026-11-18' "
                           "WHERE migration_id='python:027-power-target-operations'"))
    review_db.execute(text("INSERT INTO printers(id,name,api_type,slot_count,created_at) "
                         "VALUES(9000,'Fixture','bambu',5,'2026-11-19 12:00:00.250000')"))
    review_db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,loaded_at) "
                         "VALUES(9000,5,'empty',:stamp)"), {'stamp': stamp})
    repair_phantom_slots(sqlalchemy_runner(review_db), 9000, {1, 2, 3, 4, 17})
    assert (slots(review_db, 9000) == []) == repaired
    assert review_db.execute(text('SELECT slot_count FROM printers WHERE id=9000')).scalar_one() == (4 if repaired else 5)


def test_api_stores_suggested_prusa_bed(cert_app, review_db):
    response = cert_app.post('/printers', headers=cert_app.roles['admin'], json={
        'name': 'workshop-mk4', 'api_type': 'prusalink', 'model': 'Prusa MK4', 'bed_x_mm': 250, 'bed_y_mm': 210,
    })
    assert response.status_code == 201, response.text
    assert review_db.execute(text('SELECT bed_x_mm,bed_y_mm FROM printers WHERE id=:id'),
                             {'id': response.json()['id']}).one() == (250, 210)


def reported(db, pid):
    value = db.execute(text('SELECT ams_reported_units FROM printers WHERE id=:id'), {'id': pid}).scalar_one()
    return json.loads(value) if value else None


def standard_report():
    return {'ams': {'ams_exist_bits': '1', 'ams': [
        {'id': '0', 'tray': [{'id': str(n), 'tray_type': 'PLA'} for n in range(4)]}]}}


@pytest.mark.parametrize('initial,packet', [
    (standard_report(), standard_report()),
    (standard_report(), {'msg': 1, 'ams': {'ams': [{'id': '0'}]}}),
    ({'bed_temper': 20}, {'msg': 1, 'ams': {'ams': [{'id': '128'}]}}),
], ids=['complete', 'delta', 'unknown'])
def test_repeated_units_do_not_start_writes(wire_monitor, review_db, initial, packet):
    _, sock, clock, _ = wire_monitor
    sock.deliver({'print': initial})
    before = reported(review_db, 301)
    review_db.commit()
    transactions, updates = [], []

    def trace(statement):
        if statement.startswith('BEGIN'):
            transactions.append(statement)
        if statement.startswith('UPDATE printers'):
            updates.append(statement)

    @event.listens_for(review_db.get_bind(), 'checkout')
    def watch(connection, *_):
        connection.set_trace_callback(trace)

    for _ in range(100):
        clock[0] += 0.05
        sock.deliver({'print': packet})
    assert (len(transactions), len(updates)) == (0, 0)
    assert reported(review_db, 301) == before


@both_databases
def test_unchanged_receipt_blocks_older_report(wire_monitor, review_db):
    _, sock, clock, _ = wire_monitor
    sock.deliver({'print': standard_report()})
    first = reported(review_db, 301)
    clock[0] += 2
    sock.deliver({'print': standard_report()})
    clock[0] -= 1
    sock.deliver({'print': {'msg': 1, 'ams': {'ams': [{'id': '128'}]}}})
    assert reported(review_db, 301) == first
    clock[0] += 2
    sock.deliver({'print': {'msg': 1, 'ams': {'ams': [{'id': '128'}]}}})
    assert reported(review_db, 301)['units'] == [0, 128]


def deliver_while_busy(monkeypatch, sock, packet, blocked='BEGIN IMMEDIATE'):
    import sqlite3
    from core.db_utils import _ConnectionAdapter
    execute = _ConnectionAdapter.execute

    def busy(conn, sql, *args):
        if sql.startswith(blocked):
            raise sqlite3.OperationalError('database is locked')
        return execute(conn, sql, *args)

    with monkeypatch.context() as patch:
        patch.setattr(_ConnectionAdapter, 'execute', busy)
        sock.deliver({'print': packet})


def assert_both_reporting(db, at):
    from core.tray_grams import receipt_time
    from modules.printers.bambu_slots import stored_unreported_slots
    assert stored_unreported_slots(db, 301).isdisjoint(range(1, 9))
    assert db.execute(text("SELECT f.assigned_spool_id,s.location_printer_id,s.location_slot "
                           "FROM filament_slots f JOIN spools s ON f.assigned_spool_id=s.id "
                           "WHERE f.printer_id=301 AND f.slot_number=5")).one() == (199, 301, 5)
    assert reported(db, 301) == {'at': receipt_time(at).isoformat(timespec='microseconds'), 'units': [0, 1]}


@pytest.fixture
def two_units(wire_monitor, sync_client, review_db):
    _, sock, clock, _ = wire_monitor
    both = standard_report()
    both['ams']['ams_exist_bits'] = '3'
    both['ams']['ams'].append(dict(standard_report()['ams']['ams'][0], id='1'))
    review_db.execute(text("UPDATE printers SET slot_count=8,api_key=:placeholder WHERE id=301"),
                      {'placeholder': 'synthetic-noncredential'})
    review_db.commit()
    sock.deliver({'print': both})
    review_db.execute(text("UPDATE filament_slots SET assigned_spool_id=199 WHERE printer_id=301 AND slot_number=5"))
    review_db.execute(text("UPDATE spools SET location_printer_id=301,location_slot=5 WHERE id=199"))
    review_db.commit()
    assert_both_reporting(review_db, clock[0])
    return both


def adding_report(two_units):
    extra = dict(standard_report()['ams']['ams'][0], id='2')
    return {'ams': {'ams_exist_bits': '7', 'ams': [*two_units['ams']['ams'], extra]}}


@pytest.fixture
def missed_unit_report(two_units, wire_monitor, monkeypatch):
    monitor, sock, clock, _ = wire_monitor
    clock[0] += 1
    # Use a missed addition for the existing retry ordering checks.
    deliver_while_busy(monkeypatch, sock, adding_report(two_units))
    assert monitor._pending_unit_reports
    return clock[0]


def separate_monitor_process(monkeypatch):
    """Load an independent monitor and receipt cache against the same database."""
    import importlib.util
    import sys
    from modules.printers import bambu_slots
    from modules.printers.monitors import mqtt_printer, mqtt_status

    with monkeypatch.context() as patch:
        slots = importlib.util.module_from_spec(bambu_slots.__spec__)
        bambu_slots.__spec__.loader.exec_module(slots)
        patch.setitem(sys.modules, bambu_slots.__name__, slots)
        status = importlib.util.module_from_spec(mqtt_status.__spec__)
        mqtt_status.__spec__.loader.exec_module(status)

    def deliver(monitor, packet, at):
        message = SimpleNamespace(raw_data={'print': packet}, mqtt_received_at=at, mqtt_retained=False)
        status.handle_status(monitor, message, None, mqtt_printer)

    return deliver


def test_busy_removal_cannot_beat_other_process_heartbeat(wire_monitor, review_db, two_units, monkeypatch):
    from modules.printers.bambu_slots import latest_complete
    from modules.printers.monitors import mqtt_printer
    monitor, sock, clock, _ = wire_monitor
    start = clock[0]
    clock[0] += 6
    deliver_while_busy(monkeypatch, sock, standard_report())
    assert not monitor._pending_unit_reports
    first_receipt = latest_complete(301)
    deliver = separate_monitor_process(monkeypatch)
    other = mqtt_printer.PrinterMonitor(301, monitor.name, monitor.ip, monitor.serial, monitor.access_code)
    other._last_heartbeat = start + 5
    clock[0] = start + 7
    deliver(other, two_units, clock[0])
    assert latest_complete(301) == first_receipt
    assert_both_reporting(review_db, start)
    # A's heartbeat cannot see B's uncommitted receipt.
    clock[0] = start + 10
    sock.deliver({'print': {'bed_temper': 20}})
    assert_both_reporting(review_db, start)
    clock[0] = start + 15
    deliver(other, {'bed_temper': 20}, clock[0])
    assert_both_reporting(review_db, start + 7)


@pytest.mark.parametrize('delay,blocked', [
    (1, 'SELECT api_type,model,machine_type,ams_reported_units'),
    (1, 'BEGIN IMMEDIATE'), (10, 'UPDATE printers SET ams_reported_units'),
])
def test_busy_removal_waits_for_fresh_report(wire_monitor, review_db, two_units, monkeypatch, caplog, delay, blocked):
    from core.tray_grams import receipt_time
    monitor, sock, clock, _ = wire_monitor
    start = clock[0]
    clock[0] += delay
    with caplog.at_level('DEBUG'):
        deliver_while_busy(monkeypatch, sock, standard_report(), blocked)
    assert sum(r.levelname == 'DEBUG' and 'Dropped AMS unit report' in r.getMessage() for r in caplog.records) == 1
    assert not monitor._pending_unit_reports
    clock[0] += 10
    sock.deliver({'print': {'bed_temper': 20}})
    assert_both_reporting(review_db, start)
    clock[0] += 1
    sock.deliver({'print': standard_report()})
    assert reported(review_db, 301) == {'units': [0], 'at': receipt_time(clock[0]).isoformat(timespec='microseconds')}


def test_busy_complete_addition_still_retries(wire_monitor, review_db, missed_unit_report):
    from core.tray_grams import receipt_time
    _, sock, clock, _ = wire_monitor
    clock[0] += 10
    sock.deliver({'print': {'bed_temper': 20}})
    assert reported(review_db, 301) == {'units': [0, 1, 2],
                                       'at': receipt_time(missed_unit_report).isoformat(timespec='microseconds')}


def test_deferred_receipt_cannot_remove_newly_stored_unit(wire_monitor, review_db, two_units):
    from core.tray_grams import receipt_time
    _, sock, clock, _ = wire_monitor
    clock[0] += 2
    sock.deliver({'print': two_units})
    # An overlapping writer commits an addition after the read, before the heartbeat.
    fact = {'at': receipt_time(clock[0] - 1).isoformat(timespec='microseconds'), 'units': [0, 1, 2]}
    review_db.execute(text("UPDATE printers SET ams_reported_units=:fact WHERE id=301"), {'fact': json.dumps(fact)})
    review_db.commit()
    clock[0] += 10
    sock.deliver({'print': {'bed_temper': 20}})
    assert reported(review_db, 301) == fact


def test_locked_read_reclassifies_busy_addition_as_removal(wire_monitor, review_db, two_units, monkeypatch):
    from core.db_utils import _ConnectionAdapter
    from core.tray_grams import receipt_time
    monitor, sock, clock, _ = wire_monitor
    clock[0] += 2
    # The first read sees an addition. Another writer adds a different unit before the lock.
    fact = {'at': receipt_time(clock[0] - 1).isoformat(timespec='microseconds'), 'units': [0, 1, 3]}
    execute = _ConnectionAdapter.execute

    def add_before_lock(conn, sql, *args):
        if sql == 'BEGIN IMMEDIATE':
            review_db.execute(text("UPDATE printers SET ams_reported_units=:fact WHERE id=301"), {'fact': json.dumps(fact)})
            review_db.commit()
        return execute(conn, sql, *args)

    monkeypatch.setattr(_ConnectionAdapter, 'execute', add_before_lock)
    deliver_while_busy(monkeypatch, sock, adding_report(two_units), 'UPDATE printers SET ams_reported_units')
    assert reported(review_db, 301) == fact
    assert not monitor._pending_unit_reports


@pytest.mark.parametrize('case', ['equal', 'overtaken', 'during-write', 'fresh'])
def test_manual_removal_requires_newer_receipt(wire_monitor, review_db, two_units, sync_client, monkeypatch, case):
    from modules.printers import routes_ams
    from modules.printers.monitors import mqtt_printer
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    _, sock, clock, _ = wire_monitor
    client, headers, _ = sync_client
    start = clock[0]
    if case != 'equal':
        clock[0] += 1

    def acquire(*args, **kwargs):
        result = session.StatusReadResult(True, section=BambuPrintSection.model_validate(standard_report()),
                                          mqtt_retained=False, received_at=clock[0])
        if case == 'overtaken':
            clock[0] += 1
            sock.deliver({'print': two_units})
        return result

    monkeypatch.setattr(session, 'read_status_once', acquire)
    monkeypatch.setattr(routes_ams, 'time', mqtt_printer.time)
    if case == 'during-write':
        audit = routes_ams.log_audit

        def confirm_while_syncing(*args, **kwargs):
            clock[0] += 1
            sock.deliver({'print': two_units})
            return audit(*args, **kwargs)

        monkeypatch.setattr(routes_ams, 'log_audit', confirm_while_syncing)
    response = client.post('/printers/301/sync-ams', headers=headers)
    assert response.status_code == 200, response.text
    if case == 'fresh':
        assert reported(review_db, 301)['units'] == [0]
    else:
        assert_both_reporting(review_db, start)


@pytest.mark.parametrize('retry_first', [False, True], ids=['after-heartbeat', 'before-heartbeat'])
def test_other_monitor_confirms_both_units(wire_monitor, review_db, two_units, missed_unit_report, retry_first):
    from modules.printers.monitors import mqtt_printer
    monitor, sock, clock, _ = wire_monitor
    other = mqtt_printer.PrinterMonitor(301, monitor.name, monitor.ip, monitor.serial, monitor.access_code)
    clock[0] += 1
    newer = clock[0]
    other._last_heartbeat = newer
    other._on_status(SimpleNamespace(raw_data={'print': two_units}, mqtt_received_at=newer, mqtt_retained=False))
    assert_both_reporting(review_db, missed_unit_report - 1)
    clock[0] += 10
    if retry_first:
        sock.deliver({'print': {'bed_temper': 20}})
        assert_both_reporting(review_db, missed_unit_report - 1)
    other._on_status(SimpleNamespace(raw_data={'print': {'bed_temper': 20}}))
    if not retry_first:
        sock.deliver({'print': {'bed_temper': 20}})
    assert not monitor._pending_unit_reports
    assert_both_reporting(review_db, newer)


def test_unchanged_receipt_survives_restart(wire_monitor, review_db, two_units, monkeypatch):
    from modules.printers.monitors import mqtt_printer
    monitor, sock, clock, _ = wire_monitor
    clock[0] += 2
    newer = clock[0]
    sock.deliver({'print': two_units})
    clock[0] += 10
    sock.deliver({'print': {'bed_temper': 20}})
    assert_both_reporting(review_db, newer)
    monitor.disconnect()
    # A new process has only the committed row for ordering.
    deliver = separate_monitor_process(monkeypatch)
    restarted = mqtt_printer.PrinterMonitor(301, monitor.name, monitor.ip, monitor.serial, monitor.access_code)
    deliver(restarted, standard_report(), newer - 1)
    assert_both_reporting(review_db, newer)
    deliver(restarted, standard_report(), clock[0])
    assert reported(review_db, 301)['units'] == [0]


def test_manual_confirmation_blocks_retry(wire_monitor, review_db, two_units, missed_unit_report, sync_client, monkeypatch):
    from modules.printers import routes_ams
    from modules.printers.monitors import mqtt_printer
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    monitor, sock, clock, _ = wire_monitor
    client, headers, _ = sync_client
    clock[0] += 1
    newer = clock[0]
    result = session.StatusReadResult(True, section=BambuPrintSection.model_validate(two_units),
                                      mqtt_retained=False, received_at=newer)
    monkeypatch.setattr(session, 'read_status_once', lambda *a, **kw: result)
    monkeypatch.setattr(routes_ams, 'time', mqtt_printer.time)
    response = client.post('/printers/301/sync-ams', headers=headers)
    assert response.status_code == 200, response.text
    assert_both_reporting(review_db, newer)
    clock[0] += 10
    sock.deliver({'print': {'bed_temper': 20}})
    assert not monitor._pending_unit_reports
    assert_both_reporting(review_db, newer)


@pytest.mark.parametrize('case', ['equal', 'expired', 'out-of-order'])
def test_stale_unit_retry_discarded(wire_monitor, review_db, two_units, missed_unit_report, case):
    from core.tray_grams import receipt_time
    monitor, sock, clock, _ = wire_monitor
    expected = missed_unit_report - 1
    if case == 'equal':
        expected = missed_unit_report
        fact = dict(reported(review_db, 301), at=receipt_time(expected).isoformat(timespec='microseconds'))
        review_db.execute(text("UPDATE printers SET ams_reported_units=:fact WHERE id=301"), {'fact': json.dumps(fact)})
        review_db.commit()
    elif case == 'out-of-order':
        # A delta arrived first, but the late complete report still supersedes the failed one.
        clock[0] += 2
        sock.deliver({'print': {'msg': 1, 'ams': {'ams': [{'id': '0'}]}}})
        monitor._on_status(SimpleNamespace(raw_data={'print': two_units},
                                           mqtt_received_at=clock[0] - 1, mqtt_retained=False))
    clock[0] += 21 if case == 'expired' else 10
    sock.deliver({'print': {'bed_temper': 20}})
    assert not monitor._pending_unit_reports
    assert_both_reporting(review_db, expected)


@pytest.mark.parametrize('intervening_sync', [False, True])
def test_busy_unit_update_retried_at_heartbeat(wire_monitor, review_db, monkeypatch, intervening_sync):
    from core.tray_grams import receipt_time
    from modules.printers.bambu_slots import record_reported_units
    _, sock, clock, _ = wire_monitor
    sock.deliver({'print': standard_report()})
    clock[0] += 1
    stamp = receipt_time(clock[0]).isoformat(timespec='microseconds')
    deliver_while_busy(monkeypatch, sock, {'msg': 1, 'ams': {'ams': [{'id': '128'}]}})
    assert reported(review_db, 301)['units'] == [0]
    expected = [0, 128]
    if intervening_sync:
        # The missed delta predates this manual sync. Only the later delta may add a unit.
        clock[0] += 1
        record_reported_units(sqlalchemy_runner(review_db), 301, {1}, True, clock[0], postgres=False)
        review_db.commit()
        clock[0] += 1
        sock.deliver({'print': {'msg': 1, 'ams': {'ams': [{'id': '2'}]}}})
        stamp = receipt_time(clock[0]).isoformat(timespec='microseconds')
        expected = [1, 2]
    clock[0] += 10
    sock.deliver({'print': {'bed_temper': 20}})
    assert reported(review_db, 301) == {'at': stamp, 'units': expected}


@both_databases
def test_report_order_and_positive_unit_evidence(wire_monitor, review_db):
    from datetime import datetime, timezone
    _, sock, clock, _ = wire_monitor
    delta = {'msg': 1, 'ams': {'ams': [{'id': '128'}]}}
    empty = {'ams': {'ams_exist_bits': '0', 'ams': []}}
    for packet in (delta, empty):
        sock.deliver({'print': packet})
        assert reported(review_db, 301) is None
    sock.deliver({'print': standard_report()})
    first = reported(review_db, 301)
    assert first['units'] == [0]
    clock[0] += 0.123456
    sock.deliver({'print': delta})
    stamp = datetime.fromtimestamp(clock[0], timezone.utc).isoformat(timespec='microseconds')
    assert reported(review_db, 301) == {'at': stamp, 'units': [0, 128]}
    clock[0] += 1
    mismatch = standard_report()
    mismatch['ams']['ams'][0]['id'] = '1'
    sock.deliver({'print': mismatch})
    latest = reported(review_db, 301)
    assert latest['units'] == [0, 1, 128] and latest['at'] > stamp
    clock[0] += 1
    sock.deliver({'print': standard_report()}, retain=True)
    for packet in (empty, {'ams': {'ams_exist_bits': '1'}}, {'bed_temper': 20}):
        sock.deliver({'print': packet})
    clock[0] -= 1.5
    sock.deliver({'print': standard_report()})
    assert reported(review_db, 301) == latest
    clock[0] += 2
    sock.deliver({'print': standard_report()})
    assert reported(review_db, 301)['units'] == [0]


@pytest.mark.parametrize('manual', [False, True], ids=['monitor', 'manual'])
def test_absence_preserves_ht_spool(request, manual, review_db, monkeypatch):
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    if manual:
        client, headers, _ = request.getfixturevalue('sync_client')
        pid = 199
    else:
        _, sock, clock, _ = request.getfixturevalue('wire_monitor')
        pid = 301
        review_db.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(199,'Test','Roll','PLA')"))
        review_db.execute(text("INSERT INTO spools(id,filament_id,org_id) VALUES(199,199,1)"))
    review_db.execute(text("UPDATE spools SET location_printer_id=:id,location_slot=17 WHERE id=199"), {'id': pid})
    review_db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,assigned_spool_id) "
                           "VALUES(:id,17,'PLA',199)"), {'id': pid})
    review_db.commit()
    packets = [{'ams': {'ams': [], 'ams_exist_bits': '0'}},
               {'msg': 1, 'ams': {'ams': [{'id': '0', 'tray': [{'id': '0', 'tray_type': 'PLA'}]}]}},
               standard_report(), {'msg': 1, 'ams': {'ams': [{'id': '128'}]}}]
    for packet in packets:
        if manual:
            result = session.StatusReadResult(True, section=BambuPrintSection.model_validate(packet),
                                              mqtt_retained=False, received_at=time.time())
            monkeypatch.setattr(session, 'read_status_once', lambda *a, **kw: result)
            response = client.post(f'/printers/{pid}/sync-ams', headers=headers)
            assert response.status_code == 200, response.text
        else:
            clock[0] += 61
            sock.deliver({'print': packet})
        assert review_db.execute(text("SELECT f.assigned_spool_id,s.location_printer_id,s.location_slot "
                                      "FROM filament_slots f JOIN spools s ON f.assigned_spool_id=s.id "
                                      "WHERE f.printer_id=:id AND f.slot_number=17"), {'id': pid}).one() == (199, pid, 17)
        if packet == standard_report():
            assert reported(review_db, pid)['units'] == [0]
    assert reported(review_db, pid)['units'] == [0, 128]
    if manual:
        latest = reported(review_db, pid)
        result = session.StatusReadResult(True, section=BambuPrintSection.model_validate(standard_report()),
                                          mqtt_retained=False, received_at=time.time() - 30)
        assert client.post(f'/printers/{pid}/sync-ams', headers=headers).status_code == 200
        assert reported(review_db, pid) == latest


def test_ht_labels_survive_monitor_restart(wire_monitor, review_db):
    from core.printer_display_facts import reported_ht_slots
    monitor, sock, clock, _ = wire_monitor
    sock.deliver({'print': {'ams': {'ams': [{'id': '128', 'tray': [{'id': '0', 'tray_type': 'PLA'}]}]}}})
    assert reported_ht_slots(review_db, 301) == {17: 'PLA'}
    del monitor._display_facts
    clock[0] += 61
    sock.deliver({'print': {'ams': {'ams': [{'id': '128', 'tray': [{'id': '0'}]}]}}})
    assert reported_ht_slots(review_db, 301) == {17: 'PLA'}


def test_ht_labels_merge_and_only_explicit_empty_clears():
    from core.printer_display_facts import observe
    monitor = SimpleNamespace()
    def update(*units):
        observe(monitor, {'ams': {'ams': list(units)}})
        return monitor._display_facts['ht_trays']['value']
    def unit(n, **tray):
        return {'id': n, 'tray': [{'id': 0, **tray}]}
    both = {'17': 'PLA', '18': 'PETG'}
    assert update(unit(128, tray_type='PLA'), unit(129, tray_type='PETG')) == both
    assert update(unit(128)) == both
    assert update(unit(129, tray_type=42)) == both
    assert update(unit(128), unit(128)) == both
    assert update(unit(128, tray_type='ABS')) == {'17': 'ABS', '18': 'PETG'}
    assert update(unit(129, tray_type='')) == {'17': 'ABS', '18': None}


@both_databases
def test_unreported_slots_are_kept_but_unavailable(wire_monitor, review_db):
    from core.ams_mapping import mapping_materials, selectable_slots
    from modules.jobs.scheduler_materials import MaterialPlan
    from modules.printers.models import Printer
    from modules.printers.schemas import FilamentSlotResponse
    from modules.printers.slot_feed_policy import flagged_mapping_reason
    _, sock, _, _ = wire_monitor
    db = review_db
    db.execute(text("UPDATE printers SET slot_count=8 WHERE id=301"))
    db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type,color) "
                    "VALUES(301,5,'PETG','Blue'),(301,17,'PLA','Red')"))
    db.commit()
    assert mapping_materials(db, 301, 'bambu') == {5: 'PETG'}
    assert flagged_mapping_reason(db, 301, [4]) is None
    sock.deliver({'print': standard_report()})
    db.expire_all()
    printer = db.get(Printer, 301)
    assert {s.slot_number for s in printer.filament_slots
            if not FilamentSlotResponse.model_validate(s).reported_by_printer} == {5, 17}
    assert not printer.loaded_colors
    assert set(mapping_materials(db, 301, 'bambu')) == {1, 2, 3, 4}
    assert selectable_slots(db, 301, 'bambu', [{'slot': n} for n in (1, 5, 17)]) == [{'slot': 1}]
    plan = MaterialPlan.load(db, [301])
    assert plan.loaded[301] == ('PLA',)
    for n in (5, 17):
        assert flagged_mapping_reason(db, 301, [0, -1, n-1]) == f'AMS slot {n} is not reported by the printer'
    printer.ams_reported_units = json.dumps({'units': [2]})
    db.flush()
    plan = MaterialPlan.load(db, [301])
    plan.needed[1] = ('PETG',)
    assert plan.loaded[301] is None and not plan.excludes(1, 301)
    assert flagged_mapping_reason(db, 301, [0])
    printer.slot_count = 1
    db.flush()
    assert flagged_mapping_reason(db, 301, [0]) is None
    assert mapping_materials(db, 301, 'bambu') == {1: 'PLA'}
    printer.model = 'H3C'
    db.flush()
    assert flagged_mapping_reason(db, 301, [4]) is None
    assert 'blue' in printer.loaded_colors
    printer.model = None
    printer.installed_nozzles = [{'id': i} for i in (16, 17, 18)]
    db.flush()
    assert flagged_mapping_reason(db, 301, [4]) is None
    assert 'blue' in printer.loaded_colors


@pytest.mark.parametrize('stored,sent', [(None, ''), ('', None)])
def test_blank_model_edit_preserves_legacy_count(cert_app, review_db, stored, sent):
    seed_extra(review_db, 301, 5)
    review_db.execute(text("UPDATE printers SET model=:value,machine_type=:value WHERE id=301"), {'value': stored})
    review_db.commit()
    response = cert_app.patch('/printers/301', headers=cert_app.roles['admin'],
                              json=dict(nickname='Renamed', model=sent, machine_type=sent))
    assert response.status_code == 200
    assert response.json()['slot_count'] == 5
    assert response.json()['nickname'] == 'Renamed'


def test_edit_validates_changed_model_and_preserves_legacy_count(cert_app, review_db):
    from modules.printers.schemas import PrinterCreate
    from modules.system.routes_setup import SetupPrinterRequest
    headers = cert_app.roles['admin']
    fields = dict(name='Rack', api_type='bambu', model='H3C')
    for request in (PrinterCreate, SetupPrinterRequest):
        assert request(**fields).slot_count == 9
        for count in (1, 4, 5, 8, 12, 16):
            with pytest.raises(HTTPException, match='nine rack positions'):
                request(**fields, slot_count=count)
    def edit(**changes):
        return cert_app.patch('/printers/301', headers=headers, json=changes)
    for count in (5, 9):
        assert edit(slot_count=count).status_code == 400
    seed_extra(review_db, 301, 5)
    assert edit(nickname='Renamed').json()['slot_count'] == 5
    assert edit(slot_count=5).status_code == 200
    review_db.execute(text("UPDATE printers SET ams_reported_units=:fact WHERE id=301"), {'fact': '{"units":[0]}'})
    review_db.commit()
    response = cert_app.get('/printers/301', headers=headers)
    assert {s['slot_number'] for s in response.json()['filament_slots'] if not s['reported_by_printer']} == {5}
    assert edit(model='H2D').status_code == 400
    assert edit(machine_type='N10').status_code == 422
    assert edit(model='H3C', slot_count=9).status_code == 200
    assert edit(slot_count=8).status_code == 422
    assert edit(model='H2D Pro').status_code == 400
    assert edit(model='H2D Pro', slot_count=8).status_code == 200
    review_db.execute(text("UPDATE printers SET slot_count=20 WHERE id=301"))
    review_db.commit()
    assert edit(nickname='Still here').json()['slot_count'] == 20


def seed_reduction(db):
    db.execute(text("INSERT INTO printers(id,name,org_id,slot_count,api_type) VALUES(910,'Test printer',1,8,'bambu')"))
    db.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(910,:n,'empty')"),
               [{'n': n} for n in range(1, 9)])
    db.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(910,'Test','Roll','PLA')"))
    db.execute(text("INSERT INTO spools(id,filament_id,org_id) VALUES(910,910,1),(911,910,1)"))
    db.commit()


def reduce_count(db):
    from modules.printers.routes_crud import update_printer
    from modules.printers.schemas import PrinterUpdate
    with pytest.raises(HTTPException) as exc:
        update_printer(910, PrinterUpdate(slot_count=4), current_user={'id': 3, 'role': 'admin', 'group_id': 1}, db=db)
    assert exc.value.status_code == 409
    return exc.value.detail


@both_databases
def test_count_reduction_lists_all_blockers(review_db):
    db = review_db
    seed_reduction(db)
    db.execute(text("UPDATE filament_slots SET assigned_spool_id=910 WHERE printer_id=910 AND slot_number=5"))
    db.execute(text("UPDATE filament_slots SET spoolman_spool_id=311 WHERE printer_id=910 AND slot_number=6"))
    db.execute(text("UPDATE spools SET location_printer_id=910,location_slot=7 WHERE id=911"))
    db.execute(text("UPDATE filament_slots SET do_not_feed=TRUE WHERE printer_id=910 AND slot_number=8"))
    db.commit()
    detail = reduce_count(db)
    assert 'Slots 5, 6 and 7 still hold spools' in detail and 'Slot 8 is marked do not feed' in detail
    assert slots(db, 910) == list(range(1, 9))
    db.execute(text("UPDATE printers SET api_type='moonraker' WHERE id=910"))
    db.commit()
    assert reduce_count(db) == 'Slot 8 is marked do not feed; an admin must clear it before the slot count is reduced'


@pytest.mark.postgresql
def test_reduction_waits_for_concurrent_assignment(pg_review_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from sqlalchemy.orm import Session
    from modules.inventory.services import assign_slot
    from modules.printers.models import FilamentSlot
    db = pg_review_db
    seed_reduction(db)
    engine = db.get_bind()
    locked = Event()
    def reduce():
        with Session(engine) as other:
            def before(conn, cursor, sql, *args):
                if 'FROM printers' in sql and 'FOR UPDATE' in sql:
                    locked.set()
            event.listen(other.connection(), 'before_cursor_execute', before)
            return reduce_count(other)
    slot = db.query(FilamentSlot).filter_by(printer_id=910, slot_number=7).one()
    assign_slot(db, slot, 910)
    db.flush()
    with ThreadPoolExecutor(1) as executor:
        result = executor.submit(reduce)
        try:
            assert locked.wait(10) and not result.done()
        finally:
            db.commit()
        assert 'Slot 7 still holds a spool' in result.result(timeout=10)
    assert slot.assigned_spool_id == 910


@pytest.mark.parametrize('after_upload', [False, True])
def test_unreported_standard_slot_stops_dispatch(review_db, tmp_path, monkeypatch, after_upload):
    from modules.printers import dispatch
    from tests.test_contracts.test_multi_source_ams_dispatch import owned_read, setup_multi, transport
    engine, path, report = setup_multi(review_db, tmp_path, monkeypatch, mapping=[4], ids=(0,), materials=('PLA',), change_commands=False)
    def missing():
        review_db.execute(text("UPDATE printers SET ams_reported_units=:fact WHERE id=59"),
                          {'fact': json.dumps({'at': '2026-01-01T00:00:00.000000+00:00', 'units': [0]})})
        review_db.commit()
    if not after_upload:
        missing()
    events = []
    sent = transport(monkeypatch, path, 'legacy', events, after_upload=missing)
    owned_read(monkeypatch, engine, report, events, slots=(5,))
    ok, message = dispatch.dispatch_job(59, 53)
    assert not ok and 'AMS slot 5 is not reported by the printer' in message
    assert not sent and events == (['upload'] if after_upload else [])
