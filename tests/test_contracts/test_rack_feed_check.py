"""After a rack send the printer must feed from a position the job was sent to.

The feed rows are the farm H3C's own reports while Bambu Studio's send to position 8
(externally fed) started, Dec 8 2026: the tool mounted before (unit 32, tray 2) stays
reported until the printer changes to the external feed (id 248).
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from modules.printers import rack_feed_check as feed
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401
from tests.test_contracts.test_hms_observation_boundaries import (  # noqa: F401
    hms_boundary, monitor_db, _running_packet_monitor,
)

CAPTURE = json.loads((Path(__file__).parents[1] / 'fixtures/telemetry/h3c-external-feed-capture-2026-12-08.json').read_bytes())
SUBTASK = 'mm11-test-plate.gcode'
REMOTE = SUBTASK + '.3mf'
OLD_TOOL, EXTERNAL_8 = (32 << 8) | 2, 248 << 8
both_databases = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)


def packet(row):
    """The capture tool flattened each report; this is the printer's own shape."""
    return {'gcode_state': row['gcode_state'], 'subtask_name': row['subtask'], 'stg_cur': row['stg_cur'],
            'ams': {key: row[key] for key in ('tray_now', 'tray_pre', 'tray_tar')},
            'device': {'extruder': {'state': row['extruder_state'], 'info': row['extruder_info']}}}


def report(source, *, state='RUNNING', subtask=SUBTASK, extruder=0, layer=None):
    raw = {'gcode_state': state, 'subtask_name': subtask, 'device': {'extruder': {'info': [{'id': extruder, 'snow': source}]}}}
    if layer is not None:
        raw['layer_num'] = layer
    return raw


def test_capture_shows_what_the_check_reads():
    sources = [row['extruder_info'][0]['snow'] for row in CAPTURE['feed']]
    assert sources == [OLD_TOOL] * 4 + [EXTERNAL_8] * 3 and (OLD_TOOL, EXTERNAL_8) == (8194, 63488)
    # tray_now does not name a rack source: "255" before and after the change, then "0".
    assert [row['tray_now'] for row in CAPTURE['feed']] == ['255'] * 6 + ['0']
    echo = CAPTURE['project_file_echo']['print']
    assert feed.expected_sources([7], {8: echo['ams_mapping'][0]}) == [dict(source=EXTERNAL_8, position=8, external=True)]


@pytest.mark.parametrize('section,expected', [
    ({'device': {'extruder': {'info': [{'id': 0, 'snow': 63488}, {'id': 1, 'snow': 8194}]}}}, {0: 63488, 1: 8194}),
    ({'device': {'extruder': {'info': [{'id': 0, 'snow': '63488'}, {'id': True, 'snow': 1}, {'id': 1, 'snow': True},
                                       {'id': 2, 'snow': -1}, {'id': 3, 'snow': 65536}, {'id': 4}, 'x']}}}, {}),
    ({'device': {'extruder': {'info': 'x'}}}, {}), ({'device': {'extruder': None}}, {}), ({'device': 7}, {}),
    ({'ams': {'tray_now': '0'}}, {}), (None, {}),
])
def test_feed_source_is_parsed_in_one_place(section, expected):
    from modules.printers.monitors.mqtt_telemetry import feed_sources, h2d_extruder_temperatures
    assert feed_sources(section) == expected
    # The temperature reading of the same list is unchanged.
    assert h2d_extruder_temperatures({'device': {'extruder': {'info': [
        {'id': 0, 'temp': 220 | (230 << 16), 'snow': 1}, {'id': 1, 'temp': True}]}}}) == {0: (220.0, 230.0)}


@pytest.mark.parametrize('mapping,ids,expected', [
    ([7], {8: 248}, [(EXTERNAL_8, 8, True)]),
    ([2, -1, 8], None, [((32 << 8) | 2, 3, False), ((32 << 8) | 8, 9, False)]),
    ([7, 2, -1, 0], {8: 248}, [(EXTERNAL_8, 8, True), ((32 << 8) | 2, 3, False), (32 << 8, 1, False)]),
])
def test_expected_sources_are_what_the_command_names(mapping, ids, expected):
    assert feed.expected_sources(mapping, ids) == [dict(source=s, position=p, external=e) for s, p, e in expected]


def test_source_labels():
    expected = feed.expected_sources([7, 2], {8: 248})
    assert feed.source_label(EXTERNAL_8, expected) == 'position 8 (externally fed)'
    assert feed.source_label(OLD_TOOL, expected) == 'position 3'
    assert feed.source_label((32 << 8) | 4) == 'position 5' and feed.source_label(247 << 8) == 'position 9 (externally fed)'
    assert feed.source_label((2 << 8) | 1) == 'source 2/1' and feed.source_label((248 << 8) | 1) == 'source 248/1'


@pytest.fixture
def rack(native_engine, monkeypatch):
    """One rack printer, the tables the check and its alert read, the worker inline, alerts captured."""
    from modules.notifications import alert_dispatch
    with native_engine.begin() as db:
        db.exec_driver_sql('CREATE TABLE system_config (key VARCHAR(100) PRIMARY KEY, value JSON NOT NULL, '
                           'updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)')
        db.exec_driver_sql('CREATE TABLE printers (id INTEGER PRIMARY KEY, name TEXT, nickname TEXT)')
        db.exec_driver_sql('CREATE TABLE jobs (id INTEGER PRIMARY KEY, printer_id INTEGER, status TEXT)')
        db.exec_driver_sql('CREATE TABLE education_submissions (id INTEGER PRIMARY KEY, job_id INTEGER)')
        db.exec_driver_sql("INSERT INTO printers VALUES (9, 'H3C-9', 'Rack nine')")
        db.exec_driver_sql("INSERT INTO jobs VALUES (81, 9, 'printing'), (82, 9, 'pending')")
    alerts, failures = [], []

    def dispatch_alert(alert_type, severity, title, *, printer_id, metadata, pending_claim, dispatch_engine):
        if failures:
            raise failures.pop()
        with dispatch_engine.begin() as conn:
            payload = pending_claim(conn)
        if payload is None:
            return False
        alerts.append(dict(type=alert_type.value, severity=severity.value, title=payload[0], message=payload[1],
                           job=payload[2], printer=printer_id, metadata=metadata))
        return True
    monkeypatch.setattr(feed, 'current_engine', lambda: native_engine)
    monkeypatch.setattr(feed, '_submit', lambda target, *args: target(*args))
    monkeypatch.setattr(alert_dispatch, 'dispatch_alert', dispatch_alert)

    def monitor(**attributes):
        return SimpleNamespace(**{'printer_id': 9, '_identified_h3c': True, '_state': {}, **attributes})

    def record():
        with native_engine.connect() as db:
            value = db.execute(text('SELECT CAST(value AS TEXT) FROM system_config WHERE key=:key'),
                               {'key': feed.state_key(9)}).scalar()
        while isinstance(value, str):
            value = json.loads(value)
        return value
    return SimpleNamespace(engine=native_engine, alerts=alerts, failures=failures, monitor=monitor, record=record)


def see(monitor, raw, *, retained=False):
    """As the status handler does: merge the report, then observe it."""
    monitor._state.update({key: raw[key] for key in ('gcode_state', 'subtask_name') if key in raw})
    feed.observe(monitor, raw, SimpleNamespace(mqtt_retained=retained))


@both_databases
def test_captured_send_to_the_external_feed_matches(rack):
    monitor = rack.monitor()
    see(monitor, packet(CAPTURE['feed'][0]))  # before the send: the previous job finished on the old tool
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    assert rack.record() == dict(subtask=SUBTASK, job=81, baseline={}, changed=[],
                                 expected=[dict(source=EXTERNAL_8, position=8, external=True)])
    for row in CAPTURE['feed'][1:]:
        see(monitor, packet(row))
    assert rack.alerts == []
    # The old tool was ignored until the printer changed it; the change is remembered.
    assert (rack.record()['baseline'], rack.record()['changed']) == ({'0': OLD_TOOL}, ['0'])
    assert 'reported' not in rack.record() and 'alerted' not in rack.record()


@both_databases
def test_mismatch_raises_one_critical_alert_for_the_job(rack):
    monitor = rack.monitor()
    see(monitor, packet(CAPTURE['feed'][0]))
    feed.record_send(9, 81, REMOTE, [7, 0], {8: 248})
    see(monitor, report(OLD_TOOL, state='PREPARE'))
    see(monitor, report(OLD_TOOL))
    assert rack.alerts == []
    wrong = (32 << 8) | 4
    see(monitor, report(wrong))
    alert, = rack.alerts
    assert (alert['type'], alert['severity'], alert['printer'], alert['job']) == ('printer_error', 'critical', 9, 81)
    assert alert['title'] == 'Rack nine: feeding from the wrong position'
    assert alert['message'] == ('The printer is feeding from position 5. Job 81 was sent to '
                                'position 8 (externally fed), position 1. The print was not stopped.')
    assert alert['metadata'] == {'kind': 'rack_feed_mismatch', 'reported_source': wrong,
                                 'expected_sources': [EXTERNAL_8, 32 << 8]}
    # Dedupe per job: more reports, another wrong source, a pause and a monitor restart add nothing.
    for source in (wrong, (32 << 8) | 5, EXTERNAL_8, wrong):
        see(monitor, report(source))
    see(monitor, report((32 << 8) | 6, state='PAUSE'))
    see(rack.monitor(), report((32 << 8) | 6))
    assert len(rack.alerts) == 1 and rack.record()['alerted'] is True and rack.record()['reported'] == wrong
    # The next send to this printer is a new job with its own verdict.
    feed.record_send(9, 82, 'next.3mf', [7], {8: 248})
    see(monitor, report(wrong, subtask='next'))
    assert len(rack.alerts) == 2 and rack.alerts[1]['job'] == 82


@both_databases
def test_mixed_mapping_accepts_every_mapped_source_in_any_order(rack):
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='FINISH', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7, 2, -1, 0], {8: 248})
    for source in (OLD_TOOL, EXTERNAL_8, 32 << 8, OLD_TOOL, EXTERNAL_8):
        see(monitor, report(source))
    assert rack.alerts == [] and rack.record()['changed'] == ['0']


@both_databases
def test_previously_mounted_tool_is_ignored_until_the_printer_changes_it(rack):
    # The old tool is not mapped. While the printer has not changed it, there is no verdict.
    monitor = rack.monitor()
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    for state in ('PREPARE', 'RUNNING', 'RUNNING', 'PAUSE', 'RUNNING'):
        see(monitor, report(OLD_TOOL, state=state))
    assert rack.alerts == [] and rack.record()['baseline'] == {'0': OLD_TOOL} and rack.record()['changed'] == []
    # After the first change every value counts, a return to the old tool included.
    see(monitor, report(EXTERNAL_8))
    assert rack.alerts == []
    see(monitor, report(OLD_TOOL))
    assert len(rack.alerts) == 1 and 'feeding from position 3.' in rack.alerts[0]['message']


@both_databases
def test_tool_seen_before_the_send_is_the_one_ignored(rack):
    # The printer may report the source only when it changes: the first report of the job
    # then already carries the new source, and the value seen while idle is the old tool.
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(monitor, report((32 << 8) | 4))
    assert len(rack.alerts) == 1 and rack.record()['baseline'] == {'0': OLD_TOOL}


@both_databases
def test_restart_keeps_the_ignored_tool_and_the_verdict(rack):
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(rack.monitor(), report(OLD_TOOL))
    assert rack.record()['baseline'] == {'0': OLD_TOOL}
    # A new monitor has no memory of its own. The stored state still ignores the old tool...
    restarted = rack.monitor()
    see(restarted, report(OLD_TOOL))
    assert rack.alerts == [] and rack.record()['changed'] == []
    # ...and judges the first change, also when a further restart falls before it.
    see(rack.monitor(), report((32 << 8) | 4))
    assert len(rack.alerts) == 1
    see(rack.monitor(), report((32 << 8) | 4))
    assert len(rack.alerts) == 1


@both_databases
def test_silent_printer_gives_no_verdict(rack):
    monitor = rack.monitor()
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    before = rack.record()
    for raw in ({'gcode_state': 'RUNNING', 'subtask_name': SUBTASK}, {'gcode_state': 'RUNNING', 'ams': {'tray_now': '3'}},
                {'device': {'extruder': {'state': 1}}}, {'device': {'extruder': {'info': []}}}, {}):
        see(monitor, raw)
    # The print is known to be active; with no source reported there is nothing to judge.
    assert rack.record() == {**before, 'active': True, 'last': {}} and rack.alerts == []
    # "No source" (unit 255) is never a wrong source, before or after the mapped one.
    for source in (0xFFFF, 0xFFFF, EXTERNAL_8, 0xFF00, EXTERNAL_8, 0xFFFF):
        see(monitor, report(source))
    assert rack.alerts == [] and rack.record()['baseline'] == {'0': 0xFFFF} and rack.record()['changed'] == ['0']


@both_databases
def test_unloading_the_old_tool_is_the_printers_first_change(rack):
    monitor = rack.monitor()
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(monitor, report(OLD_TOOL))
    see(monitor, report(0xFFFF))
    assert rack.alerts == [] and rack.record()['changed'] == ['0']
    # Loaded again during this job, the unmapped tool is what the printer chose to feed from.
    see(monitor, report(OLD_TOOL))
    assert len(rack.alerts) == 1


@both_databases
def test_only_this_send_on_a_rack_printer_is_judged(rack):
    wrong = (32 << 8) | 4
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    # Another print (started at the printer or from the slicer), a finished one, a replayed report.
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, subtask='from-studio'))
    see(monitor, report(wrong, subtask='from-studio'))
    see(monitor, report(wrong, state='FINISH'))
    see(monitor, report(wrong, state='IDLE'))
    see(monitor, report(OLD_TOOL), retained=True)
    assert rack.alerts == [] and (rack.record()['baseline'], rack.record()['changed']) == ({}, [])
    # A printer that is not an identified rack is never read.
    other = SimpleNamespace(printer_id=9, _identified_h3c=False, _state={})
    see(other, report(OLD_TOOL))
    see(other, report(wrong))
    assert rack.alerts == [] and not hasattr(other, '_rack_feed_known') and not hasattr(other, '_rack_feed_queue')
    # No record for the printer (nothing sent from here): no verdict, no error.
    with rack.engine.begin() as db:
        db.execute(text('DELETE FROM system_config'))
    lone = rack.monitor()
    see(lone, report(OLD_TOOL))
    see(lone, report(wrong))
    assert rack.alerts == [] and rack.record() is None and lone._rack_feed_known == {0: wrong}


@both_databases
def test_failed_delivery_is_retried_and_never_repeated(rack):
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    wrong = (32 << 8) | 4
    rack.failures.append(RuntimeError('delivery unavailable'))
    see(monitor, report(wrong))
    assert rack.alerts == [] and rack.record()['reported'] == wrong and 'alerted' not in rack.record()
    see(monitor, report(wrong))  # the same report again is enough: the failure cleared what was seen
    assert len(rack.alerts) == 1 and rack.record()['alerted'] is True
    see(monitor, report(wrong))
    assert len(rack.alerts) == 1


@both_databases
def test_alert_writer_that_stages_nothing_is_retried(rack, monkeypatch):
    """The alert writer may refuse without raising; the finding stays open for the next report."""
    from modules.notifications import alert_dispatch
    working = alert_dispatch.dispatch_alert
    monkeypatch.setattr(alert_dispatch, 'dispatch_alert', lambda *args, **kwargs: None)
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    wrong = (32 << 8) | 4
    see(monitor, report(wrong))
    assert rack.alerts == [] and 'alerted' not in rack.record() and len(monitor._rack_feed_queue) == 1
    monkeypatch.setattr(alert_dispatch, 'dispatch_alert', working)
    see(monitor, report(wrong))
    assert len(rack.alerts) == 1 and rack.record()['alerted'] is True


@both_databases
def test_education_job_follows_the_printer_alert_rule(rack):
    with rack.engine.begin() as db:
        db.exec_driver_sql('INSERT INTO education_submissions VALUES (1, 81)')
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(monitor, report((32 << 8) | 4))
    assert rack.alerts == [] and rack.record()['alerted'] is True


def test_observe_never_raises_and_does_no_database_work_itself(monkeypatch, caplog):
    drains = []
    monkeypatch.setattr(feed, '_submit', lambda target, monitor: drains.append(target))
    monkeypatch.setattr(feed, 'current_engine', None)  # any database use here would fail
    monitor = SimpleNamespace(printer_id=9, _identified_h3c=True, _state={'gcode_state': 'RUNNING', 'subtask_name': SUBTASK})
    source = {'device': {'extruder': {'info': [{'id': 0, 'snow': EXTERNAL_8}]}}}
    feed.observe(monitor, report(OLD_TOOL))
    feed.observe(monitor, report(OLD_TOOL))  # unchanged: not queued again
    feed.observe(monitor, source)  # a delta without state
    queue = monitor._rack_feed_queue
    assert list(queue) == [feed.Input({}, {0: OLD_TOOL}, SUBTASK, 'active', False),
                           feed.Input({0: OLD_TOOL}, {0: EXTERNAL_8}, SUBTASK, 'active', False)]
    # While anything waits, every report asks the worker to drain: that is the retry.
    assert drains == [feed._drain] * 3
    # The first layer is news even when the source is unchanged; a remembered layer is not used.
    monitor._state['layer_num'] = 54
    feed.observe(monitor, source)
    feed.observe(monitor, {'layer_num': 1, **source})
    assert list(queue)[2:] == [feed.Input({0: EXTERNAL_8}, {0: EXTERNAL_8}, SUBTASK, 'active', True)]
    # Partial reports: once the layer is queued, repeats of either part are not news.
    for raw in ({'layer_num': 2}, source, {'mc_percent': 4}, {'layer_num': 3, **source}):
        feed.observe(monitor, raw)
    assert len(queue) == 3
    # The end of the print is queued once, with or without a source; then a new print's layer is news.
    feed.observe(monitor, {'gcode_state': 'FINISH'})
    feed.observe(monitor, {'gcode_state': 'FINISH', 'layer_num': 60})
    feed.observe(monitor, {'gcode_state': 'RUNNING'})
    feed.observe(monitor, {'layer_num': 1})
    assert list(queue)[3:] == [feed.Input({0: EXTERNAL_8}, {}, SUBTASK, 'ended', False),
                               feed.Input({0: EXTERNAL_8}, {}, SUBTASK, 'active', False),
                               feed.Input({0: EXTERNAL_8}, {}, SUBTASK, 'active', True)]
    # A state with no print to judge is not queued, but the picture of the sources is kept.
    feed.observe(monitor, {'gcode_state': 'SLICING', **report(OLD_TOOL), 'gcode_state': 'SLICING'})
    assert len(queue) == 6 and monitor._rack_feed_known == {0: OLD_TOOL}
    feed.observe(monitor, 'not a report')
    feed.observe(object(), report(OLD_TOOL))
    # With nothing waiting and nothing new, the worker is not asked.
    feed.observe(monitor, {'mc_percent': 5})
    queue.clear()
    del drains[:]
    feed.observe(monitor, {'mc_percent': 5})
    assert drains == [] and len(queue) == 0
    # A failing check is logged and its input stays first; nothing behind it is judged.
    feed.observe(monitor, {'gcode_state': 'RUNNING', 'layer_num': 0})
    feed.observe(monitor, {'gcode_state': 'RUNNING', 'layer_num': 1})
    feed.observe(monitor, source)
    waiting = list(queue)
    feed._drain(monitor)
    assert list(queue) == waiting and len(waiting) == 2 and 'Feed check failed for printer 9' in caplog.text


def test_queue_is_bounded_and_keeps_the_oldest_inputs(monkeypatch, caplog):
    drains = []
    monkeypatch.setattr(feed, '_submit', lambda target, monitor: drains.append(target))
    monkeypatch.setattr(feed, 'QUEUE_LIMIT', 4)
    monitor = SimpleNamespace(printer_id=9, _identified_h3c=True, _state={'gcode_state': 'RUNNING', 'subtask_name': SUBTASK})
    for tray in range(8):
        feed.observe(monitor, report((32 << 8) | tray))
    queue = monitor._rack_feed_queue
    assert [item.values[0] & 0xFF for item in queue] == [0, 1, 2, 3] and monitor._rack_feed_known == {0: (32 << 8) | 7}
    assert drains == [feed._drain] * 8   # a full queue is still drained
    # One line for the whole episode, with no report content.
    assert caplog.text.count('reports behind') == 1 and 'Feed check for printer 9 is 4 reports behind' in caplog.text
    # With room again, the state that was dropped is still news.
    queue.popleft()
    feed.observe(monitor, {'mc_percent': 1})
    assert queue[-1] == feed.Input({0: (32 << 8) | 7}, {}, SUBTASK, 'active', False) and len(queue) == 4


def test_deleting_a_printer_clears_its_feed_check_state():
    import inspect
    from modules.printers import printer_deletion
    assert "f'printer.rack_feed_check.{printer_id}'" in inspect.getsource(printer_deletion._clear_printer_config)
    assert feed.state_key(7) == 'printer.rack_feed_check.7'


@pytest.mark.parametrize('education', [False, True])
def test_status_handler_runs_the_check_and_the_alert_is_stored_for_the_job(hms_boundary, monkeypatch, education):
    """The real status handler over the real schema, with the real alert writer."""
    db = hms_boundary[0]
    monkeypatch.setattr(feed, '_submit', lambda target, *args: target(*args))
    monitor = _running_packet_monitor(hms_boundary, monkeypatch)
    monitor._reported_model = 'H3C'
    monitor._state['subtask_name'] = 'odin-dispatch-fixture'
    job = db.execute(text('SELECT id FROM jobs WHERE printer_id=9')).scalar_one()
    assert db.execute(text('SELECT count(*) FROM education_submissions WHERE job_id=:job'), {'job': job}).scalar() == 1
    if not education:
        db.execute(text('DELETE FROM education_submissions'))
    db.execute(text("UPDATE users SET role='admin'"))
    db.commit()
    feed.record_send(9, job, 'odin-dispatch-fixture.3mf', [7], {8: 248})

    def send(source, **fields):
        packet = {'device': {'extruder': {'info': [{'id': 0, 'snow': source}]}}, **fields}
        monitor._on_status(SimpleNamespace(raw_data={'print': packet}, mqtt_retained=False, report_age_seconds=None))

    def stored():
        db.expire_all()
        return db.execute(text('SELECT user_id,alert_type,severity,message,printer_id,job_id,metadata_json FROM alerts '
                               'ORDER BY user_id')).all()
    send(OLD_TOOL)
    assert monitor._identified_h3c is True and stored() == []
    send(EXTERNAL_8)
    assert stored() == []
    wrong = (32 << 8) | 4
    for _ in range(3):
        send(wrong)
    send((32 << 8) | 5)
    record = json.loads(db.execute(text('SELECT CAST(value AS TEXT) FROM system_config WHERE key=:key'),
                                   {'key': feed.state_key(9)}).scalar_one())
    while isinstance(record, str):
        record = json.loads(record)
    assert (record['baseline'], record['changed'], record['reported'], record['alerted']) == (
        {'0': OLD_TOOL}, ['0'], wrong, True)
    if education:
        assert stored() == []
        return
    message = ('The printer is feeding from position 5. '
               f'Job {job} was sent to position 8 (externally fed). The print was not stopped. '
               'Check the printer before continuing.')
    users = db.execute(text('SELECT id FROM users ORDER BY id')).scalars().all()
    assert len(users) >= 1
    assert [tuple(row[:6]) for row in stored()] == [(user, 'printer_error', 'critical', message, 9, job) for user in users]
    assert all(json.loads(row[6]) == {'kind': 'rack_feed_mismatch', 'reported_source': wrong,
                                      'expected_sources': [EXTERNAL_8]} for row in stored())


def test_real_reports_carry_the_layer_and_the_source_together():
    """A real H2D print (same report family): every status report with a feeding source has print.layer_num."""
    from modules.printers.monitors.mqtt_telemetry import feed_sources
    path = Path(__file__).parents[1] / 'fixtures/telemetry/bambu-h2d-failure-arc.jsonl'
    reports = [json.loads(line)['payload'].get('print') for line in path.read_text().splitlines()]
    with_source = [raw for raw in reports if isinstance(raw, dict) and feed_sources(raw)]
    assert len(with_source) > 600 and all(type(raw.get('layer_num')) is int for raw in with_source)
    assert any(feed.printing_layer(raw) for raw in with_source) and not all(feed.printing_layer(raw) for raw in with_source)


@pytest.mark.parametrize('raw,begun', [({'layer_num': 1}, True), ({'layer_num': 54}, True), ({'layer_num': 0}, False),
                                       ({}, False), ({'layer_num': None}, False), ({'layer_num': '1'}, False),
                                       ({'layer_num': True}, False), ({'layer_num': 1.0}, False),
                                       ({'3D': {'layer_num': 3}}, False), (None, False)])
def test_printing_has_begun_only_on_a_reported_layer(raw, begun):
    assert feed.printing_layer(raw) is begun


POSITION_9, POSITION_4 = (32 << 8) | 8, (32 << 8) | 3


@both_databases
@pytest.mark.parametrize('previous,change_tool', [(65, True), (65, False), (0, False), (1, False)])
def test_carried_layer_at_start(rack, previous, change_tool):
    monitor = rack.monitor()
    see(monitor, report(POSITION_9, state='FINISH', subtask='earlier', layer=previous))
    feed.record_send(9, 81, REMOTE, [-1, -1, -1, 3])
    see(monitor, report(POSITION_9, state='PREPARE'))
    if previous:
        see(monitor, report(POSITION_9, layer=previous))
        assert rack.alerts == [] and 'begun' not in rack.record()
    if previous == 65:
        see(monitor, {'layer_num': 0})
        assert rack.alerts == []
    if change_tool:
        see(monitor, report(POSITION_4))
        assert rack.record()['changed'] == ['0']
    see(monitor, {'gcode_state': 'RUNNING', 'layer_num': 2 if previous == 1 else 1})
    assert rack.record()['begun'] is True
    assert [alert['metadata']['reported_source'] for alert in rack.alerts] == ([] if change_tool else [POSITION_9])


@both_databases
def test_new_active_name_needs_a_live_layer_change(rack):
    monitor = rack.monitor()
    see(monitor, report(POSITION_9, subtask='earlier', layer=1))
    feed.record_send(9, 81, REMOTE, [3])
    see(monitor, report(POSITION_9, state='PAUSE'))
    see(monitor, {'layer_num': 0}, retained=True)
    see(monitor, {'layer_num': False})
    see(monitor, report(POSITION_9, layer=1))
    assert rack.alerts == []
    see(monitor, {'gcode_state': 'PAUSE', 'layer_num': 0})
    see(monitor, {'gcode_state': 'RUNNING', 'layer_num': 1})
    assert len(rack.alerts) == 1


@both_databases
@pytest.mark.parametrize('previous', [None, 65])
def test_feed_warning_identifies_the_staged_mismatch_once(rack, caplog, previous, monkeypatch):
    monitor = rack.monitor()
    see(monitor, report(POSITION_9, state='FINISH', subtask='earlier', layer=previous))
    feed.record_send(9, 81, REMOTE, [3])
    # The worker can be behind the monitor. Log the layer at the start of this print.
    monkeypatch.setattr(feed, '_submit', lambda *args: None)
    see(monitor, report(POSITION_9, layer=1))
    see(monitor, report(POSITION_9, layer=2))
    see(monitor, report(POSITION_4, subtask='later', state='PREPARE'))
    feed._drain(monitor)
    alert, = rack.alerts
    assert alert['metadata'] == {'kind': 'rack_feed_mismatch', 'reported_source': POSITION_9,
                                 'expected_sources': [POSITION_4]}
    warning, = [r.getMessage() for r in caplog.records if r.name == 'printer_events' and r.levelname == 'WARNING']
    assert SUBTASK not in warning
    assert warning == ("Rack feed mismatch printer=9 job=81 reported=8200 expected=[8195] "
                       f"baseline={{'0': 8200}} changed=[] begun=True carried_layer={previous}")


@both_databases
@pytest.mark.parametrize('delivery', ['closed', 'ended'])
def test_late_delivery_logs_the_layer_carried_into_this_print(rack, caplog, delivery):
    monitor = rack.monitor()
    see(monitor, report(POSITION_9, state='FINISH', subtask='earlier', layer=65))
    feed.record_send(9, 81, REMOTE, [3])
    see(monitor, report(POSITION_9, state='PREPARE', layer=0))
    rack.failures.append(RuntimeError('delivery unavailable'))
    see(monitor, report(POSITION_9, layer=1))
    assert rack.alerts == [] and rack.record()['reported'] == POSITION_9
    if delivery == 'closed':
        feed.close(9, 81)
    else:
        see(monitor, report(POSITION_9, state='FINISH'))
    assert len(rack.alerts) == 1
    warning, = [r.getMessage() for r in caplog.records if r.getMessage().startswith('Rack feed mismatch')]
    assert warning.endswith('carried_layer=65')


@both_databases
def test_reprint_under_the_same_name_ignores_the_last_layer_of_the_first(rack):
    monitor = rack.monitor()
    feed.record_send(9, 80, REMOTE, [8])
    see(monitor, report(POSITION_9, state='PREPARE', layer=0))
    see(monitor, report(POSITION_9, layer=65))
    see(monitor, report(POSITION_9, state='FINISH'))
    assert rack.alerts == []
    feed.record_send(9, 81, REMOTE, [3])
    see(monitor, report(POSITION_9, layer=65))
    assert rack.alerts == [] and 'begun' not in rack.record()
    see(monitor, report(POSITION_4, layer=0))
    see(monitor, {'gcode_state': 'RUNNING', 'layer_num': 1})
    assert rack.alerts == [] and rack.record()['begun'] is True


@both_databases
def test_wrong_tool_that_never_changes_alerts_once_printing_has_begun(rack):
    # The job was sent to position 8; the printer keeps feeding from the tool mounted before.
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='FINISH', subtask='earlier', layer=54))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(monitor, report(OLD_TOOL, state='PREPARE', layer=0))
    see(monitor, report(OLD_TOOL, layer=0))
    assert rack.alerts == [] and rack.record()['baseline'] == {'0': OLD_TOOL} and 'begun' not in rack.record()
    # Layer 1 while only preparing or paused is not printing; neither is a report without the layer.
    see(monitor, report(OLD_TOOL, state='PREPARE', layer=1))
    see(monitor, report(OLD_TOOL, state='PAUSE', layer=1))
    see(monitor, report(OLD_TOOL))
    assert rack.alerts == [] and 'begun' not in rack.record()
    see(monitor, report(OLD_TOOL, layer=1))
    alert, = rack.alerts
    assert alert['message'] == ('The printer is feeding from position 3. Job 81 was sent to '
                                'position 8 (externally fed). The print was not stopped.')
    assert rack.record()['begun'] is True and rack.record()['changed'] == [] and rack.record()['alerted'] is True
    for layer in (1, 2, 3):
        see(monitor, report(OLD_TOOL, layer=layer))
    assert len(rack.alerts) == 1


@both_databases
def test_unchanged_tool_that_is_mapped_never_alerts(rack):
    # The job uses the tool that was already mounted: the source never changes, and it is right.
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [2, 7], {8: 248})
    for layer in (0, 1, 2, 40):
        see(monitor, report(OLD_TOOL, layer=layer))
    see(monitor, report(EXTERNAL_8, layer=41))
    see(monitor, report(OLD_TOOL, layer=42))
    assert rack.alerts == [] and rack.record()['begun'] is True


@both_databases
def test_report_without_a_layer_does_not_end_the_exemption(rack):
    monitor = rack.monitor()
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    monitor._state['layer_num'] = 54  # left over from the print before
    for state in ('PREPARE', 'RUNNING', 'RUNNING'):
        see(monitor, report(OLD_TOOL, state=state))
    for bad in ('1', True, None, 0):
        see(monitor, {**report(OLD_TOOL), 'layer_num': bad})
    assert rack.alerts == [] and 'begun' not in rack.record() and rack.record()['changed'] == []
    # "No source" stays no source after the first layer too.
    see(monitor, report(0xFFFF, layer=1))
    assert rack.alerts == [] and rack.record()['begun'] is True
    # Once begun is known, a later report without the layer is still judged.
    see(monitor, report(OLD_TOOL))
    assert len(rack.alerts) == 1


@both_databases
def test_restart_between_the_start_and_the_first_layer(rack):
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(rack.monitor(), report(OLD_TOOL, layer=0))
    assert rack.record()['baseline'] == {'0': OLD_TOOL} and rack.alerts == []
    # The restarted monitor first sees the print already on layer 1, source unchanged.
    restarted = rack.monitor()
    see(restarted, report(OLD_TOOL, layer=1))
    assert len(rack.alerts) == 1 and rack.record()['begun'] is True
    # A further restart repeats nothing.
    see(rack.monitor(), report(OLD_TOOL, layer=2))
    assert len(rack.alerts) == 1


@both_databases
def test_restart_after_the_first_layer_keeps_that_printing_has_begun(rack):
    feed.record_send(9, 81, REMOTE, [7, 2], {8: 248})
    see(rack.monitor(), report(OLD_TOOL, layer=1))  # mapped: fine
    assert rack.alerts == [] and rack.record()['begun'] is True
    # After a restart a report without the layer shows an unmapped source for the first time.
    see(rack.monitor(), report((32 << 8) | 4))
    assert len(rack.alerts) == 1


LAYER = {'gcode_state': 'RUNNING', 'subtask_name': SUBTASK, 'layer_num': 1}
SOURCE_ONLY = {'device': {'extruder': {'info': [{'id': 0, 'snow': OLD_TOOL}]}}}


@both_databases
@pytest.mark.parametrize('restart', [False, True])
def test_layer_report_without_a_source_then_the_unchanged_source(rack, restart):
    # Real reports are partial: layer 1 arrives without the source, the source repeats without the layer.
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    monitor = rack.monitor()
    see(monitor, {'gcode_state': 'PREPARE', 'subtask_name': SUBTASK})
    see(monitor, LAYER)
    assert rack.alerts == [] and rack.record()['begun'] is True and rack.record()['baseline'] == {}
    if restart:
        monitor = rack.monitor(_state={'gcode_state': 'RUNNING', 'subtask_name': SUBTASK})
    see(monitor, SOURCE_ONLY)
    alert, = rack.alerts
    assert alert['message'].startswith('The printer is feeding from position 3. Job 81 was sent to position 8')
    see(monitor, SOURCE_ONLY)
    see(monitor, LAYER)
    assert len(rack.alerts) == 1


@both_databases
@pytest.mark.parametrize('restart', [False, True])
def test_unchanged_source_then_a_layer_report_without_a_source(rack, restart):
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='PREPARE'))
    see(monitor, report(OLD_TOOL))
    see(monitor, SOURCE_ONLY)
    assert rack.alerts == [] and rack.record()['last'] == {'0': OLD_TOOL} and 'begun' not in rack.record()
    if restart:
        monitor = rack.monitor(_state={'gcode_state': 'RUNNING', 'subtask_name': SUBTASK})
    # The layer report carries no source: the last one this print reported is judged at once.
    see(monitor, {'layer_num': 1})
    assert len(rack.alerts) == 1 and rack.record()['begun'] is True and rack.record()['changed'] == []
    see(monitor, {'layer_num': 2})
    see(monitor, SOURCE_ONLY)
    assert len(rack.alerts) == 1


@both_databases
@pytest.mark.parametrize('restart', [False, True])
def test_source_seen_only_before_the_send_gives_no_verdict(rack, restart):
    # No report of the source during the send: no verdict, however far the print gets.
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(monitor, {'gcode_state': 'PREPARE', 'subtask_name': SUBTASK})
    if restart:
        monitor = rack.monitor(_state={'gcode_state': 'PREPARE', 'subtask_name': SUBTASK})
    see(monitor, {'gcode_state': 'RUNNING', 'layer_num': 1})
    see(monitor, {'layer_num': 2})
    record = rack.record()
    assert rack.alerts == [] and (record['begun'], record['baseline'], record['last']) == (True, {}, {})
    see(monitor, {'gcode_state': 'FINISH'})
    assert rack.alerts == [] and rack.record() is None


@both_databases
@pytest.mark.parametrize('restart', [False, True])
def test_source_repeated_once_during_the_send_is_judged_at_layer_one(rack, restart):
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(monitor, {'gcode_state': 'PREPARE', 'subtask_name': SUBTASK})
    see(monitor, SOURCE_ONLY)   # the same value as before the send, reported during it
    assert rack.alerts == [] and rack.record()['last'] == {'0': OLD_TOOL} and rack.record()['changed'] == []
    if restart:
        monitor = rack.monitor(_state={'gcode_state': 'PREPARE', 'subtask_name': SUBTASK})
    see(monitor, {'gcode_state': 'RUNNING', 'layer_num': 0})
    assert rack.alerts == []
    see(monitor, {'layer_num': 1})
    alert, = rack.alerts
    assert alert['message'].startswith('The printer is feeding from position 3. Job 81 was sent to position 8')


@both_databases
def test_failed_delivery_then_a_report_without_a_source_and_then_a_new_job(rack):
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    rack.failures.append(RuntimeError('delivery unavailable'))
    see(monitor, report(OLD_TOOL, layer=1))
    assert rack.alerts == [] and rack.record()['reported'] == OLD_TOOL
    assert monitor._rack_feed_known == {0: OLD_TOOL} and len(monitor._rack_feed_queue) == 1
    see(monitor, {'mc_percent': 3})   # no source, nothing new: still judged, because the last input was not
    assert len(rack.alerts) == 1 and rack.alerts[0]['job'] == 81
    see(monitor, {'mc_percent': 4})
    see(monitor, {'gcode_state': 'FINISH'})
    assert len(rack.alerts) == 1 and rack.record() is None
    # The next job on this printer: the wrong tool is still mounted and the printer reports it again.
    feed.record_send(9, 82, 'second.gcode.3mf', [7], {8: 248})
    see(monitor, {'gcode_state': 'PREPARE', 'subtask_name': 'second.gcode'})
    see(monitor, SOURCE_ONLY)
    assert rack.record()['baseline'] == {'0': OLD_TOOL} and len(rack.alerts) == 1
    see(monitor, {'gcode_state': 'RUNNING', 'layer_num': 0})
    see(monitor, {'gcode_state': 'RUNNING', 'layer_num': 1})
    assert [alert['job'] for alert in rack.alerts] == [81, 82]


@both_databases
def test_check_that_fails_before_it_stores_anything_is_judged_again_in_full(rack, monkeypatch):
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    wrong = (32 << 8) | 4
    working = feed.current_engine

    def down():
        raise RuntimeError('database unavailable')
    monkeypatch.setattr(feed, 'current_engine', down)
    see(monitor, report(wrong, layer=1))
    assert rack.record()['baseline'] == {} and monitor._rack_feed_known == {0: wrong}
    monkeypatch.setattr(feed, 'current_engine', working)
    see(monitor, {'mc_percent': 3})   # neither the source nor the layer is in this report
    assert len(rack.alerts) == 1 and rack.record()['baseline'] == {'0': OLD_TOOL} and rack.record()['begun'] is True


@both_databases
def test_record_replaced_by_a_new_send_of_the_same_name_is_left_alone(rack, monkeypatch):
    """Between finding the old job's record and removing or alerting it, a new send of the
    same file name takes the row: the new record is neither removed nor alerted."""
    from modules.notifications import alert_dispatch
    deliver = alert_dispatch.dispatch_alert

    def replaced_meanwhile(*args, **kwargs):
        feed.record_send(9, 82, REMOTE, [7], {8: 248})
        return deliver(*args, **kwargs)
    fresh = {'subtask': SUBTASK, 'job': 82, 'baseline': {}, 'changed': [],
             'expected': [{'source': EXTERNAL_8, 'position': 8, 'external': True}]}
    for finish in (lambda: feed.close(9, 81), lambda: feed.check(9, {}, {}, SUBTASK, ended=True),
                   lambda: feed.check(9, {}, {}, SUBTASK)):
        feed.record_send(9, 81, REMOTE, [7], {8: 248})
        rack.failures.append(RuntimeError('delivery unavailable'))
        see(rack.monitor(), report(OLD_TOOL, layer=1))
        assert rack.record()['reported'] == OLD_TOOL and rack.record()['job'] == 81
        monkeypatch.setattr(alert_dispatch, 'dispatch_alert', replaced_meanwhile)
        finish()
        monkeypatch.setattr(alert_dispatch, 'dispatch_alert', deliver)
        assert rack.record() == fresh and rack.alerts == []
    # The old job's end, recorded late, does not touch the new job's record either.
    feed.close(9, 81)
    assert rack.record() == fresh


@both_databases
def test_layer_remembered_from_before_this_send_is_never_used(rack):
    monitor = rack.monitor()
    see(monitor, {'gcode_state': 'RUNNING', 'subtask_name': 'earlier', 'layer_num': 54})
    see(monitor, {'gcode_state': 'FINISH'})
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    monitor._state['layer_num'] = 54
    see(monitor, {'gcode_state': 'RUNNING', 'subtask_name': SUBTASK})
    see(monitor, SOURCE_ONLY)
    see(monitor, {'layer_num': 0})
    # A layer of another print, and a layer while this one is not running, do not count either.
    see(monitor, {'gcode_state': 'PAUSE', 'layer_num': 1})
    assert rack.alerts == [] and 'begun' not in rack.record()
    see(monitor, {'gcode_state': 'RUNNING'})
    see(monitor, {'layer_num': 1})
    assert len(rack.alerts) == 1


@both_databases
@pytest.mark.parametrize('end', ['FINISH', 'FAILED', 'IDLE'])
def test_record_is_closed_when_its_print_ends(rack, end):
    monitor = rack.monitor()
    # The end of the print before this send leaves the armed record alone.
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(monitor, report(OLD_TOOL, state='FINISH'))
    see(monitor, {'gcode_state': 'IDLE'})
    assert rack.record()['job'] == 81 and 'active' not in rack.record()
    see(monitor, report(OLD_TOOL, state='PREPARE'))
    see(monitor, report(EXTERNAL_8, layer=1))
    assert rack.record()['active'] is True and rack.record()['begun'] is True
    see(monitor, {'gcode_state': end})
    assert rack.record() is None and rack.alerts == []
    # A reprint of the same file from the printer's own history has no record: no verdict.
    for fresh in (monitor, rack.monitor()):
        see(fresh, report(OLD_TOOL, state='PREPARE'))
        see(fresh, report((32 << 8) | 4, layer=1))
        see(fresh, {'gcode_state': 'FINISH'})
    assert rack.record() is None and rack.alerts == []


@both_databases
def test_alerted_record_is_closed_at_the_end_and_a_reprint_raises_nothing(rack):
    monitor = rack.monitor()
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(monitor, report(OLD_TOOL, layer=1))
    assert len(rack.alerts) == 1 and rack.record()['alerted'] is True
    see(monitor, report(OLD_TOOL, state='FAILED'))
    assert rack.record() is None
    see(monitor, report(OLD_TOOL, layer=1))
    assert len(rack.alerts) == 1


@both_databases
def test_undelivered_alert_is_sent_before_the_record_is_closed(rack):
    monitor = rack.monitor()
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    rack.failures.append(RuntimeError('writer down'))
    see(monitor, report(OLD_TOOL, layer=1))
    assert rack.alerts == [] and rack.record()['reported'] == OLD_TOOL
    rack.failures.append(RuntimeError('writer down'))
    see(monitor, {'gcode_state': 'FINISH'})
    assert rack.alerts == [] and rack.record()['reported'] == OLD_TOOL  # kept: the next report retries
    see(monitor, {'gcode_state': 'FINISH'})
    assert len(rack.alerts) == 1 and rack.record() is None


@both_databases
def test_recorded_job_end_closes_only_that_jobs_record(rack):
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    feed.job_ended(9, None)
    feed.job_ended(9, 82)
    feed.job_ended(8, 81)
    assert rack.record()['job'] == 81
    feed.job_ended(9, 81)   # the print never became active for this monitor
    assert rack.record() is None and rack.alerts == []
    feed.job_ended(9, 81)
    # A finding that was not delivered is delivered before the record goes; a failure keeps it.
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    rack.failures.append(RuntimeError('writer down'))
    see(rack.monitor(), report(OLD_TOOL, layer=1))
    rack.failures.append(RuntimeError('writer down'))
    feed.job_ended(9, 81)
    assert rack.alerts == [] and rack.record()['reported'] == OLD_TOOL
    feed.job_ended(9, 81)
    assert len(rack.alerts) == 1 and rack.record() is None


@both_databases
def test_new_send_replaces_a_record_whose_print_never_became_active(rack):
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    feed.record_send(9, 82, 'other.gcode.3mf', [2])
    assert rack.record() == {'subtask': 'other.gcode', 'job': 82, 'baseline': {}, 'changed': [],
                             'expected': [{'source': OLD_TOOL, 'position': 3, 'external': False}]}
    monitor = rack.monitor()
    see(monitor, report((32 << 8) | 4, layer=1))   # the name of the replaced send: no record, no verdict
    assert rack.alerts == [] and 'active' not in rack.record()


def test_monitor_closes_the_record_when_it_records_the_job_end(monkeypatch):
    from modules.printers.monitors import mqtt_printer
    closed = []
    monkeypatch.setattr(mqtt_printer, 'record_job_ended', lambda **kwargs: 81)
    monkeypatch.setattr(feed, '_submit', lambda target, *args: closed.append((target, args)))
    monitor = SimpleNamespace(printer_id=9, name='Rack', _current_job_id=5, _linked_job_id=81, _state={}, _dispatch_alert=None)
    mqtt_printer.PrinterMonitor._job_ended(monitor, 'completed')
    assert closed == [(feed._close_job, (9, 81))] and monitor._current_job_id is None


@pytest.fixture
def database(rack, monkeypatch):
    """Lets a test take the feed check's database away and bring it back."""
    working = feed.current_engine

    def down():
        def unavailable():
            raise RuntimeError('database unavailable')
        monkeypatch.setattr(feed, 'current_engine', unavailable)
    return SimpleNamespace(down=down, up=lambda: monkeypatch.setattr(feed, 'current_engine', working))


POSITION_5 = (32 << 8) | 4


@both_databases
def test_a_failed_layer_one_mismatch_is_judged_before_the_mapped_source_after_it(rack, database):
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    database.down()
    see(monitor, report(POSITION_5, layer=1))
    database.up()
    assert rack.alerts == [] and rack.record()['baseline'] == {}
    see(monitor, report(EXTERNAL_8))
    alert, = rack.alerts
    assert alert['metadata']['reported_source'] == POSITION_5 and len(monitor._rack_feed_queue) == 0
    assert rack.record()['baseline'] == {'0': OLD_TOOL}


@both_databases
def test_b_unload_and_remount_that_arrive_while_the_worker_is_busy_are_judged_in_order(rack, monkeypatch):
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(monitor, report(OLD_TOOL, layer=0))   # the exempt tool, judged before printing
    assert rack.alerts == [] and rack.record()['changed'] == []
    waiting = []
    monkeypatch.setattr(feed, '_submit', lambda target, *args: waiting.append((target, args)))
    see(monitor, report(0xFFFF, layer=0))     # unloaded
    see(monitor, report(OLD_TOOL, layer=0))   # the same unmapped position mounted again
    assert [item.values for item in monitor._rack_feed_queue] == [{0: 0xFFFF}, {0: OLD_TOOL}]
    assert [item.previous for item in monitor._rack_feed_queue] == [{0: OLD_TOOL}, {0: 0xFFFF}]
    waiting[0][0](*waiting[0][1])
    # Judged one after the other, the unload is the printer's own change, so the remount is
    # this job's feed: it is unmapped and alerts when judged, no later than layer 1.
    assert rack.record()['changed'] == ['0'] and len(rack.alerts) == 1
    see(monitor, report(OLD_TOOL, layer=1))
    for target, args in waiting[1:]:
        target(*args)
    alert, = rack.alerts
    assert alert['metadata']['reported_source'] == OLD_TOOL and len(monitor._rack_feed_queue) == 0


@both_databases
def test_c_failed_finish_of_one_job_does_not_become_the_next_jobs_baseline(rack, database):
    monitor = rack.monitor()
    feed.record_send(9, 81, REMOTE, [4])
    see(monitor, report(POSITION_5, state='PREPARE'))
    see(monitor, report(POSITION_5, layer=1))
    database.down()
    see(monitor, report(OLD_TOOL, state='FINISH'))   # the source changes from 5 to 3 as job A ends
    database.up()
    feed.record_send(9, 82, 'second.gcode.3mf', [7], {8: 248})
    see(monitor, report(OLD_TOOL, state='PREPARE', subtask='second.gcode'))
    see(monitor, report(OLD_TOOL, subtask='second.gcode', layer=0))
    record = rack.record()
    assert rack.alerts == [] and (record['job'], record['baseline'], record['changed']) == (82, {'0': OLD_TOOL}, [])
    see(monitor, report(OLD_TOOL, subtask='second.gcode', layer=1))
    assert [alert['job'] for alert in rack.alerts] == [82]


@both_databases
def test_d_failed_input_of_an_earlier_print_is_not_the_later_prints_baseline(rack, database):
    monitor = rack.monitor()
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    see(monitor, report(OLD_TOOL, state='PREPARE'))
    database.down()
    see(monitor, report(EXTERNAL_8))                 # OLD -> EXTERNAL_8, not judged
    see(monitor, {'gcode_state': 'FINISH'})
    database.up()
    feed.record_send(9, 82, 'second.gcode.3mf', [4])
    see(monitor, report(EXTERNAL_8, state='PREPARE', subtask='second.gcode'))   # still mounted
    see(monitor, report(EXTERNAL_8, subtask='second.gcode', layer=0))
    record = rack.record()
    assert rack.alerts == [] and (record['job'], record['baseline'], record['changed']) == (82, {'0': EXTERNAL_8}, [])
    see(monitor, report(EXTERNAL_8, subtask='second.gcode', layer=1))
    alert, = rack.alerts
    assert alert['job'] == 82 and alert['message'].startswith(
        'The printer is feeding from position 8 (externally fed). Job 82 was sent to position 5.')


@both_databases
def test_e_failed_layer_one_mismatch_is_judged_before_the_finish_closes_the_record(rack, database):
    monitor = rack.monitor()
    see(monitor, report(OLD_TOOL, state='IDLE', subtask='earlier'))
    feed.record_send(9, 81, REMOTE, [7], {8: 248})
    database.down()
    see(monitor, report(OLD_TOOL, layer=1))
    database.up()
    assert rack.alerts == [] and 'active' not in rack.record()
    see(monitor, {'gcode_state': 'FINISH'})
    alert, = rack.alerts
    assert alert['job'] == 81 and alert['metadata']['reported_source'] == OLD_TOOL and rack.record() is None
