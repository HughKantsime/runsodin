import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from core import crypto
from modules.printers import elegoo_cc2_controls as controls, support_levels
from modules.printers.adapters.elegoo_cc2 import Refusal
from modules.printers.models import Printer
from modules.printers.monitors import elegoo_cc2_monitor as monitor
from tests.support.elegoo_cc2 import Replay
from tests.test_contracts.test_cert_A_harness import bind_engine, fernet_env, review_db


@pytest.fixture
def farm(review_db, monkeypatch, fernet_env):
    bind_engine(monkeypatch, review_db.get_bind())
    monkeypatch.setattr('modules.notifications.job_events._active_print_jobs', {})
    broker = Replay(monkeypatch)
    key = crypto.encrypt(f'{broker.serial}|{broker.code}')
    review_db.execute(text("UPDATE printers SET api_type='elegoo_cc2',api_host=:h,api_key=:k,model=NULL,"
                           "machine_type=NULL,camera_enabled=TRUE WHERE id=9"), {'h': '192.0.2.19', 'k': key})
    review_db.commit()
    broker.full['machine_status'].update(status=2, sub_status=2075, progress=45)
    broker.full['print_status'].update(state='printing', total_layer=500)
    def worker():
        thread = monitor.Monitor(9, '192.0.2.19', key)
        thread.session = broker.session(observe=thread.observe)
        return thread
    return review_db, broker, worker


@pytest.mark.parametrize('terminal,outcome', [('complete', 'completed'), ('cancelled', 'cancelled'), ('error', 'failed')])
def test_restart_closes_real_row_and_records_measurements(farm, terminal, outcome):
    db, broker, worker = farm
    broker.full['canvas_info'] = {'canvas_list': [{'canvas_id': 0, 'tray_list': [
        {'tray_id': 1, 'status': 2, 'filament_type': 'PETG', 'filament_color': '#0055AA', 'filament_name': 'Ocean blue'}]}]}
    thread = worker()
    thread.session.open()
    assert db.execute(text("SELECT status FROM print_jobs WHERE printer_id=9")).scalars().all() == ['running']
    assert db.execute(text("SELECT nozzle_temp,bed_temp FROM printer_telemetry WHERE printer_id=9")).one() == (22, 18)
    assert db.execute(text("SELECT filament_type,color,color_hex FROM filament_slots WHERE printer_id=9 AND slot_number=2")).one() == ('PETG', 'Ocean blue', '#0055AA')
    packet = db.execute(text("SELECT data FROM ws_events WHERE event_type='printer_telemetry'")).scalars().first()
    assert json.loads(packet)['data']['chamber_temp'] == 18
    from core.printer_display_facts import read_facts
    assert read_facts(db, [db.get(Printer, 9)])[9]['chamber_temp'] == 18
    thread.session.close()
    # A new process has no in-memory binding to the previous process's running job.
    from modules.notifications import job_events
    job_events._active_print_jobs.clear()
    broker.full['machine_status'].update(status=1, sub_status=0)
    if terminal == 'error':
        broker.full['machine_status']['exception_status'] = [109, 9876]
    broker.full['print_status']['state'] = terminal
    worker().session.open()
    assert db.execute(text("SELECT status FROM print_jobs WHERE printer_id=9")).scalars().all() == [outcome]
    if terminal == 'error':
        faults = json.loads(db.execute(text("SELECT hms_errors FROM printers WHERE id=9")).scalar_one())
        assert [f['message'] for f in faults] == ['Filament ran out', '9876']


def test_diagnostics_bundle_scoped_and_redacted(farm):
    from modules.system.diagnostics import get_diagnostics
    db, broker, worker = farm
    broker.full.update(sn=broker.serial, access_code=broker.code, host_name='private-name', ip='192.0.2.19',
                       undocumented={'other': broker.code})
    thread = worker()
    thread.session.open()
    thread.disconnected(adapter_message := 'The printer refused registration.', True)
    # The diagnostic caller is an org admin, so install-wide logs are excluded.
    report = asyncio.run(get_diagnostics({'role': 'admin', 'group_id': 1}, db))
    section = report['elegoo_cc2'][0]
    assert section['firmware'] == '02.01.00.00' and section['state'] == 'OFFLINE'
    assert section['last_refusal'] == adapter_message and section['status']['machine_status']['sub_status'] == 2075
    for private in (broker.serial, broker.code, 'private-name', '192.0.2.19', 'sample.gcode', thread.key):
        assert private not in json.dumps(report)
    assert asyncio.run(get_diagnostics({'role': 'admin', 'group_id': 2}, db))['elegoo_cc2'] == []


def test_default_camera_via_existing_discovery(farm, monkeypatch):
    db, broker, worker = farm
    thread = worker()
    monkeypatch.setattr(monitor, 'Session', lambda *args, **kw: broker.session(**kw))
    monkeypatch.setattr(thread.shutdown, 'is_set', lambda: bool(broker.methods()) and broker.methods()[-1] == 1002)
    monkeypatch.setattr('modules.printers.route_utils.sync_go2rtc_config_raw', lambda: None)
    seen = []
    monkeypatch.setattr('modules.printers.route_utils._check_ssrf_blocklist', seen.append)
    thread.run()
    assert seen == ['192.0.2.19']
    source = db.execute(text('SELECT camera_url FROM printers WHERE id=9')).scalar_one()
    assert crypto.decrypt(source) == 'http://192.0.2.19:8080/?action=stream'


def test_control_mailbox_single_delivery_and_opt_in(farm):
    db, broker, worker = farm
    thread = worker()
    thread.session.open()
    for action in ('resume', 'pause', 'stop'):
        assert support_levels.control_refusal(db, 9, 'elegoo_cc2', action) == support_levels.CC2_OPT_IN
        with pytest.raises(Refusal, match='administrator'):
            controls.send(9, thread.host, thread.key, action)
    support_levels.set_experimental_enabled(db, db.get(Printer, 9), True, 3)
    db.commit()
    assert support_levels.control_refusal(db, 9, 'elegoo_cc2', 'lights') == support_levels.CC2_CONTROL_REFUSAL
    assert support_levels.dispatch_refusal(db, 9, 'elegoo_cc2') == support_levels.CC2_DISPATCH_REFUSAL
    with ThreadPoolExecutor() as executor:
        result = executor.submit(controls.send, 9, thread.host, thread.key, 'pause')
        until = time.monotonic() + 4
        while not result.done() and time.monotonic() < until:
            controls.deliver(9, thread.session, thread.fingerprint)
            time.sleep(.02)
        result.result(timeout=1)
    controls.deliver(9, thread.session, thread.fingerprint)
    assert broker.methods().count(1021) == 1
    assert len(broker.sessions) == 1


def test_expired_request_never_sent(farm):
    db, broker, worker = farm
    thread = worker()
    thread.session.open()
    support_levels.set_experimental_enabled(db, db.get(Printer, 9), True, 3)
    controls.put(db, 'cc2_command:9', dict(id='sample', phase='pending', session=thread.session.client_id,
                                          action='stop', claim_by=0, expires=0))
    db.commit()
    controls.deliver(9, thread.session, thread.fingerprint)
    assert broker.methods() == [1001, 1002]
    assert 'expired' in controls.get(db, 'cc2_command:9')['error']


def test_slot_exhaustion_backs_off_and_marks_offline(farm, monkeypatch):
    from types import SimpleNamespace
    db, broker, worker = farm
    thread = worker()
    broker.register = 'too many clients'
    monkeypatch.setattr(monitor, 'Session', lambda *a, **kw: broker.session(**kw))
    monkeypatch.setattr(monitor, 'time', SimpleNamespace(monotonic=lambda: broker.now))
    attempts = []
    def wait(seconds):
        broker.now += seconds
        if len(broker.sessions) == 2:
            thread.stop()
        return thread.shutdown.is_set()
    monkeypatch.setattr(thread.shutdown, 'wait', wait)
    connect = broker.connect
    def timed_connect(*args, **kw):
        attempts.append(broker.now)
        connect(*args, **kw)
    monkeypatch.setattr(broker, 'connect', timed_connect)
    thread.run()
    assert len(attempts) == 2 and attempts[1] - attempts[0] >= 30
    assert db.execute(text('SELECT gcode_state FROM printers WHERE id=9')).scalar_one() == 'OFFLINE'
    assert 'no free connection slot' in controls.get(db, 'cc2_refusal:9')['message']


def test_probe_and_monitor_share_one_request_slot(farm, monkeypatch):
    from types import SimpleNamespace
    from modules.printers import elegoo_cc2_store as module
    clock = [100.]
    monkeypatch.setattr(module, 'time', SimpleNamespace(time=lambda: clock[0]))
    monitor_slot, probe_slot = (module.RequestSlot('192.0.2.17') for _ in range(2))
    assert monitor_slot.acquire(3) and not probe_slot.acquire(3)
    monitor_slot.release(2)
    clock[0] += 1.99
    assert not probe_slot.acquire(3)
    clock[0] += .02
    assert probe_slot.acquire(3)
    monitor_slot.release(2)  # A late release cannot remove another owner's lease.
    assert not monitor_slot.acquire(3)
