import json
from copy import deepcopy

import pytest

from modules.printers.adapters import elegoo_cc2 as adapter
from modules.printers.parsing import elegoo_cc2 as parser
from tests.support.printer_probe import probe_unsaved_printer
from tests.support.elegoo_cc2 import Replay
from tests.test_contracts.test_education_review_workflow import review_db


def status(main, sub=0, state='printing'):
    return {'machine_status': {'status': main, 'sub_status': sub},
            'print_status': {'state': state}}


@pytest.mark.parametrize('main,expected', [(0, 'BUSY'), (1, 'IDLE'), (2, 'PRINTING'),
    *[(i, 'BUSY') for i in range(3, 14)], (14, 'ERROR'), (15, 'BUSY'), (16, 'UNKNOWN'), (None, 'UNKNOWN')])
def test_machine_state(main, expected):
    assert parser.classify(status(main, state='')) == expected


@pytest.mark.parametrize('sub,expected', [
    *[(s, 'PRINTING') for s in (0, 1041, 1045, 1096, 1405, 1906, 1081, 1082, 1086, 2801, 2802,
                                2901, 2902, 1066, *range(1150, 1159), *range(1160, 1167), 2075)],
    (2501, 'PAUSED'), (2502, 'PAUSED'), (2505, 'PAUSED'), (2401, 'RESUMING'), (2402, 'RESUMING'),
    (2077, 'FINISHED'), (2503, 'STOPPING'), (2504, 'CANCELLED'), (99999, 'UNKNOWN')])
def test_print_substate(sub, expected):
    assert parser.classify(status(2, sub)) == expected


@pytest.mark.parametrize('main,job,expected', [(1, 'standby', 'IDLE'), (1, 'complete', 'FINISHED'),
    (1, 'cancelled', 'CANCELLED'), (2, 'error', 'ERROR'), (2, 'paused', 'PAUSED'), (2, 'new', 'UNKNOWN')])
def test_print_state(main, job, expected):
    assert parser.classify(status(main, state=job)) == expected


@pytest.fixture
def broker(monkeypatch):
    return Replay(monkeypatch)


def test_session_reconnect_and_heartbeat(broker):
    broker.code = ''
    session = broker.session()
    session.open()
    assert broker.password == '123456'
    assert session.identity() == ('Reported model', '02.01.00.00')
    # Keep the status current throughout this heartbeat and reconnect check.
    for ident in range(1, 31):
        broker.message(session.status_topic, {'id': ident, 'method': 6000, 'result': {}}, delay=5 * ident)
    for _ in range(280):
        session.poll()
    assert len([d for _, _, d in broker.sent if d.get('type') == 'PING']) == 7
    broker.pong = False
    with pytest.raises(adapter.Refusal, match='stopped answering'):
        for _ in range(300):
            session.poll()
    session.open()
    assert len(set(broker.sessions)) == 2
    assert broker.methods() == [1001, 1002, 1002, 1001, 1002]
    assert broker.pins == [('fixture-host', 1883)] * 2


@pytest.mark.parametrize('registration,message', [('fail', 'refused registration'), ('error: too many clients', 'no free connection slot')])
def test_registration_refusals(broker, registration, message):
    broker.register = registration
    with pytest.raises(adapter.Refusal, match=message):
        broker.session().open()
    assert broker.methods() == []


def test_bad_credentials_do_not_register(broker):
    broker.connack = 5
    with pytest.raises(adapter.Refusal, match='rejected the access code'):
        broker.session().open()
    assert not broker.sent


def test_delta_and_gap_repair(broker):
    session = broker.session()
    session.open()
    broker.establish_push_baseline(session, 1112)
    def delta(i, changes):
        session.receive(session.status_topic, json.dumps({'id': i, 'method': 6000, 'result': changes}).encode())
    delta(1113, {'extruder': {'temperature': 24}, 'exception': {'exception_code': {'803': {'time': 7}}}})
    delta(1114, {'exception': {'exception_code': {'109': {'time': 8}}}, 'gcode_move_inf': {'e': 2},
                 'toolhead': {'homed_axes': 'xy'}})
    assert session.raw['extruder'] == {'temperature': 24, 'target': 0}
    assert session.raw['exception']['exception_code'] == {'109': {'time': 8}}
    assert session.raw['gcode_move_inf'] == {'e': 2, 'x': 52.5, 'speed_mode': 1}
    assert session.raw['toolhead']['homed_axes'] == 'xy'
    assert session.raw['print_status']['current_layer'] == 250
    for i in range(1116, 1125, 2):
        delta(i, {})
    assert session.refresh
    session.poll()
    assert not session.refresh and broker.methods() == [1001, 1002, 1002, 1002]
    assert session.raw['extruder']['temperature'] == 22


def test_foreign_malformed_retained_and_oversized(broker):
    session = broker.session()
    session.open()
    baseline = deepcopy(session.raw)
    push = json.dumps({'method': 6000, 'id': 33, 'result': {'extruder': {'temperature': 999}}}).encode()
    for topic in [session.status_topic.replace(broker.serial, 'another'), session.reply_topic.replace(session.client_id, 'another'),
                  session.register_topic, session.request_topic]:
        session.receive(topic, push)
    for payload in [b'{', b'[]', push + b' ' * adapter.LIMIT]:
        session.receive(session.status_topic, payload)
    session.receive(session.status_topic, push, True)
    assert session.raw == baseline


@pytest.mark.parametrize('action,code,expected', [('pause', 1021, 'PRINTING'), ('stop', 1022, 'PRINTING'),
                                                  ('resume', 1023, 'PAUSED')])
def test_controls_state_spacing_and_unanswered(broker, action, code, expected):
    session = broker.session()
    session.open()
    with pytest.raises(adapter.Refusal, match='current printer state'):
        session.control(action)
    assert code not in broker.methods()
    session.raw.update(status(2, 2502 if expected == 'PAUSED' else 2075))
    broker.wrong_id = True
    with pytest.raises(adapter.Refusal, match='did not confirm'):
        session.control(action)
    assert broker.methods().count(code) == 1
    times = [t for t, _, d in broker.sent if 'method' in d]
    assert all(b - a >= 2 for a, b in zip(times, times[1:]))
    if action == 'resume':
        sent_at = next(t for t, _, d in broker.sent if d.get('method') == code)
        assert broker.now - sent_at == pytest.approx(adapter.RESUME_WAIT)


@pytest.mark.parametrize('action,method', [('pause', 1021), ('stop', 1022), ('resume', 1023)])
def test_control_results_and_no_overlap(broker, action, method):
    broker.full.update(status(2, 2502 if action == 'resume' else 2075))
    session = broker.session()
    session.open()
    broker.establish_push_baseline(session)
    def during():
        with pytest.raises(adapter.Refusal, match='still in progress'):
            session.read(1001)
        if action == 'resume' and not broker.codes:
            broker.message(session.status_topic, {'id': 1, 'method': 6000, 'result': status(2, 2401)}, delay=122)
    broker.on_command = during
    broker.codes[method] = 1010
    with pytest.raises(adapter.Refusal, match='not printing'):
        session.control(action)
    broker.codes.clear()
    if action == 'resume':
        broker.ignored.add(method)
    session.control(action)
    assert broker.methods().count(method) == 2


def test_connection_route_reads_attributes_only(broker, monkeypatch):
    from modules.printers import routes_crud
    from modules.printers.route_utils import TestConnectionRequest
    monkeypatch.setattr(routes_crud, '_check_ssrf_blocklist', lambda _: [])
    session = broker.session()
    monkeypatch.setattr(adapter, 'Session', lambda *args: session)
    req = TestConnectionRequest(api_host='fixture-host', api_type='elegoo_cc2', serial=broker.serial, access_code=broker.code)
    result = probe_unsaved_printer(req, {})
    assert result['model'] == 'Reported model' and result['firmware'] == '02.01.00.00'
    assert broker.methods() == [1001]


def test_itar_blocks_before_client_creation(monkeypatch):
    from core import webhook_utils
    monkeypatch.setenv('ODIN_ITAR_MODE', '1')
    monkeypatch.setattr(webhook_utils, 'is_own_service_endpoint', lambda *a: False)
    session = adapter.Session('8.8.8.8', 'fixture', factory=lambda *a, **kw: pytest.fail('opened forbidden connection'))
    with pytest.raises(webhook_utils.DeviceDestinationBlocked):
        session.open()


def test_three_heartbeat_write_failures_end_the_session(broker, monkeypatch):
    session = broker.session()
    session.open()
    def fail(*args):
        raise adapter.Refusal(adapter.NO_ANSWER)
    monkeypatch.setattr(session, '_publish', fail)
    with pytest.raises(adapter.Refusal):
        for _ in range(140):
            session.pump()
    assert session.ping_failures == 3


def test_unwritten_resume_does_not_succeed_on_state_change(broker, monkeypatch):
    broker.full.update(status(2, 2502))
    session = broker.session()
    session.open()
    broker.establish_push_baseline(session)
    original = broker.publish
    def publish(topic, payload, **kwargs):
        message = original(topic, payload, **kwargs)
        if json.loads(payload).get('method') == 1023:
            message.is_published = lambda: False
            broker.full.update(status(2, 2401))
            broker.message(session.status_topic, {'id': 1, 'method': 6000, 'result': status(2, 2401)})
        return message
    monkeypatch.setattr(broker, 'publish', publish)
    with pytest.raises(adapter.Refusal, match='did not confirm'):
        session.control('resume')
    assert broker.methods().count(1023) == 1
    assert parser.classify(session.raw) == 'RESUMING'


def test_attributes_notification_refreshes_reported_firmware(broker):
    session = broker.session()
    session.open()
    broker.attrs['firmware_version'] = '02.01.01.07'
    broker.message(session.status_topic, {'id': 9, 'method': 6008, 'result': {}})
    session.poll()
    assert session.identity()[1] == '02.01.01.07'
    assert broker.methods() == [1001, 1002, 1001]


def test_registration_reply_timeout_never_requests_attributes(broker, monkeypatch):
    original = broker.message
    def reply(topic, packet, delay=0):
        if topic == broker.reg:
            packet = dict(packet, client_id='other-client')
        original(topic, packet, delay)
    monkeypatch.setattr(broker, 'message', reply)
    with pytest.raises(adapter.Refusal, match='did not answer'):
        broker.session().open()
    assert not broker.methods() and broker.now < 5


@pytest.mark.parametrize('main,sub,job,faults,expected', [
    (1, 2075, {'state': 'complete'}, [], 'FINISHED'),
    (1, 2502, {'state': 'cancelled'}, [], 'CANCELLED'),
    (1, 2075, {'state': 'standby'}, [], 'IDLE'),
    (1, 2075, {'state': ''}, [], 'IDLE'),
    (1, ..., {}, None, 'IDLE'),
    (1, None, {}, None, 'UNKNOWN'),
    (1, 9999, {'state': 'standby'}, [], 'UNKNOWN'),
    (1, '2075', {'state': 'standby'}, [], 'UNKNOWN'),
    (5, 9999, {'state': 'standby'}, [], 'BUSY'),
    (5, 2901, {}, [], 'BUSY'),
    (3, 1152, {'state': 'printing'}, [], 'BUSY'),
    (2, 2075, {}, None, 'PRINTING'),
    (2, 2075, {}, 'bad', 'UNKNOWN'),
    (2, 9999, {}, [], 'UNKNOWN'),
    (99, 2075, {}, [], 'UNKNOWN'),
    (99, 2075, {'state': 'error'}, [109], 'UNKNOWN'),
    (2, 2075, {'state': 'error'}, {}, 'UNKNOWN'),
])
def test_classify_merged_status(main, sub, job, faults, expected):
    raw = {'machine_status': {'status': main, 'sub_status': sub, 'exception_status': faults},
           'print_status': job}
    if sub is ...:
        del raw['machine_status']['sub_status']
    assert parser.classify(raw) == expected


def test_printing_with_no_print_state_or_exception_status():
    assert parser.classify({'machine_status': {'status': 2, 'sub_status': 2075}}) == 'PRINTING'


def test_job_ends_without_repeating_sub_status():
    raw = status(2, 2075)
    parser.merge(raw, {'machine_status': {'status': 1}, 'print_status': {'state': 'complete'}})
    assert parser.classify(raw) == 'FINISHED'


def test_single_gap_followed_by_in_order_delta_requires_full_read(broker):
    session = broker.session()
    session.open()
    broker.establish_push_baseline(session)
    for ident in (1, 100, 101):
        session.receive(session.status_topic, json.dumps({
            'id': ident, 'method': 6000, 'result': {'extruder': {'temperature': ident}}}))
    assert session.refresh and session.raw['extruder']['temperature'] == 1
    session.poll()
    assert broker.methods() == [1001, 1002, 1002, 1002]
    assert session.raw['extruder']['temperature'] == 22


@pytest.mark.parametrize('late_refusal', [False, True])
def test_resume_gap_uses_spaced_full_read_and_keeps_command_reply(broker, late_refusal):
    session = broker.session()
    session.open()
    broker.establish_push_baseline(session)
    session.receive(session.status_topic, json.dumps({'id': 1, 'method': 6000, 'result': status(2, 2502)}))
    broker.ignored.add(1023)
    def command():
        broker.message(session.status_topic, {'id': 8, 'method': 6000, 'result': {}})
        if late_refusal:
            broker.message(session.reply_topic, {'id': session.sequence, 'method': 1023,
                                                'result': {'error_code': 1010}}, delay=2.25)
    broker.on_command = command
    broker.full['machine_status'].update(status=2, sub_status=2075)
    broker.full['print_status']['state'] = 'printing'
    if late_refusal:
        with pytest.raises(adapter.Refusal, match='not printing'):
            session.control('resume')
    else:
        session.control('resume')
    assert broker.methods() == [1001, 1002, 1002, 1023, 1002]
    times = [t for t, _, packet in broker.sent if 'method' in packet]
    assert all(b - a >= adapter.SPACING for a, b in zip(times, times[1:]))


@pytest.mark.parametrize('grants,ok', [([0, 1, 0], True), ([1, 128, 0], False)])
def test_suback_grants(broker, grants, ok):
    session = broker.session()
    session.sub_mid = 7
    session._subscribed(None, None, 7, grants, None)
    assert session.subscribed is ok


@pytest.mark.parametrize('version,expected', [('02.01.00.00', '02.01.00.00'), ('unvalidated', None)])
def test_ota_version_in_attributes(broker, version, expected):
    broker.attrs = {'software_version': {'ota_version': version}}
    session = broker.session()
    session.open(probe=True)
    assert session.identity()[1] == expected


def test_paho_private_transport_contract(monkeypatch):
    from inspect import signature
    client = adapter._Client(adapter.mqtt.CallbackAPIVersion.VERSION2)
    for method, args in [('_get_proxy', (client,)), ('_sock_recv', (client, 1))]:
        signature(getattr(adapter.mqtt.Client, method)).bind(*args)
    assert client._in_packet['remaining_length'] == 0
    assert client._get_proxy() is None
    monkeypatch.setattr(adapter.mqtt.Client, '_sock_recv', lambda self, size: b'x')
    assert client._sock_recv(1) == b'x'
    client._in_packet['remaining_length'] = adapter.LIMIT + 513
    with pytest.raises(OSError, match='too large'):
        client._sock_recv(1)


def test_pong_does_not_authorize_control_from_stale_status(broker):
    broker.full.update(status(2, 2075))
    session = broker.session()
    session.open()
    broker.ignored.add(1002)
    seeded_at = session.last_status
    while broker.now - seeded_at < 21:
        session.poll()  # PONGs keep arriving, but status does not.
    with pytest.raises(adapter.Refusal, match='current printer state'):
        session.control('pause')
    assert 1021 not in broker.methods()
    broker.ignored.clear()
    session.read(1002)
    session.control('pause')
    assert broker.methods().count(1021) == 1


def test_quiet_session_refreshes_status_in_time_for_control(broker):
    broker.full.update(status(2, 2075))
    session = broker.session()
    session.open()
    seeded_at = session.last_status
    while broker.now - seeded_at < 9.75:
        session.poll()
    assert broker.methods() == [1001, 1002]
    while broker.now - seeded_at < 21:
        session.poll()
    session.control('pause')
    assert broker.methods() == [1001, 1002, 1002, 1002, 1021]


@pytest.mark.parametrize('unanswered', [True, False], ids=['timeout', 'refused'])
def test_failed_quiet_refresh_keeps_last_observation_and_retries(broker, unanswered):
    broker.full.update(status(2, 2075))
    session = broker.session()
    session.open()
    seeded_at = session.last_status
    if unanswered:
        broker.ignored.add(1002)
    else:
        broker.codes[1002] = 1009
    while broker.now - seeded_at < 24:
        session.poll()
    assert broker.methods() == [1001, 1002, 1002, 1002]
    assert session.last_status == seeded_at
    with pytest.raises(adapter.Refusal, match='current printer state'):
        session.control('pause')
    assert 1021 not in broker.methods()


def test_heartbeat_expiring_during_quiet_refresh_ends_session(broker):
    session = broker.session()
    session.open()
    broker.pong = False
    broker.ignored.add(1002)
    broker.now = session.last_pong + 64
    with pytest.raises(adapter.Refusal, match='stopped answering'):
        session.poll()
    assert broker.methods() == [1001, 1002, 1002]


def test_resume_gap_with_unanswered_read_preserves_the_printer_refusal(broker):
    session = broker.session()
    session.open()
    broker.establish_push_baseline(session)
    session.receive(session.status_topic, json.dumps({'id': 1, 'method': 6000, 'result': status(2, 2502)}))
    broker.ignored.update({1002, 1023})
    def refuse_during_read():
        broker.message(session.status_topic, {'id': 8, 'method': 6000, 'result': {}})
        broker.message(session.reply_topic, {'id': session.sequence, 'method': 1023,
                                            'result': {'error_code': 1010}}, delay=2.5)
    broker.on_command = refuse_during_read
    with pytest.raises(adapter.Refusal, match='not printing'):
        session.control('resume')
    assert broker.methods() == [1001, 1002, 1002, 1023, 1002]


def test_first_push_repairs_missing_delta_once_per_session(broker):
    session = broker.session()
    for temperature in (35, 42):
        session.open()
        # The temperature changed in a lost delta. The first visible id only reports the bed.
        broker.full['extruder']['temperature'] = temperature
        for ident in (47, 48):
            broker.message(session.status_topic, {'id': ident, 'method': 6000, 'result': {'heater_bed': {'temperature': ident}}})
            session.poll()
        assert session.raw['extruder']['temperature'] == temperature
        assert session.raw['heater_bed']['temperature'] == 48
    assert broker.methods() == [1001, 1002, 1002] * 2


@pytest.mark.parametrize('first_read', ['unanswered', 'refused', 'no_pushes'])
def test_resume_confirmed_by_later_full_status(broker, first_read):
    broker.full.update(status(2, 2502, 'paused'))
    session = broker.session()
    session.open()
    broker.ignored.add(1023)

    def command():
        if first_read != 'no_pushes':
            for ident in (10, 15):
                broker.message(session.status_topic, {'id': ident, 'method': 6000, 'result': {}})
            if first_read == 'unanswered':
                broker.ignored.add(1002)
            else:
                broker.codes[1002] = 1009

        def printing():
            broker.ignored.discard(1002)
            broker.codes.clear()
            broker.full.update(status(2, 2075))
        broker.queue(printing, delay=7)

    broker.on_command = command
    session.control('resume')
    methods = broker.methods()
    assert methods.count(1023) == 1
    reads = methods[methods.index(1023) + 1:]
    assert set(reads) == {1002}
    assert len(reads) >= (1 if first_read == 'no_pushes' else 2)
    times = [t for t, _, packet in broker.sent if 'method' in packet]
    assert all(b - a >= adapter.SPACING for a, b in zip(times, times[1:]))


@pytest.fixture
def sending(broker, review_db, monkeypatch, tmp_path):
    """Run real admission, the database mailbox and the monitor on the replay clock."""
    import time
    from types import SimpleNamespace
    from sqlalchemy import text
    from core import crypto
    from modules.printers import dispatch, dispatch_acquisition, elegoo_cc2_controls as controls, support_levels
    from modules.printers.models import Printer
    from modules.printers.monitors.elegoo_cc2_monitor import Monitor
    from tests.test_contracts.dispatch_test_support import configure_dispatch
    from tests.test_contracts.test_cert_A_harness import bind_engine

    readiness = dispatch_acquisition.bounded_status_is_idle
    engine, path = configure_dispatch(review_db, tmp_path, monkeypatch, protocol='elegoo_cc2')
    monkeypatch.setattr(dispatch_acquisition, 'bounded_status_is_idle', readiness)
    bind_engine(monkeypatch, engine)
    monkeypatch.setattr('modules.notifications.job_events._active_print_jobs', {})
    key = crypto.encrypt(broker.serial + '|' + broker.code)
    review_db.execute(text("UPDATE printers SET api_key=:key,api_host='fixture-host' WHERE id=59"), {'key': key})
    support_levels.set_experimental_enabled(review_db, review_db.get(Printer, 59), False, 3, send_jobs=True)
    review_db.commit()
    monitor = Monitor(59, 'fixture-host', key)
    monitor.session = broker.session(observe=monitor.observe)
    monitor.session.open()
    broker.after_delivery = None

    def tick(seconds):
        broker.now += seconds
        controls.deliver(59, monitor.session, monitor.fingerprint)
        if broker.after_delivery:
            broker.after_delivery(monitor.session)

    monkeypatch.setattr(controls, 'time', SimpleNamespace(monotonic=lambda: broker.now, time=time.time, sleep=tick))
    return SimpleNamespace(db=review_db, path=path, monitor=monitor, send=lambda: dispatch.dispatch_job(59, 53),
        claim=lambda: review_db.execute(text('SELECT state FROM printer_dispatch_claims WHERE printer_id=59')).scalar())


@pytest.mark.parametrize('canvas', [True, False])
def test_manual_send_uses_one_connection_and_one_monitor_start(sending, broker, canvas):
    import hashlib
    import re
    from modules.printers.adapters.elegoo_cc2_upload import CHUNK
    if not canvas:
        from sqlalchemy import text
        sending.db.execute(text("UPDATE jobs SET status='pending' WHERE id=53"))
        sending.db.commit()
    if canvas:
        broker.full['canvas_info'] = dict(active_canvas_id=1, active_tray_id=2, canvas_list=[{'canvas_id': 1}])
        sending.monitor.session.read(1002)
    payload = b'T0\n' + b'G90\n' * (CHUNK // 2)
    sending.path.write_bytes(payload)
    assert sending.send() == (True, 'Print started')
    assert sending.claim() == 'accepted'
    assert len(broker.connections) == len(broker.sessions) == 1 and broker.connections[0].closed
    assert broker.pins == [('fixture-host', 1883), ('fixture-host', 80)]
    assert len(broker.puts) == 3
    name = broker.puts[0][0]['X-File-Name']
    assert re.fullmatch(r'odin-dispatch-[a-f0-9]{32}\.gcode', name)
    for index, (headers, chunk) in enumerate(broker.puts):
        offset = index * CHUNK
        assert chunk == payload[offset:offset + CHUNK]
        assert headers == {'Content-Type': 'application/octet-stream', 'Accept': 'application/json',
                           'Content-Range': f'bytes {offset}-{offset + len(chunk) - 1}/{len(payload)}',
                           'X-File-Name': name, 'X-Token': broker.code,
                           'X-File-MD5': hashlib.md5(payload, usedforsecurity=False).hexdigest()}
    starts = [packet['params'] for _, _, packet in broker.sent if packet.get('method') == 1020]
    assert starts == [{'filename': name, 'storage_media': 'local',
                       'config': {'delay_video': False, 'printer_check': True, 'bedlevel_force': False,
                                  'print_layout': 'A', 'slot_map': [{'t': 0, 'canvas_id': 1, 'tray_id': 2}] if canvas else []}}]


@pytest.mark.parametrize('response,message', [((401, 0), 'access code'), ((403, 0), '403'),
                                              ((429, 0), '429'), ((200, 9004), '9004')])
def test_upload_refusal_is_retryable_without_a_start(sending, broker, response, message):
    from modules.printers.dispatch import NoStartMessage
    broker.responses.append(response)
    ok, reason = sending.send()
    assert not ok and isinstance(reason, NoStartMessage) and message in reason
    assert len(broker.puts) == 1 and 1020 not in broker.methods()
    assert sending.claim() is None


def test_lost_chunk_reply_fences_the_printer(sending, broker):
    sending.path.write_bytes(b'G90\n' * 300000)
    broker.responses.extend([(200, 0), TimeoutError()])
    assert sending.send() == (False, adapter.START_UNKNOWN)
    assert sending.claim() == 'uncertain'
    assert not sending.send()[0]
    assert len(broker.connections) == 1 and len(broker.puts) == 2 and 1020 not in broker.methods()


@pytest.mark.parametrize('status_code', [502, 504, 302, 204])
def test_unrecognized_final_put_response_fences_without_retry(sending, broker, status_code):
    broker.responses.append((status_code, 0))
    assert sending.send() == (False, adapter.START_UNKNOWN)
    assert sending.claim() == 'uncertain'
    assert not sending.send()[0]
    assert len(broker.connections) == len(broker.puts) == 1 and 1020 not in broker.methods()


def disable_sending(db):
    from modules.printers import support_levels
    from modules.printers.models import Printer
    support_levels.set_experimental_enabled(db, db.get(Printer, 59), None, 3, send_jobs=False)
    db.commit()


def test_disable_while_waiting_for_first_put_stops_upload(sending, broker, monkeypatch):
    from tests.support.elegoo_cc2 import UploadConnection
    response = UploadConnection.getresponse

    def revoke(connection):
        disable_sending(sending.db)
        return response(connection)

    monkeypatch.setattr(UploadConnection, 'getresponse', revoke)
    sending.path.write_bytes(b'G90\n' * 300000)
    ok, reason = sending.send()
    assert len(broker.puts) == 1 and broker.connections[0].closed
    assert not ok and 'is off' in reason and 1020 not in broker.methods()
    assert sending.claim() is None


def test_disable_at_final_tray_check_prevents_publish(sending, broker, monkeypatch):
    original = adapter.slot_map

    def revoke(canvas):
        disable_sending(sending.db)
        return original(canvas)

    monkeypatch.setattr(adapter, 'slot_map', revoke)
    ok, reason = sending.send()
    assert len(broker.puts) == 1 and 1020 not in broker.methods()
    assert not ok and 'is off' in reason and sending.claim() is None


def test_a_start_refused_before_it_is_queued_frees_the_printer(sending, broker, monkeypatch):
    from modules.printers import dispatch, elegoo_cc2_controls as controls
    from modules.printers.dispatch import NoStartMessage
    gate = dispatch._post_upload_gate

    def reconnect(before_start):
        allowed = gate(before_start)
        with controls.engine.begin() as conn:
            controls.put(conn, 'cc2_live:59', {**controls.get(conn, 'cc2_live:59'), 'session': 'reconnected'})
        return allowed

    monkeypatch.setattr(dispatch, '_post_upload_gate', reconnect)
    ok, reason = sending.send()
    assert len(broker.puts) == 1 and 1020 not in broker.methods()
    assert not ok and isinstance(reason, NoStartMessage) and sending.claim() is None


def test_unloaded_tray_in_spacing_returns_known_refusal(sending, broker):
    from modules.printers import elegoo_cc2_controls as controls
    from modules.printers.dispatch import NoStartMessage
    canvas = dict(active_canvas_id=0, active_tray_id=1, canvas_list=[{'canvas_id': 0}])
    broker.full['canvas_info'] = canvas
    sending.monitor.session.read(1002)
    broker.queue(lambda: sending.monitor.session.raw['canvas_info'].update(active_tray_id=-1))
    before = broker.now
    ok, reason = sending.send()
    assert len(broker.puts) == 1 and 1020 not in broker.methods()
    assert controls.get(sending.db, 'cc2_command:59')['error'] == adapter.NO_TRAY
    assert not ok and isinstance(reason, NoStartMessage) and reason == adapter.NO_TRAY
    assert broker.now - before < 5 and sending.claim() is None


@pytest.mark.parametrize('reply,observation', [(None, 'ours'), (1009, 'ours'), (None, 'idle'), (1021, 'other')])
def test_unconfirmed_start_watches_only_the_exact_job_and_never_replays(sending, broker, reply, observation):
    if reply is None:
        broker.ignored.add(1020)
    else:
        broker.codes[1020] = reply

    def observe(session):
        if observation != 'idle':
            name = broker.puts[0][0]['X-File-Name']
            broker.full.update(status(2, 2075))
            broker.full['print_status']['filename'] = name if observation == 'ours' else 'other.gcode'
            session.read(1002)
        broker.after_delivery = None

    broker.after_delivery = observe
    if observation == 'ours':
        assert sending.send() == (True, 'Print started')
        assert sending.claim() == 'accepted'
    else:
        assert sending.send() == (False, adapter.START_UNKNOWN)
        assert sending.claim() == 'uncertain'
        started = next(t for t, _, d in broker.sent if d.get('method') == 1020)
        assert broker.now - started >= 60 + (0 if reply else 10)
        assert not sending.send()[0]
    assert broker.methods().count(1020) == len(broker.puts) == 1


@pytest.mark.parametrize('case,message', [
    ('off', 'Experimental on this printer and is off'), ('auto', 'only accepts jobs you send yourself'),
    ('file', '.gcode'), ('multi', 'single-tool'), ('stale', adapter.NO_LIVE), ('offline', adapter.NO_LIVE),
    ('bom', 'single-tool'), ('busy', adapter.BUSY), ('fault', adapter.BUSY), ('tray', adapter.NO_TRAY),
])
def test_refusals_send_no_bytes(sending, broker, monkeypatch, case, message):
    from contextvars import ContextVar
    from sqlalchemy import text
    from modules.printers import dispatch, elegoo_cc2_controls as controls, support_levels
    from modules.printers.models import Printer
    db = sending.db
    if case == 'off':
        support_levels.set_experimental_enabled(db, db.get(Printer, 59), True, 3, send_jobs=False)
    elif case == 'auto':
        monkeypatch.setattr(dispatch, '_automatic', ContextVar('auto', default=True))
    elif case == 'file':
        renamed = sending.path.rename(sending.path.with_suffix('.bgcode'))
        db.execute(text('UPDATE print_files SET stored_path=:path WHERE id=52'), {'path': str(renamed)})
    elif case == 'multi':
        sending.path.write_bytes(b'; T1\nT0\nN20 t1*42\n')
    elif case == 'bom':
        sending.path.write_bytes(b'\xef\xbb\xbf  \tT1\nT0\n')
    elif case in ('stale', 'offline'):
        live = controls.get(db, 'cc2_live:59')
        live.update({'at': 0} if case == 'stale' else {'session': None})
        controls.put(db, 'cc2_live:59', live)
    else:
        if case == 'busy':
            broker.full['machine_status']['status'] = 5
        elif case == 'fault':
            broker.full['machine_status']['exception_status'] = [109]
        else:
            broker.full['canvas_info'] = dict(active_canvas_id=0, active_tray_id=-1, canvas_list=[{'canvas_id': 0}])
        sending.monitor.session.read(1002)
    db.commit()
    before = len(broker.sent)
    ok, reason = sending.send()
    assert not ok and message in reason
    assert not broker.connections and not broker.puts and len(broker.sent) == before


def test_upload_gate_rejection_prevents_mqtt_start(sending, broker):
    from modules.printers import dispatch
    ok, reason = dispatch._dispatch_elegoo_cc2(53, sending.path, 'test.gcode', dispatch._get_printer_info(59),
                                              before_start=lambda: False)
    assert not ok and 'Post-upload' in reason
    assert len(broker.puts) == 1 and 1020 not in broker.methods()


def test_cc2_upload_rejects_public_destination_before_connections(monkeypatch):
    from core import webhook_utils
    from modules.printers.adapters import elegoo_cc2_upload as transfer
    monkeypatch.setenv('ODIN_ITAR_MODE', '1')
    monkeypatch.setattr(webhook_utils, 'is_own_service_endpoint', lambda *a: False)
    monkeypatch.setattr(transfer, 'HTTPConnection', lambda *a, **k: pytest.fail('opened forbidden connection'))
    with pytest.raises(adapter.Refusal, match='no live connection'):
        transfer.upload(None, 1, '', 'test.gcode', {'ip': '8.8.8.8'}, {}, authorize=lambda: None)


def test_cc2_default_upload_code_and_address_binding(broker):
    from io import BytesIO
    from core.license_monitor import connection_fingerprint
    from modules.printers.adapters.elegoo_cc2_upload import upload, inspect_gcode
    creds = {'ip': 'fixture-host', 'access_code': ''}
    stream = BytesIO(b'T0\nG90\n')
    args = (stream, *inspect_gcode(stream), 'test.gcode', creds)
    with pytest.raises(adapter.Refusal):
        upload(*args, {'address': connection_fingerprint('192.0.2.18')}, authorize=lambda: None)
    assert not broker.connections
    upload(*args, {'address': connection_fingerprint('192.0.2.17')}, authorize=lambda: None)
    assert broker.puts[0][0]['X-Token'] == '123456'


@pytest.mark.parametrize('command', [b'T1', b'G90\rT2', b'(next) T1', b'M6 T1', b'N20 t1*42'])
def test_single_tool_scan_checks_the_whole_file(command):
    from io import BytesIO
    from modules.printers.adapters.elegoo_cc2_upload import inspect_gcode
    with pytest.raises(adapter.Refusal, match='single-tool'):
        inspect_gcode(BytesIO(b'T0\n; T1\nG90\n' + command + b'\n'))


def test_serial_locks_aliases_but_keeps_cc2_separate_from_bambu(sending):
    from core.dispatch_identity import build_identity
    from modules.printers.dispatch import _get_printer_info
    creds = _get_printer_info(59)
    identity = build_identity(creds, b'k' * 32)
    alias = build_identity(dict(creds, ip='other-host'), b'k' * 32)
    assert identity.target_key == alias.target_key and identity != alias
    assert identity.target_key != build_identity(dict(creds, api_type='bambu'), b'k' * 32).target_key
