"""Bounded local command admission to the sole authenticated monitor owner."""
import fcntl
import json
import os
import socket
import stat
import threading
import time

from core.license_lock import LicenseLockError, require_send

TIMEOUT = 4.0
FLUSH_TIMEOUT = 2.0
MAX_FRAME = 4096

# SQLite PRAGMAs cannot bind parameters. Round down to preserve the deadline reserve.
_SQLITE_FLUSH_WAITS = {
    500: 'PRAGMA busy_timeout=500',
    750: 'PRAGMA busy_timeout=750',
    1000: 'PRAGMA busy_timeout=1000',
    1250: 'PRAGMA busy_timeout=1250',
    1500: 'PRAGMA busy_timeout=1500',
}


def _path():
    return os.path.join(os.environ.get('ODIN_MONITOR_COMMAND_DIR', '/data/monitor-commands'), 'mqtt.sock')


def _read(conn, deadline=None):
    deadline = deadline if deadline is not None else time.monotonic() + TIMEOUT
    data = bytearray()
    while not data.endswith(b'\n'):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        conn.settimeout(remaining)
        chunk = conn.recv(1024)
        if not chunk:
            raise ValueError('Incomplete command frame')
        data.extend(chunk)
        if len(data) > MAX_FRAME:
            raise ValueError('Oversize command frame')
    return json.loads(data)


def request_command(printer_id, action, *, on=None, print_job_id=None, object_ids=None):
    """Never retries. Once connected, failure is conservatively unknown."""
    require_send(printer_id, 'C' if action == 'resume' else 'N')
    deadline = time.monotonic() + TIMEOUT
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(TIMEOUT)
        try:
            conn.connect(_path())
        except OSError:
            return 'unavailable'
        try:
            conn.settimeout(max(0.001, deadline-time.monotonic()))
            conn.sendall(json.dumps(dict(printer_id=printer_id, action=action, on=on,
                print_job_id=print_job_id, object_ids=object_ids, deadline=deadline)).encode()+b'\n')
            result = _read(conn, deadline)
            if isinstance(result, dict) and 'license_error' in result:
                raise LicenseLockError.from_monitor(printer_id, result['license_error'])
            return result if result in ('accepted', 'unavailable', 'refused', 'unknown') else 'unknown'
        except LicenseLockError:
            raise
        except Exception:
            return 'unknown'


def valid_object_ids(value, *, empty=False):
    return (type(value) is list and (0 if empty else 1) <= len(value) <= 64
            and all(type(i) is int and 1 <= i <= 16777215 for i in value)
            and len(set(value)) == len(value))


def observe_skip_state(monitor, raw, *, retained=False):
    """Called under the status lock after job transitions. Never carry a previous print's list."""
    if getattr(monitor, '_skip_report_job_id', None) != monitor._current_job_id:
        monitor._state.pop('s_obj', None)
    monitor._skip_report_job_id = monitor._current_job_id
    if not retained and 's_obj' in raw and monitor._current_job_id is not None:
        monitor._state['s_obj'] = raw['s_obj']


def skip_state(monitor):
    state = monitor._state
    skipped = (state.get('s_obj') if monitor._current_job_id is not None
               and getattr(monitor, '_skip_report_job_id', None) == monitor._current_job_id else None)
    fun, plate, gcode = state.get('fun'), state.get('plate_idx'), state.get('gcode_state')
    return {'print_job_id': monitor._current_job_id,
            'gcode_state': gcode if type(gcode) is str and len(gcode) <= 32 else None,
            'skipped': skipped if valid_object_ids(skipped, empty=True) else None,
            'fun': fun if type(fun) is str and len(fun) <= 128 else None,
            'plate_idx': plate if type(plate) is int and 1 <= plate <= 9999 else None}


def request_skip_state(printer_id):
    """A bounded read over the existing local socket; no connection to a printer."""
    deadline = time.monotonic() + TIMEOUT
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(TIMEOUT)
            conn.connect(_path())
            conn.sendall(json.dumps(dict(printer_id=printer_id, action='skip_state', deadline=deadline)).encode()+b'\n')
            result = _read(conn, deadline)
        if type(result) is not dict or set(result) != {'print_job_id', 'gcode_state', 'skipped', 'fun', 'plate_idx'}:
            return None
        if not (result['print_job_id'] is None or type(result['print_job_id']) is int and result['print_job_id'] > 0):
            return None
        if not (result['plate_idx'] is None or type(result['plate_idx']) is int and 1 <= result['plate_idx'] <= 9999):
            return None
        for field, limit in (('gcode_state', 32), ('fun', 128)):
            if result[field] is not None and not (type(result[field]) is str and len(result[field]) <= limit):
                return None
        if result['skipped'] is not None and not valid_object_ids(result['skipped'], empty=True):
            return None
        return result
    except Exception:
        return None


def request_inventory_flush(printer_id):
    """Give the monitor one chance to save older observations before a spool change."""
    try:
        deadline = time.monotonic() + FLUSH_TIMEOUT
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(max(0, deadline - time.monotonic()))
            conn.connect(_path())
            frame = dict(printer_id=printer_id, action='flush_inventory', deadline=deadline)
            conn.settimeout(max(0, deadline - time.monotonic()))
            conn.sendall(json.dumps(frame).encode() + b'\n')
            if _read(conn, deadline) == 'accepted':
                return 'accepted'
    except Exception:
        pass
    return 'unavailable'


def _flush_inventory(monitor, deadline):
    """Called under the same lock as handle_status, including while disconnected."""
    if monitor._connection_retired:
        return 'unavailable'
    if getattr(monitor, '_pending_ams_report', None) is None:
        return 'accepted'
    # _stored_models can be populated before the first successful status commit.
    if (not hasattr(monitor, '_stored_models') or not hasattr(monitor, '_heartbeat_attention')
            or getattr(monitor, '_pending_rack_filaments', None)
            or getattr(monitor, '_pending_unit_reports', None)):
        return 'unavailable'

    from copy import copy
    from modules.printers.monitors import mqtt_printer as runtime
    from modules.printers.monitors.mqtt_status import sync_pending_inventory
    from modules.printers.monitors.nozzle_observations import p3c_identity
    from modules.printers.printer_models import RACK_LAYOUTS, rack_layout, rack_model_identity

    raw_pt = monitor._state.get('printer_type') or getattr(monitor, '_reported_model', '') or ''
    # p3c_identity can remember a fresh model. Only the heartbeat may do that here.
    override = p3c_identity(copy(monitor), monitor._stored_models)
    if override:
        raw_pt = getattr(monitor, '_fresh_model', None) or ''
    elif rack_layout(raw_pt) == RACK_LAYOUTS['P3C']:
        raw_pt = ''
    if not isinstance(raw_pt, str):
        raw_pt = ''
    models = (override,) if override else (raw_pt, getattr(monitor, '_reported_model', None), *monitor._stored_models)
    identity = rack_model_identity(*models)
    rack = identity if identity is not None else getattr(monitor, '_rack_rows_stored', False)
    if (rack and not identity) or deadline - time.monotonic() < 1.0:
        return 'unavailable'

    with runtime.get_db() as conn:
        remaining = deadline - time.monotonic()
        if remaining < 1.0:
            return 'unavailable'
        wait_ms = int((remaining - 0.5) * 1000)
        if getattr(conn, '_postgres', False):
            conn.execute("SELECT set_config('lock_timeout', ?, true)", (f'{wait_ms}ms',))
        else:
            step = max(ms for ms in _SQLITE_FLUSH_WAITS if ms <= wait_ms)
            conn.execute(_SQLITE_FLUSH_WAITS[step])
        committed = sync_pending_inventory(monitor, conn, runtime, rack, identity, models,
                                           regular_heartbeat_due=False, force=True, deadline=deadline)
        return 'accepted' if committed else 'unavailable'


def execute(monitors, message):
    if not isinstance(message, dict):
        return 'refused'
    pid, action = message.get('printer_id'), message.get('action')
    if type(pid) is not int or action not in ('light', 'resume', 'skip_objects', 'skip_state', 'flush_inventory'):
        return 'refused'
    if action == 'light' and type(message.get('on')) is not bool:
        return 'refused'
    if action in ('resume', 'skip_objects') and (type(message.get('print_job_id')) is not int or message['print_job_id'] <= 0):
        return 'refused'
    if action == 'skip_objects' and not valid_object_ids(message.get('object_ids')):
        return 'refused'
    deadline = message.get('deadline')
    if type(deadline) not in (int, float) or not time.monotonic() < deadline <= time.monotonic()+TIMEOUT:
        return 'refused'
    monitor = monitors.get(pid)
    if monitor is None:
        return 'unavailable'
    if action == 'flush_inventory':
        from modules.printers.monitors.mqtt_printer import PrinterMonitor
        if not isinstance(monitor, PrinterMonitor) or monitor._connection_retired:
            return 'unavailable'
        deadline = min(deadline, time.monotonic() + FLUSH_TIMEOUT)
    if not monitor._lock.acquire(timeout=max(0, deadline-time.monotonic())):
        return 'unknown'
    try:
        if action == 'flush_inventory':
            return _flush_inventory(monitor, deadline)
        transport = monitor._bambu or getattr(monitor, '_v2_adapter', None)
        if (transport is None or not transport._connected or getattr(monitor, '_transport_offline', False)
                or getattr(monitor, '_connection_retired', False)):
            return 'unavailable'
        if action == 'skip_state':
            return skip_state(monitor)
        try:
            require_send(pid, 'C' if action == 'resume' else 'N')
        except LicenseLockError as exc:
            return {'license_error': exc.detail}
        if action == 'skip_objects' and (monitor._current_job_id != message['print_job_id'] or
                monitor._state.get('gcode_state') not in ('RUNNING', 'PAUSE', 'PAUSED')):
            return 'refused'
        if action == 'resume' and (monitor._current_job_id != message['print_job_id'] or
                monitor._state.get('gcode_state') not in ('PAUSE', 'PAUSED')):
            return 'refused'
        from modules.printers.printer_models import stored_rack_refusal
        known_h3c = getattr(monitor, '_identified_h3c', False) or getattr(monitor, '_configured_h3c', False)
        if stored_rack_refusal(pid, known_h3c=known_h3c):
            return 'refused'
        if time.monotonic() >= deadline:
            return 'unknown'
        payload = ({'system': {'sequence_id': '0', 'command': 'ledctrl',
            'led_node': 'chamber_light', 'led_mode': 'on' if message['on'] else 'off'}}
            if action == 'light' else {'print': {'sequence_id': '0', 'command': 'resume'}})
        if action == 'skip_objects':
            payload = {'print': {'sequence_id': '0', 'command': 'skip_objects', 'obj_list': message['object_ids']}}
        client = transport._client
        topic = 'device/'+monitor.serial+'/request'
        result = client.publish(topic, json.dumps(payload), qos=0)
        # QoS 0: local transport acceptance only, never device execution proof.
        return 'accepted' if result.rc == 0 else 'unknown'
    except Exception:
        return 'unavailable' if action == 'flush_inventory' else 'unknown'
    finally:
        monitor._lock.release()


class CommandServer:
    def __init__(self, monitors):
        path = _path()
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        directory = os.stat(os.path.dirname(path), follow_symlinks=False)
        if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
            raise PermissionError('Command directory must be private and owned')
        self.owner = open(path+'.lock', 'a')
        fcntl.flock(self.owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(path):
            os.unlink(path)
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.socket.bind(path)
            os.chmod(path, 0o600)
            self.socket.listen(8)
            self.socket.settimeout(0.5)
        except Exception:
            self.socket.close()
            self.owner.close()
            raise
        self.stopped = threading.Event()
        self.monitors = monitors
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stopped.is_set():
            try:
                conn, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(TIMEOUT)
                try:
                    result = execute(self.monitors, _read(conn))
                    conn.sendall(json.dumps(result).encode()+b'\n')
                except Exception:
                    pass

    def close(self):
        self.stopped.set()
        self.socket.close()
        self.thread.join(TIMEOUT + 1)
        if not self.thread.is_alive():
            self.owner.close()
