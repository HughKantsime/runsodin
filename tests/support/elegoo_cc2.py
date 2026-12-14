"""In-memory MQTT broker with a virtual clock and CC2 capture-shaped responses."""
import json
from copy import deepcopy
from types import SimpleNamespace

from modules.printers.adapters.elegoo_cc2 import Session

FULL = {'gcode_move': {'extruder': 0, 'speed_mode': 1, 'x': 52.5}, 'tool_head': {'homed_axes': ''},
        'extruder': {'target': 0, 'temperature': 22}, 'heater_bed': {'target': 0, 'temperature': 18},
        'machine_status': {'exception_status': [], 'progress': 99, 'status': 1, 'sub_status': 0},
        'print_status': {'current_layer': 250, 'filename': 'sample.gcode', 'print_duration': 3699,
                         'remaining_time_sec': 34, 'state': 'complete', 'total_duration': 3828, 'uuid': 'sample-job'},
        'ztemperature_sensor': {'temperature': 18}}


class Replay:
    def __init__(self, monkeypatch):
        self.now = 0.
        self.sent, self.sessions, self.pins = [], [], []
        self.connections, self.puts, self.responses = [], [], []
        self.inbox = []
        self.register = 'ok'
        self.connack = 0
        self.pong = True
        self.attrs = {'machine_model': 'Reported model', 'firmware_version': '02.01.00.00'}
        self.full = deepcopy(FULL)
        self.codes = {}
        self.ignored = set()
        self.wrong_id = False
        self.on_command = None
        self.serial, self.code = 'fixture-serial', 'fixture-access'
        def pin(host, port):
            self.pins.append((host, port))
            return '192.0.2.17'
        monkeypatch.setattr('modules.printers.adapters.elegoo_cc2.device_connect_ip', pin)
        monkeypatch.setattr('modules.printers.adapters.elegoo_cc2_upload.device_connect_ip', pin)
        monkeypatch.setattr('modules.printers.adapters.elegoo_cc2_upload.HTTPConnection',
                            lambda *a, **kw: UploadConnection(self, *a, **kw))

    def session(self, **kwargs):
        return Session('fixture-host', self.serial, self.code, factory=self.client, clock=lambda: self.now, slot_factory=None, **kwargs)

    def client(self, version, **settings):
        assert settings['clean_session'] and not settings['reconnect_on_failure']
        assert int(settings['protocol']) == 4
        self.settings = settings
        self.sessions.append(settings['client_id'])
        return self

    def username_pw_set(self, name, code):
        assert name == 'elegoo'
        self.password = code

    def connect(self, address, port, keepalive):
        assert (address, port, keepalive) == ('192.0.2.17', 1883, 60)
        self.queue(lambda: self.on_connect(self, None, None, self.connack, None))

    def subscribe(self, topics):
        assert [q for _, q in topics] == [1, 1, 1]
        self.reg, self.reply, self.status = [name for name, _ in topics]
        self.queue(lambda: self.on_subscribe(self, None, 7, [1, 1, 1], None))
        return 0, 7

    def queue(self, callback, delay=0):
        self.inbox.append((self.now + delay, callback))

    def message(self, topic, packet, delay=0):
        msg = SimpleNamespace(topic=topic, payload=json.dumps(packet).encode(), retain=False)
        self.queue(lambda: self.on_message(self, None, msg), delay)

    def publish(self, topic, payload, qos, retain):
        assert qos == 1 and retain is False
        data = json.loads(payload)
        self.sent.append((self.now, topic, data))
        if topic.endswith('/api_register'):
            assert data['client_id'] == self.sessions[-1]
            assert self.reg.endswith('/' + data['request_id'] + '/register_response')
            self.message(self.reg, {'client_id': data['client_id'], 'error': self.register})
        elif data == {'type': 'PING'}:
            if self.pong:
                self.message(self.reply, {'type': 'PONG'})
        else:
            method = data['method']
            assert topic.endswith('/' + self.sessions[-1] + '/api_request')
            if method != 1020:
                assert method in (1001, 1002, 1021, 1022, 1023) and data['params'] == {}
            if method not in self.ignored:
                extra = self.attrs if method == 1001 else self.full if method == 1002 else {}
                self.message(self.reply, {'method': method, 'id': data['id'] + int(self.wrong_id),
                                          'result': dict(extra, error_code=self.codes.get(method, 0))})
            if method >= 1020 and self.on_command:
                self.on_command()
        return SimpleNamespace(rc=0, is_published=lambda: True)

    def loop(self, timeout):
        self.now += timeout
        for item in sorted(self.inbox, key=lambda item: item[0]):
            if item[0] <= self.now:
                self.inbox.remove(item)
                item[1]()
        return 0

    def disconnect(self):
        self.inbox.clear()

    def methods(self):
        return [d['method'] for _, _, d in self.sent if 'method' in d]

    def establish_push_baseline(self, session, ident=0):
        self.message(session.status_topic, {'id': ident, 'method': 6000, 'result': {}})
        session.poll()


class UploadConnection:
    def __init__(self, broker, ip, port, timeout):
        assert (ip, port) == ('192.0.2.17', 80) and timeout > 0
        self.broker = broker
        self.closed = False

    def connect(self):
        assert self.auto_open is False
        self.broker.connections.append(self)

    def request(self, method, path, body, headers):
        assert (method, path) == ('PUT', '/upload') and not self.closed
        self.broker.puts.append((dict(headers), body))

    def getresponse(self):
        from contextlib import nullcontext
        reply = self.broker.responses.pop(0) if self.broker.responses else (200, 0)
        if isinstance(reply, Exception):
            raise reply
        status, code = reply
        body = json.dumps({'error_code': code, 'offset': -1}).encode()
        return nullcontext(SimpleNamespace(status=status, length=0, read=lambda n: body[:n]))

    def close(self):
        self.closed = True
