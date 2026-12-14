import json
from copy import deepcopy

import pytest

from modules.printers.adapters import elegoo_cc2 as adapter
from modules.printers.parsing import elegoo_cc2 as parser
from tests.support.printer_probe import probe_unsaved_printer
from tests.support.elegoo_cc2 import Replay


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
