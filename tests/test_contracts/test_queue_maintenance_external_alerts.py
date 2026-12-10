"""B184: queue and maintenance alerts with in-app OFF use 24 h send claims, not old unread rows."""
import json
import threading
from contextlib import closing
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core import db_compat
from core.base import AlertSeverity, AlertType
from modules.notifications import alert_dispatch, alert_dispatcher, channels, quiet_hours
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db, review_session  # noqa: F401

both_databases = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)


def _set_prefs(db, user_id, alert_type, *, in_app=True, email=False, push=False):
    kind = alert_type.value if hasattr(alert_type, 'value') else alert_type
    db.execute(text("DELETE FROM alert_preferences WHERE user_id=:u AND LOWER(CAST(alert_type AS TEXT))=:t"),
               {'u': user_id, 't': kind})
    db.execute(text(
        "INSERT INTO alert_preferences(user_id,alert_type,in_app,browser_push,email) "
        "VALUES(:u,:t,:in_app,:push,:email)"
    ), {'u': user_id, 't': kind, 'in_app': in_app, 'push': push, 'email': email})
    db.commit()


def _patch_delivery(monkeypatch, engine):
    email, push = Mock(return_value=True), Mock(return_value=True)
    monkeypatch.setattr(channels, 'send_email', email)
    monkeypatch.setattr(channels, 'send_push_notification', push)
    monkeypatch.setattr(channels, 'send_webhook', Mock())
    monkeypatch.setattr(alert_dispatcher, '_deliver_email', email)
    monkeypatch.setattr(alert_dispatcher, '_deliver_browser_push', push)
    monkeypatch.setattr(alert_dispatcher, '_send_org_webhook', Mock())
    monkeypatch.setattr(alert_dispatcher, 'should_suppress_notification', lambda **_: False)
    monkeypatch.setattr(alert_dispatch, 'engine', engine)
    monkeypatch.setattr(quiet_hours, '_get_config', lambda: {'enabled': False})
    return email, push


def _dispatch_case(db, kind, *, title='Alert title', message='Alert detail', reason='no_fit',
                   printer_id=9, job_id=13, target_user_ids=(1,)):
    alert_type = AlertType(kind)
    if kind == 'queue_skipped':
        return alert_dispatcher.dispatch_alert(
            db, alert_type, AlertSeverity.WARNING, title, message,
            job_id=job_id, metadata={'reason': reason}, target_user_ids=list(target_user_ids))
    if kind == 'queue_failed_start':
        return alert_dispatcher.dispatch_alert(
            db, alert_type, AlertSeverity.WARNING, title, message,
            printer_id=printer_id, job_id=job_id, metadata={'reason': reason},
            target_user_ids=list(target_user_ids))
    return alert_dispatcher.dispatch_alert(
        db, alert_type, AlertSeverity.WARNING, title, message,
        printer_id=printer_id, target_user_ids=list(target_user_ids))


@both_databases
@pytest.mark.parametrize('kind,channel', [('queue_skipped', 'email'), ('maintenance_overdue', 'push')])
def test_in_app_off_no_alert_history_claim_window(native_engine, monkeypatch, kind, channel):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    email, push = _patch_delivery(monkeypatch, native_engine)
    with review_session(native_engine) as db:
        _set_prefs(db, 1, kind, in_app=False, email=channel == 'email', push=channel == 'push')
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 0

        _dispatch_case(db, kind)
        enabled, disabled = (email, push) if channel == 'email' else (push, email)
        enabled.assert_called_once()
        disabled.assert_not_called()

        for age, expected_sends in [('-1 minute', 1), ('-23 hours', 1), ('-86401 seconds', 2)]:
            assert db.scalars(text('SELECT channel FROM alert_send_claims')).all() == [channel]
            db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset(age)}"))
            db.commit()
            _dispatch_case(db, kind)
            assert enabled.call_count == expected_sends, age
            disabled.assert_not_called()
            assert db.scalar(text('SELECT count(*) FROM alerts')) == 0


@both_databases
def test_queue_skipped_in_app_off_old_unread_row_claim_window(native_engine, monkeypatch):
    sqlite = native_engine.dialect.name == 'sqlite'
    monkeypatch.setattr(db_compat, 'IS_SQLITE', sqlite)
    email, push = _patch_delivery(monkeypatch, native_engine)
    with review_session(native_engine) as db:
        _set_prefs(db, 1, 'queue_skipped', in_app=True, email=False, push=False)
        _dispatch_case(db, 'queue_skipped', reason='no_fit')
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 1
        db.execute(text(f"UPDATE alerts SET created_at={db_compat.sql.now_offset('-2 hours')}"))
        _set_prefs(db, 1, 'queue_skipped', in_app=False, email=True, push=False)

        _dispatch_case(db, 'queue_skipped', reason='no_fit')
        assert [email.call_count, push.call_count] == [1, 0]
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 1
        assert db.scalars(text('SELECT channel FROM alert_send_claims')).all() == ['email']

        # Still inside the 24 h claim window (past B179's 5-minute window): nothing sent.
        db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-23 hours')}"))
        db.commit()
        _dispatch_case(db, 'queue_skipped', reason='no_fit')
        assert [email.call_count, push.call_count] == [1, 0]

        # After 24 h: sends again.
        db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-25 hours')}"))
        db.commit()
        _dispatch_case(db, 'queue_skipped', reason='no_fit')
        assert [email.call_count, push.call_count] == [2, 0]
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 1
        assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 1


@both_databases
def test_queue_failed_start_in_app_off_old_unread_row_claim_window(native_engine, monkeypatch):
    sqlite = native_engine.dialect.name == 'sqlite'
    monkeypatch.setattr(db_compat, 'IS_SQLITE', sqlite)
    email, push = _patch_delivery(monkeypatch, native_engine)
    with review_session(native_engine) as db:
        _set_prefs(db, 1, 'queue_failed_start', in_app=True, email=False, push=False)
        _dispatch_case(db, 'queue_failed_start', reason='adapter_rejected')
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 1
        db.execute(text(f"UPDATE alerts SET created_at={db_compat.sql.now_offset('-2 hours')}"))
        _set_prefs(db, 1, 'queue_failed_start', in_app=False, email=False, push=True)

        _dispatch_case(db, 'queue_failed_start', reason='adapter_rejected')
        assert [email.call_count, push.call_count] == [0, 1]
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 1
        assert db.scalars(text('SELECT channel FROM alert_send_claims')).all() == ['push']

        # Still inside the 24 h claim window: nothing sent.
        db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-23 hours')}"))
        db.commit()
        _dispatch_case(db, 'queue_failed_start', reason='adapter_rejected')
        assert [email.call_count, push.call_count] == [0, 1]

        # After 24 h: sends again.
        db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-25 hours')}"))
        db.commit()
        _dispatch_case(db, 'queue_failed_start', reason='adapter_rejected')
        assert [email.call_count, push.call_count] == [0, 2]
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 1
        assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 1


@both_databases
def test_maintenance_overdue_in_app_off_old_unread_row_claim_window(native_engine, monkeypatch):
    sqlite = native_engine.dialect.name == 'sqlite'
    monkeypatch.setattr(db_compat, 'IS_SQLITE', sqlite)
    email, push = _patch_delivery(monkeypatch, native_engine)
    with review_session(native_engine) as db:
        _set_prefs(db, 1, 'maintenance_overdue', in_app=True, email=False, push=False)
        _dispatch_case(db, 'maintenance_overdue', title='Maintenance due', message='First notice')
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 1
        db.execute(text(f"UPDATE alerts SET created_at={db_compat.sql.now_offset('-2 hours')}"))
        _set_prefs(db, 1, 'maintenance_overdue', in_app=False, email=True, push=False)

        _dispatch_case(db, 'maintenance_overdue', title='Maintenance due', message='Second notice')
        assert [email.call_count, push.call_count] == [1, 0]
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 1
        assert db.scalars(text('SELECT channel FROM alert_send_claims')).all() == ['email']

        # Still inside the 24 h per-printer claim window (even with different copy): nothing sent.
        db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-23 hours')}"))
        db.commit()
        _dispatch_case(db, 'maintenance_overdue', title='Still overdue', message='Third notice')
        assert [email.call_count, push.call_count] == [1, 0]

        # After 24 h: sends again.
        db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-25 hours')}"))
        db.commit()
        _dispatch_case(db, 'maintenance_overdue', title='Still overdue', message='Fourth notice')
        assert [email.call_count, push.call_count] == [2, 0]
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 1
        assert db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 1


@pytest.mark.parametrize('kind', ['queue_skipped', 'queue_failed_start', 'maintenance_overdue'])
def test_in_app_on_unchanged_for_queue_and_maintenance(review_db, monkeypatch, kind):
    email, push = _patch_delivery(monkeypatch, review_db.get_bind())
    _set_prefs(review_db, 1, kind, in_app=True, email=True, push=True)

    _dispatch_case(review_db, kind)
    assert review_db.scalar(text('SELECT count(*) FROM alerts')) == 1
    assert [email.call_count, push.call_count] == [1, 1]
    assert review_db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0

    review_db.execute(text(f"UPDATE alerts SET created_at={db_compat.sql.now_offset('-2 hours')}"))
    review_db.commit()
    _dispatch_case(review_db, kind)
    assert review_db.scalar(text('SELECT count(*) FROM alerts')) == 1
    assert [email.call_count, push.call_count] == [1, 1]
    assert review_db.scalar(text('SELECT count(*) FROM alert_send_claims')) == 0


@pytest.mark.parametrize('kind', ['queue_skipped', 'queue_failed_start', 'maintenance_overdue'])
@pytest.mark.parametrize('email_on', [False, True])
def test_shared_destinations_unchanged_for_queue_and_maintenance(review_db, monkeypatch, kind, email_on):
    from core import event_bus
    from core.registry import registry
    from modules.organizations.services import OrgSettingsService

    email, push = _patch_delivery(monkeypatch, review_db.get_bind())
    review_db.execute(text("UPDATE groups SET settings_json=:settings WHERE id=1"),
                      {'settings': '{"webhook_url":"https://org.example.test/hook"}'})
    review_db.commit()
    monkeypatch.setattr(registry, '_providers', registry.providers | {'OrgSettingsProvider': OrgSettingsService()})
    webhook, bus = Mock(), Mock()
    monkeypatch.setattr(alert_dispatcher, '_send_org_webhook', webhook)
    monkeypatch.setattr(event_bus, 'get_event_bus', lambda: bus)

    _set_prefs(review_db, 1, kind, in_app=True, email=False, push=False)
    _dispatch_case(review_db, kind)
    webhook.assert_called_once()
    bus.publish.assert_called_once()

    review_db.execute(text(f"UPDATE alerts SET created_at={db_compat.sql.now_offset('-2 hours')}"))
    _set_prefs(review_db, 1, kind, in_app=False, email=email_on, push=False)
    _dispatch_case(review_db, kind)
    assert [email.call_count, push.call_count] == [int(email_on), 0]
    webhook.assert_called_once()
    bus.publish.assert_called_once()


def test_different_reason_or_printer_and_maintenance_task_not_blocked(review_db, monkeypatch):
    email, push = _patch_delivery(monkeypatch, review_db.get_bind())
    for kind in ('queue_skipped', 'queue_failed_start', 'maintenance_overdue'):
        _set_prefs(review_db, 1, kind, in_app=False, email=True, push=True)

    # Queue alerts: different reason for the same job sends immediately within 24 h.
    _dispatch_case(review_db, 'queue_skipped', reason='no_fit')
    _dispatch_case(review_db, 'queue_skipped', reason='material_mismatch')
    assert [email.call_count, push.call_count] == [2, 2]

    _dispatch_case(review_db, 'queue_failed_start', reason='adapter_rejected')
    _dispatch_case(review_db, 'queue_failed_start', reason='adapter_unknown')
    assert [email.call_count, push.call_count] == [4, 4]

    # Per-printer maintenance_overdue: a different printer sends immediately within 24 h.
    _dispatch_case(review_db, 'maintenance_overdue', printer_id=9)
    _dispatch_case(review_db, 'maintenance_overdue', printer_id=10)
    assert [email.call_count, push.call_count] == [6, 6]

    # maintenance_task alerts keep the 5-minute claim and are not collapsed per printer.
    alert_dispatcher.dispatch_alert(
        review_db, AlertType.MAINTENANCE_OVERDUE, AlertSeverity.INFO,
        'Maintenance due soon: P1S-09', 'Task A due soon',
        printer_id=9, metadata={'kind': 'maintenance_task', 'stage': 'due_soon', 'task_id': 1},
        target_user_ids=[1])
    alert_dispatcher.dispatch_alert(
        review_db, AlertType.MAINTENANCE_OVERDUE, AlertSeverity.CRITICAL,
        'Maintenance overdue: P1S-09', 'Task A overdue',
        printer_id=9, metadata={'kind': 'maintenance_task', 'stage': 'overdue', 'task_id': 1},
        target_user_ids=[1])
    assert [email.call_count, push.call_count] == [8, 8]


def _enable_org_webhook(db, monkeypatch):
    from core.registry import registry
    from modules.organizations.services import OrgSettingsService

    db.execute(text("UPDATE groups SET settings_json=:settings WHERE id=1"),
               {'settings': '{"webhook_url":"https://org.example.test/hook"}'})
    db.commit()
    monkeypatch.setattr(registry, '_providers', registry.providers | {'OrgSettingsProvider': OrgSettingsService()})
    webhook = Mock(return_value=True)
    monkeypatch.setattr(alert_dispatcher, '_send_org_webhook', webhook)
    return webhook


@pytest.fixture(params=['orm', 'daemon'])
def dispatch_cycle(request):
    def dispatch(db, kind, *, reason='no_fit', job_id=13, printer_id=9, target_user_ids=(1,)):
        if kind == 'print_failed':
            args = (AlertType.PRINT_FAILED, AlertSeverity.CRITICAL, 'Print Failed', 'Extruder jam')
            if request.param == 'orm':
                return alert_dispatcher.dispatch_alert(db, *args, printer_id=printer_id, job_id=job_id, target_user_ids=list(target_user_ids))
            return alert_dispatch.dispatch_alert(*args, printer_id=printer_id, job_id=job_id)
        if request.param == 'orm':
            return _dispatch_case(db, kind, reason=reason, job_id=job_id, printer_id=printer_id,
                                  target_user_ids=target_user_ids)
        alert_dispatch.dispatch_alert(
            kind, 'warning', 'Alert title', 'Alert detail',
            job_id=job_id if kind.startswith('queue_') else None,
            printer_id=None if kind == 'queue_skipped' else printer_id, metadata={'reason': reason})
    return dispatch


def _quiet(monkeypatch):
    monkeypatch.setattr(quiet_hours, 'should_suppress_notification', lambda **_: True)
    monkeypatch.setattr(alert_dispatcher, 'should_suppress_notification', lambda **_: True)


@both_databases
@pytest.mark.parametrize('kind', ['queue_skipped', 'queue_failed_start', 'maintenance_overdue'])
def test_quiet_hours_in_app_off_email_on_dedupes_deferred_for_24h(native_engine, monkeypatch, kind, dispatch_cycle):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    email, push = _patch_delivery(monkeypatch, native_engine)
    _quiet(monkeypatch)
    with review_session(native_engine) as db:
        _set_prefs(db, 1, kind, in_app=False, email=True, push=False)

        for _ in range(3):
            dispatch_cycle(db, kind)

        assert [email.call_count, push.call_count] == [0, 0]
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 0
        assert db.scalar(text(
            "SELECT count(*) FROM quiet_hours_deferred_deliveries WHERE user_id=1 AND channel='email'"
        )) == 1
        assert db.scalars(text('SELECT channel FROM alert_send_claims')).all() == ['email']

        # Still inside 24 h: no additional deferred entry.
        db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-23 hours')}"))
        db.commit()
        dispatch_cycle(db, kind)
        assert db.scalar(text(
            "SELECT count(*) FROM quiet_hours_deferred_deliveries WHERE user_id=1 AND channel='email'"
        )) == 1

        # After 24 h: a new deferred entry is allowed.
        db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-25 hours')}"))
        db.commit()
        dispatch_cycle(db, kind)
        assert db.scalar(text(
            "SELECT count(*) FROM quiet_hours_deferred_deliveries WHERE user_id=1 AND channel='email'"
        )) == 2
        assert [email.call_count, push.call_count] == [0, 0]


@both_databases
@pytest.mark.parametrize('kind', ['queue_skipped', 'queue_failed_start'])
def test_shared_webhook_no_in_app_history_queue_24h_window(native_engine, monkeypatch, kind, dispatch_cycle):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    email, push = _patch_delivery(monkeypatch, native_engine)
    with review_session(native_engine) as db:
        webhook = _enable_org_webhook(db, monkeypatch)
        db.execute(text(
            "INSERT INTO jobs (id,model_id,item_name,status,submitted_by,charged_to_user_id,charged_to_org_id) "
            "VALUES (15,12,'Second Gear','submitted',1,1,1)"
        ))
        db.commit()
        _set_prefs(db, 1, kind, in_app=False, email=False, push=False)
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 0

        # Three scheduler cycles for the same job and reason -> one webhook call.
        for _ in range(3):
            dispatch_cycle(db, kind, job_id=13, reason='no_fit')
        assert webhook.call_count == 1
        assert [email.call_count, push.call_count] == [0, 0]

        # Different job -> its own call.
        dispatch_cycle(db, kind, job_id=15, reason='no_fit')
        assert webhook.call_count == 2

        # Different reason on the same job -> its own call.
        dispatch_cycle(db, kind, job_id=13, reason='material_mismatch')
        assert webhook.call_count == 3

        # Still inside 24 h on original job/reason -> blocked.
        db.execute(text(
            f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-23 hours')} "
            "WHERE key LIKE 'alert_webhook_claim:%'"
        ))
        db.commit()
        dispatch_cycle(db, kind, job_id=13, reason='no_fit')
        assert webhook.call_count == 3

        # After 24 h -> allowed again.
        db.execute(text(
            f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-25 hours')} "
            "WHERE key LIKE 'alert_webhook_claim:%'"
        ))
        db.commit()
        dispatch_cycle(db, kind, job_id=13, reason='no_fit')
        assert webhook.call_count == 4


@both_databases
def test_shared_webhook_no_in_app_history_maintenance_overdue_24h_window(native_engine, monkeypatch, dispatch_cycle):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    email, push = _patch_delivery(monkeypatch, native_engine)
    with review_session(native_engine) as db:
        webhook = _enable_org_webhook(db, monkeypatch)
        _set_prefs(db, 1, 'maintenance_overdue', in_app=False, email=False, push=False)
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 0

        # Three cycles for the same printer -> one webhook call.
        for _ in range(3):
            dispatch_cycle(db, 'maintenance_overdue', printer_id=9)
        assert webhook.call_count == 1
        assert [email.call_count, push.call_count] == [0, 0]

        # Different printer -> its own call.
        dispatch_cycle(db, 'maintenance_overdue', printer_id=10)
        assert webhook.call_count == 2

        # Still inside 24 h -> blocked.
        db.execute(text(
            f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-23 hours')} "
            "WHERE key LIKE 'alert_webhook_claim:%'"
        ))
        db.commit()
        dispatch_cycle(db, 'maintenance_overdue', printer_id=9)
        assert webhook.call_count == 2

        # After 24 h -> allowed again.
        db.execute(text(
            f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-25 hours')} "
            "WHERE key LIKE 'alert_webhook_claim:%'"
        ))
        db.commit()
        dispatch_cycle(db, 'maintenance_overdue', printer_id=9)
        assert webhook.call_count == 3


@both_databases
def test_other_alert_types_on_webhook_unchanged(native_engine, monkeypatch, dispatch_cycle):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    _patch_delivery(monkeypatch, native_engine)
    with review_session(native_engine) as db:
        webhook = _enable_org_webhook(db, monkeypatch)
        _set_prefs(db, 1, 'print_failed', in_app=False, email=False, push=False)

        for _ in range(3):
            dispatch_cycle(db, 'print_failed')

        assert webhook.call_count == 3
        assert db.scalar(text(
            "SELECT count(*) FROM system_config WHERE key LIKE 'alert_webhook_claim:%'"
        )) == 0


@both_databases
@pytest.mark.parametrize('kind', ['queue_skipped', 'maintenance_overdue'])
def test_quiet_hours_shared_webhook_deferred_once_per_24h(native_engine, monkeypatch, kind, dispatch_cycle):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    _patch_delivery(monkeypatch, native_engine)
    _quiet(monkeypatch)
    with review_session(native_engine) as db:
        webhook = _enable_org_webhook(db, monkeypatch)
        _set_prefs(db, 1, kind, in_app=False, email=False, push=False)

        for _ in range(3):
            dispatch_cycle(db, kind)

        webhook.assert_not_called()
        assert db.scalar(text(
            "SELECT count(*) FROM quiet_hours_deferred_deliveries WHERE channel='webhook'"
        )) == 1

        db.execute(text(
            f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-25 hours')} "
            "WHERE key LIKE 'alert_webhook_claim:%'"
        ))
        db.commit()
        dispatch_cycle(db, kind)
        assert db.scalar(text(
            "SELECT count(*) FROM quiet_hours_deferred_deliveries WHERE channel='webhook'"
        )) == 2


def test_webhook_claim_released_when_unconfigured_and_purged_after_24h(review_db, monkeypatch):
    from modules.notifications import send_claims
    _patch_delivery(monkeypatch, review_db.get_bind())
    _set_prefs(review_db, 1, 'queue_skipped', in_app=False, email=False, push=False)

    # No org webhook configured yet: claim is released so configuring one later still sends.
    _dispatch_case(review_db, 'queue_skipped', job_id=13, reason='no_fit')
    assert review_db.scalar(text(
        "SELECT count(*) FROM system_config WHERE key LIKE 'alert_webhook_claim:%'"
    )) == 0

    webhook = _enable_org_webhook(review_db, monkeypatch)
    _dispatch_case(review_db, 'queue_skipped', job_id=13, reason='no_fit')
    assert webhook.call_count == 1
    assert review_db.scalar(text(
        "SELECT count(*) FROM system_config WHERE key LIKE 'alert_webhook_claim:%'"
    )) == 1

    # Fresh claim is kept by purge; expired claim is removed.
    assert send_claims.purge(review_db) == 0
    review_db.execute(text(
        f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-25 hours')} "
        "WHERE key LIKE 'alert_webhook_claim:%'"
    ))
    review_db.commit()
    assert send_claims.purge(review_db) == 1
    assert review_db.scalar(text(
        "SELECT count(*) FROM system_config WHERE key LIKE 'alert_webhook_claim:%'"
    )) == 0


def test_maintenance_task_webhook_not_collapsed_per_printer(review_db, monkeypatch):
    _patch_delivery(monkeypatch, review_db.get_bind())
    webhook = _enable_org_webhook(review_db, monkeypatch)
    _set_prefs(review_db, 1, 'maintenance_overdue', in_app=False, email=False, push=False)

    alert_dispatcher.dispatch_alert(
        review_db, AlertType.MAINTENANCE_OVERDUE, AlertSeverity.INFO,
        'Maintenance due soon: P1S-09', 'Task A due soon',
        printer_id=9, metadata={'kind': 'maintenance_task', 'stage': 'due_soon', 'task_id': 1},
        target_user_ids=[1])
    alert_dispatcher.dispatch_alert(
        review_db, AlertType.MAINTENANCE_OVERDUE, AlertSeverity.CRITICAL,
        'Maintenance overdue: P1S-09', 'Task A overdue',
        printer_id=9, metadata={'kind': 'maintenance_task', 'stage': 'overdue', 'task_id': 1},
        target_user_ids=[1])

    assert webhook.call_count == 2
    assert review_db.scalar(text(
        "SELECT count(*) FROM system_config WHERE key LIKE 'alert_webhook_claim:%'"
    )) == 0




def test_daemon_shared_duplicate_leaves_webhook_available(review_db, monkeypatch):
    _patch_delivery(monkeypatch, review_db.get_bind())
    hook = _enable_org_webhook(review_db, monkeypatch)
    _set_prefs(review_db, 1, 'maintenance_overdue', in_app=True)
    args = ('maintenance_overdue', 'warning', 'Maintenance due', 'Service needed')
    alert_dispatch.dispatch_alert(*args, printer_id=9, webhook=False)
    _set_prefs(review_db, 1, 'maintenance_overdue', in_app=False, email=True)
    alert_dispatch.dispatch_alert(*args, printer_id=9)
    alert_dispatch.dispatch_alert(*args, printer_id=9)  # personal claim is now held, too
    hook.assert_not_called()
    assert review_db.scalar(text("SELECT count(*) FROM system_config WHERE key LIKE 'alert_webhook_claim:%'")) == 0

    review_db.execute(text(f"UPDATE alerts SET created_at={db_compat.sql.now_offset('-1 hour')}"))
    review_db.commit()
    alert_dispatch.dispatch_alert(*args, printer_id=9)
    hook.assert_called_once()


def test_unconfigured_webhook_never_attempts_claim(review_db, monkeypatch, dispatch_cycle):
    engine = review_db.get_bind()
    _patch_delivery(monkeypatch, engine)
    _set_prefs(review_db, 1, 'maintenance_overdue', in_app=False)
    attempted = []
    def observe(conn, cursor, statement, parameters, context, executemany):
        if 'INSERT INTO system_config' in statement and 'alert_webhook_claim:' in str(parameters):
            attempted.append(True)
    event.listen(engine, 'before_cursor_execute', observe)
    try:
        dispatch_cycle(review_db, 'maintenance_overdue')
    finally:
        event.remove(engine, 'before_cursor_execute', observe)
    assert not attempted


def test_quiet_hours_use_returned_channel_claims(review_db, monkeypatch, dispatch_cycle):
    _patch_delivery(monkeypatch, review_db.get_bind())
    _quiet(monkeypatch)
    _set_prefs(review_db, 1, 'queue_skipped', in_app=False, email=True, push=True)
    # Use the real claim decisions while isolating the caller from list mutation.
    from modules.notifications.send_claims import claim_recipients
    def without_mutating(db, in_app, emails, pushes, **alert):
        return claim_recipients(db, in_app, list(emails), list(pushes), **alert)
    monkeypatch.setattr(alert_dispatcher, 'claim_recipients', without_mutating)
    monkeypatch.setattr(alert_dispatch, 'claim_recipients', without_mutating)
    for _ in range(2):
        dispatch_cycle(review_db, 'queue_skipped')
    assert sorted(review_db.scalars(text(
        "SELECT channel FROM quiet_hours_deferred_deliveries WHERE user_id=1"
    ))) == ['email', 'push']


def test_changed_org_webhook_has_own_window(review_db, monkeypatch, dispatch_cycle):
    _patch_delivery(monkeypatch, review_db.get_bind())
    hook = _enable_org_webhook(review_db, monkeypatch)
    _set_prefs(review_db, 1, 'queue_skipped', in_app=False)
    dispatch_cycle(review_db, 'queue_skipped')
    review_db.execute(text("""UPDATE groups SET settings_json='{"webhook_url":"https://other.example.test"}' WHERE id=1"""))
    review_db.commit()
    for _ in range(2):
        dispatch_cycle(review_db, 'queue_skipped')
    assert [call.args[0] for call in hook.call_args_list] == ['https://org.example.test/hook', 'https://other.example.test']


def _queue_workers(monkeypatch):
    workers = []
    thread_module = Mock()
    thread_module.Thread.side_effect = lambda *, target, daemon: Mock(start=lambda: workers.append(target))
    for sender in (channels, alert_dispatcher):
        monkeypatch.setattr(sender, 'threading', thread_module)
    return workers


@pytest.mark.parametrize('failure', [TimeoutError(), 503])
def test_failed_org_post_retries_next_cycle(review_db, monkeypatch, dispatch_cycle, failure):
    real_sender = alert_dispatcher._send_org_webhook
    _patch_delivery(monkeypatch, review_db.get_bind())
    _enable_org_webhook(review_db, monkeypatch)
    monkeypatch.setattr(alert_dispatcher, '_send_org_webhook', real_sender)
    _set_prefs(review_db, 1, 'queue_skipped', in_app=False)
    workers = _queue_workers(monkeypatch)
    post = Mock(side_effect=[failure if isinstance(failure, Exception) else Mock(status_code=failure), Mock(status_code=204)])
    monkeypatch.setattr(alert_dispatcher, 'safe_post', post)
    dispatch_cycle(review_db, 'queue_skipped')
    dispatch_cycle(review_db, 'queue_skipped')  # in flight
    assert len(workers) == 1
    workers.pop()()
    dispatch_cycle(review_db, 'queue_skipped')
    assert len(workers) == 1
    workers.pop()()
    dispatch_cycle(review_db, 'queue_skipped')
    assert not workers
    assert post.call_count == 2


def _system_hook(db, hook_id):
    db.execute(text("INSERT INTO webhooks(id,name,url,webhook_type,is_enabled,alert_types) "
                    "VALUES(:id,'hook',:url,'generic',TRUE,:events)"),
               {'id': hook_id, 'url': f'https://hooks.example.test/{hook_id}', 'events': '["maintenance_overdue"]'})
    db.commit()


def test_system_webhooks_have_independent_windows_and_retries(review_db, monkeypatch, dispatch_cycle, pro_license):
    engine = review_db.get_bind()
    real_sender = channels.send_webhook
    _patch_delivery(monkeypatch, engine)
    monkeypatch.setattr(channels, 'send_webhook', real_sender)
    monkeypatch.setattr(channels, 'get_db', lambda: closing(engine.raw_connection()))
    review_db.execute(text("INSERT INTO printers(id,name,is_active) VALUES(11,'Unscoped',TRUE)"))
    _set_prefs(review_db, 1, 'maintenance_overdue', in_app=False)
    workers = _queue_workers(monkeypatch)
    first, second = 'https://hooks.example.test/1', 'https://hooks.example.test/2'
    responses = {first: iter([503, 503, 204]), second: iter([204])}
    post = Mock(side_effect=lambda url, **_: Mock(status_code=next(responses[url])))
    monkeypatch.setattr(channels, 'safe_post', post)
    _system_hook(review_db, 1)
    for cycle, expected in enumerate(([first], [first, second], [first], [])):
        if cycle == 1:
            _system_hook(review_db, 2)
        dispatch_cycle(review_db, 'maintenance_overdue', printer_id=11)
        # Both second-cycle workers start before either receiver responds.
        while workers:
            workers.pop()()
        assert sorted(call.args[0] for call in post.call_args_list) == expected
        post.reset_mock()


@pytest.mark.parametrize('system', [False, True], ids=['org', 'system'])
def test_quiet_webhook_digest_routes_each_alert_once_per_destination(review_db, monkeypatch, pro_license, system,
                                                                     dispatch_cycle):
    from datetime import datetime, timedelta, timezone
    from modules.notifications.deferred_deliveries import pending_for_window
    from modules.reporting import report_runner

    _patch_delivery(monkeypatch, review_db.get_bind())
    _quiet(monkeypatch)
    _set_prefs(review_db, 1, 'maintenance_overdue', in_app=False)
    if system:
        review_db.execute(text("INSERT INTO printers(id,name,is_active) VALUES(11,'Unscoped',TRUE)"))
        _system_hook(review_db, 1)
    else:
        _enable_org_webhook(review_db, monkeypatch)
    printer = 11 if system else 9
    dispatch_cycle(review_db, 'maintenance_overdue', printer_id=printer)
    if system:
        _system_hook(review_db, 2)
    else:
        review_db.execute(text("""UPDATE groups SET settings_json='{"webhook_url":"https://other.example.test"}' WHERE id=1"""))
        review_db.commit()
    dispatch_cycle(review_db, 'maintenance_overdue', printer_id=printer)
    end = datetime.now(timezone.utc) + timedelta(minutes=1)
    rows = pending_for_window(review_db, 'system', end - timedelta(hours=1), end, channels=('webhook',))
    assert len(rows) == 1
    post = Mock(return_value=True)
    monkeypatch.setattr(report_runner, '_deliver_digest_webhook', post)
    report_runner._deliver_webhook_digests(review_db, None, 'system', {}, rows)
    expected = ['https://hooks.example.test/1', 'https://hooks.example.test/2'] if system else ['https://other.example.test']
    assert [(call.args[0], len(call.args[2])) for call in post.call_args_list] == [(url, 1) for url in expected]


@pytest.mark.parametrize('system', [False, True], ids=['org', 'system'])
def test_configured_digest_url_receives_daily_alert(review_db, monkeypatch, pro_license, system, dispatch_cycle):
    from datetime import datetime, timedelta, timezone
    from modules.notifications.deferred_deliveries import pending_for_window
    from modules.reporting import report_runner

    _patch_delivery(monkeypatch, review_db.get_bind())
    _quiet(monkeypatch)
    if system:
        kind, printer, owner, scope = 'maintenance_overdue', 11, None, 'system'
        review_db.execute(text("INSERT INTO printers(id,name,is_active) VALUES(11,'Unscoped',TRUE)"))
        _system_hook(review_db, 1)
    else:
        kind, printer, owner, scope = 'queue_skipped', 9, 1, 'org:1'
        review_db.execute(text("UPDATE groups SET settings_json=:settings WHERE id=1"), {
            'settings': json.dumps({'quiet_hours_enabled': True, 'webhook_url': 'https://org.example.test/hook'})})
    _set_prefs(review_db, 1, kind, in_app=False)
    for _ in range(3):
        dispatch_cycle(review_db, kind, printer_id=printer)

    end = datetime.now(timezone.utc) + timedelta(minutes=1)
    rows = pending_for_window(review_db, scope, end - timedelta(hours=1), end, channels=('webhook',))
    assert len(rows) == 1
    assert review_db.execute(text(
        "SELECT outcome_reason FROM quiet_hours_deferred_deliveries WHERE id=:id"
    ), {'id': rows[0]['id']}).scalar_one() is None
    from tests.test_contracts.test_cert_E_notif_quiet import move_quiet_clock
    move_quiet_clock(monkeypatch, end.replace(hour=12))
    digest_url = 'https://digest.example.test/alerts'
    post = Mock(return_value=True)
    monkeypatch.setattr(report_runner, '_deliver_digest_webhook', post)
    report_runner._deliver_webhook_digests(review_db, owner, scope, {'webhook_url': digest_url}, rows)
    expected = [('https://hooks.example.test/1', [kind])] if system else []
    expected.append((digest_url, [kind]))
    assert [(call.args[0], [row['alert_type'] for row in call.args[2]]) for call in post.call_args_list] == expected
    assert review_db.scalar(text("SELECT state FROM quiet_hours_deferred_deliveries")) == 'sent'


def test_daily_digest_includes_both_in_app_and_external_only_channels(review_db, monkeypatch, dispatch_cycle):
    _patch_delivery(monkeypatch, review_db.get_bind())
    _quiet(monkeypatch)
    for uid in (1, 2):
        _set_prefs(review_db, uid, 'queue_skipped', in_app=uid == 1, email=True, push=True)
    dispatch_cycle(review_db, 'queue_skipped', target_user_ids=(1, 2))
    assert review_db.scalars(text('SELECT user_id FROM alerts')).all() == [1]
    assert review_db.execute(text(
        'SELECT user_id,channel FROM quiet_hours_deferred_deliveries ORDER BY user_id,channel'
    )).all() == [(1, 'email'), (1, 'push'), (2, 'email'), (2, 'push')]


def test_org_destination_identity_depends_on_server_key(monkeypatch):
    from core import auth
    from modules.notifications.deferred_deliveries import org_webhook_key

    url = 'https://org.example.test/hook'
    monkeypatch.setattr(auth, 'SECRET_KEY', 'first-test-key')
    first = org_webhook_key(url)
    assert first == org_webhook_key(url)
    monkeypatch.setattr(auth, 'SECRET_KEY', 'second-test-key')
    assert first != org_webhook_key(url)


@pytest.mark.parametrize('failure', ['raises', 'unchanged', 'empty'])
def test_unreadable_org_webhook_preserves_dispatch(review_db, monkeypatch, caplog, dispatch_cycle, failure):
    from core import crypto

    _patch_delivery(monkeypatch, review_db.get_bind())
    webhook = _enable_org_webhook(review_db, monkeypatch)
    ciphertext = 'gAAAAA' + 'x' * 60
    review_db.execute(text("UPDATE groups SET settings_json=:settings WHERE id=1"),
                      {'settings': json.dumps({'webhook_url': ciphertext})})
    _set_prefs(review_db, 1, 'queue_skipped', in_app=True)
    decrypt = Mock(side_effect=ValueError(ciphertext)) if failure == 'raises' else Mock(
        return_value=ciphertext if failure == 'unchanged' else None)
    monkeypatch.setattr(crypto, 'decrypt', decrypt)
    dispatch_cycle(review_db, 'queue_skipped')
    assert review_db.scalars(text('SELECT user_id FROM alerts')).all() == [1]
    webhook.assert_not_called()
    assert review_db.scalar(text("SELECT count(*) FROM system_config WHERE key LIKE 'alert_webhook_claim:%'")) == 0
    warnings = [r.getMessage() for r in caplog.records if r.levelname == 'WARNING' and 'webhook' in r.getMessage().lower()]
    assert len(warnings) == 1
    assert ciphertext not in caplog.text


@pytest.mark.parametrize('kind', ['telegram', 'pushover', 'whatsapp'])
def test_malformed_global_webhook_warns_and_releases_claim(review_db, monkeypatch, caplog, pro_license, kind):
    engine = review_db.get_bind()
    real_sender = channels.send_webhook
    _patch_delivery(monkeypatch, engine)
    monkeypatch.setattr(channels, 'send_webhook', real_sender)
    monkeypatch.setattr(channels, 'get_db', lambda: closing(engine.raw_connection()))
    review_db.execute(text("INSERT INTO printers(id,name,is_active) VALUES(11,'Unscoped',TRUE)"))
    _system_hook(review_db, 1)
    raw = 'synthetic-invalid-configuration'
    review_db.execute(text('UPDATE webhooks SET webhook_type=:kind,url=:raw WHERE id=1'), {'kind': kind, 'raw': raw})
    _set_prefs(review_db, 1, 'maintenance_overdue', in_app=False)
    workers = _queue_workers(monkeypatch)
    post = Mock()
    monkeypatch.setattr(channels, 'trusted_post', post)
    _dispatch_case(review_db, 'maintenance_overdue', printer_id=11)
    for worker in workers:
        worker()
    post.assert_not_called()
    assert review_db.scalar(text("SELECT count(*) FROM system_config WHERE key LIKE 'alert_webhook_claim:%'")) == 0
    assert any(r.levelname == 'WARNING' and kind in r.getMessage() for r in caplog.records)
    assert raw not in caplog.text


def test_queued_webhook_workers_leave_threading_intact(monkeypatch):
    original = threading.Thread
    _queue_workers(monkeypatch)
    assert threading.Thread is original
