"""Bounded tray command/reply session. A broker ACK is not printer acceptance."""
import json
import secrets
import threading
import time
from contextlib import contextmanager

from core.printer_utils import is_idle_state
from modules.printers.telemetry.bambu.commands import BambuCommandAdapter

NOT_IDLE = 'The printer is no longer idle. Wait until it is idle and try again.'
NO_ANSWER = 'The printer did not answer.'


class TraySettingAdapter(BambuCommandAdapter):
    # The session distinguishes transport exceptions from a negative broker ACK.
    RAISE_PUBLISH_ERRORS = True

    def __init__(self, config):
        super().__init__(config)
        self.subscribed = threading.Event()
        self.replied = threading.Event()
        self.not_idle = threading.Event()
        self.status_requested = False
        self.status_received = threading.Event()
        self.disconnected = threading.Event()
        self.target = None
        self.sequence = None
        self.reply = None

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        super()._on_connect(client, userdata, flags, reason_code, properties)
        if self.is_connected():
            client.on_message = self._on_message
            client.on_subscribe = self._on_subscribe
            client.subscribe(self._config.topic_report)
        else:
            self.subscribed.set()  # wake the waiter on a refused connection

    def _on_disconnect(self, client, userdata, *args, **kwargs):
        super()._on_disconnect(client, userdata, *args, **kwargs)
        # A reconnect could miss a state change. Never resume a batch on it.
        self.disconnected.set()
        self.subscribed.set()
        self.status_received.set()
        self.replied.set()

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties=None):
        if reason_codes and all(getattr(code, 'value', code) < 128 for code in reason_codes):
            self.subscribed.set()

    def _on_message(self, client, userdata, message):
        after_request = self.status_requested
        if getattr(message, 'retain', False):
            return
        try:
            packet = json.loads(message.payload).get('print', {})
            state = packet.get('gcode_state')
            if isinstance(state, str):
                if not is_idle_state(state):
                    self.not_idle.set()
                if after_request:
                    self.status_received.set()
            with self._lock:
                if self.target is None or self.replied.is_set():
                    return
                if self.sequence is not None:
                    if (packet.get('command') != 'ams_get_rfid'
                            or str(packet.get('sequence_id')) != self.sequence
                            or any(key in packet and str(packet[key]) != str(value)
                                   for key, value in zip(('ams_id', 'slot_id'), self.target))):
                        return
                elif (packet.get('command') != 'ams_filament_setting'
                      or (int(packet.get('ams_id', -1)), int(packet.get('tray_id', -1))) != self.target):
                    return
                if isinstance(packet.get('result'), (str, int)):
                    self.reply = {key: packet.get(key) for key in ('result', 'reason')}
                    self.replied.set()
        except (ValueError, TypeError, AttributeError, OverflowError):
            return

    def _publish_message(self, topic, encoded):
        if self.disconnected.is_set() or (self.sequence is not None and self.not_idle.is_set()):
            return None
        if self.target is None:
            # Only pushall precedes the first exchange. Arm at the MQTT call
            # because the report can arrive before publish() returns.
            self.status_requested = True
        return super()._publish_message(topic, encoded)

    def request_state(self, deadline):
        now = time.monotonic()
        until = min(deadline, now + 5.0)
        if until <= now:
            return False
        self.PUBLISH_TIMEOUT_SEC = until - now
        try:
            if not self.request_full_status():
                return False
        except Exception:
            return False
        return (self.status_received.wait(max(0, until - time.monotonic()))
                and not self.disconnected.is_set() and time.monotonic() <= until)

    def exchange(self, deadline, target, send, *, sequence=None):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {'result': None, 'reason': 'reply_timeout'}
        self.PUBLISH_TIMEOUT_SEC = min(type(self).PUBLISH_TIMEOUT_SEC, remaining)
        with self._lock:
            self.target, self.sequence = target, sequence
            self.reply = None
            self.replied.clear()
        if self.disconnected.is_set() or not send():
            return {'result': None, 'reason': 'publish_failed'}
        if not self.replied.wait(max(0, deadline - time.monotonic())):
            return {'result': None, 'reason': 'reply_timeout'}
        return self.reply or {'result': None, 'reason': 'disconnected'}

    def refresh_ams_rfid(self, target, sequence):
        # The route checks stored rack identities before connecting and again
        # after live idle confirmation. Here we check live activity and config only.
        if self.not_idle.is_set() or self._config.h3c:
            return False
        return self._publish_checked({'print': {
            'sequence_id': sequence, 'command': 'ams_get_rfid',
            'ams_id': target[0], 'slot_id': target[1],
        }})


@contextmanager
def _session(config, timeout):
    adapter = TraySettingAdapter(config)
    deadline = time.monotonic() + timeout
    try:
        try:
            adapter.start()
            ready = adapter.subscribed.wait(max(0, deadline - time.monotonic()))
            connected = ready and adapter.is_connected() and not adapter.disconnected.is_set()
            error = None if connected else 'subscription_timeout'
        except Exception:
            error = 'transport_failed'
        yield adapter, deadline, error
    finally:
        try:
            adapter.stop()
        except Exception:
            # Cleanup failure cannot turn an unconfirmed command into success.
            pass


def set_tray(config, ams_id, slot_id, preset_id, material, color, nozzle_temp_min, nozzle_temp_max, *, timeout=15):
    with _session(config, timeout) as (adapter, deadline, error):
        if error:
            return {'result': None, 'reason': error}
        try:
            return adapter.exchange(deadline, (ams_id, slot_id), lambda: adapter.set_ams_filament(
                ams_id, slot_id, preset_id, material, color, nozzle_temp_min, nozzle_temp_max))
        except Exception:
            return {'result': None, 'reason': 'transport_failed'}


def read_tags(config, targets, recheck, *, timeout=15):
    """One subscription and one total time budget, shared by all requested slots."""
    slots = [{'slot_number': n, 'result': 'no_answer', 'reason': NO_ANSWER} for n in targets]
    with _session(config, timeout) as (adapter, deadline, error):
        if error or (not adapter.not_idle.is_set() and not adapter.request_state(deadline)):
            return slots
        first_id = secrets.randbelow(2_000_000_000) + 1
        refusal = NOT_IDLE if adapter.not_idle.is_set() else recheck()
        for index, slot in enumerate(slots):
            if refusal or adapter.not_idle.is_set():
                slot.update(result='refused', reason=refusal or NOT_IDLE)
                continue
            if adapter.disconnected.is_set() or not adapter.is_connected():
                break
            target = targets[slot['slot_number']]
            sequence = str(first_id + index)
            # Leave time for later slots even if a reply is lost.
            now = time.monotonic()
            until = now + (deadline - now) / (len(slots) - index)
            try:
                reply = adapter.exchange(until, target, lambda: adapter.refresh_ams_rfid(target, sequence),
                                         sequence=sequence)
            except Exception:
                break  # Keep prior answers, leave this and remaining slots unanswered.
            if reply['result'] is None:
                if adapter.not_idle.is_set() and reply['reason'] == 'publish_failed':
                    slot.update(result='refused', reason=NOT_IDLE)
            elif str(reply['result']).lower() == 'success':
                slot.update(result='accepted', reason=None)
            else:
                # Printer-supplied text may contain tag data. Keep it out of the audit.
                slot.update(result='refused', reason='The printer refused to read the tag.')
    return slots
