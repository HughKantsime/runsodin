import json
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest
from modules.printers.telemetry.bambu.tray_setting import TraySettingAdapter, set_tray
from tests.test_telemetry.test_telemetry_command_adapter import FakeMqttClient, config


@pytest.fixture
def client(config, monkeypatch):
    fake = FakeMqttClient()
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


@pytest.mark.parametrize('change', [
    {'sequence_id': '0'}, {'ams_id': 3}, {'slot_id': 0}, {'command': 'ams_filament_setting'},
    {'retain': True}, {'result': None}, {},
])
def test_tag_read_needs_a_fresh_matching_answer(config, client, change):
    from modules.printers.telemetry.bambu.tray_setting import read_tags
    original = client.publish.side_effect

    def publish(topic, encoded):
        sent = original(topic, encoded)
        if change:
            packet = {**json.loads(encoded)['print'], 'result': 'success', **change}
            client.on_message(client, None, SimpleNamespace(retain=change.get('retain', False),
                              payload=json.dumps({'print': packet})))
        return sent

    client.publish.side_effect = publish
    slots = read_tags(config, {2: (0, 1)}, lambda: None, timeout=.03)
    assert slots == [dict(slot_number=2, result='no_answer', reason='The printer did not answer.')]
    assert len(client.publishes) == 1
    client.disconnect.assert_called_once()


def test_tag_connection_failure_closes_without_publishing(config, client):
    from modules.printers.telemetry.bambu.tray_setting import read_tags
    client.connect.side_effect = OSError()
    slots = read_tags(config, {1: (0, 0), 2: (0, 1)}, lambda: None)
    assert [slot['result'] for slot in slots] == ['no_answer', 'no_answer']
    client.publish.assert_not_called()
    client.disconnect.assert_called_once()


def test_lost_first_reply_leaves_time_for_next_slot_and_late_reply_cannot_confirm_it(config, client):
    from modules.printers.telemetry.bambu.tray_setting import read_tags
    original = client.publish.side_effect

    def publish(topic, encoded):
        sent = original(topic, encoded)
        if len(client.publishes) == 2:
            for (_, raw), result in zip(client.publishes, ['fail', 'success']):
                packet = json.loads(raw)['print']
                # Some reports only echo the command and sequence.
                payload = {'print': dict(command=packet['command'], sequence_id=packet['sequence_id'], result=result)}
                client.on_message(client, None, SimpleNamespace(payload=json.dumps(payload)))
        return sent

    client.publish.side_effect = publish
    slots = read_tags(config, {1: (0, 0), 2: (0, 1)}, lambda: None, timeout=.2)
    assert [s['result'] for s in slots] == ['no_answer', 'accepted']


def test_tag_batch_cannot_resume_after_a_disconnect(config, client):
    from modules.printers.telemetry.bambu.tray_setting import read_tags
    original = client.publish.side_effect

    def publish(topic, encoded):
        sent = original(topic, encoded)
        client.on_disconnect(client, None, 1)
        client.on_connect(client, None, {}, 0)
        return sent

    client.publish.side_effect = publish
    slots = read_tags(config, {1: (0, 0), 2: (0, 1)}, lambda: None, timeout=.2)
    assert len(client.publishes) == 1
    assert [s['result'] for s in slots] == ['no_answer', 'no_answer']
