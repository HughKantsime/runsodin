import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from core import crypto
from modules.printers import elegoo_cc2_controls as controls, support_levels
from modules.printers.adapters.elegoo_cc2 import Refusal
from modules.printers.models import Printer
from modules.printers.monitors import elegoo_cc2_monitor as monitor
from tests.support.elegoo_cc2 import Replay
from tests.test_contracts.test_bambu_slot_count_and_bed import (
    both_databases, pg_review_db, pg_server, review_db, sqlite_review_db,
)
from tests.test_contracts.test_cert_A_harness import bind_engine, fernet_env


@pytest.fixture
def farm(review_db, monkeypatch, fernet_env):
    bind_engine(monkeypatch, review_db.get_bind())
    monkeypatch.setattr('modules.notifications.job_events._active_print_jobs', {})
    broker = Replay(monkeypatch)
    key = crypto.encrypt(f'{broker.serial}|{broker.code}')
    # Only the SQLite review database comes with printer 9.
    review_db.execute(text("INSERT INTO printers (id,name,is_active,org_id) VALUES (9,'CC2',TRUE,1) "
                           "ON CONFLICT(id) DO NOTHING"))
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
    # Discovery checks the service port as well as the host before storing the source.
    assert seen == ['192.0.2.19:8080']
    source = db.execute(text('SELECT camera_url FROM printers WHERE id=9')).scalar_one()
    assert crypto.is_encrypted(source)
    assert crypto.decrypt(source) == 'http://192.0.2.19:8080/?action=stream'


@both_databases
def test_control_mailbox_single_delivery_and_opt_in(farm):
    db, broker, worker = farm
    thread = worker()
    thread.session.open()
    for action in ('resume', 'pause', 'stop'):
        assert support_levels.control_refusal(db, 9, 'elegoo_cc2', action) == support_levels.EXPERIMENTAL_REFUSAL
        assert support_levels.command_refusal(db.get(Printer, 9), f'{action}_print') == support_levels.EXPERIMENTAL_REFUSAL
        with pytest.raises(Refusal) as refused:
            controls.send(9, thread.host, thread.key, action)
        assert str(refused.value) == support_levels.EXPERIMENTAL_MESSAGE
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


@pytest.mark.parametrize('refusal', ['connack', 'reply'])
def test_connection_issue_on_access_code_refusal_and_recovery(farm, monkeypatch, refusal):
    db, broker, worker = farm
    thread = worker()
    monkeypatch.setattr(monitor, 'Session', lambda *a, **kw: broker.session(**kw))
    monkeypatch.setattr(thread.shutdown, 'wait', lambda seconds: thread.stop())
    if refusal == 'connack':
        broker.connack = 5
    else:
        broker.codes[1002] = 1000
    thread.run()
    issue = text('SELECT connection_issue FROM printers WHERE id=9')
    assert db.scalar(issue) == 'auth'

    broker.connack = 0
    broker.codes.clear()
    broker.register = 'unknown refusal'
    worker_thread = worker()
    monkeypatch.setattr(worker_thread.shutdown, 'wait', lambda seconds: worker_thread.stop())
    worker_thread.run()
    assert db.scalar(issue) == 'auth'

    broker.register = 'ok'
    thread = worker()
    broker.full['machine_status']['status'] = 99
    thread.session.open()
    assert db.scalar(issue) == 'auth'
    broker.full['machine_status']['status'] = 2
    thread.session.read(1002)
    assert db.scalar(issue) is None


def test_connection_issue_on_retried_status_refusal(farm, monkeypatch):
    from types import SimpleNamespace
    db, broker, worker = farm
    thread = worker()
    issues = []
    issue = text('SELECT connection_issue FROM printers WHERE id=9')

    def recover():
        issues.append(db.scalar(issue))
        broker.codes.clear()

    broker.queue(lambda: broker.codes.update({1002: 1000}), delay=5)
    broker.queue(recover, delay=17)
    monkeypatch.setattr(monitor, 'Session', lambda *a, **kw: broker.session(**kw))
    monkeypatch.setattr(monitor, 'time', SimpleNamespace(monotonic=lambda: broker.now, time=lambda: broker.now))
    monkeypatch.setattr(thread.shutdown, 'is_set', lambda: broker.now > 26)
    monkeypatch.setattr(monitor.monitor_events(), 'discover_camera', lambda *args: None)
    thread.run()
    assert issues == ['auth']
    assert db.scalar(issue) is None
    assert len(broker.sessions) == 1
    assert broker.methods() == [1001, 1002, 1002, 1002]


def test_cc2_retries_failed_clear_once(farm, monkeypatch):
    db, broker, worker = farm
    db.execute(text("UPDATE printers SET connection_issue='auth' WHERE id=9"))
    db.commit()
    issue = text('SELECT connection_issue FROM printers WHERE id=9')
    get_db = Mock(side_effect=[RuntimeError(), monitor.connection_issue.get_db()])
    monkeypatch.setattr(monitor.connection_issue, 'get_db', get_db)
    thread = worker()
    thread.session.open()
    assert db.scalar(issue) == 'auth'
    thread.session.read(1002)
    assert db.scalar(issue) is None
    thread.session.read(1002)
    assert get_db.call_count == 2


def test_cc2_shutdown_during_refresh_does_not_record_refusal(farm, monkeypatch):
    db, broker, worker = farm
    thread = worker()

    def after_open(*args):
        broker.now += 10
        broker.codes[1002] = 1000
        broker.queue(thread.stop)

    monkeypatch.setattr(monitor, 'Session', lambda *a, **kw: broker.session(**kw))
    monkeypatch.setattr(monitor.monitor_events(), 'discover_camera', after_open)
    thread.run()
    assert broker.methods() == [1001, 1002, 1002]
    assert thread.session.refresh_failure == 'auth'
    assert db.scalar(text('SELECT connection_issue FROM printers WHERE id=9')) is None


@pytest.mark.parametrize('failure', ['refusal', 'timeout'])
def test_cc2_refresh_refusal_survives_attributes_failure(farm, monkeypatch, failure):
    db, broker, worker = farm
    thread = worker()

    def after_open(*args):
        broker.now += 10
        broker.codes.update({1002: 1000, 1001: 1001})
        broker.message(broker.status, {'method': 6008, 'id': 1})
        broker.queue(thread.stop, delay=20)
        if failure == 'timeout':
            publish = broker.publish

            def fail_attributes(*args, **kwargs):
                result = publish(*args, **kwargs)
                if broker.methods()[-1] == 1001:
                    raise TimeoutError()
                return result

            monkeypatch.setattr(broker, 'publish', fail_attributes)

    monkeypatch.setattr(monitor, 'Session', lambda *a, **kw: broker.session(**kw))
    monkeypatch.setattr(monitor.monitor_events(), 'discover_camera', after_open)
    monkeypatch.setattr(thread.shutdown, 'wait', lambda seconds: thread.stop())
    thread.run()
    assert broker.methods() == [1001, 1002, 1002, 1001]
    assert db.scalar(text('SELECT connection_issue FROM printers WHERE id=9')) == 'auth'


def test_cc2_reused_client_id_clears_open_refusal(farm, monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4
    db, broker, worker = farm
    thread = worker()
    issue = text('SELECT connection_issue FROM printers WHERE id=9')
    monkeypatch.setattr('modules.printers.adapters.elegoo_cc2.uuid', SimpleNamespace(uuid4=Mock(return_value=uuid4())))
    thread.session.open()
    thread.session.close()
    broker.connack = 5
    issues = []

    def retry(seconds):
        issues.append(db.scalar(issue))
        broker.connack = 0
        if len(issues) > 1:
            thread.stop()

    monkeypatch.setattr(monitor, 'Session', lambda *a, **kw: broker.session(**kw))
    monkeypatch.setattr(monitor.monitor_events(), 'discover_camera', lambda *args: thread.stop())
    monkeypatch.setattr(thread.shutdown, 'wait', retry)
    thread.run()
    assert broker.sessions == [broker.sessions[0]] * 3
    assert issues == ['auth']
    assert db.scalar(issue) is None


def test_connection_issue_clears_on_unreachable_broker(farm, monkeypatch):
    db, broker, worker = farm
    db.execute(text("UPDATE printers SET connection_issue='auth' WHERE id=9"))
    db.commit()
    thread = worker()
    monkeypatch.setattr(monitor, 'Session', lambda *a, **kw: broker.session(**kw))
    monkeypatch.setattr(thread.shutdown, 'wait', lambda seconds: thread.stop())
    monkeypatch.setattr(broker, 'connect', Mock(side_effect=ConnectionRefusedError()))
    thread.run()
    assert db.scalar(text('SELECT connection_issue FROM printers WHERE id=9')) is None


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
    assert db.scalar(text('SELECT connection_issue FROM printers WHERE id=9')) == 'no_free_slot'


def test_probe_and_monitor_share_one_request_slot(farm, monkeypatch):
    from types import SimpleNamespace
    from modules.printers import elegoo_cc2_store as module
    clock = [100.]
    monkeypatch.setattr(module, 'time', SimpleNamespace(time=lambda: clock[0]))
    monitor_slot, probe_slot = (module.RequestSlot('192.0.2.17') for _ in range(2))
    assert monitor_slot.acquire() and not probe_slot.acquire()
    monitor_slot.release(2)
    clock[0] += 1.99
    assert not probe_slot.acquire()
    clock[0] += .02
    assert probe_slot.acquire()
    monitor_slot.release(2)  # A late release cannot remove another owner's lease.
    assert not monitor_slot.acquire()


@pytest.mark.parametrize('new_process', [True, False])
@pytest.mark.parametrize('state', ['complete', 'cancelled', 'error', 'standby'])
def test_reconnect_closes_unconfirmed_job_without_an_outcome(farm, new_process, state):
    from core.restart_questions import ENDED_UNKNOWN
    from modules.notifications import job_events
    db, broker, worker = farm
    thread = worker()
    thread.session.open()
    thread.session.close()
    if new_process:
        job_events._active_print_jobs.clear()
        thread = worker()
    broker.full['machine_status'].update(status=1, sub_status=0)
    # Same filename, different physical print. IDLE alone also has no outcome.
    broker.full['print_status'].update(uuid='other-job' if state != 'standby' else 'sample-job', state=state)
    thread.session.open()
    row = db.execute(text('SELECT status,ended_at,error_code FROM print_jobs WHERE printer_id=9')).one()
    assert row == ('cancelled', None, ENDED_UNKNOWN)
    assert 9 not in job_events._active_print_jobs
    identifier = db.execute(text('SELECT id FROM print_jobs WHERE printer_id=9')).scalar_one()
    record = controls.get(db, f'restart_print:{identifier}')
    assert record['reported_result'] == 'unknown'
    assert record['duration_verified'] is False and record['usage_verified'] is False


def test_silent_session_does_not_resample_cached_telemetry(farm, monkeypatch):
    from types import SimpleNamespace
    db, broker, worker = farm
    thread = worker()
    # Only the initial full status gets an answer.
    broker.queue(lambda: broker.ignored.add(1002), delay=5)
    monkeypatch.setattr(monitor, 'Session', lambda *a, **kw: broker.session(**kw))
    monkeypatch.setattr(monitor, 'time', SimpleNamespace(monotonic=lambda: broker.now, time=lambda: broker.now))
    monkeypatch.setattr(thread.shutdown, 'is_set', lambda: broker.now > 70)
    monkeypatch.setattr('modules.printers.route_utils.sync_go2rtc_config_raw', lambda: None)
    thread.run()
    assert db.execute(text('SELECT count(*) FROM printer_telemetry WHERE printer_id=9')).scalar_one() == 1
    assert db.execute(text("SELECT count(*) FROM ws_events WHERE event_type='printer_telemetry'")).scalar_one() == 1


def test_unchanged_full_refresh_advances_last_seen_and_live_timestamp(farm, monkeypatch):
    from types import SimpleNamespace
    db, broker, worker = farm
    thread = worker()
    monkeypatch.setattr(monitor, 'time', SimpleNamespace(monotonic=lambda: broker.now, time=lambda: broker.now))
    thread.session.open()
    first = controls.get(db, 'cc2_live:9')
    db.execute(text("UPDATE printers SET last_seen='2000-01-01' WHERE id=9"))
    db.commit()
    while broker.now - first['at'] < 11:
        thread.session.poll()
    refreshed = controls.get(db, 'cc2_live:9')
    assert refreshed['at'] >= first['at'] + 10
    assert refreshed['status'] == first['status']
    assert db.execute(text("SELECT last_seen > '2000-01-01' FROM printers WHERE id=9")).scalar_one()
    assert db.execute(text("SELECT count(*) FROM ws_events WHERE event_type='printer_telemetry'")).scalar_one() == 2


def test_full_status_with_detached_canvas_clears_observed_slots_after_restart(farm):
    db, broker, worker = farm
    broker.full['canvas_info'] = {'canvas_list': [{'canvas_id': 0, 'tray_list': [
        {'tray_id': 1, 'status': 2, 'filament_type': 'PETG', 'filament_color': '#0055AA',
         'filament_name': 'Blue'}]}]}
    worker().session.open()
    # Simulate a pre-upgrade monitor snapshot, then a full read without Canvas data.
    live = controls.get(db, 'cc2_live:9')
    live.pop('canvas_slots', None)
    controls.put(db, 'cc2_live:9', live)
    db.execute(text("INSERT INTO filament_slots (printer_id,slot_number,filament_type) VALUES (9,7,'PLA')"))
    db.commit()
    del broker.full['canvas_info']
    worker().session.open()
    assert db.execute(text('SELECT filament_type FROM filament_slots WHERE printer_id=9 AND slot_number=2')).scalar_one() == 'PETG'
    broker.full['canvas_info'] = {'canvas_list': []}
    worker().session.open()
    row = db.execute(text('SELECT filament_type,color,color_hex FROM filament_slots '
                          'WHERE printer_id=9 AND slot_number=2')).first()
    assert row is None or row == ('empty', None, None)
    assert db.execute(text('SELECT filament_type FROM filament_slots WHERE printer_id=9 AND slot_number=7')).scalar_one() == 'PLA'


@pytest.mark.parametrize('stored', [None, '2', [2, '7'], [True]])
def test_invalid_canvas_slots_are_treated_as_empty(farm, stored):
    db, broker, worker = farm
    controls.put(db, 'cc2_live:9', {'canvas_slots': stored})
    db.commit()
    worker().session.open()
    assert controls.get(db, 'cc2_live:9')['canvas_slots'] == []


def test_abandoned_resume_slot_expires_while_live_owner_can_renew(farm, monkeypatch):
    from types import SimpleNamespace
    from modules.printers import elegoo_cc2_store as store
    clock = [100.]
    monkeypatch.setattr(store, 'time', SimpleNamespace(time=lambda: clock[0]))
    owner, replacement = (store.RequestSlot('192.0.2.17') for _ in range(2))
    assert owner.acquire()
    for _ in range(10):
        clock[0] += 2
        assert owner.renew() and not replacement.acquire()
    clock[0] += 4
    assert replacement.acquire()
    assert not owner.renew()
    owner.release(2)
    assert not owner.acquire()


def test_session_renews_wire_slot_until_resume_is_confirmed(farm, monkeypatch):
    from types import SimpleNamespace
    from modules.printers import elegoo_cc2_store as store
    _, broker, worker = farm
    monkeypatch.setattr(store, 'time', SimpleNamespace(time=lambda: broker.now))
    broker.full['machine_status']['sub_status'] = 2502
    broker.full['print_status']['state'] = 'paused'
    session = worker().session
    session.slot_factory = store.RequestSlot
    session.open()
    broker.establish_push_baseline(session)
    probe = store.RequestSlot('192.0.2.17')
    attempts = []
    def while_resuming():
        broker.queue(lambda: attempts.append(probe.acquire()), delay=100)
        broker.message(session.status_topic, {'id': 1, 'method': 6000, 'result': {
            'machine_status': {'sub_status': 2401}}}, delay=122)
    broker.on_command = while_resuming
    session.control('resume')
    assert attempts == [False]
    assert broker.methods()[:4] == [1001, 1002, 1002, 1023]
    assert broker.methods()[4:] == [1002] * 12
    assert not probe.acquire()
    broker.now += 2
    assert probe.acquire()


@pytest.mark.parametrize('new_process', [False, True])
def test_job_id_learned_after_start_also_fences_the_terminal_report(farm, new_process):
    from core.restart_questions import ENDED_UNKNOWN
    db, broker, worker = farm
    del broker.full['print_status']['uuid']
    thread = worker()
    thread.session.open()
    broker.establish_push_baseline(thread.session)
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 1, 'method': 6000, 'result': {'print_status': {'uuid': 'first-job'}}}))
    thread.session.close()
    if new_process:
        from modules.notifications import job_events
        job_events._active_print_jobs.clear()
        thread = worker()
    broker.full['machine_status'].update(status=1, sub_status=0)
    broker.full['print_status'].update(uuid='second-job', state='complete')
    thread.session.open()
    assert db.execute(text('SELECT ended_at,error_code FROM print_jobs WHERE printer_id=9')).one() == (None, ENDED_UNKNOWN)


def test_restart_waits_through_initialization_for_idle_reconciliation(farm):
    from core.restart_questions import ENDED_UNKNOWN
    db, broker, worker = farm
    worker().session.open()
    broker.full['machine_status'].update(status=0, sub_status=0)
    thread = worker()
    thread.session.open()
    assert db.execute(text('SELECT status FROM print_jobs WHERE printer_id=9')).scalar_one() == 'running'
    broker.establish_push_baseline(thread.session)
    thread.session.receive(thread.session.status_topic, json.dumps({'id': 1, 'method': 6000, 'result': {
        'machine_status': {'status': 1}, 'print_status': {'state': 'standby'}}}))
    assert db.execute(text('SELECT ended_at,error_code FROM print_jobs WHERE printer_id=9')).one() == (None, ENDED_UNKNOWN)


@pytest.mark.parametrize('intermediate_busy', [False, True])
def test_same_session_idle_closes_print_with_unknown_outcome(farm, intermediate_busy):
    from core.restart_questions import ENDED_UNKNOWN
    db, broker, worker = farm
    if not intermediate_busy:
        del broker.full['print_status']['uuid']  # Only the preceding ACTIVE state identifies a print.
    thread = worker()
    thread.session.open()
    if intermediate_busy:
        broker.full['machine_status']['status'] = 5
        thread.session.read(1002)
    broker.full['machine_status']['status'] = 1
    broker.full['print_status']['state'] = 'standby'
    thread.session.read(1002)
    assert db.execute(text('SELECT status,ended_at,error_code FROM print_jobs WHERE printer_id=9')).one() == (
        'cancelled', None, ENDED_UNKNOWN)
    assert thread.job is None


def test_replacement_active_job_leaves_old_outcome_unknown(farm):
    from core.restart_questions import ENDED_UNKNOWN
    db, broker, worker = farm
    thread = worker()
    thread.session.open()
    broker.full['print_status']['uuid'] = 'replacement'
    thread.session.read(1002)
    rows = db.execute(text('SELECT job_id,status,ended_at,error_code FROM print_jobs WHERE printer_id=9 ORDER BY id')).all()
    assert rows == [('cc2_sample-job', 'cancelled', None, ENDED_UNKNOWN), ('cc2_replacement', 'running', None, None)]


def test_reconciliation_drops_tracking_for_already_closed_row(farm):
    from modules.notifications import job_events
    db, _, worker = farm
    worker().session.open()
    db.execute(text("UPDATE print_jobs SET status='completed' WHERE printer_id=9"))
    db.commit()
    assert job_events.reconcile_unconfirmed_end(9, 'cc2_sample-job', unknown=True)
    assert 9 not in job_events._active_print_jobs
    assert db.execute(text('SELECT status FROM print_jobs WHERE printer_id=9')).scalar_one() == 'completed'


@both_databases
def test_unconfirmed_end_is_idempotent(farm):
    from core.restart_questions import ENDED_UNKNOWN
    from modules.notifications import job_events
    db, _, worker = farm
    worker().session.open()
    job_id = db.execute(text("SELECT id FROM print_jobs WHERE printer_id=9 AND status='running'")).scalar_one()
    assert job_events._active_print_jobs[9] == job_id
    row = text('SELECT id,status,ended_at,error_code FROM print_jobs WHERE printer_id=9')
    assert job_events.reconcile_unconfirmed_end(9, None, unknown=True) is True
    assert db.execute(row).one() == (job_id, 'cancelled', None, ENDED_UNKNOWN)
    assert 9 not in job_events._active_print_jobs
    record = controls.get(db, f'restart_print:{job_id}')
    assert record['reported_result'] == 'unknown'

    assert job_events.reconcile_unconfirmed_end(9, None, unknown=True) is True
    assert db.execute(row).one() == (job_id, 'cancelled', None, ENDED_UNKNOWN)
    assert controls.get(db, f'restart_print:{job_id}') == record
    assert 9 not in job_events._active_print_jobs


def test_delta_sequence_renames_unknown_row_once(farm, monkeypatch):
    from modules.notifications import event_dispatcher
    db, broker, worker = farm
    broker.full['machine_status'].update(status=1, sub_status=0, progress=0)
    broker.full['print_status'] = {'state': 'standby'}
    thread = worker()
    calls = []
    real_learned = event_dispatcher.on_print_name_learned
    def tracked(printer_id, physical_job_id, filename, replace=None):
        calls.append((printer_id, physical_job_id, filename))
        return real_learned(printer_id, physical_job_id, filename, replace=replace)
    monkeypatch.setattr(event_dispatcher, 'on_print_name_learned', tracked)

    thread.session.open()
    broker.establish_push_baseline(thread.session)
    assert db.execute(text('SELECT count(*) FROM print_jobs WHERE printer_id=9')).scalar_one() == 0

    # Delta into printing with no filename -> running row starts as 'Unknown'.
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 1, 'method': 6000, 'result': {
            'machine_status': {'status': 2, 'sub_status': 2075, 'progress': 1},
            'print_status': {'state': 'printing', 'uuid': 'late-1', 'total_layer': 200},
        }}))
    assert db.execute(text('SELECT job_name,status FROM print_jobs WHERE printer_id=9')).one() == ('Unknown', 'running')
    assert calls == []

    # Later delta supplies the real filename -> row renamed once.
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 2, 'method': 6000, 'result': {
            'machine_status': {'progress': 5},
            'print_status': {'filename': 'benchy.gcode'},
        }}))
    assert db.execute(text('SELECT job_name,status FROM print_jobs WHERE printer_id=9')).one() == ('benchy.gcode', 'running')
    assert calls == [(9, 'cc2_late-1', 'benchy.gcode')]

    # Further deltas with the same or a different filename do not rename again.
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 3, 'method': 6000, 'result': {
            'machine_status': {'progress': 10},
            'print_status': {'filename': 'benchy.gcode'},
        }}))
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 4, 'method': 6000, 'result': {
            'machine_status': {'progress': 15},
            'print_status': {'filename': 'renamed-again.gcode'},
        }}))
    assert db.execute(text('SELECT job_name,status FROM print_jobs WHERE printer_id=9')).one() == ('benchy.gcode', 'running')
    assert calls == [(9, 'cc2_late-1', 'benchy.gcode')]


@pytest.mark.parametrize('blank', ['', '   ', '\t'])
def test_empty_or_whitespace_filename_at_start_behaves_like_missing(farm, blank):
    db, broker, worker = farm
    broker.full['print_status'].update(filename=blank, uuid='blank-1')
    thread = worker()
    thread.session.open()
    broker.establish_push_baseline(thread.session)
    assert db.execute(text('SELECT job_name,status FROM print_jobs WHERE printer_id=9')).one() == ('Unknown', 'running')

    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 1, 'method': 6000, 'result': {'print_status': {'filename': 'real-file.gcode'}}}))
    assert db.execute(text('SELECT job_name,status FROM print_jobs WHERE printer_id=9')).one() == ('real-file.gcode', 'running')


def test_name_present_at_start_makes_no_second_write(farm, monkeypatch):
    from modules.notifications import event_dispatcher
    db, broker, worker = farm
    learned = Mock()
    monkeypatch.setattr(event_dispatcher, 'on_print_name_learned', learned)
    thread = worker()
    thread.session.open()
    broker.establish_push_baseline(thread.session)
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 1, 'method': 6000, 'result': {'machine_status': {'progress': 50}}}))
    assert db.execute(text('SELECT job_name,status FROM print_jobs WHERE printer_id=9')).one() == ('sample.gcode', 'running')
    learned.assert_not_called()


def test_different_uuid_mid_print_does_not_rename_earlier_row(farm):
    from core.restart_questions import ENDED_UNKNOWN
    db, broker, worker = farm
    broker.full['print_status'].update(filename='', uuid='first-uuid')
    thread = worker()
    thread.session.open()
    broker.establish_push_baseline(thread.session)
    assert db.execute(text('SELECT job_id,job_name,status FROM print_jobs WHERE printer_id=9')).all() == [
        ('cc2_first-uuid', 'Unknown', 'running')]

    # A different uuid arrives mid-print with a filename: close first as Unknown, start second with its name.
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 1, 'method': 6000, 'result': {
            'print_status': {'uuid': 'second-uuid', 'filename': 'second.gcode'}}}))
    rows = db.execute(
        text('SELECT job_id,job_name,status,error_code FROM print_jobs WHERE printer_id=9 ORDER BY id')
    ).all()
    assert rows == [
        ('cc2_first-uuid', 'Unknown', 'cancelled', ENDED_UNKNOWN),
        ('cc2_second-uuid', 'second.gcode', 'running', None),
    ]

    # A third print starts without a filename after the second had one: must not inherit second's name,
    # and learning its own name later renames only the third row.
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 2, 'method': 6000, 'result': {
            'print_status': {'uuid': 'third-uuid', 'filename': ''}}}))
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 3, 'method': 6000, 'result': {
            'print_status': {'filename': 'third.gcode'}}}))
    rows = db.execute(
        text('SELECT job_id,job_name,status FROM print_jobs WHERE printer_id=9 ORDER BY id')
    ).all()
    assert rows == [
        ('cc2_first-uuid', 'Unknown', 'cancelled'),
        ('cc2_second-uuid', 'second.gcode', 'cancelled'),
        ('cc2_third-uuid', 'third.gcode', 'running'),
    ]


def test_new_uuid_can_replace_inherited_filename_once(farm, monkeypatch):
    from modules.notifications import event_dispatcher
    db, broker, worker = farm
    learned = Mock(wraps=event_dispatcher.on_print_name_learned)
    monkeypatch.setattr(event_dispatcher, 'on_print_name_learned', learned)
    thread = worker()
    thread.session.open()
    broker.establish_push_baseline(thread.session)

    def delta(sequence, **fields):
        thread.session.receive(thread.session.status_topic, json.dumps({
            'id': sequence, 'method': 6000, 'result': {'print_status': fields}}))

    rows = text('SELECT job_id,job_name,filename,status FROM print_jobs WHERE printer_id=9 ORDER BY id')
    previous = ('cc2_sample-job', 'sample.gcode', 'sample.gcode', 'cancelled')
    delta(1, uuid='replacement')
    delta(2, filename='sample.gcode')
    assert db.execute(rows).all() == [previous, ('cc2_replacement', 'sample.gcode', 'sample.gcode', 'running')]
    learned.assert_not_called()

    delta(3, filename='new.gcode')
    delta(4, filename='later.gcode')
    assert db.execute(rows).all() == [previous, ('cc2_replacement', 'new.gcode', 'new.gcode', 'running')]
    assert thread.filename == 'new.gcode'
    learned.assert_called_once()


def test_late_name_write_failure_warns_once_and_tracks_print(farm, monkeypatch, caplog):
    from modules.notifications import event_dispatcher
    _, broker, worker = farm
    broker.full['print_status'].update(uuid='', filename='')
    thread = worker()
    thread.session.open()
    broker.establish_push_baseline(thread.session)
    learned = Mock(side_effect=RuntimeError('write failed'))
    monkeypatch.setattr(event_dispatcher, 'on_print_name_learned', learned)
    caplog.clear()

    for sequence in (1, 2):
        thread.session.receive(thread.session.status_topic, json.dumps({
            'id': sequence, 'method': 6000, 'result': {
                'print_status': {'uuid': 'late-id', 'filename': 'late.gcode'}}}))
    assert (thread.previous, thread.job, thread.filename) == ('PRINTING', 'late-id', 'late.gcode')
    learned.assert_called_once()
    assert len([r for r in caplog.records if r.name == monitor.__name__ and r.levelname == 'WARNING']) == 1


def test_completion_after_late_name_records_real_name(farm, monkeypatch):
    from modules.notifications import event_dispatcher
    db, broker, worker = farm
    broker.full['machine_status'].update(status=1, sub_status=0, progress=0)
    broker.full['print_status'] = {'state': 'standby'}
    completed = []
    real_complete = event_dispatcher.on_print_complete
    def tracked_complete(printer_id, filename, duration_seconds=None, filament_used_g=None):
        completed.append((printer_id, filename))
        return real_complete(printer_id, filename, duration_seconds, filament_used_g)
    monkeypatch.setattr(event_dispatcher, 'on_print_complete', tracked_complete)

    thread = worker()
    thread.session.open()
    broker.establish_push_baseline(thread.session)
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 1, 'method': 6000, 'result': {
            'machine_status': {'status': 2, 'sub_status': 2075, 'progress': 1},
            'print_status': {'state': 'printing', 'uuid': 'complete-1', 'print_duration': 10},
        }}))
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 2, 'method': 6000, 'result': {
            'print_status': {'filename': 'gearbox.gcode'},
        }}))
    thread.session.receive(thread.session.status_topic, json.dumps({
        'id': 3, 'method': 6000, 'result': {
            'machine_status': {'status': 1, 'sub_status': 0, 'progress': 100},
            'print_status': {'state': 'complete', 'print_duration': 600},
        }}))

    assert completed == [(9, 'gearbox.gcode')]
    assert db.execute(
        text('SELECT job_name,status FROM print_jobs WHERE printer_id=9')
    ).one() == ('gearbox.gcode', 'completed')
    assert db.execute(
        text('SELECT item_name,status FROM jobs WHERE printer_id=9')
    ).one() == ('gearbox', 'completed')


def test_running_row_with_real_name_is_never_overwritten(farm):
    from modules.notifications import job_events
    db, broker, worker = farm
    job_events.on_print_start(9, 'ODIN Dispatched Part', 120, physical_job_id='cc2_disp-1')
    # Even if a late-name call arrives for that printer / physical job id, the real name stays intact.
    assert job_events.on_print_name_learned(9, 'cc2_disp-1', 'late-from-printer.gcode') is False
    assert job_events.on_print_name_learned(9, None, 'late-from-printer.gcode') is False
    assert db.execute(
        text('SELECT job_name,filename,status FROM print_jobs WHERE printer_id=9')
    ).one() == ('ODIN Dispatched Part', 'ODIN Dispatched Part', 'running')



@both_databases
def test_start_mailbox_only_the_original_monitor_can_publish_once(farm):
    from modules.printers.dispatch_loading import _get_printer_info
    db, broker, worker = farm
    broker.full['machine_status'].update(status=1, sub_status=0)
    broker.full['print_status']['state'] = 'standby'
    thread = worker()
    thread.session.open()
    support_levels.set_experimental_enabled(db, db.get(Printer, 9), False, 3, send_jobs=True)
    db.commit()
    creds = _get_printer_info(9)
    live = controls.get(db, 'cc2_live:9')
    db.commit()
    with ThreadPoolExecutor() as executor:
        result = executor.submit(controls.start, creds, live, 'odin-dispatch-' + 'a' * 32 + '.gcode')
        until = time.monotonic() + 4
        while not result.done() and time.monotonic() < until:
            controls.deliver(9, thread.session, thread.fingerprint)
            time.sleep(.02)
        assert result.result(timeout=1) is True
    controls.deliver(9, thread.session, thread.fingerprint)
    assert broker.methods().count(1020) == 1 and len(broker.sessions) == 1
    old = controls.get(db, 'cc2_command:9')
    controls.put(db, 'cc2_command:9', dict(old, phase='pending', claim_by=time.time() + 4))
    db.commit()
    thread.session.open()
    controls.deliver(9, thread.session, thread.fingerprint)
    assert broker.methods().count(1020) == 1


@pytest.mark.parametrize('change', ['revoked', 'busy', 'tray', 'fault'])
def test_start_rechecks_authority_and_live_state_at_publish(farm, change):
    db, broker, worker = farm
    broker.full['machine_status'].update(status=1, sub_status=0)
    broker.full['print_status']['state'] = 'standby'
    thread = worker()
    thread.session.open()
    support_levels.set_experimental_enabled(db, db.get(Printer, 9), True, 3, send_jobs=True)
    controls.put(db, 'cc2_command:9', dict(id='test', phase='pending', session=thread.session.client_id,
        action='start', filename='test.gcode', slots=[], claim_by=time.time() + 4, expires=time.time() + 15))
    db.commit()

    def during_spacing():
        if change == 'revoked':
            support_levels.set_experimental_enabled(db, db.get(Printer, 9), True, 3, send_jobs=False)
            db.commit()
        elif change == 'busy':
            thread.session.raw['machine_status']['status'] = 5
        elif change == 'fault':
            thread.session.raw['machine_status']['exception_status'] = [109]
        else:
            thread.session.raw['canvas_info'] = dict(active_canvas_id=0, active_tray_id=1)
    broker.queue(during_spacing)
    controls.deliver(9, thread.session, thread.fingerprint)
    assert controls.get(db, 'cc2_command:9')['error']
    assert 1020 not in broker.methods()


def test_reported_firmware_history(farm):
    db, broker, worker = farm
    thread = worker()
    thread.session.open()
    assert db.scalar(text('SELECT version FROM printer_firmware WHERE printer_id=9')) == broker.attrs['firmware_version']
