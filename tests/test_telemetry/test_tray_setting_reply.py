import json
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest
from modules.printers.telemetry.bambu.tray_setting import NOT_IDLE, TraySettingAdapter, read_tags, set_tray
from tests.test_telemetry.test_telemetry_command_adapter import FakeMqttClient, config

PUSHALL = {'pushing': {'sequence_id': '0', 'command': 'pushall'}}


def report(fake, packet, retain=False):
    fake.on_message(fake, None, SimpleNamespace(retain=retain, payload=json.dumps({'print': packet})))


@pytest.fixture
def client(config, monkeypatch):
    fake = FakeMqttClient()
    fake.answer_status = lambda: report(fake, {'gcode_state': 'IDLE'})
    publish = fake.publish.side_effect

    def respond(topic, encoded):
        sent = publish(topic, encoded)
        if json.loads(encoded) == PUSHALL:
            fake.answer_status()
        return sent

    fake.publish.side_effect = respond
    fake.subscribe = MagicMock(side_effect=lambda *args: fake.on_subscribe(fake, None, 1, [0]))
    fake.loop_start.side_effect = lambda: fake.on_connect(fake, None, {}, 0)
    monkeypatch.setattr(TraySettingAdapter, '_client_factory', staticmethod(lambda: fake))
    monkeypatch.setattr('core.webhook_utils.device_connect_ip', lambda host, port: host)
    return fake


def reply(fake, **fields):
    fake.on_message(fake, None, SimpleNamespace(retain=False, payload=json.dumps({'print': {
        'command':'ams_filament_setting', 'ams_id':2, 'tray_id':1, 'result':'success', 'reason':None, **fields}})))


@pytest.mark.parametrize('result,reason', [('success', None), ('fail','busy')])
def test_waits_for_matching_printer_reply_and_closes(config, client, result, reason):
    original = client.publish.side_effect
    def publish(*args):
        sent = original(*args)
        reply(client, ams_id=0, result='wrong')
        reply(client, result=result, reason=reason)
        return sent
    client.publish.side_effect = publish
    assert set_tray(config, 2, 1, 'GFG02','PETG','FFFFFF',230,260,timeout=.1) == {'result':result,'reason':reason}
    assert [(topic, json.loads(raw)) for topic, raw in client.publishes] == [(config.topic_request, {'print': {
        'sequence_id': '0', 'command': 'ams_filament_setting', 'ams_id': 2, 'tray_id': 1,
        'tray_info_idx': 'GFG02', 'tray_color': 'FFFFFFFF', 'nozzle_temp_min': 230,
        'nozzle_temp_max': 260, 'tray_type': 'PETG', 'setting_id': '',
    }})]
    client.disconnect.assert_called_once()
    client.loop_stop.assert_called_once()


def test_broker_ack_without_printer_reply_times_out(config, client):
    assert set_tray(config, 2, 1, 'GFG02','PETG','FFFFFF',230,260,timeout=.001) == {'result':None,'reason':'reply_timeout'}
    client.disconnect.assert_called_once()


def test_no_subscription_ack_never_publishes(config, client):
    client.subscribe.side_effect = None
    assert set_tray(config, 2, 1, 'GFG02','PETG','FFFFFF',230,260,timeout=.001)['reason'] == 'subscription_timeout'
    client.publish.assert_not_called()


def test_retained_and_malformed_reply_are_ignored(config):
    adapter = TraySettingAdapter(config)
    adapter.target = (2, 1)
    for payload in ('bad', '[]', '{"print":null}', json.dumps({'print': {'command':'ams_filament_setting','ams_id':2,'tray_id':1,'result':'success'}})):
        adapter._on_message(None,None,SimpleNamespace(payload=payload,retain=True))
    assert not adapter.replied.is_set()


def test_rejected_subscription_never_publishes(config, client):
    client.subscribe.side_effect = lambda *args: client.on_subscribe(client,None,1,[128])
    assert set_tray(config,2,1,'GFG02','PETG','FFFFFF',230,260,timeout=.001)['reason'] == 'subscription_timeout'
    client.publish.assert_not_called()


@pytest.mark.parametrize('state', ['RUNNING', 'PAUSED', 'IDLE', 'FINISH'])
def test_tag_read_asks_for_live_state_before_recheck(config, client, state):
    events = []

    def answer():
        events.append('status')
        report(client, {'gcode_state': state})

    client.answer_status = answer
    original = client.publish.side_effect

    def publish(topic, encoded):
        sent = original(topic, encoded)
        if 'print' in json.loads(encoded):
            events.append('tag')
            report(client, {**json.loads(encoded)['print'], 'result': 'success'})
        return sent

    client.publish.side_effect = publish
    slots = read_tags(config, {1: (0, 0), 2: (0, 1)}, lambda: events.append('recheck'), timeout=.1)
    packets = [json.loads(raw) for _, raw in client.publishes]
    assert packets[0] == PUSHALL
    if state in ('RUNNING', 'PAUSED'):
        assert packets == [PUSHALL]
        assert slots == [dict(slot_number=n, result='refused', reason=NOT_IDLE) for n in (1, 2)]
        assert events == ['status']
    else:
        assert [p['print']['command'] for p in packets[1:]] == ['ams_get_rfid'] * 2
        assert [slot['result'] for slot in slots] == ['accepted', 'accepted']
        assert events == ['status', 'recheck', 'tag', 'tag']


@pytest.mark.parametrize('timeout,limit', [(15, 5), (2, 2)])
def test_late_status_cannot_extend_the_budget(config, client, monkeypatch, timeout, limit):
    from modules.printers.telemetry.bambu import tray_setting
    clock = [0]
    monkeypatch.setattr(tray_setting, 'time', SimpleNamespace(monotonic=lambda: clock[0]))

    def answer():
        clock[0] = limit + .01
        report(client, {'gcode_state': 'IDLE'})

    client.answer_status = answer
    recheck = MagicMock(return_value=None)
    slots = read_tags(config, {1: (0, 0)}, recheck, timeout=timeout)
    assert [json.loads(raw) for _, raw in client.publishes] == [PUSHALL]
    assert slots[0]['result'] == 'no_answer'
    recheck.assert_not_called()


@pytest.mark.parametrize('case', ['silent', 'retained', 'stateless', 'non_string', 'early', 'disconnect', 'failed'])
def test_tag_read_cannot_use_missing_or_stale_state(config, client, case):
    def answer():
        if case == 'retained':
            report(client, {'gcode_state': 'IDLE'}, retain=True)
        elif case == 'stateless':
            report(client, {'command': 'push_status'})
        elif case == 'non_string':
            report(client, {'gcode_state': None})
        elif case == 'disconnect':
            client.on_disconnect(client, None, 1)
            client.on_connect(client, None, {}, 0)
            report(client, {'gcode_state': 'IDLE'})

    client.answer_status = answer
    if case == 'early':
        subscribe = client.subscribe.side_effect

        def early(*args):
            subscribe(*args)
            report(client, {'gcode_state': 'IDLE'})

        client.subscribe.side_effect = early
    if case == 'failed':
        original = client.publish.side_effect

        def fail(*args):
            sent = original(*args)
            sent.rc = 1
            return sent

        client.publish.side_effect = fail
    recheck = MagicMock(return_value=None)
    slots = read_tags(config, {1: (0, 0), 2: (0, 1)}, recheck, timeout=.03)
    assert [json.loads(raw) for _, raw in client.publishes] == [PUSHALL]
    assert [slot['result'] for slot in slots] == ['no_answer', 'no_answer']
    recheck.assert_not_called()


@pytest.mark.parametrize('tags', [False, True])
def test_disconnect_and_reconnect_before_suback_never_publishes(config, client, tags):
    def reconnect(*args):
        client.on_disconnect(client, None, 1)
        client.subscribe.side_effect = lambda *args: client.on_subscribe(client, None, 2, [0])
        client.on_connect(client, None, {}, 0)

    client.subscribe.side_effect = reconnect
    if tags:
        recheck = MagicMock(return_value=None)
        assert read_tags(config, {1: (0, 0)}, recheck, timeout=.1)[0]['result'] == 'no_answer'
        recheck.assert_not_called()
    else:
        assert set_tray(config, 2, 1, 'GFG02', 'PETG', 'FFFFFF', 230, 260, timeout=.1) == {
            'result': None, 'reason': 'subscription_timeout'}
    client.publish.assert_not_called()
    client.loop_stop.assert_called_once()


@pytest.mark.parametrize('failure', ['publish', 'exchange', 'sender'])
def test_tray_exception_is_transport_failure(config, client, monkeypatch, failure):
    if failure == 'publish':
        client.publish.side_effect = RuntimeError()
    else:
        method = 'exchange' if failure == 'exchange' else 'set_ams_filament'
        monkeypatch.setattr(TraySettingAdapter, method, MagicMock(side_effect=RuntimeError()))
    assert set_tray(config, 2, 1, 'GFG02', 'PETG', 'FFFFFF', 230, 260, timeout=.1) == {
        'result': None, 'reason': 'transport_failed'}
    client.loop_stop.assert_called_once()


@pytest.mark.parametrize('failure', ['publish', 'exchange', 'sender', 'pushall'])
def test_tag_exception_stops_batch_and_preserves_prior_answers(config, client, monkeypatch, failure):
    original = client.publish.side_effect

    def publish(topic, encoded):
        packet = json.loads(encoded).get('print')
        if failure == 'pushall' or (packet and packet['slot_id'] == 1):
            raise RuntimeError()
        sent = original(topic, encoded)
        if packet:
            report(client, {**packet, 'result': 'success'})
        return sent

    client.publish.side_effect = publish
    if failure in ('exchange', 'sender'):
        method = 'exchange' if failure == 'exchange' else 'refresh_ams_rfid'
        send = getattr(TraySettingAdapter, method)

        def fail_second(adapter, *args, **kwargs):
            if len(client.publishes) == 2:
                raise RuntimeError()
            return send(adapter, *args, **kwargs)

        monkeypatch.setattr(TraySettingAdapter, method, fail_second)
    slots = read_tags(config, {1: (0, 0), 2: (0, 1), 3: (0, 2)}, lambda: None, timeout=.1)
    first = 'no_answer' if failure == 'pushall' else 'accepted'
    assert [slot['result'] for slot in slots] == [first, 'no_answer', 'no_answer']
    assert client.publish.call_count == {'pushall': 1, 'publish': 3, 'exchange': 2, 'sender': 2}[failure]
    client.loop_stop.assert_called_once()


@pytest.mark.parametrize('change', [
    {'sequence_id': '0'}, {'ams_id': 3}, {'slot_id': 0}, {'command': 'ams_filament_setting'},
    {'retain': True}, {'result': None}, {},
])
def test_tag_read_needs_a_fresh_matching_answer(config, client, change):
    original = client.publish.side_effect

    def publish(topic, encoded):
        sent = original(topic, encoded)
        if change and json.loads(encoded) != PUSHALL:
            packet = {**json.loads(encoded)['print'], 'result': 'success', **change}
            client.on_message(client, None, SimpleNamespace(retain=change.get('retain', False),
                              payload=json.dumps({'print': packet})))
        return sent

    client.publish.side_effect = publish
    slots = read_tags(config, {2: (0, 1)}, lambda: None, timeout=.03)
    assert slots == [dict(slot_number=2, result='no_answer', reason='The printer did not answer.')]
    assert len(client.publishes) == 2
    assert json.loads(client.publishes[0][1]) == PUSHALL
    assert json.loads(client.publishes[1][1])['print']['command'] == 'ams_get_rfid'
    client.disconnect.assert_called_once()


def test_tag_connection_failure_closes_without_publishing(config, client):
    client.connect.side_effect = OSError()
    slots = read_tags(config, {1: (0, 0), 2: (0, 1)}, lambda: None)
    assert [slot['result'] for slot in slots] == ['no_answer', 'no_answer']
    client.publish.assert_not_called()
    client.disconnect.assert_called_once()


def test_lost_first_reply_leaves_time_for_next_slot_and_late_reply_cannot_confirm_it(config, client):
    original = client.publish.side_effect

    def publish(topic, encoded):
        sent = original(topic, encoded)
        if len(client.publishes) == 3:
            for (_, raw), result in zip(client.publishes[1:], ['fail', 'success']):
                packet = json.loads(raw)['print']
                # Some reports only echo the command and sequence.
                payload = {'print': dict(command=packet['command'], sequence_id=packet['sequence_id'], result=result)}
                client.on_message(client, None, SimpleNamespace(payload=json.dumps(payload)))
        return sent

    client.publish.side_effect = publish
    slots = read_tags(config, {1: (0, 0), 2: (0, 1)}, lambda: None, timeout=.2)
    assert [s['result'] for s in slots] == ['no_answer', 'accepted']


def test_tag_batch_cannot_resume_after_a_disconnect(config, client):
    original = client.publish.side_effect

    def publish(topic, encoded):
        sent = original(topic, encoded)
        if json.loads(encoded) == PUSHALL:
            return sent
        client.on_disconnect(client, None, 1)
        client.on_connect(client, None, {}, 0)
        return sent

    client.publish.side_effect = publish
    slots = read_tags(config, {1: (0, 0), 2: (0, 1)}, lambda: None, timeout=.2)
    assert len(client.publishes) == 2
    assert json.loads(client.publishes[0][1]) == PUSHALL
    assert json.loads(client.publishes[1][1])['print']['command'] == 'ams_get_rfid'
    assert [s['result'] for s in slots] == ['no_answer', 'no_answer']
