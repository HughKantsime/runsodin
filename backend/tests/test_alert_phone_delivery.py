"""Phone delivery contracts using disposable databases and mocked transports."""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401


@pytest.fixture
def alert_db(review_db, monkeypatch):
    from core.economic_source_creation import _create_spool
    from modules.notifications import alert_dispatch, alert_dispatcher, channels, quiet_hours
    from modules.push import fanout
    db = review_db
    db.execute(text("INSERT INTO filament_library(id,brand,name,material) VALUES(32,'Test','PLA','PLA')"))
    spool = _create_spool(db, {'filament_id': 32, 'org_id': 1, 'remaining_weight_g': 60, 'low_stock_threshold_g': 100},
                          owner_org_id=1)
    db.info['alert_spool_id'] = spool.id
    db.execute(text("UPDATE filament_slots SET assigned_spool_id=:spool WHERE printer_id=9"),
               {'spool': spool.id})
    for kind in ('spool_low', 'printer_error', 'print_complete'):
        db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email,threshold_value) "
                        "VALUES(3,:kind,1,1,1,100)"), {'kind': kind})
    db.commit()
    monkeypatch.setattr(alert_dispatch, 'engine', db.get_bind())
    monkeypatch.setattr(quiet_hours, 'should_suppress_notification', lambda **_: False)
    monkeypatch.setattr(alert_dispatcher, 'should_suppress_notification', lambda **_: False)
    for module, names in ((channels, ('send_webhook', 'send_email', 'send_push_notification')),
                          (alert_dispatcher, ('_deliver_email', '_deliver_browser_push', '_send_org_webhook'))):
        for name in names:
            monkeypatch.setattr(module, name, Mock())
    monkeypatch.setattr(fanout, 'get_provider', Mock(return_value=Mock()))
    return db


def check_crossing(db):
    from modules.notifications.alert_dispatch import check_low_spool
    check_low_spool(db.info['alert_spool_id'], 500, 60)


def test_unread_spool_dedupes_beyond_five_minute_window(alert_db):
    """MQTT used a separate five-minute title check, bypassing unread-spool dedupe."""
    check_crossing(alert_db)
    assert alert_db.execute(text('SELECT count(*) FROM alerts')).scalar_one() == 4
    alert_db.execute(text('UPDATE alerts SET created_at=:old'),
                     {'old': datetime.now(timezone.utc) - timedelta(minutes=6)})
    alert_db.commit()
    check_crossing(alert_db)
    assert alert_db.execute(text('SELECT count(*) FROM alerts')).scalar_one() == 4


def send(db, path, kind='printer_error', message='[bambu_hms:123] original', **kwargs):
    from core.base import AlertType, AlertSeverity
    from modules.notifications import alert_dispatch, alert_dispatcher
    args = dict(alert_type=AlertType(kind), severity=AlertSeverity.WARNING,
                title='Error on Test printer', message=message, printer_id=9, **kwargs)
    if path == 'orm':
        return alert_dispatcher.dispatch_alert(db, **args)
    return alert_dispatch.dispatch_alert(**args)


@pytest.mark.parametrize('path', ['orm', 'daemon'])
@pytest.mark.parametrize('case,expected', [
    ('same', 1), ('different', 2), ('read', 2), ('dismissed', 2), ('expired', 2),
    ('legacy', 1), ('full_message_same', 1), ('full_message_different', 2),
])
def test_error_repeat_policy(alert_db, path, case, expected):
    first = 'plain error' if case.startswith('full_message') else '[bambu_hms:123] original'
    send(alert_db, path, message=first)
    if case in {'read', 'dismissed'}:
        column = 'is_read' if case == 'read' else 'is_dismissed'
        alert_db.execute(text(f'UPDATE alerts SET {column}=TRUE'))
    elif case == 'expired':
        alert_db.execute(text('UPDATE alerts SET created_at=:old'),
                         {'old': datetime.now(timezone.utc) - timedelta(hours=6, seconds=1)})
    elif case == 'legacy':
        alert_db.execute(text("UPDATE alerts SET alert_type='PRINTER_ERROR',severity='WARNING'"))
    alert_db.commit()
    second = ('plain error' if case == 'full_message_same' else 'another plain error'
              if case == 'full_message_different' else '[bambu_hms:456] new'
              if case == 'different' else '[bambu_hms:123] changed description')
    send(alert_db, path, message=second)
    counts = alert_db.execute(text('SELECT user_id,count(*) FROM alerts GROUP BY user_id')).all()
    assert dict(counts) == {uid: expected for uid in (1, 2, 3, 4)}


@pytest.mark.parametrize('path', ['orm', 'daemon', 'mqtt'])
def test_legacy_spool_and_duplicate_preferences(alert_db, monkeypatch, path):
    alert_db.execute(text("UPDATE alert_preferences SET alert_type='SPOOL_LOW' WHERE alert_type='spool_low'"))
    alert_db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email) "
                          "VALUES(3,'spool_low',1,1,1)"))
    alert_db.commit()
    def dispatch():
        if path == 'mqtt':
            check_crossing(alert_db)
        else:
            send(alert_db, path, 'spool_low', spool_id=alert_db.info['alert_spool_id'])
    dispatch()
    assert alert_db.execute(text('SELECT count(*) FROM alerts')).scalar_one() == (4 if path == 'mqtt' else 1)
    alert_db.execute(text("UPDATE alerts SET alert_type='SPOOL_LOW',severity='WARNING',created_at='2020-01-01'"))
    alert_db.commit()
    dispatch()
    assert alert_db.execute(text('SELECT count(*) FROM alerts')).scalar_one() == (4 if path == 'mqtt' else 1)


@pytest.fixture
def devices(alert_db, monkeypatch):
    from modules.push import fanout
    from modules.push.models import PushDevice
    for uid in (3, 5):
        alert_db.add(PushDevice(user_id=uid, device_id=f'device-{uid}',
                               platform='apns', token=f'synthetic-device-token-{uid}'))
    alert_db.commit()
    provider = Mock()
    monkeypatch.setattr(fanout, 'get_provider', Mock(return_value=provider))
    return provider


def test_spool_low_name_matches_settings_and_delivery(alert_db, devices):
    from modules.notifications import automation_hooks

    admin = Path(__file__).resolve().parents[2] / 'frontend/src/components/admin'
    notifications = (admin / 'NotificationsTab.tsx').read_text()
    webhooks = (admin / 'WebhookSettings.tsx').read_text()
    check_crossing(alert_db)
    title = devices.send_push_result.call_args.kwargs['title']
    name, _, details = title.partition(': ')
    assert details.startswith('Test PLA (')
    assert name == 'Spool Low'
    english = json.loads((admin.parents[1] / 'i18n/en.json').read_text())
    labels = re.findall(r"'spool_low':\s*\{\s*label:\s*t\('([^']+)'\)", notifications)
    hooks = re.findall(r"case 'spool_low': return t\('([^']+)'\)", webhooks)
    assert [english[key] for key in labels] == [name]
    assert [english[key] for key in hooks] == [name]
    assert automation_hooks.sample('spool_low')['title'] == name
    assert automation_hooks.occurrence('spool_low', 1, 'warning')['title'] == name


@pytest.mark.parametrize('path', ['orm', 'daemon', 'mqtt'])
@pytest.mark.parametrize('kind,category', [('printer_error', 'HMS_ERROR'), ('spool_low', 'SPOOL_LOW')])
def test_operational_push_and_fully_deduped_external_silence(alert_db, monkeypatch, devices, path, kind, category):
    from modules.notifications import alert_dispatcher, channels
    if path == 'mqtt' and kind == 'printer_error':
        # Exercise the MQTT forwarding method for HMS as well as the spool checker.
        from modules.printers.monitors.mqtt_printer import PrinterMonitor
        from core.base import AlertType, AlertSeverity
        monitor = object.__new__(PrinterMonitor)
        monitor.printer_id = 9
        dispatch = lambda: monitor._dispatch_alert(AlertType.PRINTER_ERROR, AlertSeverity.WARNING,
                                                   'Error on Test printer', '[hms:123] detail')
    elif path == 'mqtt':
        dispatch = lambda: check_crossing(alert_db)
    else:
        dispatch = lambda: send(alert_db, path, kind,
                                spool_id=alert_db.info['alert_spool_id'] if kind == 'spool_low' else None)
    dispatch()
    assert devices.send_push_result.call_count == 1
    assert devices.send_push_result.call_args.kwargs['category'] == category
    assert devices.send_push_result.call_args.kwargs['device_token'] == 'synthetic-device-token-3'
    sinks = [getattr(module, name) for module, names in (
        (alert_dispatcher, ('_deliver_email', '_deliver_browser_push', '_send_org_webhook')),
        (channels, ('send_webhook', 'send_email', 'send_push_notification')))
        for name in names]
    for sink in sinks:
        sink.reset_mock()
    dispatch()
    assert devices.send_push_result.call_count == 1
    for sink in sinks:
        sink.assert_not_called()


def test_push_copy_truncation_and_allowlisted_payload(alert_db, devices):
    message = 'detail ' * 50
    send(alert_db, 'orm', message=message)
    payload = devices.send_push_result.call_args.kwargs
    assert payload['title'].endswith(' needs attention')
    assert 'print' not in payload['title'].lower()
    assert payload['body'] == message[:180]
    assert set(payload['data']) == {'odin_event', 'alert_type', 'severity', 'printer_id'}


@pytest.mark.parametrize('prefs', [
    {'categories': {'HMS_ERROR': False}},
    {'quiet_hours_enabled': True, 'quiet_hours_start': '00:00', 'quiet_hours_end': '23:59'},
])
def test_device_preferences(alert_db, devices, prefs):
    import json
    alert_db.execute(text('UPDATE push_devices SET preferences_json=:prefs'), {'prefs': json.dumps(prefs)})
    alert_db.commit()
    send(alert_db, 'orm')
    devices.send_push_result.assert_not_called()


def test_canonical_preference_opt_out_wins_over_legacy(alert_db, devices):
    alert_db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app) VALUES(3,'PRINTER_ERROR',1)"))
    alert_db.execute(text("UPDATE alert_preferences SET in_app=FALSE WHERE alert_type='printer_error'"))
    alert_db.commit()
    send(alert_db, 'orm')
    devices.send_push_result.assert_not_called()


@pytest.mark.parametrize('path', ['orm', 'daemon'])
def test_education_suppressed(alert_db, devices, path):
    send(alert_db, path, job_id=13)
    devices.send_push_result.assert_not_called()


def test_education_mode_suppresses_resource_only_alert(alert_db, devices):
    alert_db.execute(text("INSERT INTO system_config(key,value) VALUES('education_mode','true')"))
    alert_db.commit()
    send(alert_db, 'orm')
    devices.send_push_result.assert_not_called()


def test_no_push_before_commit_or_after_rollback(alert_db, devices):
    from core.base import AlertType, AlertSeverity
    from modules.notifications.alert_dispatcher import stage_alert
    stage_alert(alert_db, AlertType.PRINTER_ERROR, AlertSeverity.WARNING, 'Staged', printer_id=9)
    devices.send_push_result.assert_not_called()
    alert_db.rollback()
    assert alert_db.execute(text('SELECT count(*) FROM alerts')).scalar_one() == 0


def test_terminal_outbox_delivers_once(alert_db, devices, monkeypatch):
    from modules.notifications import alert_outbox, alert_dispatcher
    from core.base import AlertType, AlertSeverity
    # Use the real outbox claim/commit/delivery/replay; terminal payload construction
    # is already covered by the foundation contracts.
    alert_db.execute(text("INSERT INTO jobs(id,item_name,status,submitted_by,charged_to_org_id) "
                          "VALUES(99,'Synthetic print','completed',3,1)"))
    identifier = alert_outbox.enqueue(alert_db, 99, 'queue_added', 3)
    alert_db.execute(text("UPDATE alert_outbox SET alert_kind='terminal:99' WHERE id=:id"), {'id': identifier})
    alert_db.commit()
    monkeypatch.setattr(alert_outbox, '_stage_terminal', lambda db, *a, **k:
        alert_dispatcher.stage_alert(db, AlertType.PRINT_COMPLETE, AlertSeverity.INFO,
                                     'Print Complete', 'Finished', printer_id=9, job_id=99))
    assert alert_outbox.dispatch(alert_db.get_bind(), identifier)
    assert devices.send_push_result.call_count == 1
    assert not alert_outbox.dispatch(alert_db.get_bind(), identifier)
    assert devices.send_push_result.call_count == 1


def test_pending_spool_alert_dedupes_without_autoflush(alert_db):
    from core.base import AlertType, AlertSeverity
    from modules.notifications.alert_dispatcher import stage_alert
    alert_db.autoflush = False
    first = stage_alert(alert_db, AlertType.SPOOL_LOW, AlertSeverity.WARNING, 'Low',
                        spool_id=alert_db.info['alert_spool_id'])
    second = stage_alert(alert_db, AlertType.SPOOL_LOW, AlertSeverity.WARNING, 'Low again',
                         spool_id=alert_db.info['alert_spool_id'])
    assert first.alerts_created == 1
    assert second.alerts_created == 0 and second.suppress_external


def test_unknown_category_allowed_by_default(alert_db, devices):
    alert_db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app) VALUES(3,'bed_cooled',1)"))
    alert_db.commit()
    send(alert_db, 'orm', kind='bed_cooled')
    assert devices.send_push_result.call_count == 1
    assert devices.send_push_result.call_args.kwargs['category'] == ''


@pytest.mark.parametrize('path', ['orm', 'daemon'])
def test_uppercase_only_preference_delivers(alert_db, devices, path):
    alert_db.execute(text("UPDATE alert_preferences SET alert_type='PRINTER_ERROR' WHERE alert_type='printer_error'"))
    alert_db.commit()
    send(alert_db, path)
    assert devices.send_push_result.call_count == 1
    assert devices.send_push_result.call_args.kwargs['category'] == 'HMS_ERROR'


@pytest.mark.parametrize('path', ['orm', 'daemon'])
def test_dedupe_is_per_user_and_printer(alert_db, devices, path):
    alert_db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email) "
                          "VALUES(1,'printer_error',FALSE,FALSE,FALSE)"))
    alert_db.commit()
    send(alert_db, path)
    assert sorted(alert_db.execute(text('SELECT user_id FROM alerts')).scalars()) == [2, 3, 4]
    alert_db.execute(text("UPDATE alert_preferences SET in_app=TRUE WHERE user_id=1 AND alert_type='printer_error'"))
    alert_db.commit()
    send(alert_db, path)
    assert sorted(alert_db.execute(text('SELECT user_id FROM alerts')).scalars()) == [1, 2, 3, 4]
    assert devices.send_push_result.call_count == 1  # user 3 was deduped; user 1 has no device
    from modules.notifications.alert_policy import active_resource_duplicate
    assert not active_resource_duplicate(alert_db, 3, 'printer_error', 10, None, '[bambu_hms:123] original')


@pytest.mark.parametrize('change', ['inactive', 'org', 'preference'])
def test_push_rechecks_eligibility_after_commit(alert_db, devices, change):
    from core.base import AlertType, AlertSeverity
    from modules.notifications.alert_dispatcher import stage_alert, deliver_staged_alert
    plan = stage_alert(alert_db, AlertType.PRINTER_ERROR, AlertSeverity.WARNING, 'Error', printer_id=9)
    alert_db.commit()
    if change == 'inactive':
        alert_db.execute(text('UPDATE users SET is_active=FALSE WHERE id=3'))
    elif change == 'org':
        alert_db.execute(text('DELETE FROM education_cost_center_printers WHERE printer_id=9'))
        alert_db.execute(text('UPDATE printers SET org_id=2 WHERE id=9'))
    else:
        alert_db.execute(text("UPDATE alert_preferences SET in_app=FALSE WHERE alert_type='printer_error'"))
    alert_db.commit()
    deliver_staged_alert(alert_db, plan)
    devices.send_push_result.assert_not_called()


def test_loaded_spool_crossings_use_scoped_personal_thresholds(alert_db, monkeypatch):
    from modules.notifications import alert_dispatch, alert_dispatcher
    from modules.organizations.services import OrgSettingsService
    from core.registry import registry
    from core.filament_ledger import record_balance_edit
    from core.print_attempts import sqlalchemy_runner
    from core.spool_weight_changes import notify_after_spool_commit
    db = alert_db
    sid = db.info['alert_spool_id']
    record_balance_edit(sqlalchemy_runner(db), sid, 500)
    db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email) "
                    "SELECT id,'spool_low',1,0,0 FROM users WHERE id<>3"))
    db.execute(text("UPDATE groups SET settings_json=:s WHERE id=1"), {"s": '{"webhook_url":"https://example.invalid"}'})
    db.execute(text("UPDATE alert_preferences SET in_app=1,threshold_value=CASE user_id "
                    "WHEN 1 THEN 250 WHEN 2 THEN 50 WHEN 5 THEN 1 END WHERE alert_type='spool_low'"))
    # User 4 has no preference row at all. User 3's threshold is NULL.
    db.execute(text("DELETE FROM alert_preferences WHERE user_id=4 AND alert_type='spool_low'"))
    db.commit()
    monkeypatch.setitem(registry._providers, 'OrgSettingsProvider', OrgSettingsService())
    def weigh(value):
        with notify_after_spool_commit():
            record_balance_edit(sqlalchemy_runner(db), sid, value)
            db.commit()
        return dict(db.execute(text('SELECT user_id,message FROM alerts ORDER BY user_id')).all())
    assert weigh(200) == {1: '200 g remaining (threshold: 250 g)'}
    alert_dispatcher._send_org_webhook.assert_not_called()
    assert weigh(99) == {1: '200 g remaining (threshold: 250 g)', 3: '99 g remaining (threshold: 100 g)',
                          4: '99 g remaining (threshold: 100 g)'}
    alert_dispatcher._send_org_webhook.assert_called_once()
    assert weigh(40)[2] == '40 g remaining (threshold: 50 g)'
    weigh(30)
    assert db.execute(text('SELECT count(*) FROM alerts')).scalar_one() == 4
    alert_dispatcher._send_org_webhook.assert_called_once()
    db.execute(text('UPDATE filament_slots SET assigned_spool_id=NULL WHERE assigned_spool_id=:id'), {'id': sid})
    db.execute(text('DELETE FROM alerts'))
    db.commit()
    weigh(500)
    assert set(weigh(40)) == {1, 2, 3, 4}
    db.execute(text('DELETE FROM alerts'))
    # A printer without a feeder can have a directly loaded spool and no assigned slot.
    db.execute(text('UPDATE spools SET location_printer_id=9 WHERE id=:id'), {'id': sid})
    db.commit()
    weigh(500)
    assert weigh(200) == {1: '200 g remaining (threshold: 250 g)'}


def test_rolled_back_measurement_never_dispatches(alert_db, monkeypatch):
    from core.spool_weight_changes import notify_after_spool_commit
    from core.filament_ledger import record_ams_measurement
    from core.print_attempts import sqlalchemy_runner
    from modules.notifications import services
    delivery = Mock()
    monkeypatch.setattr(services, 'check_low_spool', delivery)
    with pytest.raises(ValueError), notify_after_spool_commit(), alert_db.begin():
        record_ams_measurement(sqlalchemy_runner(alert_db), alert_db.info['alert_spool_id'], 10, 9)
        raise ValueError('rollback')
    delivery.assert_not_called()


def test_external_only_spool_recipient_gets_just_their_crossing(alert_db):
    from modules.notifications import alert_dispatch, channels
    db = alert_db
    db.execute(text("UPDATE alert_preferences SET threshold_value=250,in_app=0 WHERE user_id=3 AND alert_type='spool_low'"))
    db.commit()
    for before, after in [(500, 200), (200, 50), (50, 40)]:
        alert_dispatch.check_low_spool(db.info['alert_spool_id'], before, after)
    for deliver in (channels.send_push_notification, channels.send_email):
        deliver.assert_called_once()
        assert deliver.call_args.args[0] == 3
        assert 'threshold: 250 g' in deliver.call_args.args[3]
    assert db.execute(text('SELECT count(*) FROM alerts WHERE user_id=3')).scalar_one() == 0


@pytest.mark.parametrize('finish', ['rollback', 'teardown'])
def test_weigh_route_dispatch_follows_session_commit(alert_db, monkeypatch, finish):
    from modules.inventory.routes.spools import weigh_spool, SpoolWeighRequest
    from modules.notifications import services
    db = alert_db
    sid = db.info['alert_spool_id']
    db.execute(text("UPDATE spools SET spool_weight_g=100 WHERE id=:sid"), {"sid": sid})
    db.commit()
    commit = db.commit
    monkeypatch.setattr(db, 'commit', db.rollback if finish == 'rollback' else lambda: None)
    observed = []
    def deliver(spool_id, before, after):
        with db.get_bind().connect() as reader:
            observed.append(reader.execute(text("SELECT remaining_weight_g FROM spools WHERE id=:id"), {"id": spool_id}).scalar_one())
    monkeypatch.setattr(services, 'check_low_spool', deliver)
    weigh_spool(sid, SpoolWeighRequest(gross_weight_g=140), {'id': 3, 'role': 'admin', 'group_id': 1}, db)
    assert observed == []
    commit()
    commit()
    assert observed == ([40] if finish == 'teardown' else [])


def test_shared_spool_crossing_independent_of_personal_rows(alert_db, monkeypatch):
    from modules.notifications import alert_dispatch, alert_dispatcher, mqtt_republish
    from modules.organizations.services import OrgSettingsService
    from core.registry import registry
    db = alert_db
    sid = db.info['alert_spool_id']
    db.execute(text("UPDATE spools SET low_stock_threshold_g=50 WHERE id=:id"), {"id": sid})
    db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,threshold_value,in_app) "
                    "VALUES(1,'spool_low',250,TRUE)"))
    db.execute(text("UPDATE alert_preferences SET threshold_value=50 WHERE user_id=3 AND alert_type='spool_low'"))
    db.execute(text("""UPDATE groups SET settings_json='{"webhook_url":"https://example.invalid"}' WHERE id=1"""))
    db.commit()
    monkeypatch.setitem(registry._providers, 'OrgSettingsProvider', OrgSettingsService())
    monkeypatch.setattr(alert_dispatch, 'get_event_bus', lambda: SimpleNamespace(publish=mqtt_republish._on_alert_dispatched))
    monkeypatch.setattr(mqtt_republish, 'engine', db.get_bind())
    monkeypatch.setattr(mqtt_republish, '_get_config', lambda: {})
    mqtt = Mock()
    monkeypatch.setattr(mqtt_republish, 'republish_alert', mqtt)
    alert_dispatch.check_low_spool(sid, 300, 40)
    assert mqtt.call_count == alert_dispatcher._send_org_webhook.call_count == 1
    assert '50 g' in mqtt.call_args.kwargs['message']
    alert_dispatch.check_low_spool(sid, 40, 60)
    alert_dispatch.check_low_spool(sid, 60, 35)
    assert mqtt.call_count == alert_dispatcher._send_org_webhook.call_count == 2
    assert db.execute(text('SELECT count(*) FROM alerts WHERE user_id=3')).scalar_one() == 2
    db.execute(text("UPDATE alert_preferences SET threshold_value=25 WHERE user_id=3 AND alert_type='spool_low'"))
    db.commit()
    alert_dispatch.check_low_spool(sid, 35, 20)
    assert mqtt.call_count == alert_dispatcher._send_org_webhook.call_count == 2
    assert '50 g' in mqtt.call_args.kwargs['message']
    assert db.execute(text('SELECT count(*) FROM alerts WHERE user_id=3')).scalar_one() == 3
    assert '25 g' in db.scalar(text('SELECT message FROM alerts WHERE user_id=3 ORDER BY id DESC LIMIT 1'))


def test_spool_rearms_at_threshold_for_external_only(alert_db):
    from modules.notifications import alert_dispatch, channels
    db = alert_db
    db.execute(text("UPDATE alert_preferences SET in_app=FALSE WHERE user_id=3 AND alert_type='spool_low'"))
    db.commit()
    sid = db.info['alert_spool_id']
    for before, after in [(101, 99), (99, 100), (100, 99)]:
        alert_dispatch.check_low_spool(sid, before, after)
    for sink in (channels.send_email, channels.send_push_notification):
        assert sink.call_count == 2
    alert_dispatch.check_low_spool(sid, 99, 105)
    alert_dispatch.check_low_spool(sid, 105, 0)
    for sink in (channels.send_email, channels.send_push_notification):
        assert sink.call_count == 3
        assert sink.call_args.args[3].startswith('0 g remaining')


@pytest.mark.parametrize(("remaining", "display"), [(95.6321, 95), (99.6, 99)])
def test_spool_exact_threshold_and_fractional_reading(alert_db, remaining, display):
    from modules.notifications import alert_dispatch
    db = alert_db
    sid = db.info['alert_spool_id']
    alert_dispatch.check_low_spool(sid, 120, 100)
    assert db.execute(text('SELECT count(*) FROM alerts')).scalar_one() == 0
    alert_dispatch.check_low_spool(sid, 100, remaining)
    assert set(db.execute(text('SELECT message FROM alerts')).scalars()) == {f'{display} g remaining (threshold: 100 g)'}


def test_fractional_threshold_stays_distinct_from_displayed_balance(alert_db):
    from modules.notifications import alert_dispatch
    db = alert_db
    db.execute(text("UPDATE alert_preferences SET threshold_value=100.0001 WHERE user_id=3 AND alert_type='spool_low'"))
    db.commit()
    alert_dispatch.check_low_spool(db.info["alert_spool_id"], 110, 100)
    assert db.execute(text("SELECT message FROM alerts WHERE user_id=3")).scalar_one() == (
        "100 g remaining (threshold: 100.0001 g)")


def test_personal_latch_does_not_claim_future_shared_threshold(alert_db, monkeypatch):
    from modules.notifications import alert_dispatch, alert_dispatcher, channels
    from modules.organizations.services import OrgSettingsService
    from core.registry import registry
    db = alert_db
    sid = db.info["alert_spool_id"]
    db.execute(text("UPDATE alert_preferences SET threshold_value=250 WHERE user_id=3 AND alert_type='spool_low'"))
    db.execute(text("""UPDATE groups SET settings_json='{"webhook_url":"https://example.invalid"}' WHERE id=1"""))
    db.commit()
    monkeypatch.setitem(registry._providers, 'OrgSettingsProvider', OrgSettingsService())
    events = Mock()
    monkeypatch.setattr(alert_dispatch, "get_event_bus", lambda: events)
    alert_dispatch.check_low_spool(sid, 260, 249)
    assert events.publish.call_args.args[0].data["_skip_mqtt"]
    alert_dispatcher._send_org_webhook.assert_not_called()
    db.execute(text("UPDATE spools SET low_stock_threshold_g=250 WHERE id=:id"), {"id": sid})
    db.commit()
    # Replay after a threshold edit. Only the shared destination is new.
    for _ in range(2):
        alert_dispatch.check_low_spool(sid, 260, 249)
    alert_dispatcher._send_org_webhook.assert_called_once()
    assert sum(not c.args[0].data.get("_skip_mqtt") for c in events.publish.call_args_list) == 1
    channels.send_email.assert_called_once()


@pytest.mark.parametrize("previous", [None, 300])
def test_recovered_balance_rearms_even_without_observed_rise(alert_db, previous):
    from modules.notifications import alert_dispatch, channels
    db = alert_db
    sid = db.info["alert_spool_id"]
    db.execute(text("UPDATE alert_preferences SET in_app=FALSE WHERE user_id=3 AND alert_type='spool_low'"))
    db.commit()
    alert_dispatch.check_low_spool(sid, 110, 90)
    alert_dispatch.check_low_spool(sid, previous, 200)
    alert_dispatch.check_low_spool(sid, 200, 90)
    assert channels.send_email.call_count == 2


def test_restored_rfid_spool_rearms_before_its_next_slot_crossing(alert_db):
    from core.filament_ledger import record_balance_edit, restore_sealed_rfid_balance
    from core.print_attempts import sqlalchemy_runner
    from core.spool_weight_changes import notify_after_spool_commit
    from modules.notifications import alert_dispatch, channels

    db = alert_db
    sid = db.info["alert_spool_id"]
    db.execute(text("UPDATE alert_preferences SET in_app=FALSE WHERE user_id=3 AND alert_type='spool_low'"))
    db.execute(text("UPDATE spools SET initial_weight_g=500 WHERE id=:id"), {"id": sid})
    db.commit()
    alert_dispatch.check_low_spool(sid, 110, 60)
    with notify_after_spool_commit(), db.get_bind().begin() as conn:
        conn.execute(text("UPDATE filament_slots SET assigned_spool_id=NULL WHERE assigned_spool_id=:id"), {"id": sid})
        restore_sealed_rfid_balance(sqlalchemy_runner(conn), sid, dict(measured_at=None, measured_g=None, measured_printer_id=None))
    channels.send_email.assert_called_once()
    with notify_after_spool_commit(), db.get_bind().begin() as conn:
        conn.execute(text("UPDATE filament_slots SET assigned_spool_id=:id WHERE printer_id=9"), {"id": sid})
        record_balance_edit(sqlalchemy_runner(conn), sid, 80)
    assert channels.send_email.call_count == 2


@pytest.mark.parametrize("action", ["archive", "update", "bulk_archive", "bulk_delete"])
def test_retiring_spool_clears_only_its_latches(alert_db, action):
    import asyncio
    from modules.inventory.routes.spools import delete_spool, update_spool, SpoolUpdate
    from modules.inventory.routes.spool_ops import bulk_update_spools
    db = alert_db
    sid = db.info["alert_spool_id"]
    db.execute(text("UPDATE spools SET status='active' WHERE id=:id"), {"id": sid})
    keys = [f"spool-low:{sid}:legacy:100.0", f"spool-low:{sid}:legacy:100.0:shared", f"spool-low:{sid}0:legacy:100.0"]
    for key in keys:
        db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,'true')"), {"key": key})
    if action == "bulk_delete":
        db.execute(text("UPDATE filament_slots SET assigned_spool_id=NULL WHERE assigned_spool_id=:id"), {"id": sid})
        db.execute(text("UPDATE spools SET status='empty' WHERE id=:id"), {"id": sid})
    db.commit()
    admin = {"id": 3, "role": "admin", "group_id": 1}
    if action == "archive":
        delete_spool(sid, admin, db)
    elif action == "update":
        update_spool(sid, SpoolUpdate(status="archived"), admin, db)
    else:
        assert asyncio.run(bulk_update_spools({"action": action.removeprefix("bulk_"), "spool_ids": [sid]}, admin, db))["affected"] == 1
    assert db.execute(text("SELECT key FROM system_config WHERE key LIKE 'spool-low:%'")).scalars().all() == keys[2:]


@pytest.mark.parametrize("abort", [False, True])
def test_route_change_after_session_commit_waits_until_route_returns(alert_db, monkeypatch, abort):
    from core.filament_ledger import record_balance_edit
    from core.print_attempts import sqlalchemy_runner
    from core.spool_weight_changes import notify_after_spool_session_commit
    from modules.notifications import services
    check = Mock()
    monkeypatch.setattr(services, "check_low_spool", check)

    @notify_after_spool_session_commit
    def route(db):
        db.commit()
        with db.get_bind().begin() as conn:
            record_balance_edit(sqlalchemy_runner(conn), db.info["alert_spool_id"], 55)
            check.assert_not_called()
            if abort:
                raise ValueError("rollback")

    if abort:
        with pytest.raises(ValueError, match="rollback"):
            route(alert_db)
        check.assert_not_called()
    else:
        route(alert_db)
        check.assert_called_once_with(alert_db.info["alert_spool_id"], 60, 55)


@pytest.mark.parametrize("rollback", [False, True])
def test_independent_connection_owns_its_alert_inside_session_route(alert_db, monkeypatch, rollback):
    from core.filament_ledger import record_balance_edit
    from core.print_attempts import sqlalchemy_runner
    from core.spool_weight_changes import notify_after_spool_commit, notify_after_spool_session_commit
    from modules.notifications import services
    sid = alert_db.info["alert_spool_id"]
    check = Mock()
    monkeypatch.setattr(services, "check_low_spool", check)

    @notify_after_spool_session_commit
    def route(db):
        db.begin()
        try:
            with notify_after_spool_commit(), db.get_bind().begin() as conn:
                record_balance_edit(sqlalchemy_runner(conn), sid, 55)
                check.assert_not_called()
                if rollback:
                    raise ValueError("abort separate write")
        finally:
            db.rollback()

    if rollback:
        with pytest.raises(ValueError, match="abort separate write"):
            route(alert_db)
        check.assert_not_called()
    else:
        route(alert_db)
        check.assert_called_once_with(sid, 60, 55)


def test_offline_type_delivers_native_category(alert_db, devices):
    send(alert_db, 'orm', 'printer_offline')
    assert devices.send_push_result.call_count == 1
    assert devices.send_push_result.call_args.kwargs['category'] == 'PRINTER_OFFLINE'


@pytest.mark.parametrize('kind', ['spaghetti_detected', 'first_layer_issue', 'detachment_detected'])
def test_daemon_dedupes_only_identical_fault_messages(alert_db, kind):
    from modules.notifications import alert_dispatch, channels
    alert_db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email) "
                          "VALUES(3,:kind,true,false,true)"), {"kind": kind})
    alert_db.commit()
    for detail in ('Left side', 'Right side', 'Right side'):
        alert_dispatch.dispatch_alert(kind, 'warning', 'Print needs attention', detail, printer_id=9)
    rows = alert_db.execute(text("SELECT message FROM alerts WHERE alert_type=:kind AND user_id=3 ORDER BY id"),
                            {'kind': kind}).scalars().all()
    assert rows == ['Left side', 'Right side']
    assert [call.args[3] for call in channels.send_email.call_args_list] == rows


@pytest.mark.parametrize('kind', ['printer_error', 'spool_low'])
def test_resource_repeat_with_different_message_suppresses_email_and_inbox(alert_db, kind):
    from modules.notifications import channels
    if kind == 'spool_low':
        resource = {'spool_id': alert_db.info['alert_spool_id']}
        messages = ('90 grams left', '85 grams left')
    else:
        # The same printer error identity can carry revised detail text.
        resource = {'metadata': {'kind': 'control_timeout'}}
        messages = ('[control:timeout] Waiting for pause', '[control:timeout] Pause still pending')
    for message in messages:
        send(alert_db, 'daemon', kind, message, **resource)
    rows = alert_db.execute(text("SELECT message FROM alerts WHERE alert_type=:kind AND user_id=3"),
                            {'kind': kind}).scalars().all()
    assert rows == [messages[0]]
    channels.send_email.assert_called_once()


def test_daemon_null_message_dedupe_on_older_sqlite(alert_db):
    from sqlalchemy import event
    from modules.notifications import alert_dispatch
    engine = alert_db.get_bind()

    def legacy_syntax(conn, cursor, statement, parameters, context, executemany):
        if 'IS NOT DISTINCT FROM' in statement.upper():
            raise SyntaxError("SQLite before 3.39 does not parse this operator")

    event.listen(engine, 'before_cursor_execute', legacy_syntax)
    try:
        for message in (None, None, '', ''):
            alert_dispatch.dispatch_alert('detachment_detected', 'warning', 'Check print', message, printer_id=9)
    finally:
        event.remove(engine, 'before_cursor_execute', legacy_syntax)
    rows = alert_db.execute(text("SELECT message FROM alerts WHERE user_id=3 ORDER BY id")).scalars().all()
    assert rows == [None, '']
