"""Bounded tray command/reply session. A broker ACK is not printer acceptance."""
import json
import secrets
import threading
import time
from collections import deque
from contextlib import contextmanager

from core.printer_utils import is_idle_state
from modules.printers.ams_drying_lease import LeaseUnavailable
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
        self.drying_start = None
        self.drying_unit = None
        self.hardware_id = None
        self.incomplete = deque(maxlen=20)
        self.drying_report = None
        self.lease = None
        self.cancelled = False
        self.report_changed = threading.Event()
        self.drying_sent = False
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

    def _drying_status(self, packet):
        from modules.printers.ams_drying import RACK, resolve_unit, safety_changed
        if self.drying_report is not None:
            if self.drying_start and safety_changed(self.drying_report, packet):
                self.report_changed.set()
            return
        unit, reason = resolve_unit(packet, self.drying_unit, self.drying_start, self.hardware_id)
        full = isinstance(packet.get('gcode_state'), str)
        ready = unit is not None and 'info' in unit and 'fun2' in packet
        if self.drying_start:
            ready = ready and full and 'dry_sf_reason' in unit
        if ready or reason == RACK:
            self.drying_report = packet
            self.status_received.set()
        elif packet:
            self.incomplete.append((packet, unit is not None))

    def selected_report(self):
        with self._lock:
            if self.drying_report is None and self.incomplete:
                self.drying_report = next((p for p, resolved in reversed(self.incomplete) if resolved),
                                          self.incomplete[-1][0])
            return self.drying_report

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
                if after_request and self.drying_start is None:
                    self.status_received.set()
            with self._lock:
                if after_request and self.drying_start is not None and not self.drying_sent:
                    self._drying_status(packet)
                if self.target is None or self.replied.is_set():
                    return
                if self.drying_start is not None:
                    if (not self.drying_sent or packet.get('command') != 'ams_filament_drying'
                            or str(packet.get('sequence_id')) != self.sequence
                            or str(packet.get('ams_id', self.target)) != str(self.target)):
                        return
                elif self.sequence is not None:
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
                    if self.drying_start is not None and self.reply['reason'] is None:
                        self.reply['reason'] = packet.get('dry_sf_reason')
                    self.replied.set()
        except (ValueError, TypeError, AttributeError, OverflowError):
            return

    def _publish_message(self, topic, encoded):
        if self.disconnected.is_set() or (
                self.sequence is not None and self.drying_start is not False and self.not_idle.is_set()):
            return None
        if self.target is None:
            # Only pushall precedes the first exchange. Arm at the MQTT call
            # because the report can arrive before publish() returns.
            self.status_requested = True
        elif self.drying_start is not None:
            if self.report_changed.is_set() or self.drying_sent:
                return None
            if self.lease:
                # Include the commit in the window. Stop waits at most three seconds.
                before = time.monotonic()
                if not self.lease.sending() or time.monotonic() - before >= 2:
                    self.cancelled = True
                    return None
                if self.disconnected.is_set() or self.not_idle.is_set() or self.report_changed.is_set():
                    return None
                # Even an exception from publish can leave delivery uncertain.
                self.lease.publish_attempted = True
            self.drying_sent = True
        return super()._publish_message(topic, encoded)

    def request_state(self, deadline, limit=5.0):
        now = time.monotonic()
        until = min(deadline, now + limit)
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


def control_drying(config, unit, body, recheck, *, timeout=15, hardware_id=None, lease=None):
    """One live report, one fresh database check and at most one heater command."""
    from modules.printers.ams_drying import BUSY, MISMATCH, RACK, live_unit, refusal
    starting = body is not None
    if config.h3c:
        return 409, RACK
    unavailable = (503, 'ODIN could not confirm the AMS status. No drying command was sent.')
    with _session(config, timeout) as (adapter, deadline, error):
        adapter.drying_start = starting
        adapter.drying_unit = unit
        adapter.hardware_id = hardware_id
        adapter.lease = lease
        if error:
            return unavailable
        adapter.request_state(deadline, timeout / 3)
        packet = adapter.selected_report()
        if packet is None or adapter.disconnected.is_set():
            return unavailable
        target, reason = live_unit(packet, unit, starting, hardware_id)
        if reason:
            return 409, reason
        if starting and adapter.not_idle.is_set():
            return 409, BUSY
        hardware = int(target['id'])
        profile = recheck(target, packet)
        sequence = str(secrets.randbelow(2_000_000_000) + 1)
        command = {
            'sequence_id': sequence, 'command': 'ams_filament_drying', 'ams_id': hardware,
            **({'zone_id': 0} if starting else {}), 'mode': int(starting),
            'filament': profile.filament if starting else '', 'temp': body.temp_c if starting else 0,
            'duration': body.hours if starting else 0, 'humidity': 0, 'rotate_tray': False,
            'cooling_temp': profile.cooling_temp if starting else 0, 'close_power_conflict': False,
        }

        def send():
            published = adapter._publish_checked({'print': command})
            if published and lease:
                lease.sent()
            return published

        try:
            reply = adapter.exchange(deadline, hardware, send, sequence=sequence)
        except LeaseUnavailable:
            raise
        except Exception:
            reply = {'result': None}
        if not adapter.drying_sent:
            if adapter.cancelled:
                return 409, 'Drying was stopped before it started.'
            if starting and adapter.not_idle.is_set():
                return 409, BUSY
            return (409, MISMATCH) if adapter.report_changed.is_set() else unavailable
        if reply['result'] is None or time.monotonic() > deadline:
            warning = 'It may still have started.' if starting else 'It may still be heating.'
            return 503, f'{NO_ANSWER} {warning} Check the AMS.'
        if str(reply['result']).lower() != 'success':
            return 409, refusal(reply.get('reason'))
        if not starting:
            return 200, f'The printer agreed to stop drying AMS {unit}. Check the AMS as it cools.'
        duration = '1 hour' if body.hours == 1 else f'{body.hours} hours'
        return 200, (f'The printer agreed to dry AMS {unit} at {body.temp_c} °C for {duration}. '
                     'The card shows it when the printer reports it.')
