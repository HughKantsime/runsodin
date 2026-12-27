"""Foundry display facts from real monitor ingestion and scoped HTTP responses."""
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import pytest
from pydantic import ValidationError
from sqlalchemy import event, text
from sqlalchemy.orm import Session
from tests.test_contracts.test_printer_offline_behavior import offline_store, review_db, v2_offline_monitor
from tests.test_contracts.test_api_token_delegation_behavior import token_client


CASES = json.loads((Path(__file__).parents[1] / 'fixtures/display_state_cases.json').read_text())


@pytest.mark.parametrize('case', CASES)
def test_firmware_display_state(case):
    from modules.printers.dispatch_readiness import display_state, state_needs_attention
    word = case['gcode_state']
    attention = case.get('state_needs_attention', state_needs_attention(word))
    assert display_state(word, attention, case.get('api_type')) == case['expected']


@pytest.fixture
def board(v2_offline_monitor, offline_store, token_client):
    from modules.printers.telemetry.events import ConnectionEvent
    from modules.printers.routes_crud import router as printers
    from modules.jobs.routes.jobs_crud import router as jobs
    client, issue = token_client
    client.app.include_router(printers)
    client.app.include_router(jobs)
    offline_store.execute(text("UPDATE printers SET slot_count=COALESCE(slot_count,4),tags=COALESCE(tags,'[]'),timelapse_enabled=COALESCE(timelapse_enabled,0),shared=COALESCE(shared,0)"))
    offline_store.execute(text("UPDATE printers SET model='H2D',machine_type='H2D' WHERE id=199"))
    offline_store.execute(text("INSERT INTO jobs(id,item_name,printer_id,charged_to_org_id,status,ams_mapping) VALUES(701,'Next print',199,1,'pending','[0,4]')"))
    offline_store.commit()
    v2_offline_monitor[1][0](ConnectionEvent('monitor-199', 2000, 'connected'))
    return v2_offline_monitor[0], client, issue


def report(monitor, **extra):
    monitor._last_heartbeat = 0
    monitor._on_status(SimpleNamespace(raw_data={'print': {'gcode_state': 'IDLE', **extra}}))


def get_printer(client, headers):
    response = client.get('/printers/199', headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('state,error,attention,dispatch_idle', [
    ('FAILED', 0, False, True), ('FAILED', 0x0300400C, False, True),
    ('FAILED', 42, True, False), ('FAILED', None, True, False),
    ('FAILED', '0', True, False), ('FAILED', False, True, False),
    ('ERROR', 0, True, False), ('RUNOUT', 0, True, False),
    ('IDLE', 0, False, True), ('FINISH', 0, False, True),
    ('RUNNING', 0, False, False), ('PAUSE', 0, False, False),
])
def test_attention_matches_dispatch_evidence_on_list_detail_and_push(board, monkeypatch, state, error, attention, dispatch_idle):
    from modules.printers.dispatch_readiness import raw_status_is_idle
    from modules.printers.monitors import mqtt_printer
    monitor, client, issue = board
    frames = []
    monkeypatch.setattr(mqtt_printer, 'ws_push', lambda kind, data: frames.append((kind, data)))
    packet = {'gcode_state': state}
    if error is not None:
        packet['print_error'] = error
    report(monitor, **packet)
    assert raw_status_is_idle('bambu', packet) is dispatch_idle
    headers = issue(['read:printers'])
    detail = get_printer(client, headers)
    listed = next(p for p in client.get('/printers', headers=headers).json() if p['id'] == 199)
    live = next(data for kind, data in frames if kind == 'printer_telemetry')
    assert detail['gcode_state'] == listed['gcode_state'] == live['state'] == state
    for row in (detail, listed, live):
        expected = 'needs_attention' if attention else {'RUNNING': 'printing', 'PAUSE': 'paused'}.get(state, 'ready')
        assert row['display_state'] == expected
        assert row['state_needs_attention'] is attention
        assert 'print_error' not in row


@pytest.mark.parametrize('error,expected', [(0, 'ready'), (42, 'needs_attention')])
def test_unenriched_schema_and_edit_return_same_state_as_get(board, offline_store, error, expected):
    from modules.printers.models import Printer
    from modules.printers.schemas import PrinterResponse
    monitor, client, issue = board
    report(monitor, gcode_state='FAILED', print_error=error)
    row = offline_store.get(Printer, 199)
    assert PrinterResponse.model_validate(row).display_state == expected
    headers = issue(['read:printers', 'write:printers'])
    assert get_printer(client, headers)['display_state'] == expected
    edited = client.patch('/printers/199', headers=headers, json={'nickname': 'Test printer'})
    assert edited.status_code == 200
    assert edited.json()['display_state'] == expected


@pytest.mark.parametrize('detach', [False, True])
def test_plain_query_loads_failed_attention_before_serialization(board, offline_store, detach):
    from modules.printers.models import Printer
    from modules.printers.schemas import PrinterResponse
    monitor, _, _ = board
    report(monitor, gcode_state='FAILED', print_error=0)
    engine = offline_store.get_bind()
    statements = []

    def count_statement(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', count_statement)
    try:
        with Session(engine) as db:
            row = db.query(Printer).filter_by(id=199).one()
            assert len(statements) == 1
            # Slots are a separate relationship also required by the full response.
            list(row.filament_slots)
            before_serialization = len(statements)
            if detach:
                db.close()
            assert PrinterResponse.model_validate(row).model_dump()['display_state'] == 'ready'
            assert len(statements) == before_serialization
    finally:
        event.remove(engine, 'before_cursor_execute', count_statement)


@pytest.mark.parametrize('error', [0, 42])
def test_mapping_with_raw_error_matches_get(board, error):
    from modules.printers.schemas import PrinterResponse
    monitor, client, issue = board
    report(monitor, gcode_state='FAILED', print_error=error)
    detail = get_printer(client, issue(['read:printers']))
    mapping = {k: v for k, v in detail.items() if k not in ('display_state', 'state_needs_attention')}
    serialized = PrinterResponse.model_validate({**mapping, 'print_error': error}).model_dump()
    assert serialized['display_state'] == detail['display_state']
    assert serialized['state_needs_attention'] == detail['state_needs_attention']
    assert 'print_error' not in serialized


def test_schema_serializes_display_state_with_legacy_nulls():
    from modules.printers.schemas import PrinterResponse
    row = PrinterResponse.model_validate({
        'id': 1, 'name': 'Fixture', 'created_at': None, 'updated_at': '2026-11-26T12:00:00Z',
        'gcode_state': 'STANDBY', 'tags': None, 'shared': None, 'timelapse_enabled': None,
    }).model_dump()
    assert row['feeding_state'] == 'unknown' and row['feeding_observed_at'] is None
    assert row['display_state'] == 'ready'
    assert row['tags'] == [] and row['shared'] is False and row['timelapse_enabled'] is False


def test_bambu_failed_mapping_requires_error_or_attention_fact():
    from modules.printers.schemas import PrinterResponse
    with pytest.raises(ValidationError, match='state_needs_attention or print_error'):
        PrinterResponse.model_validate({'id': 1, 'name': 'Fixture', 'api_type': 'bambu',
                                       'gcode_state': 'FAILED', 'created_at': None,
                                       'updated_at': '2026-11-26T12:00:00Z'})


def test_missing_print_section_is_ignored(board):
    from modules.printers.monitors.live_state import stage_mqtt
    monitor, client, issue = board
    status = SimpleNamespace(raw_data={'print': None})
    assert stage_mqtt(monitor, status, None) is False
    report(monitor, gcode_state='FAILED', print_error=0)
    monitor._on_status(status)
    assert not get_printer(client, issue(['read:printers']))['state_needs_attention']


def test_failed_error_delta_triggers_heartbeat_and_keeps_evidence(board, monkeypatch):
    from modules.printers.monitors import mqtt_printer
    monitor, _, _ = board
    frames = []
    monkeypatch.setattr(mqtt_printer, 'ws_push', lambda kind, data: frames.append((kind, data)))
    report(monitor, gcode_state='FAILED')
    monitor._on_status(SimpleNamespace(raw_data={'print': {'print_error': 0}}))
    assert [d['state_needs_attention'] for k, d in frames if k == 'printer_telemetry'] == [True, False]
    report(monitor, gcode_state='FAILED')
    assert [d['state_needs_attention'] for k, d in frames if k == 'printer_telemetry'] == [True, False, False]


def test_failed_transitions_write_status_evidence_and_frame_at_once(v2_offline_monitor, offline_store, monkeypatch):
    monitor, _, module = v2_offline_monitor
    frames = []
    monkeypatch.setattr(module, 'ws_push', lambda kind, data: frames.append(data) if kind == 'printer_telemetry' else None)
    monkeypatch.setattr(module.time, 'time', lambda: tick)
    for tick, state, error, attention in [
        (2000, 'FAILED', 0, False), (2002, 'FAILED', 42, True), (2003, 'FAILED', 43, True),
        (2004, 'IDLE', None, False), (2005, 'FAILED', None, True),
    ]:
        packet = {'gcode_state': state, 'bed_temper': tick - 1980}
        if error is not None:
            packet['print_error'] = error
        monitor._on_status(SimpleNamespace(raw_data={'print': packet}))
        assert tuple(offline_store.execute(text('SELECT gcode_state, bed_temp FROM printers WHERE id=199')).one()) == (state, packet['bed_temper'])
        evidence = offline_store.scalar(text("SELECT value FROM system_config WHERE key='printer.attention.199'"))
        assert (json.loads(evidence) if evidence else None) == ({'print_error': error} if error is not None else None)
        frame, = frames
        assert (frame['state'], frame['bed_temp'], frame['state_needs_attention']) == (state, packet['bed_temper'], attention)
        frames.clear()


def test_identical_failed_reports_keep_ten_second_heartbeat(v2_offline_monitor, monkeypatch):
    from core import printer_display_facts
    monitor, _, module = v2_offline_monitor
    writes, pushes = [], []
    persist = printer_display_facts.persist_attention
    def record_write(*args):
        writes.append(tick)
        return persist(*args)
    monkeypatch.setattr(printer_display_facts, 'persist_attention', record_write)
    monkeypatch.setattr(module, 'ws_push', lambda kind, data: pushes.append(tick) if kind == 'printer_telemetry' else None)
    monkeypatch.setattr(module.time, 'time', lambda: tick)
    for tick in range(2000, 2022):
        monitor._on_status(SimpleNamespace(raw_data={'print': {'gcode_state': 'FAILED', 'print_error': 0}}))
    assert writes == pushes == [2000, 2010, 2020]


def test_reconnect_republishes_same_failed_error_after_evidence_reset(board):
    monitor, client, issue = board
    packet = SimpleNamespace(raw_data={'print': {'gcode_state': 'FAILED', 'print_error': 0}})
    headers = issue(['read:printers'])
    monitor._on_status(packet)
    assert not get_printer(client, headers)['state_needs_attention']
    monitor._reset_live_connection(monitor._connection_generation)
    assert get_printer(client, headers)['state_needs_attention']
    monitor._on_status(packet)
    assert not get_printer(client, headers)['state_needs_attention']


def test_bambu_quiet_failed_frame_preserves_emitter_evidence_through_hub(v2_offline_monitor, offline_store, monkeypatch):
    from core import ws_hub
    monitor, _, module = v2_offline_monitor
    monkeypatch.setattr(ws_hub, 'engine', offline_store.get_bind())
    monkeypatch.setattr(module, 'ws_push', ws_hub.push_event)
    report(monitor, gcode_state='FAILED', print_error=0)
    frame, = [msg['data'] for msg in ws_hub.read_events_since(0)[0] if msg['type'] == 'printer_telemetry']
    assert frame['state'] == 'FAILED'
    assert frame['state_needs_attention'] is False


@pytest.mark.parametrize('earlier_failed', [False, True])
def test_new_failed_episode_requires_its_own_error(board, earlier_failed):
    monitor, client, issue = board
    headers = issue(['read:printers'])
    if earlier_failed:
        report(monitor, gcode_state='FAILED', print_error=0)
        report(monitor, gcode_state='RUNNING')
    else:
        report(monitor, gcode_state='RUNNING', print_error=0)
    report(monitor, gcode_state='FAILED')
    assert get_printer(client, headers)['state_needs_attention']
    report(monitor, gcode_state='FAILED', print_error=0)
    assert not get_printer(client, headers)['state_needs_attention']


def test_retained_delta_invalidates_failed_error(board):
    monitor, client, issue = board
    report(monitor, gcode_state='FAILED', print_error=0)
    monitor._on_status(SimpleNamespace(raw_data={'print': {'mc_percent': 0}}, mqtt_retained=True))
    report(monitor, gcode_state='FAILED')
    assert get_printer(client, issue(['read:printers']))['state_needs_attention']


def test_failed_report_survives_deltas_but_not_a_new_fault_or_connection(board):
    monitor, client, issue = board
    headers = issue(['read:printers'])
    def attention():
        return get_printer(client, headers)['state_needs_attention']
    report(monitor, gcode_state='FAILED', print_error=0)
    report(monitor, gcode_state='FAILED')
    assert not attention()
    report(monitor, gcode_state='FAILED', print_error=19)
    assert attention()
    report(monitor, gcode_state='FAILED', print_error=0)
    monitor._begin_connection()
    assert attention()
    report(monitor, gcode_state='FAILED')
    assert attention()


def test_cached_failed_evidence_survives_offset_formatting_only_for_bambu(board, offline_store):
    monitor, client, issue = board
    report(monitor, gcode_state='FAILED', print_error=0)
    headers = issue(['read:printers'])
    offline_store.execute(text("UPDATE printers SET last_seen=last_seen || '+00:00' WHERE id=199"))
    offline_store.commit()
    assert not get_printer(client, headers)['state_needs_attention']
    offline_store.execute(text("UPDATE printers SET api_type='prusalink' WHERE id=199"))
    offline_store.commit()
    assert get_printer(client, headers)['state_needs_attention']


def test_monitor_feeding_chamber_binding_and_timeline_to_http(board, offline_store):
    monitor, client, issue = board
    report(monitor, chamber_temper=38, ams={'tray_now': '4', 'ams': [
        {'id': '0', 'info': '100', 'tray': [{'id': '0', 'tray_type': 'PLA'}]},
        {'id': '1', 'info': '0', 'tray': [{'id': '0', 'tray_type': 'PLA'}]},
    ]})
    offline_store.execute(text("INSERT INTO job_timeline_events(id,job_id,printer_id,org_id,kind,detail,occurred_at) VALUES"
        "('older',701,199,1,'bed_clear_confirmed','{}','2026-11-04T18:00:00+00:00'),"
        "('latest',701,199,1,'bed_clear_confirmed','{}','2026-11-04T18:31:00+00:00')"))
    offline_store.commit()
    headers = issue(['read:printers', 'read:jobs'])
    data = get_printer(client, headers)
    assert data['feeding_slot'] == 5
    assert data['chamber_temp'] == 38
    assert data['plate_clear_confirmed_at'].startswith('2026-11-04T18:31:00')
    listed = next(p for p in client.get('/printers', headers=headers).json() if p['id'] == 199)
    assert data['feeding_state'] == 'ams_slot'
    assert datetime.fromisoformat(data['feeding_observed_at']).tzinfo == timezone.utc
    for key in ('feeding_slot', 'feeding_state', 'feeding_observed_at', 'chamber_temp', 'plate_clear_confirmed_at'):
        assert listed[key] == data[key]
    restricted = issue(['read:jobs'])
    for path in ('/printers', '/printers/199'):
        response = client.get(path, headers=restricted)
        assert response.status_code == 403
        assert 'feeding_state' not in response.text and 'feeding_observed_at' not in response.text
    expected = [{'source_index': 0, 'slot_number': 1, 'nozzle': 'left'}, {'source_index': 1, 'slot_number': 5, 'nozzle': 'right'}]
    assert client.get('/jobs/701', headers=headers).json()['ams_slot_nozzles'] == expected
    assert next(j for j in client.get('/jobs', headers=headers).json() if j['id'] == 701)['ams_slot_nozzles'] == expected


@pytest.mark.parametrize('tray,expected', [('0',1),('15',16),*[(str(n), n - 128 + 17) for n in range(128, 136)],('254',None),('255',None),('-1',None),('16',None),(True,None),('bad',None)])
def test_reported_tray_identity_and_unload(board, tray, expected):
    monitor, client, issue = board
    report(monitor, ams={'tray_now': '4'})
    report(monitor, ams={'tray_now': tray})
    data = get_printer(client, issue(['read:printers']))
    assert data['feeding_slot'] == expected
    state = 'ams_slot' if expected else {'254': 'external_spool', '255': 'none'}.get(tray, 'unknown')
    assert data['feeding_state'] == state
    assert (data['feeding_observed_at'] is None) == (state == 'unknown')


RACK_CAPTURE = json.loads((Path(__file__).parents[1] / 'fixtures/telemetry/h3c-external-feed-capture-2026-12-08.json').read_bytes())


def snow(*sources):
    return {'extruder': {'info': [{'id': n, 'snow': source} for n, source in enumerate(sources)]}}


def as_rack(monitor, offline_store):
    offline_store.execute(text("UPDATE printers SET model='H3C',machine_type='N10' WHERE id=199"))
    offline_store.commit()
    monitor._stored_models = None
    monitor._reported_model = 'H3C'   # get_version identified the rack


def test_captured_rack_feed_shows_the_mounted_position_not_tray_now(board, offline_store):
    """Dec 8 2026 capture: position 3 is mounted, then the external feed at position 8; tray_now reads 255, then 0."""
    monitor, client, issue = board
    as_rack(monitor, offline_store)
    shown = []
    for row in RACK_CAPTURE['feed']:
        report(monitor, gcode_state=row['gcode_state'], stg_cur=row['stg_cur'], ams={'tray_now': row['tray_now']},
               device={'extruder': {'state': row['extruder_state'], 'info': row['extruder_info']}})
        assert monitor._identified_h3c
        data = get_printer(client, issue(['read:printers']))
        assert data['feeding_state'] == 'ams_slot'
        shown.append(data['feeding_slot'])
    assert [row['tray_now'] for row in RACK_CAPTURE['feed']] == ['255'] * 6 + ['0']
    assert shown == [3] * 4 + [8] * 3


@pytest.mark.parametrize('device,expected', [
    (snow((32 << 8) | 6), 7), (snow(248 << 8), 8), (snow(247 << 8), 9),
    (snow(255 << 8), None),               # no source
    (snow(0xFBFF), None), (snow((248 << 8) | 1), None), (snow((2 << 8) | 1), None), (snow((32 << 8) | 9), None),
    (snow('bad'), None), (snow(True), None), (snow(65536), None),   # unreadable
    (snow((32 << 8) | 6, 255 << 8), 7), (snow((32 << 8) | 6, (32 << 8) | 6), 7),
    (snow((32 << 8) | 6, 248 << 8), None),  # two extruders naming two positions: one value cannot say which
    ({'extruder': {'info': [{'id': 0, 'temp': 26}]}}, 3), ({'extruder': {'state': 1}}, 3), (None, 3),  # no source reported
])
def test_rack_feeding_position_comes_from_the_reported_source(board, offline_store, device, expected):
    monitor, client, issue = board
    as_rack(monitor, offline_store)
    report(monitor, device=snow((32 << 8) | 2))
    packet = {'ams': {'tray_now': '5'}}   # never read on a rack
    if device is not None:
        packet['device'] = device
    report(monitor, **packet)
    assert get_printer(client, issue(['read:printers']))['feeding_slot'] == expected


def test_printer_without_a_rack_still_reads_tray_now(board):
    monitor, client, issue = board
    report(monitor, ams={'tray_now': '4'}, device=snow(248 << 8))
    assert get_printer(client, issue(['read:printers']))['feeding_slot'] == 5
    report(monitor, device=snow((32 << 8) | 6))
    assert get_printer(client, issue(['read:printers']))['feeding_slot'] == 5
    report(monitor, ams={'tray_now': '255'}, device=snow((32 << 8) | 6))
    assert get_printer(client, issue(['read:printers']))['feeding_slot'] is None


@pytest.mark.parametrize('packet,expected', [({'chamber_temper': 0},0),({'chamber_temper':38},38),
    ({'device':{'ctc':{'info':{'temp':(60 << 16) | 41}}}},41),
    ({'chamber_temper':True},None),({'chamber_temper':float('nan')},None),({'chamber_temper':999},None),
    ({'device':{'ctc':{'info':{'temp':True}}}},None)])
def test_reported_chamber_formats_and_invalid_values(board, packet, expected):
    monitor, client, issue = board
    report(monitor, **packet)
    assert get_printer(client, issue(['read:printers']))['chamber_temp'] == expected


@pytest.mark.parametrize('condition', ['fresh', 'stale', 'offline', 'recreated', 'wrong_protocol', 'bambu'])
def test_moonraker_reads_only_recent_matching_feeding_slot(condition):
    import time
    from core.printer_display_facts import cache_key, read_facts
    printer = SimpleNamespace(id=9, api_type='moonraker', gcode_state='RUNNING', created_at='2026-01-01')
    now = time.time()
    entry = {'printer_created_at': str(printer.created_at), 'protocol': 'moonraker',
             'facts': {'feeding_slot': {'value': 2, 'at': now}, 'chamber_temp': {'value': 38, 'at': now}}}
    expected = {}
    if condition == 'fresh':
        expected = {'feeding_slot': 2, 'feeding_state': 'ams_slot',
                    'feeding_observed_at': datetime.fromtimestamp(now, timezone.utc)}
    elif condition == 'stale':
        entry['facts']['feeding_slot']['at'] -= 301
    elif condition == 'offline':
        printer.gcode_state = 'OFFLINE'
    elif condition == 'recreated':
        printer.created_at = '2026-01-02'
    elif condition == 'wrong_protocol':
        entry['protocol'] = 'bambu'
    elif condition == 'bambu':
        printer.api_type = 'bambu'
        del entry['protocol']
        expected = {'feeding_slot': 2, 'chamber_temp': 38, 'feeding_state': 'ams_slot',
                    'feeding_observed_at': datetime.fromtimestamp(now, timezone.utc)}
    facts = read_facts(None, [printer], settings={cache_key(9): json.dumps(entry)})
    assert facts.get(9, {}) == expected


@pytest.mark.parametrize('slot', [2, None])
def test_moonraker_feeding_report_on_list_and_detail(board, offline_store, monkeypatch, slot):
    from modules.printers.monitors import moonraker_monitor
    _, client, issue = board
    offline_store.execute(text("UPDATE printers SET api_type='moonraker', model='Kobra S1', machine_type=NULL WHERE id=199"))
    offline_store.commit()
    monkeypatch.setattr(moonraker_monitor, 'engine', offline_store.get_bind())
    monitor = moonraker_monitor.MoonrakerMonitor(199, 'Fixture', '192.0.2.1')
    now = datetime.now(timezone.utc)
    monitor._store_feeding_slot(slot, now.timestamp())
    headers = issue(['read:printers'])
    listed = next(p for p in client.get('/printers', headers=headers).json() if p['id'] == 199)
    for data in (listed, get_printer(client, headers)):
        assert data['feeding_slot'] == slot
        if slot is None:
            assert data['feeding_state'] == 'unknown' and data['feeding_observed_at'] is None
        else:
            assert data['feeding_state'] == 'ams_slot'
            assert datetime.fromisoformat(data['feeding_observed_at']) == now


def test_partial_packets_preserve_fact_timestamps_and_expiry(board, offline_store, monkeypatch):
    from core import printer_display_facts as display
    monitor, client, issue = board
    headers = issue(['read:printers'])
    now = datetime.now(timezone.utc).timestamp()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(now, tz)

    monkeypatch.setattr(display, 'datetime', Clock)
    def stored():
        return json.loads(offline_store.execute(text('SELECT value FROM system_config WHERE key=:key'),
                                                {'key': display.cache_key(199)}).scalar_one())

    report(monitor, chamber_temper=38, ams={'tray_now': '4', 'ams': []})
    old = stored()
    assert old['session'] and old['facts']['feeding_slot'] == {
        'at': old['session_seen_at'], 'value': 5, 'session': old['session'], 'raw': 4}
    for _ in range(31):
        now += 10
        report(monitor, ams={'humidity': '3'})
    current = stored()
    assert current['facts'] == old['facts']
    assert current['session_seen_at'] == old['session_seen_at'] + 310
    data = get_printer(client, headers)
    assert data['feeding_slot'] == 5 and data['feeding_state'] == 'ams_slot'
    assert datetime.fromisoformat(data['feeding_observed_at']).timestamp() == old['session_seen_at']
    assert data['chamber_temp'] is None
    printer = SimpleNamespace(id=199, api_type='bambu', gcode_state='RUNNING', created_at=old['printer_created_at'])
    assert 'slot_extruders' not in display.read_facts(offline_store, [printer])[199]
    now += 301
    data = get_printer(client, headers)
    assert data['feeding_slot'] is None and data['feeding_state'] == 'unknown' and data['feeding_observed_at'] is None


def test_clock_step_back_recovers_on_next_heartbeat(board, v2_offline_monitor, monkeypatch):
    from core import printer_display_facts as display
    monitor, client, issue = board
    headers = issue(['read:printers'])
    now = datetime.now(timezone.utc).timestamp()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(now, tz)

    monkeypatch.setattr(display, 'datetime', Clock)
    monkeypatch.setattr(v2_offline_monitor[2].time, 'time', lambda: now)
    report(monitor, ams={'tray_now': 1}, chamber_temper=38)
    observed = get_printer(client, headers)['feeding_observed_at']
    now -= 3600
    assert get_printer(client, headers)['feeding_slot'] is None
    monitor._on_status(SimpleNamespace(raw_data={'print': {'mc_percent': 5}}))
    data = get_printer(client, headers)
    assert data['feeding_slot'] == 2 and data['feeding_observed_at'] == observed
    assert data['chamber_temp'] is None


@pytest.mark.parametrize('session,seen_age', [('old', 0), ('', 0), (None, 0), ('new', 301), ('new', -60)])
def test_recent_slot_still_requires_a_current_session(session, seen_age):
    from core.printer_display_facts import cache_key, read_facts
    now = datetime.now(timezone.utc).timestamp()
    printer = SimpleNamespace(id=9, api_type='bambu', gcode_state='RUNNING', created_at='2026-01-01')
    entry = {'printer_created_at': printer.created_at, 'session': 'new' if session == 'old' else session,
             'session_seen_at': now - seen_age, 'facts': {'feeding_slot': {'value': 2, 'at': now, 'session': session}}}
    assert 'feeding_slot' not in read_facts(None, [printer], settings={cache_key(9): json.dumps(entry)})[9]


@pytest.mark.parametrize('change', ['legacy', 'different_session', 'recreated'])
def test_old_slot_needs_a_matching_session_and_printer(change):
    from core.printer_display_facts import cache_key, read_facts
    now = datetime.now(timezone.utc).timestamp()
    printer = SimpleNamespace(id=9, api_type='bambu', gcode_state='RUNNING', created_at='2026-01-01')
    fact = {'value': 2, 'at': now - 301}
    entry = {'printer_created_at': printer.created_at, 'facts': {'feeding_slot': fact}}
    if change != 'legacy':
        entry.update(session='new', session_seen_at=now)
        fact['session'] = 'old' if change == 'different_session' else 'new'
    if change == 'recreated':
        printer.created_at = '2026-01-02'
    assert 'feeding_slot' not in read_facts(None, [printer], settings={cache_key(9): json.dumps(entry)}).get(9, {})


@pytest.mark.parametrize('change', ['disconnected', 'connected', 'retired', 'legacy', 'replacement'])
def test_first_session_write_supersedes_recent_slot_even_when_only_fact(board, offline_store, v2_offline_monitor, change):
    from core.printer_display_facts import cache_key
    from modules.printers.telemetry.events import ConnectionEvent
    monitor, client, issue = board
    emit = v2_offline_monitor[1][0]
    headers = issue(['read:printers'])
    report(monitor, ams={'tray_now': '0'})
    first = monitor._display_session
    assert get_printer(client, headers)['feeding_state'] == 'ams_slot'
    if change in ('retired', 'replacement'):
        monitor.disconnect()
    elif change == 'legacy':
        monitor._bambu = SimpleNamespace(_connected=False, connect_failure=None)
        monitor._reset_live_connection(monitor._connection_generation)
    else:
        emit(ConnectionEvent('monitor-199', 2001, change))
    assert 'feeding_slot' not in monitor._display_facts

    def stored():
        return json.loads(offline_store.execute(text('SELECT value FROM system_config WHERE key=:key'),
                                                {'key': cache_key(199)}).scalar_one())

    assert stored()['facts']['feeding_slot']['value'] == 1
    if change == 'disconnected':
        data = get_printer(client, headers)
        assert data['gcode_state'] == 'OFFLINE' and data['feeding_slot'] is None
    if change == 'replacement':
        monitor = v2_offline_monitor[2].PrinterMonitor(199, 'Replacement', '127.0.0.1', 'synthetic', '')
        monitor._camera_discovered = True
        monitor._recover_orphaned_jobs = lambda: None
        monitor._on_state_change = lambda *args: None
    if change in ('retired', 'replacement'):
        assert monitor._connect_v2()
        emit = v2_offline_monitor[1][-1]
    if change == 'legacy':
        monitor._bambu._connected = True
        monitor._reset_live_connection(monitor._connection_generation)
    elif change != 'connected':
        emit(ConnectionEvent('monitor-199', 2002, 'connected'))
    assert monitor._display_session and monitor._display_session != first
    if change == 'disconnected':
        assert get_printer(client, headers)['feeding_slot'] is None
    report(monitor)
    entry = stored()
    assert entry['session'] == monitor._display_session and entry['facts'] == {}
    data = get_printer(client, headers)
    assert data['feeding_state'] == 'unknown' and data['feeding_slot'] is None and data['feeding_observed_at'] is None
    report(monitor, ams={'tray_now': 1})
    assert get_printer(client, headers)['feeding_slot'] == 2


@pytest.mark.parametrize('failure', ['write', 'commit', 'rollback'])
def test_empty_session_write_retries_after_optional_cache_failure(board, offline_store, monkeypatch, failure):
    from core import printer_display_facts as display
    monitor, client, issue = board
    headers = issue(['read:printers'])
    report(monitor, ams={'tray_now': 1})
    old = get_printer(client, headers)
    assert old['feeding_slot'] == 2
    assert monitor._reset_live_connection(monitor._connection_generation)
    assert monitor._display_facts == {}
    persist = display.persist
    pending, rollbacks = [], []

    def fail():
        raise RuntimeError('cache unavailable')

    def fail_after_write(conn, owner):
        pending.append((owner._pending_bed, owner._pending_nozzle_diameter, owner._pending_right_nozzle))
        session = persist(conn, owner)
        rollback = conn.rollback

        def rollback_cache():
            rollbacks.append(True)
            if failure == 'rollback':
                raise RuntimeError('rollback unavailable')
            rollback()

        conn.rollback = rollback_cache
        if failure == 'commit':
            conn.commit = fail
            return session
        fail()

    with monkeypatch.context() as patch:
        patch.setattr(display, 'persist', fail_after_write)
        report(monitor, gcode_state='FINISH', bed_temper=37, nozzle_diameter=0.6, nozzle_temper_1=190)
    assert pending == [(None, None, {})]
    assert rollbacks == [True]
    assert monitor._last_heartbeat == 2000  # Even a failed rollback must let the heartbeat finish.
    assert monitor._persisted_display_session is None
    row = offline_store.execute(text('SELECT gcode_state,bed_temp,nozzle_diameter,nozzle_1_temp FROM printers WHERE id=199')).one()
    assert tuple(row) == ('FINISH', 37, 0.6, 190)
    data = get_printer(client, headers)
    assert data['gcode_state'] == 'FINISH'
    # Accepted limit: the old slot is visible until retry, at most 300 s from the last cached heartbeat.
    assert data['feeding_state'] == 'ams_slot' and data['feeding_slot'] == 2
    assert data['feeding_observed_at'] == old['feeding_observed_at']
    report(monitor)
    assert monitor._persisted_display_session == monitor._display_session
    data = get_printer(client, headers)
    assert data['feeding_state'] == 'unknown' and data['feeding_slot'] is None and data['feeding_observed_at'] is None


@pytest.mark.parametrize('condition', ['offline','retained','retired'])
def test_untrusted_or_offline_reports_do_not_show_live_facts(board, offline_store, condition):
    monitor, client, issue = board
    if condition == 'retired':
        monitor._connection_retired = True
    monitor._on_status(SimpleNamespace(raw_data={'print':{'chamber_temper':38,'ams':{'tray_now':'4'}}}, mqtt_retained=condition == 'retained'))
    if condition == 'offline':
        offline_store.execute(text("UPDATE printers SET gcode_state='OFFLINE' WHERE id=199")); offline_store.commit()
    data = get_printer(client, issue(['read:printers']))
    assert data['feeding_slot'] is None and data['chamber_temp'] is None
    assert data['feeding_state'] == 'unknown' and data['feeding_observed_at'] is None


@pytest.mark.parametrize('path', ['/printers','/printers/199','/jobs','/jobs/701'])
def test_existing_routes_require_auth_and_correct_token_scope(board, path):
    _, client, issue = board
    assert client.get(path).status_code in (401,403)
    assert client.get(path, headers=issue(['read:jobs' if path.startswith('/printers') else 'read:printers'])).status_code == 403


def test_cross_org_printer_and_job_facts_remain_hidden(board, offline_store):
    monitor, client, issue = board
    report(monitor, chamber_temper=38, ams={'tray_now':'4'})
    offline_store.execute(text('UPDATE printers SET org_id=2 WHERE id=199'))
    offline_store.execute(text('UPDATE jobs SET charged_to_org_id=2 WHERE id=701')); offline_store.commit()
    headers = issue(['read:printers','read:jobs'])
    assert client.get('/printers/199',headers=headers).status_code == 404
    assert client.get('/jobs/701',headers=headers).status_code == 404
    assert 199 not in [p['id'] for p in client.get('/printers',headers=headers).json()]
    assert 701 not in [j['id'] for j in client.get('/jobs',headers=headers).json()]


def test_related_resource_permissions_and_hidden_plate_events(board, offline_store):
    monitor, client, issue = board
    report(monitor, ams={'ams':[{'id':'0','info':'100','tray':[{'id':'0','tray_type':'PLA'}]}]})
    offline_store.execute(text("INSERT INTO job_timeline_events(id,job_id,printer_id,org_id,kind,detail,occurred_at) VALUES('clear',701,199,1,'bed_clear_confirmed','{}','2026-11-04T18:31:00+00:00')"));offline_store.commit()
    assert get_printer(client, issue(['read:printers']))['plate_clear_confirmed_at'] is None
    assert client.get('/jobs/701',headers=issue(['read:jobs'])).json()['ams_slot_nozzles'] == []
    offline_store.execute(text('UPDATE jobs SET charged_to_org_id=2 WHERE id=701'));offline_store.commit()
    assert get_printer(client,issue(['read:printers','read:jobs']))['plate_clear_confirmed_at'] is None


def test_mapping_without_binding_keeps_real_slot_and_omits_nozzle(board):
    _, client, issue = board
    result = client.get('/jobs/701',headers=issue(['read:printers','read:jobs'])).json()
    assert result['ams_slot_nozzles'] == [
        {'source_index':0,'slot_number':1,'nozzle':None}, {'source_index':1,'slot_number':5,'nozzle':None}]


def test_job_cannot_read_foreign_printer_binding_even_with_both_scopes(board, offline_store):
    monitor, client, issue = board
    report(monitor, ams={'ams':[{'id':'0','info':'100','tray':[{'id':'0','tray_type':'PLA'}]}]})
    offline_store.execute(text('UPDATE printers SET org_id=2 WHERE id=199'));offline_store.commit()
    headers = issue(['read:jobs','read:printers'])
    assert client.get('/jobs/701',headers=headers).json()['ams_slot_nozzles'] == []
    offline_store.execute(text('UPDATE printers SET shared=1 WHERE id=199'));offline_store.commit()
    assert client.get('/jobs/701',headers=headers).json()['ams_slot_nozzles'][0]['nozzle'] == 'left'


def test_pinned_unassigned_job_uses_existing_pin_columns(board, offline_store):
    _, client, issue = board
    offline_store.execute(text("UPDATE jobs SET printer_id=NULL,target_type='specific',target_filter='199' WHERE id=701"));offline_store.commit()
    assert client.get('/jobs/701',headers=issue(['read:jobs','read:printers'])).json()['ams_slot_nozzles'][0]['slot_number'] == 1


def test_shared_printer_confirmation_uses_latest_visible_job(board, offline_store):
    _, client, issue = board
    offline_store.execute(text("INSERT INTO jobs(id,item_name,printer_id,charged_to_org_id,status) VALUES(702,'Foreign job',199,2,'pending')"))
    offline_store.execute(text("INSERT INTO job_timeline_events(id,job_id,printer_id,org_id,kind,detail,occurred_at) VALUES"
        "('visible',701,199,1,'bed_clear_confirmed','{}','2026-11-04T18:00:00+00:00'),"
        "('hidden',702,199,2,'bed_clear_confirmed','{}','2026-11-04T18:31:00+00:00')"));offline_store.commit()
    assert get_printer(client,issue(['read:printers','read:jobs']))['plate_clear_confirmed_at'].startswith('2026-11-04T18:00:00')


def test_captured_h2d_report_contains_real_chamber_and_tray_binding():
    from pathlib import Path
    from core.printer_display_facts import observe
    capture = Path(__file__).resolve().parents[1] / 'fixtures/telemetry/bambu-h2d-failure-arc.jsonl'
    for line in capture.read_text().splitlines():
        packet = json.loads(line).get('payload', {}).get('print', {})
        if packet.get('device', {}).get('ctc', {}).get('info', {}).get('temp') is not None and packet.get('ams', {}).get('ams'):
            monitor = SimpleNamespace()
            observe(monitor, packet)
            assert monitor._display_facts['chamber_temp']['value'] == packet['device']['ctc']['info']['temp'] & 0xffff
            assert set(monitor._display_facts['slot_extruders']['value'].values()) <= {0, 1}
            assert monitor._display_facts['slot_extruders']['value']
            break
    else:
        pytest.fail('Capture is missing chamber/AMS observations')


@pytest.mark.parametrize('scopes', [['read:jobs'], ['read:jobs', 'read:printers']])
@pytest.mark.parametrize('pin,active,org,expected', [
    ('199', 1, 1, None),
    ('199', 0, 1, 'pinned_printer_inactive'),
    ('199', 1, 2, 'pinned_printer_inaccessible'),
    ('999999', 1, 1, 'pinned_printer_missing'),
    ('deleted:199', 1, 1, 'pinned_printer_deleted'),
    ('invalid', 1, 1, 'pinned_target_invalid'),
])
def test_job_list_reuses_printers_without_losing_pin_issues(board, offline_store, scopes, pin, active, org, expected):
    from sqlalchemy import event
    _, client, issue = board
    # The assignment differs from the pin. Pin lookup must not use the
    # display-facts `assignment or pin` shortcut or actor visibility.
    from modules.printers.models import Printer
    offline_store.add(Printer(id=198, name='Other assignment', model='A1', machine_type='A1',
                              api_type='bambu', org_id=1, is_active=True))
    offline_store.flush()
    offline_store.execute(text("UPDATE jobs SET printer_id=198,target_type='specific',target_filter=:pin WHERE id=701"), {'pin': pin})
    offline_store.execute(text('UPDATE printers SET is_active=:active,org_id=:org,shared=0 WHERE id=199'), {'active': active, 'org': org})
    offline_store.commit()
    seen = []
    def count(conn, cursor, statement, *args):
        if 'FROM printers' in statement and 'is_active' in statement:
            seen.append(statement)
    engine = offline_store.get_bind()
    event.listen(engine, 'before_cursor_execute', count)
    try:
        response = client.get('/jobs', headers=issue(scopes))
        assert response.status_code == 200, response.text
        job = next(j for j in response.json() if j['id'] == 701)
        assert job['pinned_printer_issue'] == expected
        assert job['ams_slot_nozzles'] == []
    finally:
        event.remove(engine, 'before_cursor_execute', count)
    assert len(seen) == 1, seen


def test_ht_job_displays_its_physical_slot_and_reported_nozzle(board, offline_store):
    monitor, client, issue = board
    offline_store.execute(text("UPDATE jobs SET ams_mapping='[-1,16]' WHERE id=701"))
    offline_store.commit()
    report(monitor, ams={'tray_now': '128', 'ams': [
        {'id': '128', 'info': '10002104', 'tray': [{'id': '0', 'tray_type': 'PC'}]},
    ]})
    headers = issue(['read:printers', 'read:jobs'])
    assert get_printer(client, headers)['feeding_slot'] == 17
    assert client.get('/jobs/701', headers=headers).json()['ams_slot_nozzles'] == [
        {'source_index': 1, 'slot_number': 17, 'nozzle': 'left'}]


@pytest.mark.parametrize('protocol,model,known', [
    ('bambu', 'H2D', True), ('bambu', 'H2D Pro', True), ('bambu', 'H2C', True),
    ('bambu', 'P1S', False), ('bambu', 'H3C', False), ('moonraker', 'H2D', False),
])
def test_printer_slot_nozzles_on_list_and_detail(board, offline_store, protocol, model, known):
    from core.printer_display_facts import cache_key, MAX_AGE_SECONDS
    monitor, client, issue = board
    report(monitor, ams={'ams': [
        {'id': '0', 'info': '100', 'tray': [{'id': '0', 'tray_type': 'PLA'}]},
        {'id': '1', 'info': '0', 'tray': [{'id': '0', 'tray_type': 'PLA'}]},
    ]})
    for number in (1, 5, 9):
        offline_store.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type) "
                                  "SELECT 199,:n,'PLA' WHERE NOT EXISTS (SELECT 1 FROM filament_slots "
                                  "WHERE printer_id=199 AND slot_number=:n)"), {'n': number})
    offline_store.execute(text('UPDATE printers SET api_type=:protocol,model=:model,machine_type=:model WHERE id=199'),
                          {'protocol': protocol, 'model': model})
    offline_store.commit()
    headers = issue(['read:printers'])

    def check(expected):
        listing = client.get('/printers', headers=headers)
        assert listing.status_code == 200
        for printer in (get_printer(client, headers), next(row for row in listing.json() if row['id'] == 199)):
            slots = {s['slot_number']: s['nozzle'] for s in printer['filament_slots']}
            assert [slots[n] for n in (1, 5, 9)] == expected

    check(['left', 'right', None] if known else [None] * 3)
    if known:
        key = {'key': cache_key(199)}
        entry = json.loads(offline_store.execute(text('SELECT value FROM system_config WHERE key=:key'), key).scalar_one())
        entry['facts']['slot_extruders']['at'] -= MAX_AGE_SECONDS + 1
        offline_store.execute(text('UPDATE system_config SET value=:value WHERE key=:key'), {**key, 'value': json.dumps(entry)})
        offline_store.commit()
        check([None] * 3)


@pytest.fixture
def nozzle_picker(board, offline_store, tmp_path):
    from modules.archives.routes import archives_crud
    from modules.models_library.routes import print_files
    monitor, client, issue = board
    client.app.include_router(print_files.router)
    client.app.include_router(archives_crud.router)
    path = tmp_path / 'sparse.3mf'
    report(monitor, ams={'ams': [{'id': '1', 'info': '0', 'tray': [{'id': '0', 'tray_type': 'PLA'}]}]})
    offline_store.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type) "
                               "SELECT 199,5,'PLA' WHERE NOT EXISTS (SELECT 1 FROM filament_slots "
                               "WHERE printer_id=199 AND slot_number=5)"))
    offline_store.execute(text("INSERT INTO print_files(id,org_id,stored_path,filename,filaments_json) "
                               "VALUES(701,1,:path,'sparse.3mf',:filaments)"),
                          {'path': str(path), 'filaments': json.dumps([{'slot': 2, 'type': 'PLA'}])})
    offline_store.execute(text("INSERT INTO print_archives(id,job_id,printer_id,print_file_id,org_id,ownership_state) "
                               "VALUES(701,701,199,701,1,'known')"))
    offline_store.commit()

    def picker(route, headers, **params):
        response = client.get(route, params={'printer_id': 199, **params}, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        return result.get('ams_preview', result)

    return path, picker, issue


def test_mapping_preview_uses_verified_file_source_ids_and_reported_slot_numbers(nozzle_picker):
    from tests.test_contracts.test_h2d_source_mapping import fixture
    path, picker, issue = nozzle_picker
    path.write_bytes(fixture(used=(1,), tower=True))
    headers = issue(['read:printers', 'read:models', 'read:jobs'])
    for route in ('/print-files/701', '/archives/701/ams-preview'):
        result = picker(route, headers)
        assert [(s['slot'], s['extruder']) for s in result['required']] == [(2, 1)]
        assert next(s for s in result['available'] if s['slot'] == 5)['nozzle'] == 'right'
    restricted = picker('/archives/701/ams-preview', issue(['read:jobs']))
    assert all('nozzle' not in slot for slot in restricted['available'])
    path.unlink()
    assert 'extruder' not in picker('/print-files/701', headers)['required'][0]


def test_archive_nozzle_preview_reads_only_the_requested_plate(nozzle_picker, offline_store):
    import io
    import zipfile
    from xml.etree import ElementTree as ET
    from tests.test_contracts.test_h2d_source_mapping import fixture
    path, picker, issue = nozzle_picker
    offline_store.execute(text("UPDATE print_files SET filaments_json=:rows WHERE id=701"),
                          {'rows': json.dumps([{'slot': 1, 'type': 'PLA'}])})
    offline_store.commit()
    root = ET.Element('config')
    with zipfile.ZipFile(path, 'w') as package:
        for number in (1, 2):
            with zipfile.ZipFile(io.BytesIO(fixture(mapping=(number,), tower=True))) as source:
                if number == 1:
                    package.writestr('Metadata/project_settings.config', source.read('Metadata/project_settings.config'))
                plate = ET.fromstring(source.read('Metadata/slice_info.config')).find('plate')
                plate.find("metadata[@key='index']").set('value', str(number))
                root.append(plate)
                for ext in ('json', 'gcode'):
                    package.writestr(f'Metadata/plate_{number}.{ext}', source.read(f'Metadata/plate_1.{ext}'))
        package.writestr('Metadata/slice_info.config', ET.tostring(root))
    headers = issue(['read:printers', 'read:models', 'read:jobs'])
    route = '/archives/701/ams-preview'
    for index, expected in ((0, 1), (1, 0)):
        assert picker(route, headers, plate_index=index)['required'][0]['extruder'] == expected
    for params in ({}, {'plate_index': 2}):
        result = picker(route, headers, **params)
        assert 'extruder' not in result['required'][0]
        assert next(s for s in result['available'] if s['slot'] == 5)['nozzle'] == 'right'
