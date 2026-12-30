"""Synthetic P3C reports and device doubles only. No P3C hardware capture."""
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.test_contracts.dispatch_test_support import configure_dispatch
from tests.test_contracts.test_api_token_delegation_behavior import review_db, token_client
from tests.test_contracts.test_printer_offline_behavior import offline_store, v2_offline_monitor


MESSAGE = 'ODIN can monitor the P3C but cannot send prints to it yet.'


@pytest.mark.parametrize('value', ['N11', 'N11-V2', 'Bambu Lab P3C', 'P3C', '331', '331SYNTHETIC'])
def test_synthetic_identity(value):
    from core.printer_identity import canonical_machine
    from modules.printers.printer_models import normalize_model_name
    from modules.printers.schemas import PrinterCreate
    from modules.system.routes_setup import SetupPrinterRequest
    assert normalize_model_name('bambu', value) == 'P3C'
    assert canonical_machine(value) == 'p3c'
    for schema in (PrinterCreate, SetupPrinterRequest):
        created = schema(name='Synthetic', api_type='bambu', model=value)
        assert created.model == 'P3C' and created.slot_count == 7


def started_as_p3c(monitor, value=True):
    """As load_printers starts a monitor from the stored record, before its first heartbeat."""
    monitor._configured_p3c, monitor._stored_models = value, None


def synthetic_report():
    return {
        'printer_type': 'N11-V2', 'nozzle_temper': 80,
        'device': {
            'extruder': {'info': [{'id': 0, 'temp': (100 << 16) | 85, 'snow': 0x2103}]},
            'nozzle': {'info': [
                {'id': 0 if i == 3 else 16 + i, 'addr_id': i, 'diameter': 0.4,
                 'temp': (220 << 16) | 215 if i == 3 else 28} for i in range(7)]},
        },
        'ams': {'tray_exist_bits': format(0x7f << 37, 'x'), 'ams': [
            {'id': '33', 'humidity': '2', 'humidity_raw': '36', 'tray': [
                {'id': str(i), 'tray_type': 'PETG', 'tray_color': f'1122{i:02X}FF'}
                for i in reversed(range(7))]}]},
    }


def test_synthetic_monitor_and_views(v2_offline_monitor, offline_store, token_client):
    from modules.printers import routes_crud, routes_status
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.printers.telemetry.events import BambuReportEvent
    from modules.printers.services import bambu_tray_counts

    monitor, emit, runtime = v2_offline_monitor
    packet = synthetic_report()
    assert bambu_tray_counts(packet, 'N11') == {'ams_slots': 7, 'ams_ht_slots': 0}
    assert bambu_tray_counts(packet, 'H3C')['ams_slots'] == 0
    emit[0](BambuReportEvent('monitor-199', 2000, BambuPrintSection.model_validate(packet), False))
    client, issue = token_client
    client.app.include_router(routes_crud.router)
    client.app.include_router(routes_status.router)
    headers = issue(['read:printers'])
    detail = client.get('/printers/199', headers=headers).json()
    assert detail['model'] == 'P3C' and detail['slot_count'] == 7
    assert detail['support_level'] == 'experimental' and detail['support_source'] == MESSAGE
    assert not detail['unidentified_rack'] and not detail['unavailable_controls']
    assert [(s['slot_number'], s['filament_type'], s['color_hex']) for s in
            sorted(detail['filament_slots'], key=lambda s: s['slot_number'])] == [
        (i + 1, 'PETG', f'1122{i:02X}') for i in range(7)]
    assert [(n['position'], n['nozzle_id'], n['mounted']) for n in detail['installed_nozzles']] == [
        (i + 1, 16 + i, i == 3) for i in range(7)]
    assert (detail['nozzle_temp'], detail['nozzle_target_temp']) == (215, 220)
    assert offline_store.execute(text('SELECT humidity,humidity_percent FROM ams_telemetry WHERE printer_id=199')).all() == [(2, 36)]
    assert monitor._display_facts['feeding_slot']['value'] is None
    assert detail['feeding_state'] == 'unsupported'
    assert detail['feeding_slot'] is None and detail['feeding_observed_at'] is None
    assert detail['ams_humidity'] == {'level': 2, 'percent': 36}
    monitor._last_heartbeat = monitor._last_ams_slot_sync = 0
    monitor._on_status(SimpleNamespace(raw_data={'print': {
        'ams': {'tray_exist_bits': format(0x77 << 37, 'x')},
        'vir_slot': [{'id': '252', 'tray_type': 'TPU', 'tray_color': 'CC1122FF'}],
        'device': {'extruder': {'info': [{'id': 0, 'temp': (230 << 16) | 225}]}}}}))
    detail = client.get('/printers/199', headers=headers).json()
    assert (detail['nozzle_temp'], detail['nozzle_target_temp']) == (225, 230)
    fourth = next(s for s in detail['filament_slots'] if s['slot_number'] == 4)
    assert fourth['externally_fed'] and fourth['filament_type'] == 'TPU'


def test_synthetic_product_name_after_first_report(v2_offline_monitor, offline_store):
    import json
    from modules.printers.telemetry.bambu.raw import BambuInfoSection, BambuPrintSection
    from modules.printers.telemetry.events import BambuInfoEvent, BambuReportEvent

    monitor, emit, runtime = v2_offline_monitor
    offline_store.execute(text('UPDATE printers SET model=NULL,machine_type=NULL WHERE id=199'))
    offline_store.commit()
    packet = synthetic_report()
    del packet['printer_type']
    emit[0](BambuReportEvent('monitor-199', 2000, BambuPrintSection.model_validate(packet), False))
    info = BambuInfoSection(command='get_version', module=[
        dict(name='ota', sw_ver='synthetic', product_name='Bambu Lab P3C')])
    emit[0](BambuInfoEvent('monitor-199', 2001, info, False))
    runtime.time.time = lambda: 2061
    emit[0](BambuReportEvent('monitor-199', 2061, BambuPrintSection(gcode_state='IDLE'), False))
    count, tools, temp = offline_store.execute(text(
        'SELECT slot_count,installed_nozzles,nozzle_temp FROM printers WHERE id=199')).one()
    assert count == 7 and len(json.loads(tools)) == 7
    assert temp == 215
    assert offline_store.execute(text(
        "SELECT count(*) FROM filament_slots WHERE printer_id=199 AND filament_type='PETG'")).scalar_one() == 7
    assert monitor._ams_zones[0][1]['humidity_percent'] == 36
    assert monitor._display_facts['ams_humidity']['value'] == {'level': 2, 'percent': 36}


def test_synthetic_partial_tools_and_unverified_weights():
    from modules.printers.printer_models import RACK_LAYOUTS
    from modules.printers.nozzle_capability import installed_nozzles
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.printers.telemetry.bambu.status_view import ams_slots_from_section
    packet = synthetic_report()
    packet['device']['nozzle']['info'] = [{'id': 16}, {'id': 0, 'addr_id': 6}]
    tools = installed_nozzles(packet, include_rack=True, layout=RACK_LAYOUTS['P3C'])
    assert {row['position'] for row in tools} == set(range(1, 8))
    assert [row['position'] for row in tools if row['mounted']] == [7]
    for tray in packet['ams']['ams'][0]['tray']:
        tray.update(remain_g=500, tray_weight=1000, remain=50, tag_uid='SYNTHETIC')
    slots = ams_slots_from_section(BambuPrintSection.model_validate(packet), layout=RACK_LAYOUTS['P3C'])
    assert len(slots) == 7
    assert all(s.remain_g is None and s.tray_weight is None and s.remaining_percent is None for s in slots)


@pytest.fixture
def synthetic_target(review_db, tmp_path, monkeypatch):
    from modules.printers import dispatch, smart_plug
    from modules.printers.adapters.bambu import BambuPrinter
    from modules.printers.telemetry.bambu import ftp_upload
    from paho.mqtt.client import Client
    configure_dispatch(review_db, tmp_path, monkeypatch, 'bambu', slot_count=7)
    review_db.execute(text("UPDATE printers SET model='N11-V2' WHERE id=59"))
    review_db.commit()

    def forbidden(*args, **kwargs):
        pytest.fail('Reached device preparation, upload or MQTT publish')
    for obj, name in [(smart_plug, 'prepare_bounded_dispatch_power'), (BambuPrinter, 'connect'),
                      (BambuPrinter, 'upload_file'), (ftp_upload, 'upload_file'), (Client, 'publish')]:
        monkeypatch.setattr(obj, name, forbidden)
    return dispatch


def test_synthetic_queue_and_scheduler(synthetic_target, review_db, monkeypatch):
    from core import scheduler_settings
    from modules.jobs.scheduler import Scheduler
    dispatch = synthetic_target
    assert dispatch.dispatch_job(59, 53) == (False, MESSAGE)
    monkeypatch.setattr(scheduler_settings, 'auto_dispatch_enabled', lambda db_or_conn=None, *, settings=None: True)
    monkeypatch.setattr(dispatch, '_scheduled_candidates', lambda *a: pytest.fail('Selected a job'))
    dispatch.attempt_dispatch(59)
    review_db.execute(text('UPDATE printers SET is_active=FALSE WHERE id<>59'))
    review_db.execute(text("UPDATE jobs SET status='pending',quantity=1,printer_id=NULL WHERE id=53"))
    review_db.commit()
    assert 'No active printers found' in Scheduler().run(review_db).errors
    assert review_db.execute(text('SELECT printer_id FROM jobs WHERE id=53')).scalar_one() is None


def test_synthetic_serial_overrides_stale_model(synthetic_target, review_db):
    from core.crypto import encrypt
    from modules.printers.dispatch_support import automatic_dispatch_unsupported_reason
    review_db.execute(text("UPDATE printers SET model='P1S',api_key=:value WHERE id=59"),
                      {'value': encrypt('331SYNTHETIC|synthetic')})
    review_db.commit()
    row = review_db.execute(text('SELECT * FROM printers WHERE id=59')).mappings().one()
    assert automatic_dispatch_unsupported_reason(row) == MESSAGE
    assert synthetic_target.dispatch_job(59, 53) == (False, MESSAGE)


@pytest.mark.parametrize('wait', [True, False])
def test_synthetic_token_dispatch_and_start_next(synthetic_target, token_client, wait):
    from modules.jobs.routes import jobs_lifecycle
    from modules.printers import routes_start_next
    client, issue = token_client
    client.app.include_router(jobs_lifecycle.router)
    client.app.include_router(routes_start_next.router)
    headers = issue(['admin', 'write:jobs'])
    result = client.post('/jobs/53/dispatch', headers=headers, params={'wait': wait})
    assert result.status_code == 400 and result.json()['detail'] == MESSAGE
    result = client.post('/printers/59/start-next', headers=headers, params={'wait': wait}, json={
        'suggested_job_id': 53, 'suggestion_fingerprint': 'a' * 64,
        'request_id': str(uuid4()), 'bed_clear_confirmed': True})
    assert result.json()['message'] == MESSAGE and not result.json()['success']


@pytest.mark.parametrize('legacy', [True, False])
def test_synthetic_transport_guards(synthetic_target, legacy):
    from modules.printers.adapters.bambu import BambuPrinter
    from modules.printers.telemetry.bambu.adapter import BambuAdapterConfig
    from modules.printers.telemetry.bambu.commands import BambuCommandAdapter
    dispatch = synthetic_target
    send = dispatch._dispatch_bambu_legacy if legacy else dispatch._dispatch_bambu_v2
    assert send(53, 'synthetic', 'synthetic.3mf', dispatch._get_printer_info(59)) == (False, MESSAGE)
    for serial in ('331SYNTHETIC', 'SYNTHETICPRINTER'):
        for checked in (True, False):
            if legacy:
                sender = BambuPrinter('127.0.0.1', serial, '', printer_id=59, allow_print_start=checked)
            else:
                sender = BambuCommandAdapter(BambuAdapterConfig('59', serial, '127.0.0.1', '', allow_print_start=checked))
            sender._client, sender._connected = Mock(), True
            assert not sender.start_print('synthetic.3mf')
            sender._client.publish.assert_not_called()


@pytest.mark.parametrize('source', ['code', 'product', 'serial', 'late'])
def test_synthetic_setup_and_printer_connection(monkeypatch, source):
    from modules.printers.route_utils import TestConnectionRequest
    from modules.printers.telemetry import feature_flag
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuInfoSection, BambuPrintSection
    from modules.printers.telemetry.events import BambuInfoEvent, BambuReportEvent, ConnectionEvent
    from modules.printers.telemetry.state import PrinterState, PrinterStatus
    from modules.system import routes_setup
    from tests.support.printer_probe import probe_unsaved_printer

    packet = synthetic_report()
    if source != 'code':
        del packet['printer_type']

    class SyntheticAdapter:
        def __init__(self, config, emitter):
            self.emit = emitter

        def start(self):
            self.emit(ConnectionEvent('synthetic', 2000, 'connected'))
            if source == 'product':
                info = BambuInfoSection(command='get_version', module=[
                    dict(name='ota', sw_ver='synthetic', product_name='Bambu Lab P3C')])
                self.emit(BambuInfoEvent('synthetic', 2000, info, False))
            self.emit(BambuReportEvent('synthetic', 2000, BambuPrintSection.model_validate(packet), False))

        def request_version(self):
            assert source == 'late'
            info = BambuInfoSection(command='get_version', module=[
                dict(name='ota', sw_ver='synthetic', product_name='Bambu Lab P3C')])
            self.emit(BambuInfoEvent('synthetic', 2001, info, False))
            return True

        def stop(self):
            pass

        def status(self):
            return PrinterStatus(state=PrinterState.IDLE, last_event_ts=2000)

    monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: True)
    monkeypatch.setattr(session, 'BambuTelemetryAdapter', SyntheticAdapter)
    serial = '331SYNTHETIC' if source == 'serial' else 'SYNTHETIC'
    request = TestConnectionRequest(api_type='bambu', api_host='192.0.2.1', serial=serial, access_code='synthetic')
    for result in (routes_setup._test_bambu_v2(request), probe_unsaved_printer(request, {})):
        assert result['model'] == 'P3C' and result['ams_slots'] == 7
        assert result['nozzle_temp'] == 215


def test_synthetic_controls_follow_bambu(offline_store, token_client, monkeypatch):
    from fastapi import Depends
    from modules.printers import routes_controls, routes_experimental
    offline_store.execute(text("UPDATE printers SET machine_type='N11' WHERE id=199"))
    offline_store.commit()
    client, issue = token_client
    client.app.include_router(routes_controls.router, dependencies=[Depends(routes_experimental.experimental_controls_guard)])
    calls = []
    monkeypatch.setattr(routes_controls, '_send_printer_command', lambda p, action: calls.append(action) or True)
    headers = issue(['admin', 'write:printers'])
    for action in ('pause', 'resume', 'stop'):
        assert client.post(f'/printers/199/{action}', headers=headers).status_code == 200
    assert calls == ['pause_print', 'resume_print', 'stop_print']


def test_synthetic_slot_boundaries():
    from modules.printers.printer_models import RACK_LAYOUTS
    from modules.printers.telemetry.bambu.ams_identity import ams_slot_number, unit_and_tray, tray_exists

    for model, unit, base, count in [('P3C', 33, 37, 7), ('H3C', 32, 28, 9)]:
        layout = RACK_LAYOUTS[model]
        assert ams_slot_number(unit, count, layout=layout) is None
        assert ams_slot_number(unit, 0) is None
        for i in range(count):
            assert ams_slot_number(unit, i, layout=layout) == i + 1
            assert unit_and_tray(i + 1, layout=layout) == (unit, i)
            assert tray_exists(format(1 << (base + i), 'x'), i + 1, layout=layout)
            assert not tray_exists(format(1 << (base + i - 1), 'x'), i + 1, layout=layout)
    for number in range(1, 25):
        pair = divmod(number - 1, 4) if number <= 16 else (128 + number - 17, 0)
        assert unit_and_tray(number) == pair and ams_slot_number(*pair) == number


@pytest.fixture
def wrong_model(synthetic_target, review_db):
    from core.crypto import encrypt
    review_db.execute(text("UPDATE printers SET model='P1S',machine_type='C12',api_key=:key WHERE id=59"),
                      {'key': encrypt('331SYNTHETIC|synthetic')})
    review_db.commit()
    return review_db.execute(text('SELECT * FROM printers WHERE id=59')).mappings().one()


def test_synthetic_stored_credential(wrong_model, review_db):
    from modules.printers.dispatch_support import dispatch_unsupported_reason
    from modules.printers.support_levels import experimental_refusal_for_printer
    assert dispatch_unsupported_reason(wrong_model) == MESSAGE
    assert experimental_refusal_for_printer(review_db, 59) == MESSAGE


def test_synthetic_control_and_schema(wrong_model, review_db):
    from modules.printers.models import Printer
    from modules.printers.schemas import PrinterResponse, FilamentSlotResponse
    from modules.printers.support_levels import control_proof
    row = review_db.get(Printer, 59)
    assert control_proof(row, 'pause') == 'unproven'
    slot = row.filament_slots[0]
    slot.tray_observation = {'ams_unit': 33, 'observed': {'preset': 'SYNTHETIC-PETG'},
                             'rack_filament_sources': {'vir_slot': {'type': 'TPU'}}}
    reading = FilamentSlotResponse.model_validate(slot)
    assert reading.preset_id == 'SYNTHETIC-PETG' and reading.rack_filament['type'] == 'TPU'
    wire = PrinterResponse.model_validate(row).model_dump()
    assert wire['model'] == 'P3C' and wire['support_source'] == MESSAGE
    assert wire['camera_source'] is None
    assert '331SYNTHETIC' not in str(wire) and 'api_key' not in wire


@pytest.mark.parametrize('legacy', [True, False])
@pytest.mark.parametrize('evidence', ['credential', 'report', 'changed'])
def test_synthetic_stale_transport(synthetic_target, wrong_model, review_db, legacy, evidence):
    dispatch = synthetic_target
    send = dispatch._dispatch_bambu_legacy if legacy else dispatch._dispatch_bambu_v2
    creds = dispatch._get_printer_info(59)
    if evidence != 'credential':
        creds['serial'] = 'SYNTHETIC'
        review_db.execute(text("UPDATE printers SET api_key=NULL WHERE id=59"))
        if evidence == 'report':
            creds['reported_model'] = 'N11'
        else:
            review_db.execute(text("UPDATE printers SET machine_type='N11' WHERE id=59"))
        review_db.commit()
    assert send(53, 'synthetic', 'synthetic.3mf', creds) == (False, MESSAGE)


def test_synthetic_stale_standalone_start(wrong_model):
    from modules.printers.printer_models import stored_rack_refusal
    for checked in (True, False):
        assert stored_rack_refusal(59, payload={'print': {'command': 'project_file'}},
                                   allow_print_start=checked) == MESSAGE


@pytest.mark.parametrize('source', ['credential', 'report'])
def test_synthetic_live_temperatures(wrong_model, source):
    from modules.printers.routes_status import _live_temperatures
    packet = synthetic_report()
    row = dict(wrong_model, nozzle_target_temp=225)
    if source == 'credential':
        del packet['printer_type']
    else:
        row.pop('api_key')
    assert _live_temperatures(row, packet) == (215, 220)
    packet['device']['nozzle']['info'][3]['temp'] = 215.5
    assert _live_temperatures(row, packet) == (215.5, 225)


@pytest.mark.parametrize('source', ['credential', 'report'])
@pytest.mark.parametrize('legacy', [True, False])
def test_synthetic_sync_ams(offline_store, token_client, monkeypatch, legacy, source):
    from core.crypto import encrypt
    from cryptography.fernet import Fernet
    monkeypatch.setenv('ENCRYPTION_KEY', Fernet.generate_key().decode())
    from modules.printers import routes_ams, routes_bambu
    from modules.printers.telemetry import feature_flag
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    packet = synthetic_report()
    serial = 'SYNTHETIC'
    if source == 'credential':
        del packet['printer_type']
        serial = '331SYNTHETIC'
    offline_store.execute(text("UPDATE printers SET api_host='192.0.2.1',api_key=:key,model='H3C',slot_count=9 WHERE id=199"),
                          {'key': encrypt(serial + '|synthetic')})
    offline_store.commit()
    monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: True)
    result = session.StatusReadResult(True, section=BambuPrintSection.model_validate(packet), mqtt_retained=False)
    monkeypatch.setattr(session, 'read_status_once', lambda *a, **kw: result)
    client, issue = token_client
    client.app.include_router(routes_bambu.router if legacy else routes_ams.router)
    path = '/printers/199/bambu/sync-ams' if legacy else '/printers/199/sync-ams'
    response = client.post(path, headers=issue(['admin', 'write:printers']))
    assert response.status_code == 200
    data = response.json()
    assert data['slots_updated' if legacy else 'slots_synced'] == 7
    if legacy:
        assert sorted((s['ams_id'], s['tray_id']) for s in data['slots']) == [(33, i) for i in range(7)]


def test_synthetic_new_identity_between_heartbeats(v2_offline_monitor, offline_store):
    from modules.printers.support_levels import experimental_refusal_for_printer
    monitor, _, runtime = v2_offline_monitor
    offline_store.execute(text("UPDATE printers SET model='P1S',machine_type='C12' WHERE id=199"))
    offline_store.commit()
    monitor._last_heartbeat = runtime.time.time()
    monitor._on_status(SimpleNamespace(raw_data={'print': {'printer_type': 'N11'}}, mqtt_retained=False))
    assert experimental_refusal_for_printer(offline_store, 199) == MESSAGE


def test_synthetic_no_unverified_feeder(v2_offline_monitor):
    from modules.printers.monitors.live_state import stage_mqtt
    from modules.printers.printer_models import RACK_LAYOUTS
    from core.printer_display_facts import observe
    monitor, _, _ = v2_offline_monitor
    monitor._rack_layout = RACK_LAYOUTS['P3C']
    for packet in ({'gcode_state': 'PAUSE'}, dict(synthetic_report(), gcode_state='RUNNING')):
        monitor._feeding_slot = 2
        monitor._display_facts = {'feeding_slot': {'value': 2}}
        stage_mqtt(monitor, SimpleNamespace(), packet)
        observe(monitor, packet)
        assert monitor._feeding_slot is None
        assert monitor._display_facts['feeding_slot']['value'] is None


def test_synthetic_partial_target():
    from modules.printers.adapters.bambu import BambuPrinter
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.printers.telemetry.bambu.status_view import BambuV2StatusView
    printer = BambuPrinter('192.0.2.1', '331SYNTHETIC', '')
    printer._parse_status({'print': synthetic_report()})
    partial = {'device': {'nozzle': {'info': [{'id': 0, 'temp': 215.5}]}}}
    printer._parse_status({'print': partial})
    assert (printer._status.nozzle_temp, printer._status.nozzle_target) == (215.5, 220)
    view = BambuV2StatusView(SimpleNamespace(nozzle_target=220),
                             section=BambuPrintSection.model_validate(partial), serial='331SYNTHETIC')
    assert (view.nozzle_temp, view.nozzle_target) == (215.5, 220)


@pytest.mark.parametrize('method', ['_publish', '_publish_nowait'])
def test_synthetic_p3c_is_not_known_h3c(monkeypatch, method):
    from modules.printers import printer_models
    from modules.printers.adapters.bambu import BambuPrinter
    printer = BambuPrinter('192.0.2.1', 'SYNTHETIC', '')
    printer._status.printer_type = 'N11'
    printer._client, printer._connected = Mock(), True
    guard = Mock(return_value=MESSAGE)
    monkeypatch.setattr(printer_models, 'stored_rack_refusal', guard)
    assert not getattr(printer, method)({'print': {'command': 'pause'}})
    assert guard.call_args.kwargs['known_h3c'] is False


@pytest.mark.parametrize('code,expected_wait', [('C12', 0), ('N10', 0), ('late', 0), (None, 3), ('Unknown', 3)])
def test_synthetic_probe_version_uses_remaining_time(monkeypatch, code, expected_wait):
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.printers.telemetry.events import BambuReportEvent, ConnectionEvent
    clock = [0]

    class Event:
        ready = False

        def set(self):
            self.ready = True

        def is_set(self):
            return self.ready

        def wait(self, timeout):
            if not self.ready:
                clock[0] += timeout
            return self.ready

    class Adapter:
        def __init__(self, config, emitter):
            self.emit = emitter

        def start(self):
            clock[0] += 5
            self.emit(ConnectionEvent('synthetic', 0, 'connected'))
            self.emit(BambuReportEvent('synthetic', 5, BambuPrintSection(printer_type=code, bed_temper=55), False))

        def request_version(self):
            assert code not in ('C12', 'N10')
            if code == 'late':
                for model in ('C12', 'N10'):
                    self.emit(BambuReportEvent('synthetic', 6, BambuPrintSection(printer_type=model, bed_temper=56), False))
            return True

        def status(self):
            return SimpleNamespace()

        def stop(self):
            pass

    monkeypatch.setattr(session, 'threading', SimpleNamespace(Event=Event, TIMEOUT_MAX=100))
    monkeypatch.setattr(session, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(session, 'BambuTelemetryAdapter', Adapter)
    result = session.read_status_once(session.BambuAdapterConfig('synthetic', 'SYNTHETIC', '192.0.2.1', '',
                                                                 probe_model=True), timeout=8)
    assert clock[0] == 5 + expected_wait
    assert result.success and result.section.bed_temper == (56 if code == 'late' else 55)
    if code == 'N10':
        assert result.view.printer_type == 'H3C'
    if code in ('C12', 'late'):
        assert result.view.printer_type == 'P1S'


def test_synthetic_first_partial_packet_cannot_save_a_runout_slot(v2_offline_monitor, offline_store):
    monitor, _, _ = v2_offline_monitor
    offline_store.execute(text("UPDATE printers SET model='N11' WHERE id=199"))
    offline_store.commit()
    started_as_p3c(monitor)
    monitor._feeding_slot = 2
    monitor._on_status(SimpleNamespace(raw_data={'print': {
        'gcode_state': 'PAUSE', 'stg_cur': 6, 'ams': {'tray_now': '3'}}}))
    assert monitor._feeding_slot is None
    assert monitor._display_facts['feeding_slot']['value'] is None


@pytest.mark.parametrize('reported', [False, True])
def test_only_p3c_withholds_feeding_status(v2_offline_monitor, offline_store, reported):
    from core.printer_display_facts import read_facts
    from modules.printers.models import Printer
    from modules.printers.schemas import PrinterResponse
    from modules.printers.telemetry.events import ConnectionEvent

    # A monitor can record a slot before the printer is identified as a P3C.
    if reported:
        monitor, emit, _ = v2_offline_monitor
        emit[0](ConnectionEvent('monitor-199', 2000, 'connected'))
        monitor._on_status(SimpleNamespace(raw_data={'print': {'gcode_state': 'RUNNING', 'ams': {'tray_now': '4'}}}))
    row = offline_store.get(Printer, 199)
    if reported:
        facts = read_facts(offline_store, [row])[199]
        row.feeding_slot = facts['feeding_slot']
        row.feeding_state = facts['feeding_state']
        row.feeding_observed_at = facts['feeding_observed_at']
        assert row.feeding_slot == 5 and row.feeding_observed_at is not None

    for model in ('P1S', 'H3C', 'P3C'):
        row.model = model
        mapping = {name: getattr(row, name) for name in PrinterResponse.model_fields if hasattr(row, name)}
        for source in (row, mapping):
            wire = PrinterResponse.model_validate(source).model_dump()
            if model == 'P3C':
                assert wire['feeding_state'] == 'unsupported'
                assert wire['feeding_slot'] is None and wire['feeding_observed_at'] is None
            else:
                assert wire['feeding_state'] == ('ams_slot' if reported else 'unknown')


def test_synthetic_stored_p3c_skips_prefix_and_hides_old_feeder(offline_store, monkeypatch):
    from modules.printers import bambu_hms_bundle
    from modules.printers.models import Printer
    from modules.printers.schemas import PrinterResponse
    row = offline_store.get(Printer, 199)
    row.model, row.api_key, row.feeding_slot = 'P3C', 'synthetic', 5
    monkeypatch.setattr(bambu_hms_bundle, 'credential_prefix', lambda _: pytest.fail('Resolved rack decrypted again'))
    wire = PrinterResponse.model_validate(row).model_dump()
    assert wire['feeding_slot'] is None and wire['support_source'] == MESSAGE


def test_synthetic_serial_overrides_conflicting_version(v2_offline_monitor, offline_store):
    monitor, _, _ = v2_offline_monitor
    monitor.serial = '331SYNTHETIC'
    monitor._feeding_slot = 4
    monitor._on_product_name('Bambu Lab H3C', monitor._connection_generation)
    assert monitor._rack_layout.model == 'P3C' and not monitor._identified_h3c
    assert monitor._feeding_slot is None
    assert offline_store.execute(text("SELECT machine_type FROM printers WHERE id=199")).scalar_one() == 'P3C'


@pytest.mark.parametrize('source', ['product', 'report'])
@pytest.mark.parametrize('serial,expected', [('SYNTHETIC', 'A1 Mini'), ('331SYNTHETIC', 'P3C')])
def test_reused_p3c_identity(v2_offline_monitor, offline_store, source, serial, expected):
    from modules.printers.dispatch_support import dispatch_unsupported_reason
    monitor, _, _ = v2_offline_monitor
    monitor.serial = serial
    offline_store.execute(text("UPDATE printers SET model='P3C',machine_type='N11' WHERE id=199"))
    offline_store.commit()
    monitor._on_status(SimpleNamespace(raw_data={'print': {'bed_temper': 55}}, mqtt_retained=False))
    def stored():
        return offline_store.execute(text('SELECT model,machine_type,api_type FROM printers WHERE id=199')).mappings().one()
    assert dispatch_unsupported_reason(stored()) == MESSAGE
    if source == 'product':
        monitor._on_product_name('Bambu Lab A1 mini', monitor._connection_generation)
    monitor._last_heartbeat = 0
    packet = {'printer_type': 'N1'} if source == 'report' else {'bed_temper': 56}
    monitor._on_status(SimpleNamespace(raw_data={'print': packet}, mqtt_retained=False))
    row = stored()
    assert (row['model'], row['machine_type']) == (expected, expected)
    assert dispatch_unsupported_reason(row) == (MESSAGE if expected == 'P3C' else None)
    assert (monitor._rack_layout is not None) == (expected == 'P3C')


@pytest.mark.parametrize('code,retained', [('Unknown', False), ('N1', True), (None, False)])
def test_inconclusive_identity_keeps_p3c(v2_offline_monitor, offline_store, code, retained):
    monitor, _, _ = v2_offline_monitor
    offline_store.execute(text("UPDATE printers SET model=NULL,machine_type='N11' WHERE id=199"))
    offline_store.commit()
    monitor._on_status(SimpleNamespace(raw_data={'print': {'printer_type': code}}, mqtt_retained=retained))
    monitor._last_heartbeat = 0
    monitor._on_status(SimpleNamespace(raw_data={'print': {'bed_temper': 55}}, mqtt_retained=False))
    assert offline_store.execute(text('SELECT machine_type FROM printers WHERE id=199')).scalar_one() in ('N11', 'P3C')


def test_only_live_product_can_replace_p3c_on_reconnect(v2_offline_monitor, offline_store):
    from modules.printers.telemetry.bambu.raw import BambuInfoSection
    from modules.printers.telemetry.events import BambuInfoEvent, ConnectionEvent
    monitor, emit, _ = v2_offline_monitor
    monitor._on_product_name('Bambu Lab P3C', monitor._connection_generation)
    emit[0](ConnectionEvent('monitor-199', 2001, 'connected'))
    info = BambuInfoSection(command='get_version', module=[
        dict(name='ota', sw_ver='synthetic', product_name='Bambu Lab A1 mini')])
    for retained, expected in [(True, 'P3C'), (False, 'A1 Mini')]:
        emit[0](BambuInfoEvent('monitor-199', 2002, info, retained))
        assert offline_store.execute(text('SELECT machine_type FROM printers WHERE id=199')).scalar_one() == expected


def test_patch_confirmed_bambu_model(offline_store, token_client):
    from modules.printers import routes_crud
    offline_store.execute(text("UPDATE printers SET model='P3C',machine_type='N11',slot_count=7 WHERE id=199"))
    offline_store.commit()
    client, issue = token_client
    client.app.include_router(routes_crud.router)
    response = client.patch('/printers/199', headers=issue(['admin', 'write:printers']), json={
        'api_type': 'bambu', 'model': 'A1 Mini', 'machine_type': 'A1 Mini', 'slot_count': 4})
    assert response.status_code == 200
    assert offline_store.execute(text('SELECT model,machine_type,slot_count FROM printers WHERE id=199')).one() == (
        'A1 Mini', 'A1 Mini', 4)


@pytest.mark.parametrize('retained,delta', [(True, None), (None, None), (True, 'bed'), (True, 'ams'), (False, None)])
def test_legacy_rack_sync_requires_fresh_report(monkeypatch, offline_store, token_client, retained, delta):
    from core.crypto import encrypt
    from cryptography.fernet import Fernet
    from modules.printers import routes_ams
    from modules.printers.adapters import bambu
    from modules.printers.telemetry import feature_flag
    monkeypatch.setenv('ENCRYPTION_KEY', Fernet.generate_key().decode())
    offline_store.execute(text("UPDATE printers SET api_host='192.0.2.1',api_key=:key,model='P1S',machine_type='C12' WHERE id=199"),
                          {'key': encrypt('SYNTHETIC|synthetic')})
    offline_store.commit()
    device = bambu.BambuPrinter('192.0.2.1', 'SYNTHETIC', '')
    packet = synthetic_report()
    if delta == 'ams':
        device._parse_status({'print': {'printer_type': packet.pop('printer_type')}}, mqtt_retained=retained)
        device._parse_status({'print': packet}, mqtt_retained=False)
    else:
        device._parse_status({'print': packet}, mqtt_retained=retained)
    if delta == 'bed':
        device._parse_status({'print': {'bed_temper': 55}}, mqtt_retained=False)
    monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: False)
    monkeypatch.setattr(routes_ams.time, 'sleep', lambda _: None)
    monkeypatch.setattr(bambu, 'BambuPrinter', lambda **kw: SimpleNamespace(
        connect=lambda: True, get_status=device.get_status, disconnect=lambda: None))
    client, issue = token_client
    client.app.include_router(routes_ams.router)
    response = client.post('/printers/199/sync-ams', headers=issue(['admin', 'write:printers']))
    if retained is False:
        assert response.status_code == 200 and response.json()['slots_synced'] == 7
    else:
        assert response.status_code == 409
        assert response.json()['detail'] == 'The printer model changed. Refresh its details and try syncing again.'
        assert offline_store.execute(text('SELECT count(*) FROM filament_slots WHERE printer_id=199')).scalar_one() == 0
    assert offline_store.execute(text('SELECT machine_type FROM printers WHERE id=199')).scalar_one() == (
        'P3C' if retained is False else 'C12')


@pytest.mark.parametrize('packet', [{'bed_temper': 50}, {'nozzle_target_temper': 110}])
def test_unrelated_delta_preserves_mounted_target(packet):
    from modules.printers.adapters.bambu import BambuPrinter
    printer = BambuPrinter('192.0.2.1', 'SYNTHETIC', '')
    printer._parse_status({'print': synthetic_report()}, mqtt_retained=False)
    printer._parse_status({'print': packet})
    assert printer.get_status().nozzle_target == 220


def test_h3c_report_wins_over_product():
    from modules.printers.telemetry.bambu.raw import BambuPrintSection
    from modules.printers.telemetry.bambu.status_view import BambuV2StatusView
    view = BambuV2StatusView(SimpleNamespace(), section=BambuPrintSection(printer_type='N10'), product='Bambu Lab A1')
    assert view.printer_type == 'H3C'


@pytest.mark.parametrize('source', ['report', 'product'])
@pytest.mark.parametrize('stored,expected', [((None, None), ('X9Z', 'X9Z')), (('P3C', 'N11'), ('P3C', 'N11'))])
def test_synthetic_unlisted_model_is_recorded_but_never_replaces_a_p3c(v2_offline_monitor, offline_store, source, stored, expected):
    monitor, _, _ = v2_offline_monitor
    offline_store.execute(text('UPDATE printers SET model=:m,machine_type=:t WHERE id=199'), dict(m=stored[0], t=stored[1]))
    offline_store.commit()
    packet = {'gcode_state': 'IDLE'}
    if source == 'product':
        monitor._on_product_name('X9Z', monitor._connection_generation)
    else:
        packet['printer_type'] = 'X9Z'
    monitor._last_heartbeat = 0
    monitor._on_status(SimpleNamespace(raw_data={'print': packet}))
    row = offline_store.execute(text('SELECT model,machine_type FROM printers WHERE id=199')).one()
    assert tuple(row) == expected


@pytest.mark.parametrize('retained,age', [(True, 0), (None, 0), (False, 600)])
@pytest.mark.parametrize('stored,reported', [('P1S', 'N11'), ('P3C', 'C12')])
def test_unverified_code_cannot_change_rack(v2_offline_monitor, offline_store, retained, age, stored, reported):
    monitor, _, _ = v2_offline_monitor
    offline_store.execute(text('UPDATE printers SET model=:name,machine_type=:name WHERE id=199'), {'name': stored})
    offline_store.commit()
    started_as_p3c(monitor, stored == 'P3C')
    for packet in ({'printer_type': reported}, {'bed_temper': 55}):
        monitor._last_heartbeat = 0
        monitor._on_status(SimpleNamespace(raw_data={'print': packet}, mqtt_retained=retained if 'printer_type' in packet else False,
                                           report_age_seconds=age if 'printer_type' in packet else 0))
        assert offline_store.execute(text('SELECT model,machine_type FROM printers WHERE id=199')).one() == (stored, stored)
        assert bool(monitor._rack_layout) == (stored == 'P3C')


@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('stored,product', [('P1S', 'Bambu Lab P3C'), ('P3C', 'Bambu Lab A1')])
def test_unknown_product_retention_cannot_change_rack(v2_offline_monitor, offline_store, monkeypatch, legacy, stored, product):
    from modules.printers.adapters.bambu import BambuPrinter
    from modules.printers.telemetry import feature_flag
    from modules.printers.telemetry.bambu.raw import BambuInfoSection
    from modules.printers.telemetry.events import BambuInfoEvent

    monitor, emit, _ = v2_offline_monitor
    offline_store.execute(text('UPDATE printers SET model=:name,machine_type=:name WHERE id=199'), {'name': stored})
    offline_store.commit()
    info = dict(command='get_version', module=[dict(name='ota', sw_ver='1', product_name=product)])
    if legacy:
        monkeypatch.setattr(feature_flag, 'is_v2_enabled', lambda: False)
        monkeypatch.setattr(BambuPrinter, 'connect', lambda self: True)
        assert monitor.connect()
        monitor._bambu._parse_status({'info': info}, mqtt_retained=None)
        monitor._bambu._parse_status({'print': {'bed_temper': 55}}, mqtt_retained=False)
    else:
        emit[0](BambuInfoEvent('monitor-199', 2000, BambuInfoSection.model_validate(info), None))
        monitor._on_status(SimpleNamespace(raw_data={'print': {'bed_temper': 55}}, mqtt_retained=False))
    assert offline_store.execute(text('SELECT model,machine_type FROM printers WHERE id=199')).one() == (stored, stored)


@pytest.mark.parametrize('source', ['product', 'report'])
@pytest.mark.parametrize('model', ['Bench 2', 'Unknown', None])
def test_replacing_p3c_machine_type_keeps_non_p3c_model(v2_offline_monitor, offline_store, source, model):
    monitor, _, _ = v2_offline_monitor
    offline_store.execute(text("UPDATE printers SET model=:model,machine_type='N11' WHERE id=199"), {'model': model})
    offline_store.commit()
    started_as_p3c(monitor)
    if source == 'product':
        monitor._on_product_name('Bambu Lab A1 mini', monitor._connection_generation)
    else:
        monitor._on_status(SimpleNamespace(raw_data={'print': {'printer_type': 'N1'}}, mqtt_retained=False))
    assert offline_store.execute(text('SELECT model,machine_type FROM printers WHERE id=199')).one() == (model, 'A1 Mini')


@pytest.mark.parametrize('replacement', [
    {'print': {'printer_type': 'C12'}},
    {'info': {'module': [{'name': 'ota', 'product_name': 'Bambu Lab P1S'}]}},
])
def test_mounted_target_survives_reconnect_until_new_evidence(monkeypatch, replacement):
    from modules.printers.adapters.bambu import BambuPrinter
    printer = BambuPrinter('192.0.2.1', 'SYNTHETIC', '')
    printer._client = Mock()
    monkeypatch.setattr(printer, 'request_full_status', lambda: True)
    printer._parse_status({'info': {'module': [{'name': 'ota', 'product_name': 'Bambu Lab P3C'}]}}, mqtt_retained=False)
    packet = synthetic_report()
    del packet['printer_type']
    printer._parse_status({'print': packet}, mqtt_retained=False)
    printer._on_connect(printer._client, None, {}, 0)
    printer._parse_status({'print': {'bed_temper': 55}}, mqtt_retained=False)
    assert printer.get_status().nozzle_target == 220
    printer._parse_status({'print': {'device': {'nozzle': {'info': [{'id': 0, 'temp': (230 << 16) | 225}]}}}},
                          mqtt_retained=False)
    assert printer.get_status().nozzle_target == 230
    printer._parse_status(replacement, mqtt_retained=False)
    assert printer.get_status().nozzle_target == 0


@pytest.mark.parametrize('first', ['retained', 'nameless', 'timeout', 'no-probe', 'product', 'unlisted'])
def test_probe_waits_for_a_live_model(monkeypatch, first):
    from modules.printers.telemetry.bambu import session
    from modules.printers.telemetry.bambu.raw import BambuInfoSection, BambuPrintSection
    from modules.printers.telemetry.events import BambuReportEvent, BambuInfoEvent, ConnectionEvent

    late = []

    class Event:
        ready = False

        def set(self):
            self.ready = True

        def is_set(self):
            return self.ready

        def wait(self, timeout):
            if not self.ready and late:
                late.pop()()
            return self.ready

    class Adapter:
        def __init__(self, config, emitter):
            self.emit = emitter

        def start(self):
            self.emit(ConnectionEvent('synthetic', 0, 'connected'))
            retained = first not in ('nameless', 'unlisted')
            section = BambuPrintSection(printer_type='N1' if retained else None)
            self.emit(BambuReportEvent('synthetic', 1, section, retained))

        def request_version(self):
            assert first != 'no-probe'
            if first == 'product':
                info = BambuInfoSection(command='get_version', module=[
                    dict(name='ota', sw_ver='1', product_name='Bambu Lab H3C')])
                self.emit(BambuInfoEvent('synthetic', 2, info, False))
                return True
            self.emit(BambuInfoEvent('synthetic', 2, BambuInfoSection(command='get_version', module=[]), False))
            if first != 'timeout':
                section = BambuPrintSection(printer_type={'nameless': 'N10', 'unlisted': 'X9Z'}.get(first, 'N11'))
                late.append(lambda: self.emit(BambuReportEvent('synthetic', 3, section, False)))
            return True

        def status(self):
            return SimpleNamespace()

        def stop(self):
            pass

    monkeypatch.setattr(session, 'threading', SimpleNamespace(Event=Event, TIMEOUT_MAX=100))
    monkeypatch.setattr(session, 'BambuTelemetryAdapter', Adapter)
    result = session.read_status_once(session.BambuAdapterConfig('synthetic', 'SYNTHETIC', '192.0.2.1', '',
                                                                 probe_model=first != 'no-probe'))
    if first == 'product':
        assert result.view.printer_type == 'Bambu Lab H3C'
    elif first in ('timeout', 'no-probe'):
        assert result.section.printer_type == 'N1' and result.mqtt_retained is True
        if first == 'no-probe':
            assert result.view.printer_type == ''
    else:
        assert result.view.printer_type == {'nameless': 'H3C', 'unlisted': 'X9Z'}.get(first, 'P3C')
        assert result.received_at == 3 and result.mqtt_retained is False


def test_product_keeps_an_operator_edit_since_the_last_heartbeat(v2_offline_monitor, offline_store):
    monitor, _, _ = v2_offline_monitor
    offline_store.execute(text("UPDATE printers SET model='P3C',machine_type='N11' WHERE id=199"))
    offline_store.commit()
    monitor._on_status(SimpleNamespace(raw_data={'print': {'bed_temper': 55}}, mqtt_retained=False))
    offline_store.execute(text("UPDATE printers SET model='Bench 2' WHERE id=199"))
    offline_store.commit()
    monitor._on_product_name('Bambu Lab A1 mini', monitor._connection_generation)
    assert offline_store.execute(text('SELECT model,machine_type FROM printers WHERE id=199')).one() == ('Bench 2', 'A1 Mini')


def test_partial_tool_temperature_keeps_the_last_target(v2_offline_monitor):
    monitor, _, _ = v2_offline_monitor
    for packet in ({'printer_type': 'N11', 'device': {'nozzle': {'info': [{'id': 0, 'temp': 220 << 16 | 215}]}}},
                   {'device': {'nozzle': {'info': [{'id': 0, 'temp': 215.5}]}}}):
        monitor._on_status(SimpleNamespace(raw_data={'print': packet}, mqtt_retained=False, report_age_seconds=0))
    assert (monitor._state['nozzle_temper'], monitor._state['nozzle_target_temper']) == (215.5, 220)


@pytest.mark.parametrize('model,machine_type,expected', [
    ('P3C', None, True), ('Bench 2', 'N11', True), ('P1S', 'C12', False), ('H3C', 'H3C', False), (None, None, False)])
def test_monitor_learns_a_stored_p3c_when_it_starts(offline_store, monkeypatch, model, machine_type, expected):
    from modules.printers.monitors import mqtt_monitor
    offline_store.execute(text("UPDATE printers SET api_host='192.0.2.1',api_key='synthetic',model=:m,machine_type=:t WHERE id=199"),
                          {'m': model, 't': machine_type})
    offline_store.commit()
    monkeypatch.setenv('ENCRYPTION_KEY', 'synthetic')
    monkeypatch.setattr(mqtt_monitor.crypto, 'decrypt', lambda _: 'SYNTHETIC|synthetic')
    rows = mqtt_monitor.MQTTMonitorDaemon.load_printers(SimpleNamespace(), bind=offline_store.get_bind())
    row, = [r for r in rows if r['id'] == 199]
    assert row.get('rack', {}).get('configured_p3c', False) is expected


def test_p3c_learned_from_a_report_survives_a_reconnect(v2_offline_monitor, offline_store):
    monitor, _, _ = v2_offline_monitor
    offline_store.execute(text('UPDATE printers SET model=NULL,machine_type=NULL WHERE id=199'))
    offline_store.commit()
    monitor._on_status(SimpleNamespace(raw_data={'print': {'printer_type': 'N11'}}, mqtt_retained=False))
    assert offline_store.execute(text('SELECT machine_type FROM printers WHERE id=199')).scalar_one() in ('N11', 'P3C')
    assert monitor._reset_live_connection(monitor._connection_generation)
    # A replayed product name arrives before the next heartbeat reads the record again.
    monitor._on_product_name('Bambu Lab P1S', monitor._connection_generation, retained=True)
    assert offline_store.execute(text('SELECT machine_type FROM printers WHERE id=199')).scalar_one() in ('N11', 'P3C')
    monitor._feeding_slot = 2
    monitor._on_status(SimpleNamespace(raw_data={'print': {
        'gcode_state': 'PAUSE', 'stg_cur': 6, 'ams': {'tray_now': '3'}}}))
    assert monitor._feeding_slot is None
