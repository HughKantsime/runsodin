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
    assert monitor._display_facts['feeding_slot']['value'] == 4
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
    emit[0](BambuInfoEvent('monitor-199', 2001, info))
    runtime.time.time = lambda: 2061
    emit[0](BambuReportEvent('monitor-199', 2061, BambuPrintSection(gcode_state='IDLE'), False))
    count, tools, temp = offline_store.execute(text(
        'SELECT slot_count,installed_nozzles,nozzle_temp FROM printers WHERE id=199')).one()
    assert count == 7 and len(json.loads(tools)) == 7
    assert temp == 215
    assert offline_store.execute(text(
        "SELECT count(*) FROM filament_slots WHERE printer_id=199 AND filament_type='PETG'")).scalar_one() == 7
    assert monitor._ams_zones[0][1]['humidity_percent'] == 36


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
    monkeypatch.setattr(scheduler_settings, 'auto_dispatch_enabled', lambda: True)
    monkeypatch.setattr(dispatch, '_get_next_scheduled_job', lambda *a: pytest.fail('Selected a job'))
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


@pytest.mark.parametrize('source', ['code', 'product', 'serial'])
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
                self.emit(BambuInfoEvent('synthetic', 2000, info))
            self.emit(BambuReportEvent('synthetic', 2000, BambuPrintSection.model_validate(packet), False))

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
