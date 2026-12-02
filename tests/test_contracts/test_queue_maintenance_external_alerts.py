"""B184: queue and maintenance alerts with in-app OFF use 24 h send claims, not old unread rows."""
from unittest.mock import Mock

import pytest
from sqlalchemy import text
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


@both_databases
@pytest.mark.parametrize('kind', ['queue_skipped', 'queue_failed_start', 'maintenance_overdue'])
def test_quiet_hours_in_app_off_email_on_dedupes_deferred_for_24h(native_engine, monkeypatch, kind):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    email, push = _patch_delivery(monkeypatch, native_engine)
    monkeypatch.setattr(alert_dispatcher, 'should_suppress_notification', lambda **_: True)
    with review_session(native_engine) as db:
        _set_prefs(db, 1, kind, in_app=False, email=True, push=False)

        for _ in range(3):
            _dispatch_case(db, kind)

        assert [email.call_count, push.call_count] == [0, 0]
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 0
        assert db.scalar(text(
            "SELECT count(*) FROM quiet_hours_deferred_deliveries WHERE user_id=1 AND channel='email'"
        )) == 1
        assert db.scalars(text('SELECT channel FROM alert_send_claims')).all() == ['email']

        # Still inside 24 h: no additional deferred entry.
        db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-23 hours')}"))
        db.commit()
        _dispatch_case(db, kind)
        assert db.scalar(text(
            "SELECT count(*) FROM quiet_hours_deferred_deliveries WHERE user_id=1 AND channel='email'"
        )) == 1

        # After 24 h: a new deferred entry is allowed.
        db.execute(text(f"UPDATE alert_send_claims SET claimed_at={db_compat.sql.now_offset('-25 hours')}"))
        db.commit()
        _dispatch_case(db, kind)
        assert db.scalar(text(
            "SELECT count(*) FROM quiet_hours_deferred_deliveries WHERE user_id=1 AND channel='email'"
        )) == 2
        assert [email.call_count, push.call_count] == [0, 0]


@both_databases
@pytest.mark.parametrize('kind', ['queue_skipped', 'queue_failed_start'])
def test_shared_webhook_no_in_app_history_queue_24h_window(native_engine, monkeypatch, kind):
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
            _dispatch_case(db, kind, job_id=13, reason='no_fit')
        assert webhook.call_count == 1
        assert [email.call_count, push.call_count] == [0, 0]

        # Different job -> its own call.
        _dispatch_case(db, kind, job_id=15, reason='no_fit')
        assert webhook.call_count == 2

        # Different reason on the same job -> its own call.
        _dispatch_case(db, kind, job_id=13, reason='material_mismatch')
        assert webhook.call_count == 3

        # Still inside 24 h on original job/reason -> blocked.
        db.execute(text(
            f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-23 hours')} "
            "WHERE key LIKE 'alert_webhook_claim:%'"
        ))
        db.commit()
        _dispatch_case(db, kind, job_id=13, reason='no_fit')
        assert webhook.call_count == 3

        # After 24 h -> allowed again.
        db.execute(text(
            f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-25 hours')} "
            "WHERE key LIKE 'alert_webhook_claim:%'"
        ))
        db.commit()
        _dispatch_case(db, kind, job_id=13, reason='no_fit')
        assert webhook.call_count == 4


@both_databases
def test_shared_webhook_no_in_app_history_maintenance_overdue_24h_window(native_engine, monkeypatch):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    email, push = _patch_delivery(monkeypatch, native_engine)
    with review_session(native_engine) as db:
        webhook = _enable_org_webhook(db, monkeypatch)
        _set_prefs(db, 1, 'maintenance_overdue', in_app=False, email=False, push=False)
        assert db.scalar(text('SELECT count(*) FROM alerts')) == 0

        # Three cycles for the same printer -> one webhook call.
        for _ in range(3):
            _dispatch_case(db, 'maintenance_overdue', printer_id=9)
        assert webhook.call_count == 1
        assert [email.call_count, push.call_count] == [0, 0]

        # Different printer -> its own call.
        _dispatch_case(db, 'maintenance_overdue', printer_id=10)
        assert webhook.call_count == 2

        # Still inside 24 h -> blocked.
        db.execute(text(
            f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-23 hours')} "
            "WHERE key LIKE 'alert_webhook_claim:%'"
        ))
        db.commit()
        _dispatch_case(db, 'maintenance_overdue', printer_id=9)
        assert webhook.call_count == 2

        # After 24 h -> allowed again.
        db.execute(text(
            f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-25 hours')} "
            "WHERE key LIKE 'alert_webhook_claim:%'"
        ))
        db.commit()
        _dispatch_case(db, 'maintenance_overdue', printer_id=9)
        assert webhook.call_count == 3


@both_databases
def test_other_alert_types_on_webhook_unchanged(native_engine, monkeypatch):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    _patch_delivery(monkeypatch, native_engine)
    with review_session(native_engine) as db:
        webhook = _enable_org_webhook(db, monkeypatch)
        _set_prefs(db, 1, 'print_failed', in_app=False, email=False, push=False)

        for _ in range(3):
            alert_dispatcher.dispatch_alert(
                db, AlertType.PRINT_FAILED, AlertSeverity.CRITICAL,
                'Print Failed', 'Extruder jam', printer_id=9, job_id=13, target_user_ids=[1])

        assert webhook.call_count == 3
        assert db.scalar(text(
            "SELECT count(*) FROM system_config WHERE key LIKE 'alert_webhook_claim:%'"
        )) == 0


@both_databases
@pytest.mark.parametrize('kind', ['queue_skipped', 'maintenance_overdue'])
def test_quiet_hours_shared_webhook_deferred_once_per_24h(native_engine, monkeypatch, kind):
    monkeypatch.setattr(db_compat, 'IS_SQLITE', native_engine.dialect.name == 'sqlite')
    _patch_delivery(monkeypatch, native_engine)
    monkeypatch.setattr(alert_dispatcher, 'should_suppress_notification', lambda **_: True)
    with review_session(native_engine) as db:
        webhook = _enable_org_webhook(db, monkeypatch)
        _set_prefs(db, 1, kind, in_app=False, email=False, push=False)

        for _ in range(3):
            _dispatch_case(db, kind)

        webhook.assert_not_called()
        assert db.scalar(text(
            "SELECT count(*) FROM quiet_hours_deferred_deliveries WHERE channel='webhook'"
        )) == 1

        db.execute(text(
            f"UPDATE system_config SET updated_at={db_compat.sql.now_offset('-25 hours')} "
            "WHERE key LIKE 'alert_webhook_claim:%'"
        ))
        db.commit()
        _dispatch_case(db, kind)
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


