"""Immediate email and browser push share a per-recipient rule across dispatchers."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
from inspect import signature
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text

from core.base import AlertSeverity, AlertType
from core.db_compat import sql
from modules.notifications import alert_dispatch, alert_dispatcher, channels, quiet_hours
from tests.test_contracts.test_alert_transaction_staging_behavior import push_response_error
from tests.test_contracts.test_cert_E_notif_postgres import pg_engine
from tests.test_contracts.test_cert_E_notif_quiet import move_quiet_clock, prefs
from tests.test_contracts.test_education_review_workflow import review_db


@pytest.fixture
def deliveries(review_db, monkeypatch):
    email, push = Mock(return_value=True), Mock(return_value=True)
    monkeypatch.setattr(channels, 'send_email', email)
    monkeypatch.setattr(channels, 'send_push_notification', push)
    monkeypatch.setattr(channels, 'send_webhook', Mock())
    monkeypatch.setattr(alert_dispatcher, '_deliver_email', email)
    monkeypatch.setattr(alert_dispatcher, '_deliver_browser_push', push)
    monkeypatch.setattr(alert_dispatch, 'engine', review_db.get_bind())
    monkeypatch.setattr(quiet_hours, '_get_config', lambda: {'enabled': False})
    return email, push


def send(path, db, kind='bed_cooled', message='First message', **kwargs):
    args = (AlertType(kind), AlertSeverity.WARNING, 'Same title', message)
    if path == 'api':
        return alert_dispatcher.dispatch_alert(db, *args, **kwargs)
    return alert_dispatch.dispatch_alert(*args, **kwargs)


@pytest.fixture
def org_spool_id(review_db):
    from core.economic_source_creation import _create_spool
    review_db.execute(text("INSERT INTO filament_library(id,brand,name) VALUES(32,'Test','Test')"))
    spool = _create_spool(review_db, dict(filament_id=32, org_id=1, remaining_weight_g=150, spool_weight_g=100),
                          owner_org_id=1)
    review_db.commit()
    return spool.id


@pytest.mark.parametrize('path,expected', [('api', 2), ('daemon', 1)])
def test_in_app_golden(review_db, deliveries, path, expected):
    prefs(review_db, 1, 'bed_cooled', email=True, push=True)
    for _ in range(2):
        send(path, review_db)
    assert review_db.scalar(text('SELECT COUNT(*) FROM alerts')) == expected
    assert [mock.call_count for mock in deliveries] == [expected, expected]


@pytest.mark.parametrize('path', ['api', 'daemon'])
@pytest.mark.parametrize('kind', ['bed_cooled', 'first_layer_issue', 'detachment_detected', 'spaghetti_detected'])
@pytest.mark.parametrize('channel', ['email', 'push'])
def test_external_only_window(review_db, deliveries, path, kind, channel):
    prefs(review_db, 1, kind, in_app=False, email=channel == 'email', push=channel == 'push')
    send(path, review_db, kind)
    for age, count in [('-1 minute', 1), ('-6 minutes', 2)]:
        review_db.execute(text(f"UPDATE alert_send_claims SET claimed_at={sql.now_offset(age)}"))
        review_db.commit()
        send(path, review_db, kind)
        assert [m.call_count for m in deliveries] == ([count, 0] if channel == 'email' else [0, count])
    assert review_db.scalar(text('SELECT count(*) FROM alerts')) == 0
    assert review_db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 1


@pytest.mark.parametrize('first,second', [('daemon', 'api'), ('api', 'daemon')])
def test_channel_and_message_have_separate_claims(review_db, deliveries, first, second):
    prefs(review_db, 1, 'bed_cooled', in_app=False, email=True)
    send(first, review_db)
    prefs(review_db, 1, 'bed_cooled', in_app=False, email=True, push=True)
    send(second, review_db)
    assert [m.call_count for m in deliveries] == [1, 1]
    send(first, review_db, message='Different')
    assert [m.call_count for m in deliveries] == [2, 2]


@pytest.mark.parametrize('first,second', [('daemon', 'api'), ('api', 'daemon')])
@pytest.mark.parametrize('resource', ['spool', 'job'])
def test_org_resource_only_claim_shared_across_dispatchers(review_db, deliveries, org_spool_id, first, second, resource):
    db = review_db
    kind, job_id, spool_id = ('spool_low', None, org_spool_id) if resource == 'spool' else ('job_approved', 13, None)
    prefs(db, 1, kind, in_app=False, email=True, push=True)
    for path in (first, second):
        send(path, db, kind, job_id=job_id, spool_id=spool_id)
    assert [mock.call_count for mock in deliveries] == [1, 1]
    recipient_arg = 1 if first == 'api' else 0
    assert all(mock.call_args.args[recipient_arg] == 1 for mock in deliveries)
    identity = [kind, 1, None, job_id, spool_id, 'Same title', 'First message']
    key = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
    assert db.execute(text('SELECT user_id,channel,alert_key FROM alert_send_claims ORDER BY channel')).all() == [
        (1, 'email', key), (1, 'push', key)]
    assert db.scalar(text('SELECT count(*) FROM alerts')) == 0


@pytest.mark.parametrize('path', ['api', 'daemon'])
@pytest.mark.parametrize('kind', ['spool_low', 'printer_error'])
@pytest.mark.parametrize('in_app', [False, True])
def test_old_unread_resource_alert_after_preference_change(review_db, deliveries, org_spool_id, path, kind, in_app):
    db = review_db
    db.execute(text('UPDATE users SET is_active=FALSE WHERE id<>1'))
    prefs(db, 1, kind, in_app=True)
    resource = {'spool_id': org_spool_id} if kind == 'spool_low' else {'printer_id': 9}
    send(path, db, kind, **resource)
    db.execute(text(f"UPDATE alerts SET created_at={sql.now_offset('-1 hour')}"))
    prefs(db, 1, kind, in_app=in_app, email=True, push=True)
    send(path, db, kind, **resource)
    send(path, db, kind, **resource)
    expected = 0 if in_app else 1
    assert [m.call_count for m in deliveries] == [expected, expected]
    assert db.scalars(text('SELECT channel FROM alert_send_claims ORDER BY channel')).all() == (
        [] if in_app else ['email', 'push'])
    db.execute(text(f"UPDATE alert_send_claims SET claimed_at={sql.now_offset('-6 minutes')}"))
    db.commit()
    send(path, db, kind, **resource)
    assert [m.call_count for m in deliveries] == [2 * expected, 2 * expected]
    assert db.execute(text('SELECT user_id,is_read,is_dismissed FROM alerts')).all() == [(1, False, False)]


@pytest.mark.parametrize('email', [False, True])
def test_daemon_unread_spool_repeat_skips_shared_delivery(review_db, deliveries, org_spool_id, monkeypatch, email):
    from core.registry import registry
    from modules.organizations.services import OrgSettingsService
    db = review_db
    db.execute(text("UPDATE groups SET settings_json=:settings WHERE id=1"),
               {'settings': '{"webhook_url":"https://org.example.test/hook"}'})
    monkeypatch.setattr(registry, '_providers', registry.providers | {'OrgSettingsProvider': OrgSettingsService()})
    webhook, bus = Mock(), Mock()
    monkeypatch.setattr(alert_dispatcher, '_send_org_webhook', webhook)
    monkeypatch.setattr(alert_dispatch, 'get_event_bus', lambda: bus)
    prefs(db, 1, 'spool_low')
    send('daemon', db, 'spool_low', spool_id=org_spool_id)
    webhook.assert_called_once()
    bus.publish.assert_called_once()
    db.execute(text(f"UPDATE alerts SET created_at={sql.now_offset('-1 hour')}"))
    prefs(db, 1, 'spool_low', in_app=False, email=email)
    send('daemon', db, 'spool_low', spool_id=org_spool_id)
    assert [m.call_count for m in deliveries] == [int(email), 0]
    webhook.assert_called_once()
    bus.publish.assert_called_once()


def test_entirely_deduplicated_api_plan_claims_nothing(review_db, deliveries):
    db = review_db
    recipients = [1, 2]
    for user_id in recipients:
        prefs(db, user_id, 'maintenance_overdue', in_app=True, email=True, push=True)

    def stage():
        return alert_dispatcher.stage_alert(db, AlertType.MAINTENANCE_OVERDUE, AlertSeverity.WARNING,
                                            'Same title', printer_id=9, target_user_ids=recipients)

    first = stage()
    db.commit()
    assert sorted(first.email_users) == recipients
    assert db.scalars(text('SELECT user_id FROM alerts WHERE is_read=FALSE ORDER BY user_id')).all() == recipients

    plan = stage()
    db.commit()
    assert plan.suppress_external is True
    assert plan.push_users == plan.email_users == plan.claims == ()
    assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0
    alert_dispatcher.deliver_staged_alert(db, plan)
    assert [mock.call_count for mock in deliveries] == [0, 0]
    assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0


@pytest.mark.parametrize('path', ['api', 'daemon'])
@pytest.mark.parametrize('failed', [0, 1], ids=['email', 'push'])
def test_failed_handoff_retries_only_its_channel(review_db, deliveries, path, failed):
    prefs(review_db, 1, 'bed_cooled', in_app=False, email=True, push=True)
    deliveries[failed].side_effect = [RuntimeError('handoff refused'), True]
    send(path, review_db)
    assert review_db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 1
    review_db.execute(text(f"UPDATE alert_send_claims SET claimed_at={sql.now_offset('-1 minute')}"))
    review_db.commit()
    send(path, review_db)
    assert deliveries[failed].call_count == 2
    assert deliveries[1 - failed].call_count == 1


@pytest.mark.parametrize('path', ['api', 'daemon'])
@pytest.mark.parametrize('digest', [False, True])
def test_first_send_after_quiet_hours(review_db, deliveries, monkeypatch, path, digest):
    prefs(review_db, 1, 'bed_cooled', in_app=False, email=True, push=True)
    monkeypatch.setattr(quiet_hours, '_get_config', lambda: dict(
        enabled=True, start='22:00', end='07:00', timezone='UTC', digest_enabled=digest))
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES('quiet_hours_digest',:digest)"),
                      {"digest": str(digest).lower()})
    review_db.commit()
    before = datetime.now(timezone.utc).replace(hour=6, minute=59, second=0, microsecond=0)
    move_quiet_clock(monkeypatch, before)
    from modules.reporting import report_runner
    report_runner.process_quiet_hours_digest(review_db)
    send(path, review_db)
    assert review_db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0
    assert [m.call_count for m in deliveries] == [0, 0]
    # SQLite owns the deferral timestamp. Move those rows onto the same clock as quiet hours.
    review_db.execute(text('UPDATE quiet_hours_deferred_deliveries SET created_at=:clock'),
                      {'clock': before.replace(tzinfo=None)})
    review_db.commit()
    move_quiet_clock(monkeypatch, before + timedelta(minutes=2))
    send(path, review_db)
    assert [m.call_count for m in deliveries] == [1, 1]

    from modules.reporting import report_runner
    engine = review_db.get_bind()
    monkeypatch.setattr(quiet_hours, 'engine', engine)
    monkeypatch.setattr(report_runner, 'email_is_licensed', lambda: True)
    monkeypatch.setattr(report_runner, 'get_smtp_config', lambda db: {'enabled': True})
    digest_email, digest_push = Mock(return_value=True), Mock(return_value=True)
    monkeypatch.setattr(report_runner, '_deliver_digest_email', digest_email)
    monkeypatch.setattr(report_runner, '_deliver_digest_push', digest_push)
    claim_queries = []
    def observe(conn, cursor, statement, params, context, many):
        if 'alert_send_claims' in statement:
            claim_queries.append(statement)
    event.listen(engine, 'before_cursor_execute', observe)
    try:
        report_runner.process_quiet_hours_digest(review_db)
    finally:
        event.remove(engine, 'before_cursor_execute', observe)
    assert [digest_email.call_count, digest_push.call_count] == [int(digest)] * 2
    assert claim_queries == []


@pytest.mark.parametrize('path,count', [('api', 2), ('daemon', 1)])
@pytest.mark.parametrize('kind', ['print_paused', 'print_failed', 'print_complete', 'print_cancelled', 'printer_offline'])
def test_exempt_with_another_users_in_app_row_matches_base(review_db, deliveries, path, count, kind):
    prefs(review_db, 1, kind, in_app=False, email=True, push=True)
    prefs(review_db, 2, kind, in_app=True, email=True, push=True)
    for _ in range(2):
        send(path, review_db, kind)
    uid_arg = 1 if path == 'api' else 0
    for handoff in deliveries:
        for uid in (1, 2):
            assert sum(call.args[uid_arg] == uid for call in handoff.call_args_list) == count
    rows = review_db.scalars(text('SELECT user_id FROM alerts WHERE user_id IN (1,2)')).all()
    assert rows == [2] * count


@pytest.mark.parametrize('path', ['api', 'daemon'])
@pytest.mark.parametrize('kind', ['print_paused', 'print_failed', 'print_complete', 'print_cancelled', 'printer_offline'])
def test_independent_events_never_claim(review_db, deliveries, path, kind):
    # Keep this case external-only, including alert types with seeded in-app defaults.
    review_db.execute(text('UPDATE users SET is_active=FALSE WHERE id<>1'))
    prefs(review_db, 1, kind, in_app=False, email=True, push=True)
    send(path, review_db, kind)
    send(path, review_db, kind)
    uid_arg = 1 if path == 'api' else 0
    assert [sum(call.args[uid_arg] == 1 for call in m.call_args_list) for m in deliveries] == [2, 2]
    assert review_db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0


@pytest.mark.parametrize('path', ['daemon', 'weigh_route'])
def test_two_crossings_within_window(review_db, deliveries, org_spool_id, path):
    db = review_db
    uid, sid = 1, org_spool_id
    db.execute(text("UPDATE spools SET low_stock_threshold_g=100 WHERE id=:sid"), {"sid": sid})
    prefs(db, uid, 'spool_low', in_app=False, email=True, push=True)
    db.execute(text("UPDATE filament_slots SET assigned_spool_id=:spool WHERE printer_id=9"), {'spool': sid})
    db.commit()
    if path == 'weigh_route':
        from modules.inventory.routes.spools import SpoolWeighRequest, weigh_spool
        for gross in (170, 250, 170):
            weigh_spool(sid, SpoolWeighRequest(gross_weight_g=gross), {'id': 3, 'role': 'admin', 'group_id': 1}, db)
    else:
        for before, after in [(150, 70), (70, 150), (150, 70)]:
            alert_dispatch.check_low_spool(sid, before, after)
    assert [m.call_count for m in deliveries] == [2, 2]
    assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0


@pytest.mark.parametrize('api', [alert_dispatcher.stage_alert, alert_dispatcher.dispatch_alert])
def test_only_daemon_accepts_crossing_key(api):
    assert 'crossing_key' not in signature(api).parameters


def test_another_users_in_app_row_does_not_block_first_push(review_db, deliveries):
    prefs(review_db, 1, 'bed_cooled', in_app=True, email=True)
    prefs(review_db, 2, 'bed_cooled', in_app=False, email=True)
    send('daemon', review_db)
    prefs(review_db, 2, 'bed_cooled', in_app=False, email=True, push=True)
    send('daemon', review_db)
    assert [m.call_count for m in deliveries] == [2, 1]
    assert review_db.scalar(text('SELECT count(*) FROM alerts')) == 1
    channels.send_webhook.assert_called_once()


@pytest.fixture
def transport_db(review_db, monkeypatch):
    from core import db_utils
    monkeypatch.setattr(db_utils, 'engine', review_db.get_bind())
    monkeypatch.setattr(alert_dispatch, 'engine', review_db.get_bind())
    monkeypatch.setattr(channels, 'send_webhook', Mock())
    monkeypatch.setattr(quiet_hours, '_get_config', lambda: {'enabled': False})
    return review_db


@pytest.mark.parametrize('path', ['api', 'daemon'])
def test_smtp_refusal_including_background_worker(transport_db, monkeypatch, path):
    import smtplib
    import threading
    from types import SimpleNamespace
    from core import license_manager, itar_connect
    db = transport_db
    db.execute(text("INSERT INTO system_config(key,value) VALUES('smtp_config',:config)"),
               {'config': '{"enabled":true,"host":"smtp.test","from_address":"alerts@example.test"}'})
    prefs(db, 1, 'bed_cooled', in_app=False, email=True)
    monkeypatch.setattr(license_manager, 'get_license', lambda: Mock(has_feature=lambda _: True))
    smtp = Mock()
    smtp.send_message.side_effect = [smtplib.SMTPRecipientsRefused({}), {}]
    monkeypatch.setattr(itar_connect, 'smtp_connection', lambda *a, **kw: smtp)
    threads = []
    def worker(**options):
        thread = threading.Thread(**options)
        threads.append(thread)
        return thread
    monkeypatch.setattr(alert_dispatcher, 'threading', SimpleNamespace(Thread=worker))
    for expected_claims in [0, 1, 1]:
        send(path, db)
        for thread in threads:
            thread.join(5)
            assert not thread.is_alive()
        assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == expected_claims
    assert smtp.send_message.call_count == 2


@pytest.mark.parametrize('path', ['api', 'daemon'])
@pytest.mark.parametrize('status', [404, 410, 503])
def test_push_endpoint_outcome(transport_db, monkeypatch, path, status):
    import pywebpush
    from requests import Response
    from modules.notifications import vapid
    db = transport_db
    db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) "
                    "VALUES(1,'https://example.test/sub','fixture','fixture')"))
    prefs(db, 1, 'bed_cooled', in_app=False, push=True)
    monkeypatch.setattr(vapid, 'env_override', lambda: {'private_key': 'fixture'})
    response = Response()
    response.status_code = status
    transport = Mock(side_effect=[pywebpush.WebPushException('endpoint refused', response=response), None])
    monkeypatch.setattr(pywebpush, 'webpush', transport)
    send(path, db)
    expired = status in (404, 410)
    assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0
    assert db.scalar(text('SELECT count(*) FROM push_subscriptions')) == int(not expired)
    if expired:
        send(path, db)  # No remaining subscriptions.
        assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0
        db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) "
                        "VALUES(1,'https://example.test/new','fixture','fixture')"))
        db.commit()
    send(path, db)
    assert transport.call_count == 2
    assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 1


@pytest.mark.parametrize('path', ['api', 'daemon'])
def test_missing_webpush_releases_claim(transport_db, monkeypatch, path):
    from modules.notifications import vapid
    db = transport_db
    db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) "
                    "VALUES(1,'https://example.test/sub','fixture','fixture')"))
    prefs(db, 1, 'bed_cooled', in_app=False, push=True)
    monkeypatch.setattr(vapid, 'env_override', lambda: {'private_key': 'fixture'})
    monkeypatch.setitem(sys.modules, 'pywebpush', None)
    send(path, db)
    assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0


@pytest.mark.parametrize('path', ['api', 'daemon'])
def test_push_handoff_without_acceptance_retries(review_db, deliveries, path):
    prefs(review_db, 1, 'bed_cooled', in_app=False, push=True)
    deliveries[1].side_effect = [None, True]
    send(path, review_db)
    send(path, review_db)
    assert deliveries[1].call_count == 2
    assert review_db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 1


@pytest.mark.parametrize('missing,remaining', [('send_push_notification', 'email'), ('send_email', 'push')])
def test_missing_daemon_channel_releases_only_its_claim(review_db, deliveries, monkeypatch, caplog, missing, remaining):
    prefs(review_db, 1, 'bed_cooled', in_app=False, email=True, push=True)
    monkeypatch.delattr(channels, missing)
    send('daemon', review_db)
    assert 'Failed to dispatch alert' not in caplog.text
    assert [mock.call_count for mock in deliveries] == [int(remaining == 'email'), int(remaining == 'push')]
    assert review_db.scalars(text('SELECT channel FROM alert_send_claims')).all() == [remaining]


@pytest.mark.parametrize('path', ['daemon', 'api'])
def test_release_on_the_engine_that_staged_the_claim(review_db, deliveries, monkeypatch, path):
    from core import db as core_db
    monkeypatch.setattr(alert_dispatch, 'engine', core_db.live_engine)
    monkeypatch.setattr(core_db, 'engine', review_db.get_bind())
    prefs(review_db, 1, 'bed_cooled', in_app=False, push=True)

    def fail_handoff(*args, **kwargs):
        monkeypatch.setattr(core_db, 'engine', None)
        return False

    deliveries[1].side_effect = fail_handoff
    send(path, review_db)
    deliveries[1].assert_called_once()
    assert review_db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0


def test_rollback_and_late_failure_do_not_steal_a_new_claim(review_db, deliveries, monkeypatch):
    from modules.notifications.send_claims import sql
    db = review_db
    prefs(db, 1, 'bed_cooled', in_app=False, email=True)
    def stage():
        return alert_dispatcher.stage_alert(db, AlertType.BED_COOLED, AlertSeverity.WARNING, 'Same title')
    assert stage().commit_required
    db.rollback()
    assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0
    with monkeypatch.context() as clock:
        clock.setattr(sql, 'now', lambda: sql.now_offset('-6 minutes'))
        old_claim = stage().claims[0]
        db.commit()
    new_claim = stage().claims[0]
    db.commit()
    old_claim.release(db.get_bind())
    assert db.scalar(text('SELECT claimed_at FROM alert_send_claims')) == new_claim.claimed_at


def test_scope_recheck_releases_unsent_claims(review_db, deliveries):
    db = review_db
    prefs(db, 1, 'bed_cooled', in_app=False, email=True, push=True)
    plan = alert_dispatcher.stage_alert(db, AlertType.BED_COOLED, AlertSeverity.WARNING, 'Same title')
    db.commit()
    db.execute(text('UPDATE users SET is_active=FALSE WHERE id=1'))
    db.commit()
    alert_dispatcher.deliver_staged_alert(db, plan)
    assert [m.call_count for m in deliveries] == [0, 0]
    assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0


@pytest.mark.parametrize('path', ['api', 'daemon'])
def test_one_accepted_push_prevents_resend_to_that_device(transport_db, monkeypatch, path):
    import pywebpush
    from modules.notifications import vapid
    db = transport_db
    db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) VALUES "
                    "(1,'https://example.test/one','test','test'),(1,'https://example.test/two','test','test')"))
    prefs(db, 1, 'bed_cooled', in_app=False, push=True)
    monkeypatch.setattr(vapid, 'env_override', lambda: {'private_key': 'fixture'})
    transport = Mock(side_effect=[None, RuntimeError('unavailable')])
    monkeypatch.setattr(pywebpush, 'webpush', transport)
    send(path, db)
    send(path, db)
    assert transport.call_count == 2
    assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 1


@pytest.mark.parametrize('database', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)])
def test_raw_cleanup_failure_recovers_connection(request, monkeypatch, caplog, database):
    import pywebpush
    from core import db_utils
    from modules.notifications import vapid
    engine = (request.getfixturevalue('pg_engine') if database == 'postgresql'
              else request.getfixturevalue('review_db').get_bind())
    monkeypatch.setattr(db_utils, 'engine', engine)
    monkeypatch.setattr(vapid, 'env_override', lambda: {'private_key': 'fixture'})
    with db_utils.get_db() as conn:
        conn.execute("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) "
                     "VALUES(1,'expired','test','test')")
        conn.execute("CREATE TABLE pinned_subscription (sub_id INTEGER REFERENCES push_subscriptions(id))")
        conn.execute("INSERT INTO pinned_subscription SELECT id FROM push_subscriptions WHERE endpoint='expired'")
        conn.commit()
        monkeypatch.setattr(channels, 'get_db', lambda: nullcontext(conn))
        transport = Mock(side_effect=push_response_error(410))
        monkeypatch.setattr(pywebpush, 'webpush', transport)
        assert channels.send_push_notification(1, 'bed_cooled', 'Test', 'Test') is False
        transport.assert_called_once()
        assert 'Expired push subscription cleanup failed' in caplog.text
        # PostgreSQL rejects this query until the failed DELETE has been rolled back.
        assert conn.execute("SELECT count(*) FROM pinned_subscription").fetchone()[0] == 1
        if database == 'sqlite':
            assert not conn.in_transaction  # SQLite lets reads proceed even with the failed write still open.


def test_raw_cleanup_continues_after_first_expired_endpoint_fails(transport_db, monkeypatch):
    import pywebpush
    from modules.notifications import vapid
    db = transport_db
    db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) VALUES "
                    "(1,'first','test','test'),(1,'second','test','test')"))
    db.execute(text("CREATE TRIGGER refuse_first BEFORE DELETE ON push_subscriptions WHEN OLD.endpoint='first' "
                    "BEGIN SELECT RAISE(ABORT, 'cleanup refused'); END"))
    db.commit()
    monkeypatch.setattr(vapid, 'env_override', lambda: {'private_key': 'fixture'})
    transport = Mock(side_effect=push_response_error(410))
    monkeypatch.setattr(pywebpush, 'webpush', transport)
    assert channels.send_push_notification(1, 'bed_cooled', 'Test', 'Test') is False
    assert [call.kwargs['subscription_info']['endpoint'] for call in transport.call_args_list] == ['first', 'second']
    assert db.scalars(text('SELECT endpoint FROM push_subscriptions')).all() == ['first']


def test_api_cleanup_continues_after_first_expired_endpoint_fails(transport_db, monkeypatch, caplog):
    import pywebpush
    from modules.notifications import vapid
    db = transport_db
    db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) VALUES "
                    "(1,'first','test','test'),(1,'second','test','test')"))
    db.execute(text("CREATE TRIGGER refuse_first BEFORE DELETE ON push_subscriptions WHEN OLD.endpoint='first' "
                    "BEGIN SELECT RAISE(ABORT, 'cleanup refused'); END"))
    prefs(db, 1, 'bed_cooled', in_app=False, push=True)
    monkeypatch.setattr(vapid, 'env_override', lambda: {'private_key': 'fixture'})
    transport = Mock(side_effect=push_response_error(410))
    monkeypatch.setattr(pywebpush, 'webpush', transport)

    send('api', db)

    assert [call.kwargs['subscription_info']['endpoint'] for call in transport.call_args_list] == ['first', 'second']
    assert db.scalars(text('SELECT endpoint FROM push_subscriptions')).all() == ['first']
    assert 'Expired push subscription cleanup failed for user 1' in caplog.text


@pytest.mark.parametrize('path,failure', [('daemon', 'delete'), ('api', 'flush'), ('api', 'mark_deleted')])
def test_accepted_push_survives_expired_subscription_cleanup(transport_db, monkeypatch, caplog, path, failure):
    import pywebpush
    from requests import Response
    from sqlalchemy.orm import Session
    from modules.notifications import vapid
    db = transport_db
    db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) VALUES "
                    "(1,'https://example.test/one','test','test'),(1,'https://example.test/two','test','test')"))
    if failure == 'mark_deleted':
        monkeypatch.setattr(Session, 'delete', Mock(side_effect=RuntimeError('cleanup refused')))
    else:
        db.execute(text("CREATE TRIGGER refuse_cleanup BEFORE DELETE ON push_subscriptions "
                        "BEGIN SELECT RAISE(ABORT, 'cleanup refused'); END"))
    prefs(db, 1, 'bed_cooled', in_app=False, push=True)
    monkeypatch.setattr(vapid, 'env_override', lambda: {'private_key': 'fixture'})
    response = Response()
    response.status_code = 410
    transport = Mock(side_effect=[None, pywebpush.WebPushException('expired', response=response)])
    monkeypatch.setattr(pywebpush, 'webpush', transport)
    send(path, db)
    send(path, db)
    assert transport.call_count == 2
    assert db.scalar(text("SELECT count(*) FROM alert_send_claims WHERE user_id=1 AND channel='push'")) == 1
    assert db.scalar(text('SELECT count(*) FROM push_subscriptions')) == 2
    assert 'cleanup' in caplog.text.lower()


@pytest.mark.parametrize('path', ['api', 'daemon'])
@pytest.mark.parametrize('in_app', [False, True])
@pytest.mark.parametrize('status', [None, 503], ids=['connection-410', '503-body-404'])
def test_push_error_text_does_not_expire_subscription(transport_db, monkeypatch, path, in_app, status):
    import pywebpush
    from requests import Response
    from modules.notifications import vapid
    db = transport_db
    db.execute(text("INSERT INTO push_subscriptions(user_id,endpoint,p256dh_key,auth_key) "
                    "VALUES(1,'https://example.test/sub','fixture','fixture')"))
    prefs(db, 1, 'bed_cooled', in_app=in_app, push=True)
    monkeypatch.setattr(vapid, 'env_override', lambda: {'private_key': 'fixture'})
    error = ConnectionError('connection 410 unavailable')
    if status is not None:
        response = Response()
        response.status_code = status
        response._content = b'upstream 404'
        error = pywebpush.WebPushException('upstream 404', response=response)
    transport = Mock(side_effect=[error, None])
    monkeypatch.setattr(pywebpush, 'webpush', transport)
    send(path, db)
    transport.assert_called_once()
    assert db.scalar(text('SELECT count(*) FROM push_subscriptions')) == 1
    assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0
    if not in_app:
        send(path, db)
        assert transport.call_count == 2
        assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 1


@pytest.mark.parametrize('kind', list(AlertType))
def test_per_recipient_rules_consult_print_event_policy(monkeypatch, kind):
    from modules.notifications import alert_policy
    # Make every kind exempt in turn. Each rule must consult the same decision
    # before doing any recipient lookup, even for a normally resource-keyed type.
    exempt = Mock(return_value=True)
    monkeypatch.setattr(alert_policy, 'is_print_event', exempt)
    assert not alert_dispatcher._should_deduplicate(None, 1, kind, 2, 3, 4)
    exempt.assert_called_once_with(kind)
    exempt.reset_mock()
    assert not alert_policy.active_resource_duplicate(None, 1, kind, 2, 3)
    exempt.assert_called_once_with(kind)
    exempt.reset_mock()
    assert not alert_policy.uses_external_send_claim(kind)
    exempt.assert_called_once_with(kind)

    exempt.return_value = False
    own_identity = Mock(return_value=True)
    monkeypatch.setattr(alert_policy, 'has_own_identity', own_identity)
    assert not alert_dispatcher._should_deduplicate(None, 1, kind, 2, 3, 4)
    own_identity.assert_called_once_with(kind)
    own_identity.reset_mock()
    assert not alert_policy.uses_active_resource_rule(kind, 2, 3)
    own_identity.assert_called_once_with(kind)
    own_identity.reset_mock()
    assert not alert_policy.uses_external_send_claim(kind, 'crossing')
    own_identity.assert_called_once_with(kind, 'crossing')


@pytest.mark.parametrize('kind', list(AlertType))
def test_daemon_global_duplicate_uses_same_resource_policy(review_db, deliveries, org_spool_id, monkeypatch, kind):
    from modules.notifications import alert_policy
    db = review_db
    db.execute(text('UPDATE users SET is_active=FALSE WHERE id<>1'))
    prefs(db, 1, kind, in_app=True)

    def dispatch():
        # Read rows still match the global window, but never the active-resource rule.
        db.execute(text('UPDATE alerts SET is_read=TRUE'))
        db.commit()
        send('daemon', db, kind, printer_id=9, spool_id=org_spool_id)

    dispatch()
    dispatch()
    keyed = kind in (AlertType.PRINTER_ERROR, AlertType.SPOOL_LOW)
    assert db.scalar(text('SELECT count(*) FROM alerts')) == (2 if keyed else 1)
    monkeypatch.setattr(alert_policy, 'uses_active_resource_rule', lambda *args: not keyed)
    dispatch()
    assert db.scalar(text('SELECT count(*) FROM alerts')) == 2


def test_documented_external_alert_window():
    docs = (Path(__file__).resolve().parents[2] / 'docs/features/alerts.md').read_text()
    delivery = docs.split('## Alert delivery\n', 1)[1].split('\n## ', 1)[0]
    assert 'With in-app alerts off, the same alert reaches you by email or push at most once in five minutes.' in delivery
