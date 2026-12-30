"""Late Bambu tray evidence, using owned SQLite/PostgreSQL and real accounting."""
import json
import logging
from threading import Event, RLock
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from tests.test_contracts.test_spool_rfid_identity import identity_engine, postgres_server, inventory, seed, rows
from tests.test_contracts.test_tray_identity import print_case, USER

KEY = 'quota_attempt:filament:job:87:print:129:observed_trays'
OLD_TOOL = (32 << 8) | 2   # rack position 3, the tool mounted before the Dec 8 capture's print


@pytest.fixture(autouse=True)
def monitor_database(inventory, monkeypatch):
    """Keep production daemon connections and SQL dialect on the owned engine."""
    from core import db, db_compat, db_utils
    monkeypatch.setattr(db, 'engine', inventory)
    monkeypatch.setattr(db_utils, 'engine', inventory)
    # Production derives these together from DATABASE_URL at process startup.
    # This suite switches dialects in-process, so replacing only the connection
    # leaves sql.now()/now_offset()/returning_id() using the startup dialect.
    for module in (db, db_compat):
        monkeypatch.setattr(module, 'IS_SQLITE', inventory.dialect.name == 'sqlite')
        monkeypatch.setattr(module, 'IS_POSTGRES', inventory.dialect.name == 'postgresql')


def test_heartbeat_commits_status_before_first_and_later_display_writes(inventory, monkeypatch):
    from core.db_utils import _ConnectionAdapter
    from core.printer_display_facts import cache_key
    from modules.printers.monitors import mqtt_printer

    monitor = mqtt_printer.PrinterMonitor(1, 'Test', '127.0.0.1', 'synthetic', '')
    monitor._camera_discovered = True
    monitor._on_state_change = lambda *args: None
    monkeypatch.setattr(mqtt_printer, 'ws_push', lambda *args: None)
    monkeypatch.setattr(mqtt_printer, 'mqtt_republish', None)
    monitor._display_facts = {}  # Already initialized before this reconnect.
    assert monitor._reset_live_connection(monitor._connection_generation)
    trace = []
    execute, commit = _ConnectionAdapter.execute, _ConnectionAdapter.commit

    def record(conn, statement, parameters=None):
        trace.append((conn, statement, parameters or ()))
        return execute(conn, statement, parameters)

    def committed(conn):
        commit(conn)
        trace.append((conn, 'COMMIT', ()))

    monkeypatch.setattr(_ConnectionAdapter, 'execute', record)
    monkeypatch.setattr(_ConnectionAdapter, 'commit', committed)
    for packet, writes_cache in [({}, True), ({}, False), ({'ams': {'tray_now': 1}}, True)]:
        trace.clear()
        monitor._last_heartbeat = 0
        monitor._on_status(SimpleNamespace(raw_data={'print': {'gcode_state': 'IDLE', **packet}}))
        status, = [i for i, (_, sql, _) in enumerate(trace) if sql.startswith('UPDATE printers SET last_seen=')]
        # Later AMS telemetry may also commit on this connection.
        commits = [i for i, (conn, sql, _) in enumerate(trace)
                   if i > status and conn is trace[status][0] and sql == 'COMMIT']
        cache = [i for i, (_, sql, params) in enumerate(trace)
                 if sql.startswith('SELECT created_at FROM printers') or cache_key(1) in params]
        assert len(commits) >= 2
        assert cache == list(range(commits[0] + 1, commits[1]))
        assert [trace[i][1].split()[0] for i in cache] == (['SELECT', 'INSERT'] if writes_cache else [])
        assert monitor._persisted_display_session == monitor._display_session


def stored_trays(engine):
    found = rows(engine, "SELECT slot FROM print_attempt_evidence WHERE print_job_id=129 AND kind='tray' ORDER BY slot")
    return [[slot for (slot,) in found]] if found else []


def setup_slots(engine, bound=True, pending=False):
    from core.tray_identity import advance
    seed(engine, 38, sealed=False)
    seed(engine, 56, sealed=False)
    seed(engine, 57, sealed=False)
    state, _ = advance({}, dict(tray_type='PETG', tray_color='FFFFFF'))
    if pending:
        state, _ = advance(state, dict(tray_type='PETG', tray_color='898989'))
    with engine.begin() as c:
        c.execute(text("UPDATE printers SET model='A1',machine_type='A1' WHERE id=1"))
        c.execute(text('INSERT INTO filament_slots(printer_id,slot_number,assigned_spool_id,tray_observation) VALUES(1,3,38,NULL),(1,4,:spool,:state)'),
                  dict(spool=56 if bound else None, state=json.dumps(state)))
        c.execute(text('UPDATE spools SET location_printer_id=1,location_slot=3 WHERE id=38'))
    return state


def telemetry(engine):
    """Real status ingestion, with transport, clock and unrelated I/O excluded."""
    from core.db_live import live_get_db
    from modules.printers.monitors.mqtt_status import handle_status
    monitor = SimpleNamespace(
        # A connected monitor has been reset for its generation; without this the first report
        # counts as a new connection and the reset drops the slot the same report carried.
        _lock=RLock(), _connection_retired=False, _connection_generation=1, _live_mqtt_generation=1,
        _state={}, _current_job_id=129, _pending_running_state=None,
        _pending_hms_terminal=None, _status_received=Event(), _last_gcode_state='RUNNING',
        _transport_offline=False, _last_heartbeat=100, _last_progress_update=100, _last_spool_check=100,
        _camera_discovered=True, printer_id=1, name='A1 fixture',
        _on_state_change=lambda *args: None,
    )
    runtime = SimpleNamespace(
        get_db=live_get_db, time=SimpleNamespace(time=lambda: 100), log=logging.getLogger(__name__),
        finite_nozzle_measurement=lambda _: None, h2d_extruder_temperatures=lambda _: {},
        parse_bambu_speed=lambda _: {}, json=json,
    )
    def send(tray=None, state='RUNNING', **fields):
        raw = dict(gcode_state=state, **fields)
        if tray is not None:
            raw['ams'] = {'tray_now': tray}
        handle_status(monitor, SimpleNamespace(raw_data={'print':raw}), 1, runtime)
    send.monitor, send.runtime = monitor, runtime
    return send


def observe(engine, values):
    send = telemetry(engine)
    send(255)
    for value in values:
        send(value)
    return send


@pytest.mark.parametrize('bound', [False, True])
def test_a1_start_255_then_only_tray_three_uses_start_slot_four(inventory, bound):
    setup_slots(inventory, bound)
    def during():
        # A new binding after START must never supply the fallback's identity.
        with inventory.begin() as c:
            c.execute(text('UPDATE filament_slots SET assigned_spool_id=57 WHERE slot_number=4'))
        observe(inventory, [3, '3', 255, 254, 3])
    outcome, reason, _ = print_case(inventory, target=None, after_capture=during)
    assert (outcome, reason) == (('accounted', None) if bound else ('unresolved', 'no_bound_spool'))
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools WHERE id=38') == [(1000,)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools WHERE id=57') == [(1000,)]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == ([(56, 165.89)] if bound else [])
    entry = json.loads(rows(inventory, 'SELECT consumption_json FROM print_archives')[0][0])[0]
    assert entry['spool_id'] == (56 if bound else None)
    if not bound:
        assert entry['slot_number'] == 4 and entry['reason'] == 'no_bound_spool'
    assert stored_trays(inventory) == [[3]]


@pytest.mark.parametrize('values,reason', [([3, 2, 3], 'multiple_trays_observed'),
    ([255, 254, -1, 16, True, False, 3.5, '3.5', 'bad'], 'missing_material_mapping')])
def test_ambiguous_or_missing_tray_stays_unattributed(inventory, values, reason):
    setup_slots(inventory)
    outcome, actual, _ = print_case(inventory, target=None,
                                   after_capture=lambda: observe(inventory, values))
    assert (outcome, actual) == ('unresolved', reason)
    assert rows(inventory, 'SELECT count(*) FROM spool_usage') == [(0,)]
    assert json.loads(rows(inventory, 'SELECT consumption_json FROM print_archives')[0][0]) == [
        dict(spool_id=None, grams_used=165.89, reason=reason)]


@pytest.mark.parametrize('confirm_before', [False, True])
def test_observed_pending_slot_held_until_same_confirmation(inventory, confirm_before):
    from modules.inventory.routes.filament_slots import confirm_tray_identity, ConfirmTrayIdentity
    state = setup_slots(inventory, pending=True)
    def confirm():
        with Session(inventory) as db:
            return confirm_tray_identity(1, 4, ConfirmTrayIdentity(observed_state=state['id'], decision='same'),
                                         current_user=USER, db=db)
    def during():
        observe(inventory, [3])
        if confirm_before:
            confirm()
    outcome, reason, entries = print_case(inventory, target=None, after_capture=during)
    if not confirm_before:
        assert (outcome, reason) == ('unresolved', 'spool_change_pending')
        assert entries[0]['identity_state'] == state['hold_id']
        assert rows(inventory, 'SELECT count(*) FROM spool_usage') == [(0,)]
        confirm()
    else:
        assert (outcome, reason) == ('accounted', None)
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools WHERE id=38') == [(1000,)]
    assert confirm()['replayed']


def test_observations_are_distinct_durable_transactional_and_survive_job_cleanup(inventory):
    from core.print_attempts import clear_job_attempts, sqlalchemy_runner
    from modules.archives.attempt_accounting import record_attempt_tray
    setup_slots(inventory)
    def during():
        with pytest.raises(RuntimeError, match='rollback'):
            with inventory.begin() as c:
                assert record_attempt_tray(c, 129, 1, 2)
                raise RuntimeError('rollback')
        assert stored_trays(inventory) == []
        observe(inventory, [0, 3, 15, 3])
        # A recreated monitor rereads the durable set; duplicates do no writes.
        writes = []
        def statement(conn, cursor, sql, parameters, context, executemany):
            if sql.lstrip().upper().startswith(('UPDATE', 'INSERT', 'DELETE')):
                writes.append(sql)
        event.listen(inventory, 'before_cursor_execute', statement)
        try:
            with inventory.begin() as c:
                assert not record_attempt_tray(c, 129, 1, 3)
                assert not record_attempt_tray(c, 129, 2, 4)
                assert not record_attempt_tray(c, 129, 1, 255)
        finally:
            event.remove(inventory, 'before_cursor_execute', statement)
        assert writes == []
        assert stored_trays(inventory) == [[0, 3, 15]]
        event.listen(inventory, 'before_cursor_execute', statement)
        try:
            with inventory.begin() as c:
                assert record_attempt_tray(c, 129, 1, 5)
                from modules.archives.attempt_accounting import mark_attempt_tray_evidence_incomplete
                mark_attempt_tray_evidence_incomplete(c, 129, 1)
                assert len(writes) == 3
                assert writes[0].startswith('UPDATE print_jobs')
                assert all(sql.startswith('INSERT INTO print_attempt_evidence') for sql in writes[1:])
                mark_attempt_tray_evidence_incomplete(c, 129, 1)
                assert len(writes) == 3
        finally:
            event.remove(inventory, 'before_cursor_execute', statement)
    print_case(inventory, target=None, after_capture=during)
    with inventory.begin() as c:
        c.execute(text("UPDATE print_jobs SET status='completed' WHERE id=129"))
        assert not record_attempt_tray(c, 129, 1, 4)
        clear_job_attempts(sqlalchemy_runner(c), 87)
    assert stored_trays(inventory) == [[0, 3, 5, 15]]


def test_transient_write_failure_retries_before_terminal(inventory, monkeypatch):
    from modules.archives import attempt_accounting
    setup_slots(inventory)
    original = attempt_accounting.record_attempt_tray
    def during():
        send = observe(inventory, [3])
        transitions = []
        send.monitor._on_state_change = lambda *args: transitions.append(args)
        def fail(*args):
            raise RuntimeError('synthetic write failure')
        monkeypatch.setattr(attempt_accounting, 'record_attempt_tray', fail)
        send(2)
        assert send.monitor._pending_attempt_trays == {2}
        monkeypatch.setattr(attempt_accounting, 'record_attempt_tray', original)
        send(state='PAUSE')
        assert stored_trays(inventory) == [[2, 3]]
        assert send.monitor._pending_attempt_trays == set()
        transitions.clear()
        send(state='FINISH')
        assert transitions == [('PAUSE', 'FINISH')]
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('unresolved', 'multiple_trays_observed')


@pytest.mark.parametrize('materials,expected', [
    (None, ('accounted', None)),
    ('[]', ('accounted', None)),
    ('[{"used_grams":80},{"used_grams":85.89}]', ('unresolved', 'missing_material_mapping')),
    ('[{"used_grams":-1}]', ('unresolved', 'invalid_material_quantity')),
    ('[{"used_grams":10}]', ('unresolved', 'conflicting_material_quantities')),
    ('{}', ('unresolved', 'invalid_material_metadata')),
])
def test_fallback_eligibility_is_frozen_from_file(inventory, materials, expected):
    setup_slots(inventory)
    def during():
        with inventory.begin() as c:
            c.execute(text("UPDATE print_files SET filaments_json='[]',filament_weight_grams=900 WHERE id=8"))
        observe(inventory, [3])
    assert print_case(inventory, target=None, after_capture=during, materials_json=materials)[:2] == expected
    assert rows(inventory, 'SELECT weight_used_g FROM spool_usage') == ([(165.89,)] if expected[0] == 'accounted' else [])


def test_actual_a1_fixture_start_sentinel_then_slot_four(inventory):
    """Replay the fixture's sparse tray/state sequence, moving its tray 0 to 3."""
    from pathlib import Path
    setup_slots(inventory)
    fixture = Path(__file__).parents[1] / 'fixtures/telemetry/bambu-a1-happy-path.jsonl'
    state, tray = None, None
    sequence = []
    for line in fixture.read_text().splitlines():
        record = json.loads(line)
        if record.get('direction') != 'recv':
            continue
        packet = record.get('payload', {}).get('print', {})
        state = packet.get('gcode_state', state)
        tray = packet.get('ams', {}).get('tray_now', tray)
        if state in ('RUNNING', 'PAUSE') and (not sequence or 'tray_now' in packet.get('ams', {})):
            sequence.append(tray)
    assert str(sequence[0]) == '255'
    assert {str(value) for value in sequence} == {'255', '0'}
    def during():
        observe(inventory, [3 if str(value) == '0' else value for value in sequence])
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('accounted', None)
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]


def test_cached_tray_and_previous_attempt_are_not_new_evidence(inventory):
    from modules.archives.attempt_accounting import capture_attempt_spools, resolve_attempt_material_plan
    setup_slots(inventory)
    def during():
        send = observe(inventory, [3])
        with inventory.begin() as c:
            c.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at) VALUES(130,1,87,'running',CURRENT_TIMESTAMP)"))
            assert capture_attempt_spools(c, 130, 1, source='fixture')
        send.monitor._current_job_id = 130
        send()  # Cached ams.tray_now=3 must not become evidence for print 130.
        with inventory.connect() as c:
            snapshot = json.loads(c.execute(text('SELECT spool_snapshot FROM print_jobs WHERE id=130')).scalar_one())
            assert resolve_attempt_material_plan(c, snapshot, 130)['reason'] == 'missing_material_mapping'
        assert rows(inventory, "SELECT DISTINCT print_job_id FROM print_attempt_evidence") == [(129,)]
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('accounted', None)


@pytest.mark.parametrize('key', [KEY, KEY.replace('job:87:', '')])
def test_reused_print_id_cannot_charge_a_previous_prints_legacy_tray(inventory, upgrade_tray_evidence, key):
    setup_slots(inventory)
    with inventory.begin() as c:
        c.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at,created_at) "
                       "VALUES(129,1,'running','2025-01-01 12:00:00','2025-01-01 12:00:00')"))
        c.execute(text("INSERT INTO system_config(key,value,updated_at) VALUES(:key,'[3]','2025-01-01 12:00:00')"),
                  {'key': key})
    # PostgreSQL refuses ALTER TABLE on a table with rows written in the same transaction.
    with inventory.begin() as c:
        upgrade_tray_evidence(c)
        c.execute(text('DELETE FROM print_jobs WHERE id=129'))

    def same_second():
        with inventory.begin() as c:
            c.execute(text("UPDATE print_jobs SET started_at='2025-01-01 12:00:00',created_at='2025-01-01 12:00:00' "
                           "WHERE id=129"))
    assert print_case(inventory, target=None, after_capture=same_second)[:2] == ('unresolved', 'missing_material_mapping')
    assert rows(inventory, 'SELECT COUNT(*) FROM spool_usage') == [(0,)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools WHERE id=56') == [(1000,)]


@pytest.fixture
def upgrade_tray_evidence(inventory):
    from core.schema.migrator import apply_python_migration
    from tests.test_contracts.test_post027_migration_089 import migration, restore_088_schema
    with inventory.begin() as c:
        restore_088_schema(c)

    def upgrade(c):
        assert apply_python_migration(c, migration.__name__)
    return upgrade


@pytest.mark.parametrize('case,expected', [
    ('other_job_after_end', ('accounted', None)),
    ('unlinked_incomplete_after_end', ('accounted', None)),
    ('one_tray', ('accounted', None)),
    ('running_during_upgrade', ('unresolved', 'multiple_trays_observed')),
])
def test_legacy_tray_accounting_across_upgrade(inventory, upgrade_tray_evidence, case, expected):
    from modules.archives.attempt_accounting import record_attempt_tray
    setup_slots(inventory)
    with inventory.begin() as c:
        c.execute(text("INSERT INTO groups(id,name,is_org) VALUES(1,'Print team',TRUE)"))

    def during():
        with inventory.begin() as c:
            c.execute(text("UPDATE print_jobs SET started_at='2025-01-01 12:00:00' WHERE id=129"))
            c.execute(text("INSERT INTO system_config(key,value,updated_at) VALUES(:key,'[3]',:stamp)"),
                      {'key': KEY, 'stamp': None if case == 'one_tray' else '2025-01-01 12:00:10'})
            if case != 'running_during_upgrade':
                c.execute(text("UPDATE print_jobs SET status='completed',ended_at='2025-01-01 12:01:00' WHERE id=129"))
            if case in ('other_job_after_end', 'unlinked_incomplete_after_end'):
                key = KEY.replace('job:87:', 'job:86:')
                value = '[2]'
                if case == 'unlinked_incomplete_after_end':
                    key, value = KEY.replace('job:87:', '').replace('observed_trays', 'tray_evidence_incomplete'), 'true'
                c.execute(text("INSERT INTO system_config(key,value,updated_at) VALUES(:key,:value,'2025-01-01 12:01:01')"),
                          {'key': key, 'value': value})
            upgrade_tray_evidence(c)
            if case == 'running_during_upgrade':
                assert record_attempt_tray(c, 129, 1, 2)

    assert print_case(inventory, target=None, after_capture=during)[:2] == expected
    charged = expected[0] == 'accounted'
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == ([(56, 165.89)] if charged else [])
    balances = rows(inventory, 'SELECT remaining_weight_g FROM spools WHERE id IN (38,56) ORDER BY id')
    assert balances[0] == (1000,)
    assert balances[1][0] == pytest.approx(834.11 if charged else 1000)


@pytest.mark.parametrize('link_birth,reason', [
    (None, 'missing_material_mapping'),
    ('previous', 'missing_material_mapping'),
    ('current', 'tray_evidence_incomplete'),
])
def test_pre089_reused_print_ignores_previous_jobs_tray(inventory, upgrade_tray_evidence, link_birth, reason):
    from core.print_attempts import clear_job_attempts, sqlalchemy_runner
    setup_slots(inventory)
    with inventory.begin() as c:
        c.execute(text("INSERT INTO jobs(id,item_name,printer_id) VALUES(87,'Previous job',1)"))
        c.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at) "
                       "VALUES(129,1,87,'completed',CURRENT_TIMESTAMP)"))
        c.execute(text("INSERT INTO system_config(key,value) VALUES(:key,'[3]')"), {'key': KEY})
        c.execute(text("DELETE FROM print_jobs WHERE id=129"))

    def during():
        with inventory.begin() as c:
            upgrade_tray_evidence(c)
            clear_job_attempts(sqlalchemy_runner(c), 87)
            c.execute(text('DELETE FROM jobs WHERE id=87'))
            if link_birth is not None:
                nonce = c.scalar(text("SELECT COALESCE(economic_birth_nonce,'') FROM print_jobs WHERE id=129"))
                c.execute(text("INSERT INTO print_attempt_evidence(print_job_id,print_birth_nonce,kind,payload) "
                               "VALUES(129,:birth,'link','{}')"),
                          {'birth': nonce if link_birth == 'current' else 'previous'})

    assert print_case(inventory, target=None, after_capture=during, job_id=88)[:2] == ('unresolved', reason)
    assert rows(inventory, 'SELECT spool_id FROM spool_usage') == []
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools ORDER BY id') == [(1000,)] * 3


def test_concurrent_new_trays_union_without_lost_update(inventory):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from modules.archives.attempt_accounting import record_attempt_tray
    setup_slots(inventory)
    def during():
        ready = Barrier(2)
        def write(tray):
            with inventory.begin() as c:
                ready.wait(timeout=10)
                return record_attempt_tray(c, 129, 1, tray)
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(write, [2, 3])) == [True, True]
        assert stored_trays(inventory) == [[2, 3]]
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('unresolved', 'multiple_trays_observed')


@pytest.mark.parametrize('native_json', [False, True])
def test_driver_json_representation_preserves_tray_union_and_accounting(inventory, upgrade_tray_evidence, monkeypatch, native_json):
    """Exercise PG's decoded JSON return type even on an owned SQLite run."""
    from modules.archives import attempt_accounting
    setup_slots(inventory)
    original = attempt_accounting.execute

    def execute(connection, statement, parameters=()):
        result = original(connection, statement, parameters)
        if native_json and statement.startswith('SELECT key,value FROM system_config'):
            values = [(key, json.loads(value) if isinstance(value, str) else value)
                      for key, value in result.fetchall()]
            return SimpleNamespace(fetchall=lambda: values)
        return result

    monkeypatch.setattr(attempt_accounting, 'execute', execute)
    def during():
        with inventory.begin() as connection:
            connection.execute(text("INSERT INTO system_config(key,value) VALUES(:key,'[3]')"), {'key': KEY})
            upgrade_tray_evidence(connection)
            assert attempt_accounting._tray_evidence(connection, 129, 87) == ([3], False)
            assert attempt_accounting.record_attempt_tray(connection, 129, 1, 3)
            assert not attempt_accounting.record_attempt_tray(connection, 129, 1, 3)
        observe(inventory, [3, 255])
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('accounted', None)
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]


def wire_terminal(send, engine, monkeypatch):
    """Real MQTT lifecycle/terminal transactions; suppress external delivery only."""
    from core import job_timeline, event_bus, job_terminal_observations
    from core.db_compat import sql
    from modules.notifications import error_handling, alert_dispatch, event_dispatcher
    from modules.archives import archive
    from modules.printers.monitors import mqtt_printer
    monkeypatch.setattr(job_terminal_observations, 'dispatch_terminal_alert', lambda *a, **kw: None)
    monkeypatch.setattr(job_timeline, 'enqueue', lambda *a, **kw: None)
    monkeypatch.setattr(job_timeline, 'close_pause_episode', lambda *a, **kw: None)
    monkeypatch.setattr(job_timeline, 'for_printer', lambda *a, **kw: None)
    monkeypatch.setattr(event_bus, 'get_event_bus', lambda: SimpleNamespace(publish=lambda *a: None))
    monkeypatch.setattr(archive, 'create_print_archive', lambda *a, **kw: None)
    monkeypatch.setattr(alert_dispatch, '_start_bed_cooled_monitor', lambda *a: None)
    monkeypatch.setattr(error_handling, 'dispatch_alert', lambda *a, **kw: None)
    monkeypatch.setattr(event_dispatcher, 'increment_care_counters', lambda *a, **kw: None)
    monitor = send.monitor
    monitor._linked_job_id = 87
    monitor._dispatch_alert = lambda **kw: None
    monitor._job_ended = lambda status: mqtt_printer.PrinterMonitor._job_ended(monitor, status)
    transitions = []
    def transition(old, new):
        transitions.append((old, new))
        mqtt_printer.PrinterMonitor._on_state_change(monitor, old, new)
    monitor._on_state_change = transition
    # Run the actual heartbeat UPDATE and assert its persisted status below.
    send.runtime.sql = sql
    send.runtime.resolve_stage_label = lambda *a: None
    send.runtime.parse_lights = lambda *a: None
    send.runtime.mqtt_republish = None
    return transitions


@pytest.mark.parametrize('terminal', ['FINISH', 'FAILED_WITH_HMS'])
def test_persistent_tray_failure_does_not_stall_terminal_or_heartbeat(inventory, monkeypatch, terminal):
    from modules.archives import attempt_accounting
    setup_slots(inventory)
    record_tray = attempt_accounting.record_attempt_tray
    def during():
        send = observe(inventory, [2])
        transitions = wire_terminal(send, inventory, monkeypatch)
        def fail(*args):
            raise RuntimeError('synthetic persistent tray failure')
        monkeypatch.setattr(attempt_accounting, 'record_attempt_tray', fail)
        send(3)
        send.monitor._last_heartbeat = 0
        if terminal == 'FINISH':
            for _ in range(100):
                send(state='FINISH')
            assert transitions == [('RUNNING', 'FINISH')]
            assert send.monitor._current_job_id is None
            status = 'completed'
        else:
            with inventory.begin() as c:
                c.execute(text("UPDATE print_jobs SET filename='fixture.3mf' WHERE id=129"))
            send(state='FAILED', hms=[{'attr': 0x0C000300, 'code': 0x00030006}], subtask_name='fixture.3mf')
            status = 'failed'
        assert rows(inventory, 'SELECT status FROM print_jobs WHERE id=129') == [(status,)]
        assert rows(inventory, 'SELECT last_seen IS NOT NULL FROM printers WHERE id=1') == [(True,)]
        assert send.monitor._last_heartbeat == 100
        assert stored_trays(inventory) == [[2]]
        assert send.monitor._pending_attempt_trays == {3}
        # Even a later recovered writer cannot repair a completed attempt.
        monkeypatch.setattr(attempt_accounting, 'record_attempt_tray', record_tray)
        with inventory.begin() as c:
            assert not record_tray(c, 129, 1, 3)
        with inventory.connect() as c:
            snapshot = json.loads(c.execute(text('SELECT spool_snapshot FROM print_jobs WHERE id=129')).scalar_one())
            assert attempt_accounting.resolve_attempt_material_plan(c, snapshot, 129)['reason'] == 'tray_evidence_incomplete'
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('unresolved', 'tray_evidence_incomplete')
    assert rows(inventory, 'SELECT count(*) FROM spool_usage') == [(0,)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools ORDER BY id') == [(1000,)] * 3
    assert json.loads(rows(inventory, 'SELECT consumption_json FROM print_archives')[0][0]) == [
        dict(spool_id=None, grams_used=165.89, reason='tray_evidence_incomplete')]
    from core.print_attempts import clear_job_attempts, sqlalchemy_runner
    with inventory.begin() as c:
        c.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at) VALUES(130,1,87,'running',CURRENT_TIMESTAMP)"))
        assert attempt_accounting.capture_attempt_spools(c, 130, 1, source='next-attempt')
        snapshot = json.loads(c.execute(text('SELECT spool_snapshot FROM print_jobs WHERE id=130')).scalar_one())
        assert attempt_accounting.resolve_attempt_material_plan(c, snapshot, 130)['reason'] == 'missing_material_mapping'
        clear_job_attempts(sqlalchemy_runner(c), 87)
    assert rows(inventory, "SELECT print_job_id FROM print_attempt_evidence WHERE kind='incomplete'") == [(129,)]



def test_valid_first_packet_tray_then_second_tray_never_charges_first(inventory):
    setup_slots(inventory)
    def during():
        send = telemetry(inventory)
        send.monitor._current_job_id = None
        send.monitor._last_gcode_state = 'IDLE'
        def start(*args):
            send.monitor._current_job_id = 129
        send.monitor._on_state_change = start
        send(2)  # Valid first RUNNING packet must remain only observed evidence.
        with inventory.connect() as c:
            plan = json.loads(c.execute(text('SELECT spool_snapshot FROM print_jobs WHERE id=129')).scalar_one())['material_plan']
            assert plan['state'] == 'unresolved' and plan['reason'] == 'missing_material_mapping'
            assert plan['observed_tray_fallback']['estimated_grams'] == 165.89
        send(3)
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('unresolved', 'multiple_trays_observed')
    assert stored_trays(inventory) == [[2, 3]]
    assert rows(inventory, 'SELECT count(*) FROM spool_usage') == [(0,)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools ORDER BY id') == [(1000,)] * 3


def test_previous_print_cached_start_tray_is_not_evidence(inventory, monkeypatch):
    """Exercise the actual start callback with an AMS value from the previous print."""
    from modules.printers.monitors import mqtt_job_lifecycle
    setup_slots(inventory)
    send = telemetry(inventory)
    identifier, _, _ = mqtt_job_lifecycle.record_job_started(
        1, 'A1 fixture', {'subtask_name': 'fixture', 'ams': {'tray_now': 2}}, lambda **kw: None, lambda: None)
    assert identifier is not None
    with inventory.connect() as c:
        plan = json.loads(c.execute(text('SELECT spool_snapshot FROM print_jobs WHERE id=:id'), dict(id=identifier)).scalar_one())['material_plan']
        assert plan['state'] == 'unresolved' and plan['reason'] == 'missing_material_mapping'
    send.monitor._current_job_id = identifier
    send.monitor._state = {'ams': {'tray_now': 2}, 'subtask_name': 'fixture'}
    send()  # Fresh RUNNING without fresh AMS must not reuse cached tray 2.
    assert rows(inventory, "SELECT print_job_id FROM print_attempt_evidence WHERE kind='tray'") == []


def test_h3c_running_report_charges_position_seven(inventory, monkeypatch):
    from modules.printers.monitors.mqtt_telemetry import parse_ams_env
    from modules.printers.telemetry.bambu import ams_evidence
    from tests.test_contracts.test_h3c_readonly import capture_packet
    from core.db_live import live_get_db
    from modules.printers.monitors.ams_inventory import sync_ams_inventory
    from modules.printers.telemetry.bambu.ams_identity import inventory_report
    packet = capture_packet('ams3h-loaded')
    packet['ams']['tray_now'] = '6'
    seventh = packet['ams']['ams'][0]['tray'][6]
    seed(inventory, 56, sealed=False, tag=seventh['tag_uid'], tray_uuid=seventh['tray_uuid'])
    with live_get_db() as conn:
        conn.execute("UPDATE printers SET model='H3C',machine_type='N10',slot_count=9 WHERE id=1")
        report = inventory_report(packet['ams']['ams'], packet['ams']['tray_exist_bits'], h3c=True)
        assert sync_ams_inventory(conn, 1, report, h3c=True) == 9
        conn.commit()
    assert rows(inventory, 'SELECT assigned_spool_id FROM filament_slots WHERE printer_id=1 AND slot_number=7') == [(56,)]

    facts = []
    parse = ams_evidence.parse_raw_ams_facts
    def capture_facts(*args, **kwargs):
        result = parse(*args, **kwargs)
        facts.extend(result)
        return result
    monkeypatch.setattr(ams_evidence, 'parse_raw_ams_facts', capture_facts)

    def during():
        send = telemetry(inventory)
        send.runtime.parse_ams_env = parse_ams_env
        send.monitor._note_ams_report = lambda report: None
        # tray_now ('6' here) is not read on a rack: the source and the layer are.
        send(state='RUNNING', ams=packet['ams'], layer_num=1,
             device={'extruder': {'info': [{'id': 0, 'snow': (32 << 8) | 6}]}})
        assert send.monitor._display_facts['feeding_slot']['value'] == 7
        seventh, = [fact for fact in facts if fact.slot_number == 7]
        assert (seventh.unit_id, seventh.tray_id, seventh.material, seventh.extruder) == (32, 6, 'PLA', None)
        assert [f.slot_number for f in facts if f.material_state == 'explicit_empty'] == [2, 3, 4, 5, 6, 8]
        send('0')  # tray_now names no rack source
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('accounted', None)
    assert stored_trays(inventory) == [[6]]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]


def test_h3c_tagless_colour_change_does_not_charge_previous_spool(inventory):
    from core.db_live import live_get_db
    from modules.printers.monitors.ams_inventory import sync_ams_inventory
    from modules.printers.telemetry.bambu.ams_identity import inventory_report
    from tests.test_contracts.test_h3c_readonly import capture_packet

    ams = capture_packet('ams3h-loaded')['ams']
    tray = ams['ams'][0]['tray'][6]
    seed(inventory, 56, sealed=False, tag=tray['tag_uid'], tray_uuid=tray['tray_uuid'])
    with live_get_db() as conn:
        conn.execute("UPDATE printers SET model='H3C',slot_count=9 WHERE id=1")
        held = inventory_report(ams['ams'], ams['tray_exist_bits'], h3c=True)
        sync_ams_inventory(conn, 1, held, h3c=True)
        assert conn.execute('SELECT assigned_spool_id FROM filament_slots WHERE printer_id=1 AND slot_number=7').fetchone()[0] == 56
        delta = [{'id': '32', 'tray': [{'id': '6', 'tray_color': '112233FF'}]}]
        sync_ams_inventory(conn, 1, inventory_report(delta, previous=held, h3c=True), h3c=True)
        conn.commit()

    assert print_case(inventory, target=None, observed_tray=6)[:2] == ('unresolved', 'no_bound_spool')
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools WHERE id=56') == [(1000,)]
    assert rows(inventory, 'SELECT spool_id FROM spool_usage') == []


def rack_telemetry(inventory, monkeypatch, spools):
    """A rack printer with a spool bound at each given position, and its status handler."""
    from modules.printers import rack_feed_check
    monkeypatch.setattr(rack_feed_check, '_submit', lambda target, *args: None)   # the feed alert is not under test
    for spool in spools.values():
        seed(inventory, spool, sealed=False)
    with inventory.begin() as c:
        c.execute(text("UPDATE printers SET model='H3C',machine_type='N10',slot_count=9 WHERE id=1"))
        for position, spool in spools.items():
            c.execute(text('INSERT INTO filament_slots(printer_id,slot_number,assigned_spool_id) VALUES(1,:n,:spool)'),
                      dict(n=position, spool=spool))
            c.execute(text('UPDATE spools SET location_printer_id=1,location_slot=:n WHERE id=:spool'),
                      dict(n=position, spool=spool))
    send = telemetry(inventory)
    send.monitor._reported_model = 'H3C'   # get_version identified the rack
    return send


def test_rack_print_fed_from_the_external_source_charges_no_ams_spool(inventory, monkeypatch):
    """The Dec 8 capture: a print not sent from ODIN, fed from the external source at position 8."""
    from tests.test_contracts.test_rack_feed_check import CAPTURE, packet
    send = rack_telemetry(inventory, monkeypatch, {1: 38, 3: 56})
    reports = [packet(row) for row in CAPTURE['feed'][1:]]
    assert [r['gcode_state'] for r in reports] == ['PREPARE'] + ['RUNNING'] * 5
    assert reports[-1]['ams']['tray_now'] == '0' and reports[-1]['device']['extruder']['info'][0]['snow'] == 248 << 8

    def during():
        for report in reports:
            send(state=report['gcode_state'], **{k: v for k, v in report.items() if k != 'gcode_state'})
        assert send.monitor._identified_h3c is True
    outcome, reason, _ = print_case(inventory, target=None, after_capture=during)
    assert rows(inventory, 'SELECT spool_id FROM spool_usage') == []
    assert stored_trays(inventory) == []
    assert (outcome, reason) == ('unresolved', 'missing_material_mapping')
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools ORDER BY id') == [(1000,), (1000,)]


def snow(source, extruder=0):
    return {'extruder': {'info': [{'id': extruder, 'snow': source}]}}


def test_rack_position_and_reported_source_round_trip():
    """A reported (unit, tray) maps to ODIN's tray number by the inverse of what the send writes."""
    from modules.printers.printer_models import BAMBU_RACK_POSITIONS
    from modules.printers.telemetry.bambu.ams_identity import ams_slot_number, print_mapping_fields, unit_and_tray
    assert list(BAMBU_RACK_POSITIONS['H3C']) == list(range(1, 10))
    for position in BAMBU_RACK_POSITIONS['H3C']:
        unit, tray = unit_and_tray(position, h3c=True)
        assert (unit, tray) == (32, position - 1)
        assert ams_slot_number(unit, tray, h3c=True) == position
        assert print_mapping_fields([position - 1], h3c=True)['ams_mapping2'] == [{'ams_id': unit, 'slot_id': tray}]
    for unit, tray in ((248, 0), (240, 0), (255, 0), (255, 255), (32, 9), (0, 0), (128, 0)):
        assert ams_slot_number(unit, tray, h3c=True) is None


@pytest.mark.parametrize('previous,change_tool', [(65, True), (65, False), (0, False), (1, False)])
def test_carried_layer_at_start_records_only_the_printing_tray(inventory, monkeypatch, previous, change_tool):
    from tests.test_contracts.test_rack_feed_check import POSITION_9, POSITION_4
    send = rack_telemetry(inventory, monkeypatch, {4: 38, 9: 56})
    send.monitor._current_job_id = None
    send(state='FINISH', subtask_name='earlier', layer_num=previous, device=snow(POSITION_9))
    send(state='PREPARE', subtask_name='next', device=snow(POSITION_9))

    def during():
        send.monitor._current_job_id = 129
        if previous:
            send(layer_num=previous, device=snow(POSITION_9))
            assert stored_trays(inventory) == []
        if previous == 65:
            send(layer_num=0)
            assert stored_trays(inventory) == []
        if change_tool:
            send(device=snow(POSITION_4))
            assert stored_trays(inventory) == [[3]]
        send(layer_num=2 if previous == 1 else 1, device=snow(POSITION_4 if change_tool else POSITION_9))
        assert stored_trays(inventory) == ([[3]] if change_tool else [[8]])
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('accounted', None)
    assert rows(inventory, 'SELECT spool_id FROM spool_usage') == [(38 if change_tool else 56,)]


def test_rack_print_fed_from_the_tool_already_mounted_is_charged_at_layer_one(inventory, monkeypatch):
    send = rack_telemetry(inventory, monkeypatch, {1: 38, 3: 56})

    def during():
        send(state='PREPARE', device=snow(OLD_TOOL))
        send(state='RUNNING', device=snow(OLD_TOOL), ams={'tray_now': '0'})
        send(state='RUNNING', layer_num=0, device=snow(OLD_TOOL))
        assert stored_trays(inventory) == []
        send(state='RUNNING', layer_num=1, device=snow(OLD_TOOL))
        assert stored_trays(inventory) == [[2]]
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('accounted', None)
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]
    assert rows(inventory, 'SELECT remaining_weight_g FROM spools WHERE id=38') == [(1000,)]


def test_rack_tool_changed_before_the_first_layer_counts_and_so_does_a_return(inventory, monkeypatch):
    send = rack_telemetry(inventory, monkeypatch, {3: 56, 5: 38})
    send.monitor._rack_feed_known = {0: OLD_TOOL}   # seen before this attempt

    def during():
        send(state='PREPARE', device=snow((32 << 8) | 4))   # the printer changed it; not yet printing
        assert stored_trays(inventory) == []
        send(state='RUNNING')
        assert stored_trays(inventory) == [[4]]
        send(state='PAUSE', device=snow(OLD_TOOL))
        assert stored_trays(inventory) == [[2, 4]]
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('unresolved', 'multiple_trays_observed')
    assert rows(inventory, 'SELECT spool_id FROM spool_usage') == []


def test_rack_print_cancelled_before_the_first_layer_charges_nothing(inventory, monkeypatch):
    send = rack_telemetry(inventory, monkeypatch, {1: 38, 3: 56})

    def during():
        send(state='PREPARE', device=snow(OLD_TOOL))
        send(state='RUNNING', device=snow(OLD_TOOL), ams={'tray_now': '0'})
        send(state='RUNNING', layer_num=0, device=snow(OLD_TOOL))
        send(state='PAUSE', device=snow(OLD_TOOL))
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('unresolved', 'missing_material_mapping')
    assert stored_trays(inventory) == []
    assert rows(inventory, 'SELECT spool_id FROM spool_usage') == []


def test_rack_monitor_restarted_mid_print_records_from_the_first_layer_report(inventory, monkeypatch):
    send = rack_telemetry(inventory, monkeypatch, {3: 56})   # a new monitor: no source known
    assert not hasattr(send.monitor, '_rack_feed_known')

    def during():
        send(state='RUNNING', device=snow(OLD_TOOL))
        assert stored_trays(inventory) == []
        send(state='RUNNING', layer_num=12)   # reports are partial: the layer arrives without the source
        assert stored_trays(inventory) == [[2]]
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('accounted', None)
    assert rows(inventory, 'SELECT spool_id FROM spool_usage') == [(56,)]


@pytest.mark.parametrize('source', [255 << 8, (255 << 8) | 255, (32 << 8) | 9, 3, 248 << 8])
def test_rack_source_that_names_no_tray_records_nothing(inventory, monkeypatch, source):
    send = rack_telemetry(inventory, monkeypatch, {1: 38, 4: 56})

    def during():
        send(state='RUNNING', layer_num=3, device=snow(source), ams={'tray_now': '3'})
        send(state='RUNNING', layer_num=3, device={'extruder': {'info': [{'id': 0, 'snow': '8194'}]}})
        send(state='RUNNING', layer_num=3, ams={'tray_now': '0'})
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('unresolved', 'missing_material_mapping')
    assert stored_trays(inventory) == []


def test_rack_replayed_report_is_not_observed(inventory, monkeypatch):
    from modules.printers.monitors.mqtt_status import handle_status
    send = rack_telemetry(inventory, monkeypatch, {3: 56})

    def during():
        send(state='RUNNING')
        raw = dict(gcode_state='RUNNING', layer_num=4, device=snow(OLD_TOOL))
        handle_status(send.monitor, SimpleNamespace(raw_data={'print': raw}, mqtt_retained=True), 1, send.runtime)
        assert send.monitor._identified_h3c is True
        assert (send.monitor._attempt_feed['last'], send.monitor._attempt_feed['begun']) == ({}, False)
        assert stored_trays(inventory) == []
        handle_status(send.monitor, SimpleNamespace(raw_data={'print': raw}, mqtt_retained=False), 1, send.runtime)
        assert stored_trays(inventory) == [[2]]
    print_case(inventory, target=None, after_capture=during)


def test_printer_without_a_rack_still_reads_tray_now_and_never_the_source(inventory):
    setup_slots(inventory)

    def during():
        send = telemetry(inventory)
        send(255, layer_num=1, device=snow(OLD_TOOL))
        send(3, layer_num=1, device=snow((32 << 8) | 6))
        assert getattr(send.monitor, '_identified_h3c', False) is False and not hasattr(send.monitor, '_attempt_feed')
    assert print_case(inventory, target=None, after_capture=during)[:2] == ('accounted', None)
    assert stored_trays(inventory) == [[3]]
    assert rows(inventory, 'SELECT spool_id,weight_used_g FROM spool_usage') == [(56, 165.89)]


@pytest.mark.parametrize('marker', ['none', 'before', 'after', 'legacy_job', 'legacy_jobless', 'malformed'])
def test_print_evidence_spans_a_job_link_and_deletion(inventory, upgrade_tray_evidence, marker):
    from core.print_attempts import clear_job_attempts, sqlalchemy_runner
    from modules.archives.attempt_accounting import (mark_attempt_tray_evidence_incomplete, record_attempt_tray,
                                                     resolve_attempt_material_plan)
    plan = {'state': 'unresolved', 'reason': 'missing_material_mapping', 'scheduled_job_id': None,
            'observed_tray_fallback': {}}
    with inventory.begin() as c:
        c.execute(text("INSERT INTO print_jobs(id,printer_id,status,spool_snapshot,started_at) VALUES(129,1,'running','{}',CURRENT_TIMESTAMP)"))
        c.execute(text("INSERT INTO jobs(id,item_name,printer_id) VALUES(87,'fixture',1)"))
        first_key = 'quota_attempt:filament:print:129:observed_trays'
        c.execute(text("INSERT INTO system_config(key,value) VALUES (:k,'[1]')"), {'k': first_key})
    # PostgreSQL refuses ALTER TABLE on a table with rows written in the same transaction.
    with inventory.begin() as c:
        upgrade_tray_evidence(c)
        assert record_attempt_tray(c, 129, 1, 2)
        if marker == 'before':
            mark_attempt_tray_evidence_incomplete(c, 129, 1)
        c.execute(text('UPDATE print_jobs SET scheduled_job_id=87 WHERE id=129'))
        assert not record_attempt_tray(c, 129, 1, 2)
        assert record_attempt_tray(c, 129, 1, 3)
        c.execute(text("INSERT INTO system_config(key,value) VALUES (:k,'[4]')"), {'k': KEY})
        if marker == 'malformed':
            damaged = json.dumps('[5') if c.dialect.name == 'postgresql' else '[5'
            c.execute(text("INSERT INTO system_config(key,value) VALUES (:k,:value)"),
                      {'k': KEY.replace('job:87:', 'job:88:'), 'value': damaged})
        if marker == 'after':
            mark_attempt_tray_evidence_incomplete(c, 129, 1)
        elif marker.startswith('legacy_'):
            key = KEY if marker == 'legacy_job' else first_key
            c.execute(text("INSERT INTO system_config(key,value) VALUES (:k,'true')"),
                      {'k': key.replace('observed_trays', 'tray_evidence_incomplete')})
        clear_job_attempts(sqlalchemy_runner(c), 87)
        c.execute(text('UPDATE print_jobs SET scheduled_job_id=NULL WHERE id=129'))
        c.execute(text('DELETE FROM jobs WHERE id=87'))
        from modules.archives.attempt_accounting import _tray_evidence
        incomplete = marker in ('before', 'after', 'legacy_jobless')
        assert _tray_evidence(c, 129, None) == ([1, 2, 3], incomplete)
        assert resolve_attempt_material_plan(c, {'material_plan': plan}, 129)['reason'] == (
            'tray_evidence_incomplete' if incomplete else 'multiple_trays_observed')


def test_evidence_is_append_only_and_scoped_to_the_print_birth(inventory):
    from sqlalchemy.exc import DBAPIError
    from modules.archives.attempt_accounting import _tray_evidence, mark_attempt_tray_evidence_incomplete
    with inventory.begin() as c:
        c.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(129,1,'running',CURRENT_TIMESTAMP)"))
        c.execute(text("INSERT INTO print_attempt_evidence(print_job_id,print_birth_nonce,kind,slot,payload) "
                       "VALUES (129,'different','tray',1,'{}')"))
        mark_attempt_tray_evidence_incomplete(c, 129, 1)
        mark_attempt_tray_evidence_incomplete(c, 129, 1)
        if inventory.dialect.name == 'sqlite':
            c.execute(text("INSERT OR REPLACE INTO print_attempt_evidence(print_job_id,print_birth_nonce,kind,payload) "
                           "VALUES(129,'','incomplete','true')"))
            assert c.scalar(text("SELECT payload FROM print_attempt_evidence WHERE kind='incomplete'")) == '{}'
        assert _tray_evidence(c, 129, None) == ([], True)
        assert c.scalar(text("SELECT COUNT(*) FROM print_attempt_evidence WHERE kind='incomplete'")) == 1
    for sql in ("UPDATE print_attempt_evidence SET slot=2 WHERE kind='tray'", "DELETE FROM print_attempt_evidence"):
        with pytest.raises(DBAPIError), inventory.begin() as c:
            c.execute(text(sql))
