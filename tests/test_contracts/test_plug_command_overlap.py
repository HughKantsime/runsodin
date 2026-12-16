"""B236 characterization. Real dispatch, routes, timers and journal, offline transports."""
import importlib.util
import json
import multiprocessing
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import text

from modules.notifications import mqtt_republish
from modules.printers import dispatch, plug_http_protocol, plug_power_acquisition, power_fence
from modules.printers import routes_smart_plug, smart_plug
from tests.test_contracts.dispatch_test_support import configure_dispatch
from tests.test_contracts.test_api_token_delegation_behavior import interactive_headers, token_client
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_session

pytestmark = pytest.mark.parametrize('native_engine', [
    'sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql),
], indirect=True)

A, B = 59, 60
LEGACY = ('homeassistant', 'mqtt')
ALL = ('tasmota', *LEGACY)
HOST = '192.0.2.13'
ENTITY = 'switch.fixture'
STARTED = (True, 'Print started')


@pytest.fixture
def review_db(native_engine, monkeypatch):
    from core import db, db_compat
    for module in (db, db_compat):
        monkeypatch.setattr(module, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
        monkeypatch.setattr(module, 'IS_POSTGRES', native_engine.dialect.name == 'postgresql')
    with review_session(native_engine) as session:
        yield session


def _inline_process(*, target, args, daemon):
    # Run the actual worker and receipt parser with the same in-memory fake as
    # the API. A spawned interpreter would lose the transport replacements.
    # Use the worker's in-process clock. Only a spawned sender can arm SIGALRM.
    sender, config, deadline = args
    return SimpleNamespace(start=lambda: target(sender, config, deadline.monotonic_end, parent_pid=None),
                           exitcode=0, is_alive=lambda: False,
                           join=lambda timeout: None, close=lambda: None)


class Plug:
    def __init__(self, engine, client):
        self.engine, self.client = engine, client
        self.on = True
        self.trace = []
        self.entered, self.release = threading.Event(), threading.Event()
        self.release.set()

    def record(self, event):
        self.trace.append((time.monotonic_ns(), event))

    def command(self, action):
        self.record(action)
        if not self.entered.is_set():
            self.entered.set()
            assert self.release.wait(15)
        self.on = not self.on if action == 'TOGGLE' else action == 'ON'
        self.record('applied ' + action)

    @contextmanager
    def in_flight(self, function, *args):
        # Hold the first request after receipt but before relay application.
        self.release.clear()
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(function, *args)
            try:
                assert self.entered.wait(10)
                yield first
            finally:
                self.release.set()
                first.result(timeout=15)

    def http(self, url, method='GET', headers=None, data=None, timeout=None):
        if self.kind == 'tasmota':
            prefix = f'http://{HOST}/cm?cmnd=Power%20'
            assert url.startswith(prefix)
            action = url[len(prefix):]
            if action:
                self.command(action)
            else:
                self.record('read')
            return 200, json.dumps({'POWER': 'ON' if self.on else 'OFF'})
        assert self.kind == 'homeassistant'
        if method == 'POST':
            assert json.loads(data) == {'entity_id': ENTITY}
            service = url.removeprefix(f'http://{HOST}/api/services/switch/')
            self.command({'turn_on': 'ON', 'turn_off': 'OFF', 'toggle': 'TOGGLE'}[service])
            return 200, '[]'
        assert url == f'http://{HOST}/api/states/{ENTITY}'
        self.record('read')
        return 200, json.dumps({'state': 'on' if self.on else 'off'})

    def broker(self, *args, **kwargs):
        def publish(topic, action, qos, retain):
            assert (self.kind, topic, qos, retain) == ('mqtt', ENTITY, 1, False)
            self.command(action)
            return SimpleNamespace(rc=0, wait_for_publish=lambda timeout: None, is_published=lambda: True)

        def connect(host, port, keepalive):
            assert (host, port) == (HOST, 1883)
            client.on_connect(client, None, None, 0)
            return 0

        client = SimpleNamespace(connect=connect, loop_start=lambda: 0, publish=publish,
                                 disconnect=lambda: None, loop_stop=lambda: None)
        return client

    def adapter(self, job_id, *args, **kwargs):
        self.record(f'start {job_id}')
        return True, 'Accepted'

    def configure(self, kind, *printers):
        self.kind = kind
        config = dict(type=kind, auto_on=True, auto_off=True, cooldown_minutes=0)
        if kind != 'mqtt':
            config['host'] = HOST if kind == 'tasmota' else 'http://' + HOST
        if kind != 'tasmota':
            config['entity_id'] = ENTITY
        if kind == 'homeassistant':
            config['auth_token'] = 'synthetic'
        for pid in printers:
            assert self.client.put(f'/printers/{pid}/plug', json=config).status_code == 200

    def manual(self, pid, action, **kwargs):
        return self.client.post(f'/printers/{pid}/plug/{action.lower()}', **kwargs)

    def audits(self, action):
        with self.engine.connect() as conn:
            return conn.execute(text('SELECT details FROM audit_logs WHERE action=:a'), {'a': action}).scalars().all()

    def cooldown(self, pid, module=smart_plug):
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE printers SET last_seen=CURRENT_TIMESTAMP WHERE id=:pid"), {'pid': pid})
            conn.execute(text("""
                INSERT INTO print_jobs(id,printer_id,filename,started_at,status,observed_received_at)
                VALUES(599,:pid,'previous.gcode',CURRENT_TIMESTAMP,'completed',CURRENT_TIMESTAMP)
            """), {'pid': pid})
        # Drive the real zero-delay callback exactly once, at the chosen boundary.
        with patch.object(threading.Timer, 'start', lambda timer: None):
            module.on_print_complete(pid, print_job_id=599)
        return module._cooldown_timers[pid]

    def journal(self):
        with self.engine.connect() as conn:
            return conn.execute(text(
                'SELECT printer_id,purpose,state,outcome FROM power_target_operations'
            )).all()

    @property
    def dispatch_on(self):
        return ['ON', 'applied ON'] + (['read'] if self.kind == 'homeassistant' else []) + ['start 53']

    def check(self, events, on, cached, journal=()):
        assert self.on is on
        assert self.journal() == list(journal)
        with self.engine.connect() as conn:
            jobs = conn.execute(text('SELECT id,status FROM jobs WHERE id IN (53,54) ORDER BY id')).all()
            assert jobs == [(jid, 'printing' if f'start {jid}' in events else 'scheduled') for jid in (53, 54)]
        # /plug returns the last observation. The Printers page uses /state,
        # which performs a new read and can repair a stale per-printer cache.
        for pid, state in cached.items():
            path = f'/printers/{pid}/plug'
            expected = None if self.kind == 'mqtt' else state
            assert self.client.get(path).json()['power_state'] == expected
            live = self.client.get(path + '/state')
            if self.kind == 'mqtt':
                assert live.status_code == 400
            else:
                assert live.json() == {'power_state': on}
                assert self.client.get(path).json()['power_state'] == on
                events.append('read')
        assert [event for _, event in self.trace] == events
        times = [stamp for stamp, _ in self.trace]
        assert times == sorted(times)


@pytest.fixture
def plug(review_db, token_client, tmp_path, monkeypatch):
    engine, _ = configure_dispatch(review_db, tmp_path, monkeypatch)
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO printers(id,name,api_type,api_host,is_active,org_id,slot_count,
                                 bed_x_mm,bed_y_mm,nozzle_diameter,gcode_state)
            VALUES(60,'Second printer','moonraker','192.0.2.12',TRUE,1,1,256,256,.4,'IDLE')
        """))
        conn.execute(text("INSERT INTO filament_slots(printer_id,slot_number,filament_type) VALUES(60,1,'PLA')"))
        conn.execute(text('UPDATE jobs SET printer_id=60 WHERE id=54'))
    client, _ = token_client
    client.app.include_router(routes_smart_plug.router)
    client.headers.update(interactive_headers())
    fake = Plug(engine, client)
    monkeypatch.setattr(dispatch, '_dispatch_moonraker', fake.adapter)
    monkeypatch.setattr(smart_plug, '_cooldown_timers', {})
    monkeypatch.setattr(smart_plug.plug_safety, '_last_notice', {})
    monkeypatch.setattr(smart_plug, '_power_locks', {})
    monkeypatch.setattr(plug_power_acquisition, '_spawn_context', lambda: SimpleNamespace(
        Pipe=multiprocessing.Pipe, Process=_inline_process))
    monkeypatch.setattr(plug_http_protocol, 'http_request', fake.http)
    from core.mqtt_connection_snapshot import MqttConnectionSnapshot
    snapshot = MqttConnectionSnapshot(HOST, 1883, '', '', False)
    monkeypatch.setattr(mqtt_republish, 'get_power_connection_snapshot', lambda **kwargs: snapshot)
    monkeypatch.setattr('core.itar_connect.mqtt_client', fake.broker)
    shared = fake.broker()
    monkeypatch.setattr(mqtt_republish, '_get_client', lambda: shared)
    monkeypatch.setattr(mqtt_republish, '_client', shared)
    return fake


@pytest.fixture
def monitor(plug, monkeypatch):
    # Monitor daemons register their own subscribers. Load the same code with
    # independent locks and timers, sharing only the database and fake transport.
    spec = importlib.util.spec_from_file_location('monitor_smart_plug', smart_plug.__file__)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    module.engine = plug.engine
    return module


@pytest.mark.parametrize('kind', ALL)
def test_dispatches_share_one_destination(plug, kind):
    # B236: parked, overlap possible
    plug.configure(kind, A, B)
    plug.on = False
    with plug.in_flight(dispatch.dispatch_job, A, 53) as first:
        assert plug.journal() == []
        assert dispatch.dispatch_job(B, 54) == STARTED
        assert not first.done()
    assert first.result() == STARTED
    plug.check(['ON', *plug.dispatch_on[:-1], 'start 54', *plug.dispatch_on[1:]], True, {A: True, B: True})


@pytest.mark.parametrize('kind', LEGACY)
@pytest.mark.parametrize('pid', [A, B])
@pytest.mark.parametrize('action', ['OFF', 'TOGGLE'])
def test_manual_can_cut_power_after_start(plug, kind, pid, action):
    # B236: parked, overlap possible
    plug.configure(kind, A, B)
    with plug.in_flight(plug.manual, pid, action) as first:
        assert dispatch.dispatch_job(A, 53) == STARTED
    response = first.result()
    assert response.status_code == 200
    assert response.json() == ({'power_state': False} if kind == 'homeassistant'
                               else {'accepted': True, 'power_state': None})
    events = [action, *plug.dispatch_on, 'applied ' + action]
    if kind == 'homeassistant':
        events.append('read')
    plug.check(events, False, {A: True, B: None, pid: False})


@pytest.mark.parametrize('kind', LEGACY)
@pytest.mark.parametrize('pid', [A, B])
@pytest.mark.parametrize('action', ['OFF', 'TOGGLE'])
def test_manual_finishes_while_dispatch_on_is_in_flight(plug, kind, pid, action):
    # B236: parked for unreadable MQTT TOGGLE only. A readable ON needs confirmation.
    plug.configure(kind, A, B)
    with plug.in_flight(dispatch.dispatch_job, A, 53) as first:
        response = plug.manual(pid, action)
        guarded = action == 'OFF' or kind == 'homeassistant'
        if guarded:
            assert response.status_code == 409
            detail = response.json()['detail']
            assert detail['code'] == 'plug_busy' and detail['busy_printers'] == ['Owned dispatch test']
            assert plug.on and not plug.audits('plug_power_cut_confirmed')
            response = plug.manual(pid, action, json={'confirm_power_cut': True})
            audits = plug.audits('plug_power_cut_confirmed')
            assert len(audits) == 1 and 'Owned dispatch test' in str(audits)
        assert response.status_code == 200
        assert response.json() == ({'power_state': False} if kind == 'homeassistant'
                                   else {'accepted': True, 'power_state': None})
        assert not plug.on and not first.done()
    assert first.result() == STARTED
    reads = ['read', 'read'] if action == 'TOGGLE' and kind == 'homeassistant' else []
    events = ['ON', *reads, action, 'applied ' + action]
    if kind == 'homeassistant':
        events.append('read')
    plug.check([*events, *plug.dispatch_on[1:]], True, {A: True, B: False if pid == B else None})


@pytest.mark.parametrize('action', ['OFF', 'TOGGLE'])
def test_tasmota_same_printer_manual_owns_target(plug, action):
    # B236: prevented by the dispatch target lock
    plug.configure('tasmota', A)
    with plug.in_flight(plug.manual, A, action) as first:
        ok, reason = dispatch.dispatch_job(A, 53)
        assert not ok and 'target ownership conflict' in reason
    assert first.result().json() == {'power_state': False}
    plug.check([action, 'applied ' + action], False, {A: False},
               [(A, 'manual_' + action.lower(), 'complete', 'off_observed')])


def test_tasmota_dispatch_owns_target(plug):
    # B236: prevented by the dispatch target lock
    plug.configure('tasmota', A)
    with plug.in_flight(dispatch.dispatch_job, A, 53) as first:
        for action in ('OFF', 'TOGGLE'):
            assert plug.manual(A, action).status_code == 409
    assert first.result() == STARTED
    plug.check(['ON', 'read', *plug.dispatch_on[1:]], True, {A: True})


@pytest.mark.parametrize('pid', [A, B])
def test_tasmota_already_shared(plug, pid):
    # B236: prevented by the duplicate destination check
    plug.configure('tasmota', A, B)
    assert power_fence._snapshot(smart_plug, pid, 'manual_off') is None
    for action in ('OFF', 'TOGGLE'):
        assert plug.manual(pid, action).status_code == 409
    plug.cooldown(pid).function()
    with plug.in_flight(dispatch.dispatch_job, A, 53) as first:
        for action in ('OFF', 'TOGGLE'):
            assert plug.manual(pid, action).status_code == 409
    assert first.result() == STARTED
    plug.check(['ON', 'read', *plug.dispatch_on[1:]], True, {A: True, B: None, pid: True})


@pytest.mark.parametrize('source', ['OFF', 'TOGGLE', 'cooldown'])
def test_tasmota_share_added_after_command_started(plug, source):
    # B236: parked, overlap possible
    plug.configure('tasmota', B)
    action = 'OFF' if source == 'cooldown' else source
    purpose = 'cooldown_off' if source == 'cooldown' else 'manual_' + action.lower()
    send = plug.cooldown(B).function if source == 'cooldown' else lambda: plug.manual(B, action)
    with plug.in_flight(send) as first:
        assert plug.journal() == [(B, purpose, 'command_started', None)]
        plug.configure('tasmota', A)
        assert dispatch.dispatch_job(A, 53) == STARTED
    if source != 'cooldown':
        assert first.result().status_code == 409
    plug.check([action, *plug.dispatch_on, 'applied ' + action], False, {A: True, B: None},
               [(B, purpose, 'cleanup_uncertain', None)])


@pytest.mark.parametrize('kind', ALL)
def test_dispatch_cancels_pending_local_cooldown(plug, kind):
    # B236: prevented by dispatch cancelling the same printer's timer
    plug.configure(kind, A)
    timer = plug.cooldown(A)
    assert dispatch.dispatch_job(A, 53) == STARTED
    assert timer.finished.is_set() and A not in smart_plug._cooldown_timers
    timer.function()  # Even a callback already queued cannot act.
    plug.check(plug.dispatch_on, True, {A: True})


@pytest.mark.parametrize('kind', ALL)
def test_monitor_timer_due_after_next_start(plug, monitor, kind):
    # B236: prevented by the active print and dispatch claim check
    plug.configure(kind, A)
    timer = plug.cooldown(A, monitor)
    assert dispatch.dispatch_job(A, 53) == STARTED
    assert monitor._cooldown_timers[A] is timer and not timer.finished.is_set()
    assert not monitor._auto_off_safe(A)
    timer.function()
    assert A not in monitor._cooldown_timers
    plug.check(plug.dispatch_on, True, {A: True})


def test_tasmota_cooldown_owns_target(plug, monitor):
    # B236: prevented by the dispatch target lock
    plug.configure('tasmota', A)
    with plug.in_flight(plug.cooldown(A, monitor).function):
        assert plug.journal() == [(A, 'cooldown_off', 'command_started', None)]
        ok, reason = dispatch.dispatch_job(A, 53)
        assert not ok and 'target ownership conflict' in reason
    plug.check(['OFF', 'applied OFF'], False, {A: False},
               [(A, 'cooldown_off', 'complete', 'off_observed')])


@pytest.mark.parametrize('kind', LEGACY)
def test_local_cooldown_finishes_before_dispatch_on(plug, kind):
    # B236: prevented by the process-local printer power lock
    plug.configure(kind, A)
    timer = plug.cooldown(A)
    lock = smart_plug._printer_power_lock(A)

    def acquire(timeout):
        # Release the fake OFF only once dispatch contends on the actual lock.
        assert not lock.acquire(blocking=False)
        plug.release.set()
        return lock.acquire(timeout=timeout)

    with plug.in_flight(timer.function):
        with patch.dict(smart_plug._power_locks, {A: SimpleNamespace(acquire=acquire, release=lock.release)}):
            assert dispatch.dispatch_job(A, 53) == STARTED
    events = ['OFF', 'applied OFF']
    if kind == 'homeassistant':
        events.append('read')
    plug.check([*events, *plug.dispatch_on], True, {A: True})


@pytest.mark.parametrize('kind', LEGACY)
@pytest.mark.parametrize('pid', [A, B])
def test_already_sent_monitor_off_can_still_arrive_after_start(plug, monitor, kind, pid):
    # B236: parked, overlap possible
    plug.configure(kind, A, B)
    with plug.in_flight(plug.cooldown(pid, monitor).function):
        assert dispatch.dispatch_job(A, 53) == STARTED
    events = ['OFF', *plug.dispatch_on, 'applied OFF']
    if kind == 'homeassistant':
        events.append('read')
    plug.check(events, False, {A: True, B: None, pid: False})


@pytest.mark.parametrize('kind', LEGACY)
def test_shared_printer_cooldown_due_after_start(plug, kind):
    # B236a: prevented even though B's timer was not cancelled
    plug.configure(kind, A, B)
    timer = plug.cooldown(B)
    assert dispatch.dispatch_job(A, 53) == STARTED
    assert smart_plug._cooldown_timers[B] is timer and not timer.finished.is_set()
    timer.function()
    plug.check(plug.dispatch_on, True, {A: True, B: None})
    assert_skip(plug)


@pytest.mark.parametrize('phase', ['preparing', 'command_started', 'release_pending', 'cleanup_uncertain'])
def test_tasmota_unfinished_operation_only_blocks_its_own_printer(plug, phase):
    # B236: parked, overlap possible
    plug.configure('tasmota', B)
    transition = power_fence._stage_transition

    def interrupt(conn, owner, revision, current, target, **kwargs):
        # Fail journal writes leaving the selected phase. For cleanup_uncertain
        # let cleanup commit after the observed OFF could not be recorded.
        if current == phase or (phase == 'cleanup_uncertain' and target == 'release_pending'):
            raise RuntimeError('Interrupted journal write')
        return transition(conn, owner, revision, current, target, **kwargs)

    # B235a closes preparing in the owner's finally. Simulate losing the
    # owner before that cleanup too, to retain this parked crash state.
    with patch.object(power_fence, '_stage_transition', interrupt), \
            patch.object(power_fence, '_finish_unsent', side_effect=RuntimeError('Owner lost')):
        assert plug.manual(B, 'OFF').status_code == 409
    outcome = 'off_observed' if phase == 'release_pending' else None
    retained = [(B, 'manual_off', phase, outcome)]
    assert plug.journal() == retained
    plug.configure('tasmota', A)
    with plug.engine.connect() as conn:
        destination = conn.execute(text('SELECT destination_key FROM power_target_operations')).scalar_one()
    assert power_fence._destination(smart_plug.get_plug_config(A)) == destination
    ok, reason = dispatch.dispatch_job(B, 54)
    refusal = ('outcome of an earlier smart plug command is unknown'
               if phase in ('command_started', 'cleanup_uncertain') else 'unresolved dispatch claim or sender')
    assert not ok and refusal in reason
    assert dispatch.dispatch_job(A, 53) == STARTED
    events = [] if phase == 'preparing' else ['OFF', 'applied OFF']
    plug.check([*events, *plug.dispatch_on], True, {A: True, B: False if events else None}, retained)


def assert_skip(plug):
    assert len(plug.audits('plug_auto_off_skipped')) == 1
    notes = [plug.client.get(f'/printers/{pid}/plug').json()['last_skip'] for pid in (A, B)]
    assert notes[0] == notes[1] and notes[0].startswith('Automatic power-off skipped at ')
    assert notes[0].endswith(': Owned dispatch test was busy. ODIN will not switch this plug off automatically for this print.')


def _monitor_engine(url):
    from core.schema.bootstrap import configure_orm
    from tests.test_contracts.test_power_operation_stuck_states import _child_engine
    engine = _child_engine(url)
    configure_orm()
    return engine


def _monitor_process(url, pid, pipe):
    # Own engine, timer and module state. Pause after the old same-printer
    # safety read but BEFORE handing a command to either offline transport.
    engine = _monitor_engine(url)
    mqtt_republish.get_power_connection_snapshot = lambda **kw: SimpleNamespace(host=HOST, port=1883)
    sent = []
    smart_plug.ha_switch = smart_plug.mqtt_power = lambda *a, **kw: sent.append('OFF')
    safe = smart_plug._auto_off_safe

    def pause(printer_id):
        result = safe(printer_id)
        pipe.send(result)
        assert pipe.poll(20) and pipe.recv()
        return result

    smart_plug._auto_off_safe = pause
    Plug(engine, None).cooldown(pid).function()
    pipe.send(sent)
    engine.dispose()


@pytest.mark.parametrize('kind', LEGACY)
@pytest.mark.parametrize('pid', [A, B])
def test_in_flight_monitor_cooldown_can_cut_power_after_start(plug, kind, pid):
    # B236a: dispatch before the final read prevents transmission.
    plug.configure(kind, A, B)
    ctx = multiprocessing.get_context('spawn')
    parent, child = ctx.Pipe()
    process = ctx.Process(target=_monitor_process, args=(plug.engine.url, pid, child))
    process.start()
    child.close()
    try:
        assert parent.poll(15) and parent.recv() is True
        assert dispatch.dispatch_job(A, 53) == STARTED
        parent.send(True)
        assert parent.poll(15) and parent.recv() == []
        process.join(10)
        assert process.exitcode == 0
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)
        parent.close()
    assert_skip(plug)
    plug.check(plug.dispatch_on, True, {A: True, B: None})


@pytest.mark.parametrize('kind', LEGACY)
def test_finished_dispatch_since_scheduling_still_cancels_off(plug, kind):
    plug.configure(kind, A, B)
    timer = plug.cooldown(B)
    assert dispatch.dispatch_job(A, 53) == STARTED
    with plug.engine.begin() as conn:
        conn.execute(text('DELETE FROM printer_dispatch_claims WHERE printer_id=59'))
        conn.execute(text("UPDATE jobs SET status='completed' WHERE id=53"))
    timer.function()
    assert plug.on and not plug.journal()
    assert_skip(plug)
    assert plug.manual(B, 'OFF').status_code == 200


@pytest.mark.parametrize('kind', ALL)
def test_manual_off_after_start_needs_explicit_confirmation(plug, kind):
    plug.configure(kind, A)
    assert dispatch.dispatch_job(A, 53) == STARTED
    for body in ({}, {'confirm_power_cut': False}, {'confirm_power_cut': 1}, {'confirm_power_cut': 'true'}):
        response = plug.manual(A, 'OFF', json=body)
        assert response.status_code == 409 and response.json()['detail']['code'] == 'plug_busy'
    assert plug.on and plug.journal() == []
    if kind in LEGACY:
        assert plug.manual(A, 'OFF', json={'confirm_power_cut': True}).status_code == 200
        assert not plug.on and len(plug.audits('plug_power_cut_confirmed')) == 1


def test_all_busy_names_and_hidden_count(plug):
    plug.configure('homeassistant', A, B)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='paused' WHERE id IN (53,54)"))
    assert plug.manual(A, 'OFF').json()['detail']['busy_printers'] == ['Owned dispatch test', 'Second printer']
    with plug.engine.begin() as conn:
        conn.execute(text('UPDATE printers SET org_id=2,shared=FALSE WHERE id=60'))
    response = plug.manual(A, 'OFF')
    assert response.status_code == 409 and 'Second printer' not in response.text
    assert response.json()['detail']['hidden_count'] == 1
    assert plug.manual(A, 'OFF', json={'confirm_power_cut': True}).status_code == 200
    assert 'Second printer' in str(plug.audits('plug_power_cut_confirmed'))


@pytest.mark.parametrize('kind', ALL)
def test_mismatch_requires_measured_off_and_running_print(plug, kind):
    plug.configure(kind, A)
    path = f'/printers/{A}/plug'
    plug.on = False
    plug.client.get(path + '/state')
    assert plug.client.get(path).json()['power_mismatch'] is False
    with plug.engine.begin() as conn:
        conn.execute(text("""INSERT INTO print_jobs(id,printer_id,filename,started_at,status)
            VALUES(598,59,'active.gcode','2099-01-01 00:00:00','running')"""))
    # The last stored OFF is enough, regardless of when this worker saw it.
    assert plug.client.get(path).json()['power_mismatch'] is (kind != 'mqtt')
    plug.client.get(path + '/state')
    assert plug.client.get(path).json()['power_mismatch'] is (kind != 'mqtt')
    plug.on = True
    plug.client.get(path + '/state')
    assert plug.client.get(path).json()['power_mismatch'] is False


def test_claim_before_power_on_is_not_a_mismatch(plug):
    plug.configure('homeassistant', A)
    plug.on = False
    with plug.in_flight(dispatch.dispatch_job, A, 53) as first:
        assert plug.client.get('/printers/59/plug/state').json()['power_state'] is False
        assert plug.client.get('/printers/59/plug').json()['power_mismatch'] is False
    assert first.result() == STARTED


def test_normalized_destinations(plug):
    from modules.printers.plug_safety import plug_identity
    def key(kind, host, entity=ENTITY, port=1883, payloads=('ON', 'OFF')):
        return plug_identity(kind, host, entity, broker=(host, port), payloads=payloads)
    assert key('tasmota', 'Relay') == key('tasmota', 'relay:80') != key('tasmota', 'relay:81')
    ha = key('homeassistant', 'HTTPS://Hub:443/Room/')
    assert ha == key('homeassistant', 'https://hub/Room')
    for url in ('http://hub/Room', 'https://hub:8443/Room', 'https://hub/room', 'https://alias/Room'):
        assert ha != key('homeassistant', url)
    assert ha != key('homeassistant', 'https://hub/Room', 'switch.other')
    mqtt = key('mqtt', 'Hub')
    assert mqtt == key('mqtt', 'hub')
    assert mqtt != key('mqtt', 'hub', 'Switch.fixture')
    assert mqtt != key('mqtt', 'hub', port=8883)
    assert mqtt != key('mqtt', 'hub', payloads=('1', '0'))


def test_printer_list_identifies_configured_plugs_without_setup_details(plug):
    from modules.printers import routes_crud
    plug.configure('homeassistant', A)
    with plug.engine.begin() as conn:
        conn.execute(text('UPDATE printers SET slot_count=1 WHERE slot_count IS NULL'))
    plug.client.app.include_router(routes_crud.router)
    response = plug.client.get('/printers')
    assert response.status_code == 200
    printer = next(p for p in response.json() if p['id'] == A)
    assert printer['plug_type'] == 'homeassistant'
    assert not {'plug_host', 'plug_auth_token', 'plug_entity_id'} & printer.keys()


@pytest.mark.parametrize('kind', ALL)
def test_failed_safety_read_never_owns_a_command_or_stops_future_work(plug, kind):
    plug.configure(kind, A)
    timer = plug.cooldown(A)
    with patch.object(smart_plug.plug_safety, 'busy_printers', side_effect=RuntimeError('Interrupted')):
        timer.function()
    assert not plug.trace and not plug.journal() and A not in smart_plug._cooldown_timers
    assert plug.manual(A, 'OFF').status_code == 200
    assert dispatch.dispatch_job(A, 53) == STARTED


def test_dispatch_while_mqtt_client_connects_prevents_publication(plug, monkeypatch):
    plug.configure('mqtt', A, B)
    timer = plug.cooldown(B)

    def connect():
        assert dispatch.dispatch_job(A, 53) == STARTED
        return mqtt_republish._client
    monkeypatch.setattr(mqtt_republish, '_get_client', connect)
    timer.function()
    assert_skip(plug)
    assert not plug.audits('plug_auto_off_allowed')
    plug.check(plug.dispatch_on, True, {A: True, B: None})


@pytest.mark.parametrize('kind', ['homeassistant', 'tasmota'])
def test_busy_toggle_from_off_or_unreadable_is_unchanged(plug, kind, monkeypatch):
    plug.configure(kind, A)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='paused' WHERE id=53"))
    plug.on = False
    assert plug.manual(A, 'TOGGLE').json() == {'power_state': True}
    monkeypatch.setattr(smart_plug, 'get_power_state', lambda pid: None)
    assert plug.manual(A, 'TOGGLE').json() == {'power_state': False}
    assert not plug.audits('plug_power_cut_confirmed')


@pytest.mark.parametrize('action', ['OFF', 'TOGGLE'])
def test_refused_confirmed_cut_is_not_audited(plug, action):
    plug.configure('tasmota', A, B)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='printing' WHERE id=54"))
    body = {'confirm_power_cut': True}
    invalid = plug.manual(A, action, json=body, headers={'X-Power-Request-Nonce': 'invalid'})
    assert invalid.status_code == 422
    assert not plug.audits('plug_power_cut_confirmed')
    refused = plug.manual(A, action, json=body)
    assert refused.status_code == 409
    assert refused.json()['detail'] == {
        'code': 'plug_cut_refused',
        'message': 'Power command was refused or its outcome is uncertain; reconcile before retrying. '
                   'To cut power now, do it at the plug or printer.'}
    assert not plug.audits('plug_power_cut_confirmed')
    assert plug.on and not plug.journal()


@pytest.mark.parametrize('kind', LEGACY)
def test_rejected_confirmed_cut_is_not_audited(plug, kind, monkeypatch):
    plug.configure(kind, A)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='paused' WHERE id=53"))
    monkeypatch.setattr(smart_plug, 'ha_switch', lambda *args: None)
    monkeypatch.setattr(mqtt_republish, '_get_client', lambda: None)
    assert plug.manual(A, 'OFF', json={'confirm_power_cut': True}).status_code == 400
    assert not plug.audits('plug_power_cut_confirmed')


@pytest.mark.parametrize('kind', LEGACY)
@pytest.mark.parametrize('state', ['PREPARE', 'RUNNING', 'PAUSED'])
def test_front_panel_print_still_blocks_cooldown_after_monitor_drops(plug, kind, state):
    plug.configure(kind, A, B)
    timer = plug.cooldown(A)
    # B started at the printer. No dispatch, claim or active job was recorded.
    with plug.engine.begin() as conn:
        conn.execute(text("DELETE FROM jobs WHERE printer_id=60"))
        conn.execute(text("UPDATE printers SET gcode_state=:state,last_seen='2020-01-01 00:00:00' WHERE id=60"),
                     {'state': state})
    timer.function()
    assert plug.on and not plug.trace
    assert len(plug.audits('plug_auto_off_skipped')) == 1
    assert not plug.audits('plug_auto_off_allowed')
    smart_plug.plug_safety._last_notice.clear()
    for pid in (A, B):
        status = plug.client.get(f'/printers/{pid}/plug').json()
        assert 'ODIN lost contact with Second printer while it was printing' in status['last_skip']
        assert 'Automatic power-off for this plug is paused until that printer reports again' in status['last_skip']
        assert 'manually' in status['last_skip'] and 'confirm' in status['last_skip']
    if kind == 'homeassistant':
        assert plug.manual(A, 'TOGGLE').status_code == 409
    refusal = plug.manual(A, 'OFF')
    assert refusal.status_code == 409 and refusal.json()['detail']['busy_printers'] == ['Second printer']
    assert plug.manual(A, 'OFF', json={'confirm_power_cut': True}).status_code == 200
    assert not plug.on and len(plug.audits('plug_power_cut_confirmed')) == 1


@pytest.mark.parametrize('change', ['idle', 'inactive', 'moved'])
def test_lost_contact_no_longer_blocks_a_later_cooldown(plug, change):
    plug.configure('homeassistant', A, B)
    timer = plug.cooldown(A)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE printers SET gcode_state='PREPARE',last_seen=NULL,org_id=2,shared=FALSE WHERE id=60"))
    timer.function()
    assert plug.on and not plug.trace
    note = plug.client.get('/printers/59/plug').json()['last_skip']
    assert 'lost contact with another printer' in note and 'Second printer' not in note
    with plug.engine.begin() as conn:
        if change == 'idle':
            conn.execute(text("UPDATE printers SET gcode_state='IDLE',last_seen=CURRENT_TIMESTAMP WHERE id=60"))
        elif change == 'inactive':
            conn.execute(text("UPDATE printers SET is_active=FALSE WHERE id=60"))
        else:
            conn.execute(text("UPDATE printers SET plug_entity_id='switch.other' WHERE id=60"))
        conn.execute(text("DELETE FROM print_jobs WHERE id=599"))
    plug.cooldown(A).function()
    assert not plug.on
    assert 'is paused' not in (plug.client.get('/printers/59/plug').json()['last_skip'] or '')


@pytest.mark.parametrize('state', ['OFFLINE', 'UNKNOWN', None])
def test_unknown_sharing_printer_state_cannot_authorize_power_off(plug, state):
    plug.configure('mqtt', A, B)
    timer = plug.cooldown(A)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE printers SET gcode_state=:state WHERE id=60"), {'state': state})
    timer.function()
    assert plug.on and not plug.trace
    note = plug.client.get('/printers/59/plug').json()['last_skip']
    assert 'Second printer' in note and 'is paused' in note
    assert 'was printing' not in note and 'confirm' not in note


@pytest.mark.parametrize('reason', ['fresh', 'printing', 'paused', 'running'])
def test_sharing_printer_with_live_evidence_still_blocks_cooldown(plug, reason):
    plug.configure('homeassistant', A, B)
    timer = plug.cooldown(A)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE printers SET gcode_state='PREPARE',last_seen=NULL,plug_auto_off=FALSE WHERE id=60"))
        if reason == 'fresh':
            conn.execute(text('UPDATE printers SET last_seen=CURRENT_TIMESTAMP WHERE id=60'))
        elif reason == 'running':
            conn.execute(text("""INSERT INTO print_jobs(printer_id,filename,started_at,status)
                VALUES(60,'active.gcode',CURRENT_TIMESTAMP,'running')"""))
        else:
            conn.execute(text("UPDATE jobs SET status=:status WHERE id=54"), {'status': reason})
    timer.function()
    assert plug.on and len(plug.audits('plug_auto_off_skipped')) == 1
    note = plug.client.get('/printers/59/plug').json()['last_skip']
    assert note.endswith('Second printer was busy. ODIN will not switch this plug off automatically for this print.')
    assert plug.manual(A, 'OFF').status_code == 409


@pytest.mark.parametrize('kind', LEGACY)
def test_skip_follows_plug_when_printer_moves(plug, kind):
    plug.configure(kind, A, B)
    timer = plug.cooldown(A)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='printing' WHERE id=54"))
    timer.function()
    assert len(plug.audits('plug_auto_off_skipped')) == 1
    assert plug.client.put('/printers/59/plug', json={'entity_id': 'switch.other'}).status_code == 200
    smart_plug.plug_safety._last_notice.clear()
    assert plug.client.get('/printers/59/plug').json()['last_skip'] is None
    assert 'Second printer was busy' in plug.client.get('/printers/60/plug').json()['last_skip']


def _measure_off(url):
    engine = _monitor_engine(url)
    smart_plug.ha_get_state = lambda *args: False
    assert smart_plug.get_power_state(A) is False
    engine.dispose()


def test_mismatch_uses_off_measured_in_another_process(plug):
    plug.configure('homeassistant', A)
    with plug.engine.begin() as conn:
        conn.execute(text("""INSERT INTO print_jobs(printer_id,filename,started_at,status)
            VALUES(59,'active.gcode',CURRENT_TIMESTAMP,'running')"""))
    process = multiprocessing.get_context('spawn').Process(target=_measure_off, args=(plug.engine.url,))
    process.start()
    process.join(15)
    if process.is_alive():
        process.terminate()
        process.join(5)
    assert process.exitcode == 0
    path = '/printers/59/plug'
    status = plug.client.get(path).json()
    assert not status['power_state'] and status['power_mismatch']
    assert plug.client.put(path, json={'entity_id': 'switch.other'}).status_code == 200
    assert plug.client.get(path).json()['power_mismatch'] is False


@pytest.mark.parametrize('change', ['disabled', 'removed', 'moved', 'shared'])
def test_ineligible_tasmota_cooldown_does_not_report_a_busy_skip(plug, change):
    plug.configure('tasmota', A)
    if change == 'shared':
        plug.configure('tasmota', B)
    timer = plug.cooldown(A)
    path = '/printers/59/plug'
    if change == 'disabled':
        assert plug.client.put(path, json={'auto_off': False}).status_code == 200
    elif change == 'removed':
        assert plug.client.delete(path).status_code == 200
    elif change == 'moved':
        assert plug.client.put(path, json={'host': '192.0.2.14'}).status_code == 200
    plug.configure('tasmota', B)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='printing' WHERE id=54"))
    timer.function()
    assert not plug.trace and not plug.journal()
    assert not plug.audits('plug_auto_off_skipped')
    assert plug.client.get('/printers/60/plug').json()['last_skip'] is None


@pytest.mark.parametrize('busy', [True, False])
def test_tasmota_relay_becomes_shared_during_cooldown(plug, busy):
    plug.configure('tasmota', A)
    timer = plug.cooldown(A)
    plug.configure('tasmota', B)
    if busy:
        with plug.engine.begin() as conn:
            conn.execute(text("UPDATE jobs SET status='printing' WHERE id=54"))
    timer.function()
    assert plug.on and not plug.trace and not plug.journal()
    audits = plug.audits('plug_auto_off_skipped')
    assert len(audits) == 1 and 'shared_relay' in str(audits) and 'busy' not in str(audits)
    smart_plug.plug_safety._last_notice.clear()
    for pid in (A, B):
        note = plug.client.get(f'/printers/{pid}/plug').json()['last_skip']
        assert 'ODIN does not switch shared Tasmota relays' in note
        assert 'busy' not in note and 'Second printer' not in note


def test_tasmota_confirms_a_busy_cut_when_no_dispatch_fence_is_held(plug):
    plug.configure('tasmota', A)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='paused' WHERE id=53"))
    assert plug.manual(A, 'OFF').json()['detail']['code'] == 'plug_busy'
    assert not plug.journal()
    assert plug.manual(A, 'OFF', json={'confirm_power_cut': True}).json() == {'power_state': False}
    assert len(plug.audits('plug_power_cut_confirmed')) == 1
    assert plug.journal() == [(A, 'manual_off', 'complete', 'off_observed')]


def test_tasmota_replayed_receipt_does_not_audit_a_second_cut(plug):
    plug.configure('tasmota', A)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE jobs SET status='paused' WHERE id=53"))
    for _ in range(2):
        response = plug.manual(A, 'OFF', headers={'X-Power-Request-Nonce': 'b' * 32},
                               json={'confirm_power_cut': True})
        assert response.json() == {'power_state': False}
    assert [event for _, event in plug.trace] == ['OFF', 'applied OFF']
    assert len(plug.audits('plug_power_cut_confirmed')) == 1


def test_tasmota_failed_final_read_never_creates_a_command(plug):
    plug.configure('tasmota', A)
    timer = plug.cooldown(A)
    with patch.object(smart_plug.plug_safety, 'busy_printers',
                      side_effect=[('allowed', [], None), RuntimeError('Read interrupted')]):
        timer.function()
    assert not plug.trace and plug.journal() == []
    assert plug.manual(A, 'OFF').status_code == 200
    assert dispatch.dispatch_job(A, 53) == STARTED


def test_skip_redaction_and_inactive_printer(plug):
    plug.configure('mqtt', A, B)
    timer = plug.cooldown(A)
    with plug.engine.begin() as conn:
        conn.execute(text("UPDATE printers SET org_id=2,shared=FALSE,gcode_state='PREPARE',last_seen=CURRENT_TIMESTAMP WHERE id=60"))
    timer.function()
    status = plug.client.get('/printers/59/plug/state?include_status=true').json()
    assert status['power_state'] is None and 'Another printer was busy' in status['last_skip']
    assert 'Second printer' not in str(status)
    with plug.engine.begin() as conn:
        conn.execute(text('UPDATE printers SET is_active=FALSE WHERE id=60'))
    assert plug.manual(A, 'OFF').status_code == 200
    assert not plug.on


def _crash_before_off(url, kind):
    import os
    engine = _monitor_engine(url)
    # The same synthetic target key must be used by both Tasmota owners.
    from core import auth
    auth.SECRET_KEY = 'synthetic-power-test-key-for-crash-only'
    check = smart_plug.plug_safety.busy_printers
    calls = 0

    def crash(*args):
        nonlocal calls
        calls += 1
        if calls == (2 if kind == 'tasmota' else 1):
            os._exit(23)
        return check(*args)

    smart_plug.plug_safety.busy_printers = crash
    smart_plug.ha_switch = smart_plug.mqtt_power = lambda *a, **kw: os._exit(24)
    plug_power_acquisition.bounded_http_power_action = lambda *a: os._exit(24)
    Plug(engine, None).cooldown(A).function()


@pytest.mark.parametrize('kind', ALL)
def test_crash_inside_cooldown_check_leaves_manual_and_dispatch_working(plug, kind, monkeypatch):
    from core import auth
    plug.configure(kind, A)
    monkeypatch.setattr(auth, 'SECRET_KEY', 'synthetic-power-test-key-for-crash-only')
    plug.client.headers.update(interactive_headers())
    process = multiprocessing.get_context('spawn').Process(target=_crash_before_off, args=(plug.engine.url, kind))
    process.start()
    process.join(15)
    if process.is_alive():
        process.terminate()
        process.join(5)
    assert process.exitcode == 23 and plug.journal() == []
    assert plug.manual(A, 'OFF').status_code == 200
    assert dispatch.dispatch_job(A, 53) == STARTED
