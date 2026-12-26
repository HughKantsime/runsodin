"""Experimental Elegoo MQTT LAN session. A single owner pumps Paho and serializes all requests."""
from copy import deepcopy
import json
import re
import threading
import time
import uuid

import paho.mqtt.client as mqtt

from core.printer_presence import bed_reading
from core.webhook_utils import device_connect_ip
from modules.printers.elegoo_cc2_store import RequestSlot
from modules.printers.connection_reasons import AUTH, UNKNOWN, failed, reason_for_exception
from modules.printers.parsing.elegoo_cc2 import classify, merge, normalize, obj, slot_map

LIMIT = 65536
SPACING = 2
STATUS_REFRESH_INTERVAL = 10
STATUS_MAX_AGE = 20
START_TIMEOUT = 10
START_UNKNOWN = ("ODIN could not confirm whether the printer started this job. "
                 "Check the printer, then resolve it under Dispatch recovery before sending again.")
NO_LIVE = "ODIN has no live connection to the printer. Check LAN Only and free a connection slot."
BUSY = "The printer is busy or reports a fault."
NO_TRAY = "Load the filament on the printer first."
RESUME_WAIT = 135
NO_SLOT = "The printer has no free connection slot. Close the Elegoo slicer or another tool and try again."
NO_ANSWER = "The printer did not answer. Check its address, serial number and LAN Only setting."
UNCONFIRMED = "The printer did not confirm the request. Check the printer before trying again."
ACTIONS = {'pause': (1021, ('PRINTING',)), 'stop': (1022, ('PRINTING', 'PAUSED', 'RESUMING')),
           'resume': (1023, ('PAUSED',))}
ERRORS = {109: 'Filament ran out', 1000: 'Access code rejected', 1001: 'Unknown command',
          1003: 'Invalid parameter', 1009: 'Printer busy', 1010: 'Printer is not printing',
          1014: 'Invalid print file', 1017: 'USB drive missing', 1021: 'Print file missing',
          1026: 'Bed levelling data missing'}


class Refusal(Exception):
    def __init__(self, message, reason='unknown'):
        super().__init__(message)
        self.reason = reason


def credentials(serial, code):
    if not isinstance(serial, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', serial):
        raise Refusal('Enter the serial number from the printer.')
    # 127 bytes of plaintext fit the existing 255-character Fernet column.
    if not isinstance(code, str) or len((serial + '|' + code).encode()) > 127:
        raise Refusal('The printer access code is too long.')
    return serial, code


class _Client(mqtt.Client):
    # Both private hooks and _in_packet are from paho-mqtt 2.1.0.
    def _get_proxy(self):
        # A device destination is pinned to a directly connected IP.
        return None

    def _sock_recv(self, size):
        # Paho 2.1 has no MQTT 3 size setting. Limit even fragmented packets before buffering.
        if self._in_packet['remaining_length'] > LIMIT + 512:
            raise OSError('Printer packet too large')
        return super()._sock_recv(size)


class Session:
    def __init__(self, host, serial, code='', *, factory=_Client, clock=time.monotonic, observe=None, slot_factory=RequestSlot):
        self.serial, self.code = credentials(serial, code)
        self.host, self.factory, self.clock, self.observe = host, factory, clock, observe
        self.slot_factory = slot_factory
        self.client = None
        self.bed_reading = None
        self.refresh_failure = None
        self.sequence = 0
        self.request_lock = threading.Lock()

    def open(self, *, probe=False):
        self.close()
        self.client_id = 'odin_' + uuid.uuid4().hex[:16]
        root = f'elegoo/{self.serial}'
        self.register_topic = root + '/api_register'
        self.register_reply = f'{root}/{self.client_id}_req/register_response'
        self.request_topic = f'{root}/{self.client_id}/api_request'
        self.reply_topic = f'{root}/{self.client_id}/api_response'
        self.status_topic = root + '/api_status'
        self.raw, self.attributes = {}, {}
        self.pending = {}
        self.registration = self.last_push = None
        self.ping_failures = 0
        self.slot_held = False
        self.refresh = self.attributes_changed = self.seeded = self.registered = False
        self.last_status = self.last_refresh_attempt = self.last_send = float('-inf')
        self.connected = self.subscribed = False
        self.failure = None
        try:
            self.ip = ip = device_connect_ip(self.host, 1883)
            self.wire_slot = self.slot_factory(ip) if self.slot_factory else None
            c = self.client = self.factory(mqtt.CallbackAPIVersion.VERSION2, client_id=self.client_id,
                                           clean_session=True, protocol=mqtt.MQTTv311, reconnect_on_failure=False)
            c.connect_timeout = 3
            c.username_pw_set('elegoo', self.code or '123456')
            c.on_connect = self._connected
            c.on_subscribe = self._subscribed
            c.on_message = lambda _, __, msg: self.receive(msg.topic, msg.payload, msg.retain)
            c.connect(ip, 1883, keepalive=60)
            self._wait(lambda: self.connected, 3)
            rc, self.sub_mid = c.subscribe([(t, 1) for t in (self.register_reply, self.reply_topic, self.status_topic)])
            if rc:
                raise Refusal(NO_ANSWER)
            self._wait(lambda: self.subscribed, 3)
            self._publish(self.register_topic, {'client_id': self.client_id, 'request_id': self.client_id + '_req'})
            self._wait(lambda: self.registration is not None, 3)
            if self.registration != 'ok':
                if 'too many clients' in self.registration.lower():
                    raise Refusal(NO_SLOT, 'no_free_slot')
                raise Refusal('The printer refused registration. Check the serial number and turn on LAN Only.')
            self.registered = True
            self.last_pong = self.last_ping = self.clock()
            self.read(1001)
            if not probe:
                self.read(1002)
        except Exception:
            self.close()
            raise

    def _connected(self, client, data, flags, reason, properties):
        if reason == 0:
            self.connected = True
        elif getattr(reason, 'value', reason) in (4, 5, 134, 135):
            self.failure = Refusal('The printer rejected the access code. Check it on the LAN Only screen.', 'auth')
        else:
            self.failure = Refusal(NO_ANSWER)

    def _subscribed(self, client, data, mid, reasons, properties):
        self.subscribed = mid == self.sub_mid and len(reasons) == 3 and all(r in (0, 1) for r in reasons)

    def _publish(self, topic, body):
        message = self.client.publish(topic, json.dumps(body), qos=1, retain=False)
        if message.rc:
            raise Refusal(NO_ANSWER)
        return message

    def receive(self, topic, payload, retained=False):
        if retained or len(payload) > LIMIT or topic not in (self.reply_topic, self.register_reply, self.status_topic):
            return
        try:
            packet = json.loads(payload)
            if not isinstance(packet, dict):
                return
            if topic == self.register_reply:
                if packet.get('client_id') == self.client_id and isinstance(packet.get('error'), str):
                    self.registration = packet['error']
                return
            if not self.registered:
                return
            method, ident, result = packet.get('method'), packet.get('id'), packet.get('result')
            if topic == self.reply_topic and packet.get('type') == 'PONG':
                self.last_pong = self.clock()
                return
            if type(ident) != int or type(method) != int:
                return
            if topic == self.status_topic and method == 6008:
                self.attributes_changed = True
                return
            if not isinstance(result, dict):
                return
            if topic == self.reply_topic:
                if (method, ident) in self.pending:
                    self.pending[method, ident] = result
                    if type(result.get('error_code')) == int and result['error_code'] == 0:
                        if method == 1002:
                            self.raw = normalize(result)
                            self.seeded, self.refresh = True, False
                            self._observed(result)
                        elif method == 1001:
                            self.attributes = result
                return
            if method == 6000 and self.seeded and ident != self.last_push:
                # The seed has no push id. Anchor the sequence with one more full read.
                gap = self.last_push is None or ident != self.last_push + 1
                self.last_push = ident
                self.refresh |= gap
                if not self.refresh:
                    merged = deepcopy(self.raw)
                    merge(merged, normalize(result))
                    if len(json.dumps(merged)) > LIMIT:
                        self.raw, self.refresh = {}, True
                    else:
                        self.raw = merged
                        self._observed(result)
        except (UnicodeError, ValueError, RecursionError):
            return

    def _observed(self, report):
        heater = obj(report.get('heater_bed'))
        if 'temperature' in heater:
            self.bed_reading = bed_reading(heater['temperature'])
        self.last_status = self.clock()
        if self.observe:
            self.observe(self.raw)

    def _check_slot(self):
        if self.slot_held and not self.wire_slot.renew():
            raise Refusal('The printer request slot expired.')

    def pump(self, seconds=0.25):
        self._check_slot()
        if self.client.loop(timeout=seconds) and not self.failure:
            self.failure = Refusal(NO_ANSWER)
        if self.failure:
            raise self.failure
        now = self.clock()
        if self.registered:
            if now - self.last_pong >= 65:
                self.failure = Refusal('The printer stopped answering its connection check.')
                raise self.failure
            if now - self.last_ping >= 10:
                self.last_ping = now
                try:
                    self._publish(self.request_topic, {'type': 'PING'})
                    self.ping_failures = 0
                except Refusal as exc:
                    self.ping_failures += 1
                    if self.ping_failures >= 3:
                        self.failure = exc
                        raise

    def _wait(self, predicate, seconds, timeout=NO_ANSWER):
        end = self.clock() + seconds
        while not predicate():
            left = end - self.clock()
            if left <= 0:
                raise Refusal(timeout)
            self.pump(min(0.25, left))

    def _request(self, method, action=None, authorize=None, params=None):
        if not self.request_lock.acquire(blocking=False):
            raise Refusal('Another printer request is still in progress.')
        try:
            if self.wire_slot is not None:
                self._wait(self.wire_slot.acquire, 4, 'Another request is using this printer.')
                self.slot_held = True
            try:
                self._exchange(method, action, authorize, params=params)
            finally:
                if self.wire_slot is not None:
                    self.slot_held = False
                    self.wire_slot.release(SPACING)
        finally:
            self.request_lock.release()

    def _exchange(self, method, action, authorize, *, timeout=3, params=None):
        self._wait(lambda: self.clock() - self.last_send >= SPACING, SPACING + 1)
        if authorize and method != 1020:
            authorize()
        self._check_slot()
        if method == 1020:
            if self.refresh or not self.seeded or self.clock() - self.last_status > STATUS_MAX_AGE:
                raise Refusal(NO_LIVE)
            if classify(self.raw) not in ('IDLE', 'FINISHED', 'CANCELLED'):
                raise Refusal(BUSY)
            if slot_map(self.raw.get('canvas_info')) != params['config']['slot_map']:
                raise Refusal(NO_TRAY)
            timeout = START_TIMEOUT
        if action and (self.refresh or not self.seeded or self.clock() - self.last_status > STATUS_MAX_AGE
                       or classify(self.raw) not in ACTIONS[action][1]):
            raise Refusal('The current printer state does not allow this control.')
        self.sequence += 1
        key = method, self.sequence
        self.pending[key] = None

        def publish():
            self.last_send = self.clock()
            return self._publish(self.request_topic, {'method': method, 'id': self.sequence, 'params': params or {}})

        try:
            written = authorize(publish) if method == 1020 else publish()
            if action == 'resume':
                job_id = obj(self.raw.get('print_status')).get('uuid')
                deadline = self.last_send + RESUME_WAIT

                def resumed():
                    reply = self.pending[key]
                    if reply is not None and reply.get('error_code') != 0:
                        return True
                    # A status read shares the resume's slot. Keep the command id
                    # registered so a late refusal still wins during the read.
                    now = self.clock()
                    needs_status = self.refresh or now - self.last_status >= STATUS_REFRESH_INTERVAL
                    if needs_status and now - self.last_send >= SPACING and now < deadline:
                        try:
                            self._exchange(1002, None, None, timeout=min(3, deadline - now))
                        except Refusal:
                            if self.failure:
                                raise
                        reply = self.pending[key]
                        if reply is not None and reply.get('error_code') != 0:
                            return True
                    same_job = not job_id or obj(self.raw.get('print_status')).get('uuid') == job_id
                    return (written.is_published() and same_job and not self.refresh
                            and classify(self.raw) in ('RESUMING', 'PRINTING'))
                self._wait(resumed, RESUME_WAIT, UNCONFIRMED)
            else:
                self._wait(lambda: self.pending[key] is not None, timeout, UNCONFIRMED if action else NO_ANSWER)
            reply = self.pending[key]
            if reply is not None:
                code = reply.get('error_code')
                if type(code) != int:
                    raise Refusal(UNCONFIRMED)
                if code:
                    raise Refusal(f"The printer refused the request ({ERRORS.get(code, code)}).",
                                  AUTH if code == 1000 else UNKNOWN)
        finally:
            del self.pending[key]

    def read(self, method):
        if method not in (1001, 1002):
            raise ValueError('Unknown status request')
        self._request(method)

    def poll(self):
        self.refresh_failure = None
        self.pump()
        if self.refresh:
            self.read(1002)
        elif self.seeded and self.clock() - max(self.last_status, self.last_refresh_attempt) >= STATUS_REFRESH_INTERVAL:
            self.last_refresh_attempt = self.clock()
            try:
                self.read(1002)
            except Refusal as exc:
                # A missed status reply is retriable. Transport and heartbeat failures end the session.
                if self.failure:
                    raise
                self.refresh_failure = exc.reason
        if self.attributes_changed:
            self.attributes_changed = False
            self.read(1001)

    def start(self, filename, slots, authorize):
        config = dict(delay_video=False, printer_check=True, bedlevel_force=False, print_layout='A', slot_map=slots)
        self._request(1020, authorize=authorize, params=dict(storage_media='local', filename=filename, config=config))

    def control(self, action, authorize=None):
        self._request(ACTIONS[action][0], action, authorize)

    def identity(self):
        info = self.attributes
        model = info.get('machine_model') or obj(info.get('machine_info')).get('machine_model')
        version = (info.get('firmware_version') or info.get('version') or obj(info.get('machine_info')).get('firmware_version')
                   or obj(info.get('software_version')).get('ota_version'))
        return (model if isinstance(model, str) and len(model) <= 100 else None,
                version if isinstance(version, str) and re.fullmatch(r'[vV]?[0-9]+(?:\.[0-9]+){1,4}', version)
                and version not in (self.code, self.serial, self.host) else None)

    def close(self):
        if self.client is not None:
            try:
                self.client.disconnect()
            finally:
                self.client = None


def test_connection(host, serial, code):
    try:
        session = Session(host, serial, code or '')
        try:
            session.open(probe=True)
            model, firmware = session.identity()
            detail = ', '.join(filter(None, [model, f'Firmware {firmware}' if firmware else None]))
            return dict(success=True, state='connected', model=model, firmware=firmware,
                        detail=detail or 'The printer did not report its model or firmware.')
        finally:
            session.close()
    except Refusal as exc:
        return failed(exc.reason, str(exc))
    except Exception as exc:
        return failed(reason_for_exception(exc), NO_ANSWER)
