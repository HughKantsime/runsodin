"""Start alerts at the monitor, dispatch, webhook and digest boundaries."""
import json
from contextlib import closing
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from core import event_bus, events
from core.interfaces.event_bus import Event
from modules.notifications import alert_dispatcher, channels, mqtt_republish, print_started, quiet_hours
from modules.notifications.services import register_start_alert
from tests.test_contracts.test_cert_E_notif_channels import notif_env, review_db, signed_license
from tests.test_contracts.test_education_dispatch_receipt_binding import actual_education_dispatch, admitted_education
from tests.test_contracts.test_monitor_restart_reconciliation import (
    generic, manual_bambu, moonraker, moonraker_status, packet,
)
from tests.test_contracts.test_queue_maintenance_external_alerts import _patch_delivery, _queue_workers, _set_prefs


KIND = 'print_started'


def starts(db):
    return db.execute(text("SELECT user_id,severity,title,message,metadata_json,job_id FROM alerts "
                           "WHERE alert_type='print_started' ORDER BY id")).all()


@pytest.mark.parametrize('sent', [False, True])
def test_watched_print_through_monitor_and_subscriber(moonraker, notif_env, monkeypatch, sent):
    _set_prefs(notif_env, 1, KIND)
    monitor = moonraker.monitor()
    monitor._process_status(moonraker_status('complete', filename=''))
    filename = 'folder/gear.gcode'
    if sent:
        names = []
        def accept(job_id, path, name, creds, **options):
            names.append(name)
            return True, 'Accepted'
        monkeypatch.setattr(moonraker.dispatch, '_dispatch_moonraker', accept)
        assert moonraker.dispatch.dispatch_job(59, 53)[0]
        filename = names[0]
    monitor._process_status(moonraker_status('printing', filename, total=1))
    attempt_id = monitor._current_job_db_id
    assert attempt_id
    for state in ('paused', 'printing', 'printing'):
        monitor._process_status(moonraker_status(state, filename, total=2))
    alert, = starts(notif_env)
    assert (alert.user_id, alert.severity, alert.message) == (1, 'info', 'Started on Owned dispatch test.')
    assert alert.title == ('Print started: synthetic.gcode' if sent else 'Print started: gear.gcode')
    assert alert.job_id == (53 if sent else None)
    assert json.loads(alert.metadata_json) == {'print_job_id': attempt_id}


@pytest.mark.parametrize('resume,reconnect', [(True, False), (False, False), (False, True)])
def test_first_print_after_gap_is_silent(moonraker, notif_env, resume, reconnect):
    _set_prefs(notif_env, 1, KIND)
    monitor = moonraker.monitor()
    if reconnect:
        monitor._process_status(moonraker_status('complete', filename=''))
        monitor._recover_after_reconnect()
    expected = moonraker.row(started=30) if resume else None
    monitor._process_status(moonraker_status('printing', total=30))
    assert monitor._current_job_db_id
    if resume:
        assert monitor._current_job_db_id == expected
    assert not starts(notif_env)


def test_handover_witness_claims_existing_row_once(moonraker, notif_env):
    _set_prefs(notif_env, 1, KIND)
    witnesses = [moonraker.monitor(), moonraker.monitor()]
    for monitor in witnesses:
        monitor._process_status(moonraker_status('complete', filename=''))
    first = moonraker.monitor()
    first._process_status(moonraker_status('printing', total=1))
    assert not starts(notif_env)
    for monitor in witnesses:
        monitor._process_status(moonraker_status('printing', total=2))
        assert monitor._current_job_db_id == first._current_job_db_id
    assert moonraker.seen.timeline.count('started') == 1
    alert, = starts(notif_env)
    assert json.loads(alert.metadata_json)['print_job_id'] == first._current_job_db_id


def test_shared_handover_does_not_republish_job_started(generic, notif_env):
    _set_prefs(notif_env, 1, KIND)
    witness = generic.monitor()
    witness._process_status(generic.status('IDLE'))
    generic.monitor()._process_status(generic.status('PRINTING'))
    assert not starts(notif_env)
    witness._process_status(generic.status('PRINTING'))
    assert len(generic.seen.started) == 1
    alert, = starts(notif_env)
    assert json.loads(alert.metadata_json)['print_job_id'] == generic.tracked[59]


@pytest.mark.parametrize('generic,intermediate', [
    ('prusalink', 'BUSY'), ('prusalink', 'UNKNOWN'), ('elegoo', 'UNKNOWN'), ('anycubic_lan', 'UNKNOWN'),
], indirect=['generic'])
def test_undecided_frame_preserves_idle_witness(generic, notif_env, intermediate):
    _set_prefs(notif_env, 1, KIND)
    monitor = generic.monitor()
    for state in ('IDLE', intermediate, 'PRINTING'):
        monitor._process_status(generic.status(state))
    assert len(starts(notif_env)) == 1


@pytest.mark.parametrize('generic', ['elegoo'], indirect=True)
@pytest.mark.parametrize('initial', [None, 'IDLE', 'PAUSED'])
def test_elegoo_temperature_only_frame_is_not_idle(generic, notif_env, initial):
    from modules.printers.adapters.elegoo import ElegooPrinter
    _set_prefs(notif_env, 1, KIND)
    monitor = generic.monitor()
    if initial:
        monitor._process_status(generic.status(initial))
    printer = ElegooPrinter('127.0.0.1')
    printer.on_status(monitor._process_status)
    printer._parse_status({'Status': {'TempOfHotbed': 30}})
    monitor._process_status(generic.status('PRINTING'))
    assert len(starts(notif_env)) == int(initial == 'IDLE')


@pytest.mark.parametrize('report', [
    {}, {'TempOfHotbed': 30}, {'CurrentStatus': []}, {'CurrentStatus': None},
    {'CurrentStatus': 0}, {'CurrentStatus': 1}, {'CurrentStatus': [False]},
    {'CurrentStatus': [], 'PrintInfo': {'Status': 0}}, {'PrintInfo': {'Status': None}},
])
def test_elegoo_stateless_report_is_unknown(report):
    from modules.printers.monitors.live_state import elegoo_has_state
    from modules.printers.parsing.elegoo import parse_status
    assert not elegoo_has_state(report)
    assert parse_status({'Status': report})['internal_state'] == 'UNKNOWN'


@pytest.mark.parametrize('current,detail,expected', [
    ({'CurrentStatus': [1]}, None, 'PRINTING'),
    ({'CurrentStatus': [1]}, -1, 'PRINTING'),
    ({'CurrentStatus': [0]}, -1, 'IDLE'),
    ({'CurrentStatus': [0]}, None, 'IDLE'),
    ({'CurrentStatus': [0]}, 17, 'UNKNOWN'),
    ({'CurrentStatus': [8]}, [], 'HEATING'),
    ({'CurrentStatus': [0]}, 16, 'FINISHED'),
    ({}, -1, 'UNKNOWN'),
    ({}, 8, 'PRINTING'),
    ({}, 0, 'IDLE'),
    ({'CurrentStatus': []}, 8, 'UNKNOWN'),
    ({'CurrentStatus': None}, None, 'UNKNOWN'),
])
def test_elegoo_current_and_print_status(current, detail, expected):
    from modules.printers.monitors.live_state import elegoo_has_state
    from modules.printers.parsing.elegoo import parse_status
    report = {**current, 'PrintInfo': {'Status': detail}}
    assert parse_status({'Status': report})['internal_state'] == expected
    assert elegoo_has_state(report) == (expected != 'UNKNOWN')


@pytest.mark.parametrize('generic', ['elegoo'], indirect=True)
@pytest.mark.parametrize('report', [{}, {'CurrentStatus': []}, {'CurrentStatus': None}, {'CurrentStatus': 0}])
def test_elegoo_stateless_frame_cannot_witness_start(generic, notif_env, report):
    _set_prefs(notif_env, 1, KIND)
    monitor = generic.monitor()
    status = generic.status('IDLE')
    status.raw_data = {'Data': {'Status': report}}
    monitor._process_status(status)
    monitor._process_status(generic.status('PRINTING'))
    assert not starts(notif_env)


def test_start_push_is_independent_of_completion_preference():
    from modules.push.fanout import CATEGORIES, _skip_reason
    preferences = json.dumps({'categories': {'PRINT_COMPLETE': False}})
    assert _skip_reason(preferences, CATEGORIES['print_complete'], False) == 'category_off'
    assert _skip_reason(preferences, CATEGORIES[KIND], False) is None
    assert CATEGORIES[KIND] == 'PRINT_STARTED'


def test_bambu_handover_claims_existing_print(notif_env, tmp_path, monkeypatch):
    from tests.test_contracts.test_dispatch_real_monitor_correlation import configure_dispatch
    from modules.printers.monitors import mqtt_printer
    configure_dispatch(notif_env, tmp_path, monkeypatch, protocol='bambu')
    _set_prefs(notif_env, 1, KIND)
    first, witness = [mqtt_printer.PrinterMonitor(59, 'Synthetic', '127.0.0.1', 'SYNTHETICPRINTER', 'synthetic')
                      for _ in range(2)]
    first._camera_discovered = witness._camera_discovered = True
    packet(witness, gcode_state='IDLE')
    for monitor in (first, witness):
        packet(monitor, gcode_state='RUNNING', subtask_name='gear.gcode', gcode_file='gear.gcode')
    assert first._current_job_id == witness._current_job_id
    alert, = starts(notif_env)
    assert json.loads(alert.metadata_json)['print_job_id'] == first._current_job_id


def test_bambu_education_handover_is_silent(admitted_education, review_db, monkeypatch, caplog):
    from modules.printers.monitors import mqtt_job_lifecycle, mqtt_printer
    engine, uploaded, name, start = admitted_education
    monkeypatch.setattr(mqtt_printer, 'get_db', mqtt_job_lifecycle.get_db)
    _set_prefs(review_db, 1, KIND, push=True)
    _, push = _patch_delivery(monkeypatch, engine)
    witness = mqtt_printer.PrinterMonitor(9, 'Synthetic', '127.0.0.1', 'SYNTHETICPRINTER', 'synthetic')
    witness._camera_discovered = True
    caplog.set_level('INFO')
    packet(witness, gcode_state='IDLE')
    attempt = start('mqtt')
    assert attempt is not None
    packet(witness, gcode_state='RUNNING', subtask_name=name, gcode_file='Metadata/plate_1.gcode')
    assert witness._current_job_id == attempt
    assert witness._linked_job_id == uploaded['job_id']
    assert not starts(review_db)
    push.assert_not_called()
    channels.send_webhook.assert_not_called()
    alert_dispatcher._send_org_webhook.assert_not_called()
    assert name not in caplog.text


def test_bambu_handover_checks_incoming_filename_too(notif_env, tmp_path, monkeypatch):
    from tests.test_contracts.test_dispatch_real_monitor_correlation import configure_dispatch
    from modules.printers.monitors import mqtt_printer
    configure_dispatch(notif_env, tmp_path, monkeypatch, protocol='bambu')
    _set_prefs(notif_env, 1, KIND)
    first, witness = [mqtt_printer.PrinterMonitor(59, 'Synthetic', '127.0.0.1', 'SYNTHETICPRINTER', 'synthetic')
                      for _ in range(2)]
    first._camera_discovered = witness._camera_discovered = True
    packet(witness, gcode_state='IDLE')
    packet(first, gcode_state='RUNNING', subtask_name='gear.gcode')
    packet(witness, gcode_state='RUNNING', subtask_name='gear.gcode', gcode_file='odin-' + 'a' * 32 + '.gcode')
    assert witness._current_job_id == first._current_job_id is not None
    assert not starts(notif_env)


@pytest.mark.parametrize('idle', [True, False])
def test_shared_start_publishers(generic, notif_env, idle):
    _set_prefs(notif_env, 1, KIND)
    monitor = generic.monitor()
    if idle:
        monitor._process_status(generic.status('IDLE'))
    monitor._process_status(generic.status('PRINTING'))
    assert [event.data['witnessed'] for event in generic.seen.started] == [idle]
    assert len(starts(notif_env)) == int(idle)


@pytest.mark.parametrize('reconnect', [True, False])
def test_bambu_needs_idle_on_this_connection(manual_bambu, reconnect):
    monitor = manual_bambu.monitor()
    with manual_bambu.engine.begin() as conn:
        conn.execute(text("UPDATE print_jobs SET status='completed',ended_at=CURRENT_TIMESTAMP WHERE id=:id"),
                     {'id': manual_bambu.identifier})
    seen = []
    event_bus.get_event_bus().subscribe(events.JOB_STARTED, lambda event: seen.append(event.data))
    packet(monitor, gcode_state='IDLE')
    if reconnect:
        monitor._reset_live_connection(monitor._connection_generation)
    packet(monitor, gcode_state='RUNNING', subtask_name='new.gcode', gcode_file='new.gcode')
    assert [event['witnessed'] for event in seen] == [not reconnect]


@pytest.fixture
def publish(notif_env):
    bus = event_bus.InMemoryEventBus()
    register_start_alert(bus)
    register_start_alert(bus)
    def fire(identifier, *, job=None):
        notif_env.execute(text(
            "INSERT INTO print_jobs(id,printer_id,filename,job_name,status,started_at,scheduled_job_id) "
            "VALUES(:id,9,'gear.gcode','gear.gcode','running',CURRENT_TIMESTAMP,:job) ON CONFLICT(id) DO NOTHING"
        ), {'id': identifier, 'job': job})
        notif_env.commit()
        bus.publish(Event(event_type=events.JOB_STARTED, source_module='printers', data={
            'printer_id': 9, 'print_job_id': identifier, 'job_name': 'gear.gcode', 'witnessed': True,
        }))
    return fire


def test_duplicate_event_checks_metadata_without_collapsing_two_prints(notif_env, publish):
    _set_prefs(notif_env, 1, KIND)
    publish(70)
    notif_env.execute(text("DELETE FROM system_config WHERE key='printer.print_started_fired.9'"))
    publish(70)
    publish(71)
    assert [json.loads(row.metadata_json)['print_job_id'] for row in starts(notif_env)] == [70, 71]


def test_education_owned_row_is_silent(notif_env, publish):
    _set_prefs(notif_env, 1, KIND)
    publish(70, job=13)
    assert not starts(notif_env)


def test_opt_in_only_even_for_webhooks_and_replay(notif_env, publish, monkeypatch):
    default = next(row for row in alert_dispatcher.DEFAULT_PREFERENCES if row['alert_type'] == KIND)
    assert not any(default[channel] for channel in ('in_app', 'browser_push', 'email'))
    notif_env.execute(text("DELETE FROM education_cost_center_printers WHERE printer_id=9"))
    notif_env.execute(text("UPDATE printers SET org_id=NULL WHERE id=9"))
    for selection in ('all', KIND):
        notif_env.execute(text("INSERT INTO webhooks(name,url,webhook_type,is_enabled,alert_types) "
                               "VALUES('Hook',:url,'generic',TRUE,:selection)"),
                          {'url': f'https://{selection}.example.test', 'selection': json.dumps([selection])})
    monkeypatch.setattr(channels, 'get_db', lambda: closing(notif_env.get_bind().raw_connection()))
    workers = _queue_workers(monkeypatch)
    post = Mock(return_value=Mock(status_code=204))
    monkeypatch.setattr(channels, 'safe_post', post)
    monkeypatch.setattr(alert_dispatcher, 'safe_post', post)
    publish(70)
    publish(70)
    while workers:
        workers.pop()()
    assert not starts(notif_env)
    assert [call.args[0] for call in post.call_args_list] == ['https://print_started.example.test']
    send = Mock()
    monkeypatch.setattr(mqtt_republish, 'republish_alert', send)
    monkeypatch.setattr(mqtt_republish, '_get_config', lambda: {'enabled': True})
    mqtt_republish._on_alert_dispatched(Mock(data={'alert_type': KIND}))
    send.assert_not_called()


def test_quiet_hours_defer_external_only_delivery_once(notif_env, publish, monkeypatch):
    _set_prefs(notif_env, 1, KIND, in_app=False, email=True)
    monkeypatch.setattr(quiet_hours, 'should_suppress_notification', lambda **kwargs: True)
    monkeypatch.setattr(quiet_hours, 'governing_scope', lambda *args: 'system')
    email = Mock()
    monkeypatch.setattr(channels, 'send_email', email)
    publish(70)
    publish(70)
    email.assert_not_called()
    assert not starts(notif_env)
    assert notif_env.execute(text("SELECT user_id, channel FROM quiet_hours_deferred_deliveries "
                                  "WHERE alert_type='print_started'")).all() == [(1, 'email')]


@pytest.mark.parametrize('protocol', ['octoprint', 'ultimaker', 'raise3d'])
@pytest.mark.parametrize('gap', [False, True])
def test_polling_monitor_needs_uninterrupted_idle(protocol, gap, monkeypatch):
    import time
    from core import job_timeline
    from modules.notifications import event_dispatcher
    from modules.printers.adapters.octoprint import OctoPrintState, OctoPrintStatus
    from modules.printers.adapters.ultimaker import UltimakerState, UltimakerStatus
    from modules.printers.monitors.octoprint_monitor import OctoPrintMonitorThread
    from modules.printers.monitors.ultimaker_monitor import UltimakerMonitorThread
    from modules.printers.monitors import live_state
    from modules.printers.adapters.raise3d import Raise3DState, Raise3DStatus
    from modules.printers.monitors.raise3d_monitor import Raise3DMonitorThread
    make, status, state = {
        'octoprint': (OctoPrintMonitorThread, OctoPrintStatus, OctoPrintState),
        'ultimaker': (UltimakerMonitorThread, UltimakerStatus, UltimakerState),
        'raise3d': (Raise3DMonitorThread, Raise3DStatus, Raise3DState),
    }[protocol]
    monitor = make(59, 'Synthetic', '127.0.0.1')
    monitor._last_heartbeat = time.time()
    start = Mock()
    monkeypatch.setattr(event_dispatcher, 'on_print_start', start)
    monkeypatch.setattr(event_dispatcher, 'reconcile_unconfirmed_end', Mock(return_value=True))
    monkeypatch.setattr(job_timeline, 'close_pause_episode', Mock())
    monkeypatch.setattr(live_state, 'observe_status', Mock())
    monkeypatch.setattr(monitor, '_persist_state', Mock(return_value=False))
    monitor._process_status(status(state=state.IDLE, internal_state='IDLE'))
    if gap:
        monitor._process_status(status(state=state.UNKNOWN, internal_state='UNKNOWN'))
    monitor._process_status(status(state=state.PRINTING, internal_state='PRINTING', filename='gear.gcode', **({} if protocol == 'raise3d' else {'job_read': True})))
    assert start.call_args.kwargs['witnessed'] is not gap


@pytest.mark.parametrize('reconnected', [False, True])
def test_cc2_only_counts_idle_in_this_session(monkeypatch, reconnected):
    from core import job_timeline
    from modules.notifications import event_dispatcher
    from modules.printers.monitors.elegoo_cc2_monitor import Monitor
    monitor = Monitor(59, '127.0.0.1', '')
    monitor.session = Mock(client_id='first')
    start = Mock()
    monkeypatch.setattr(event_dispatcher, 'on_print_start', start)
    monkeypatch.setattr(event_dispatcher, 'reconcile_unconfirmed_end', Mock(return_value=False))
    monkeypatch.setattr(job_timeline, 'close_pause_episode', Mock())
    monitor.lifecycle('IDLE', {}, {}, [])
    if reconnected:
        monitor.session = Mock(client_id='second')
    monitor.lifecycle('PRINTING', {'filename': 'gear.gcode'}, {'total_layers': 5, 'elapsed_seconds': 1}, [])
    assert start.call_args.kwargs['witnessed'] is not reconnected


def test_automation_sample_and_photo_policy():
    from modules.notifications import alert_photos, automation_hooks
    sample = automation_hooks.sample(KIND)
    assert sample['title'] == 'Print started'
    assert sample['job']['status'] == 'printing'
    assert KIND not in alert_photos.EVENTS


def test_bambu_dispatched_start_reports_original_file(notif_env, tmp_path, monkeypatch):
    from tests.test_contracts.test_dispatch_real_monitor_correlation import configure_dispatch
    from modules.printers import dispatch
    from modules.printers.monitors import mqtt_printer
    configure_dispatch(notif_env, tmp_path, monkeypatch, protocol='bambu')
    _set_prefs(notif_env, 1, KIND)
    names = []
    def accept(job_id, path, name, creds, **options):
        names.append(name)
        return True, 'Accepted'
    monkeypatch.setattr(dispatch, '_dispatch_bambu', accept)
    monitor = mqtt_printer.PrinterMonitor(59, 'Synthetic', '127.0.0.1', 'SYNTHETICPRINTER', 'synthetic')
    monitor._camera_discovered = True
    packet(monitor, gcode_state='IDLE')
    assert dispatch.dispatch_job(59, 53)[0]
    packet(monitor, gcode_state='RUNNING', subtask_name=names[0], gcode_file='Metadata/plate_1.gcode')
    alert, = starts(notif_env)
    assert (alert.title, alert.job_id) == ('Print started: synthetic.3mf', 53)
