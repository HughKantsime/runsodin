"""External-only preferences use the same five-minute window across dispatchers."""
import pytest
from sqlalchemy import text

from core.base import AlertSeverity, AlertType
from modules.notifications import alert_dispatch, alert_dispatcher, channels, quiet_hours
from modules.notifications.models import AlertPreference
from tests.test_contracts.test_cert_E_notif_postgres import pg_engine
from tests.test_contracts.test_education_review_workflow import review_db


@pytest.fixture
def delivery(review_db, monkeypatch):
    calls = []
    quiet = [False]
    monkeypatch.setattr(alert_dispatch, 'engine', review_db.get_bind())
    for module in (quiet_hours, alert_dispatcher):
        monkeypatch.setattr(module, 'should_suppress_notification', lambda **_: quiet[0])
    monkeypatch.setattr(channels, 'send_email', lambda uid, *a, **kw: calls.append((uid, 'email')))
    monkeypatch.setattr(channels, 'send_push_notification', lambda uid, *a, **kw: calls.append((uid, 'push')))
    monkeypatch.setattr(alert_dispatcher, '_deliver_email', lambda db, uid, *a: calls.append((uid, 'email')))
    monkeypatch.setattr(alert_dispatcher, '_deliver_browser_push', lambda db, uid, *a: calls.append((uid, 'push')))
    monkeypatch.setattr(channels, 'send_webhook', lambda *a, **kw: None)
    monkeypatch.setattr(alert_dispatcher, '_send_org_webhook', lambda *a, **kw: None)

    def send(path, kind):
        if path == 'daemon':
            alert_dispatch.dispatch_alert(kind.value, 'warning', 'Check the printer', 'A test fault', printer_id=9)
        else:
            alert_dispatcher.dispatch_alert(review_db, kind, AlertSeverity.WARNING, 'Check the printer',
                                           'A test fault', printer_id=9)
    return send, calls, quiet


def preference(db, kind, uid, channel, in_app=False):
    db.add(AlertPreference(user_id=uid, alert_type=kind, in_app=in_app, email=channel == 'email',
                           browser_push=channel == 'push'))
    db.commit()


def age_receipts(db, minutes):
    db.execute(text("UPDATE quiet_hours_deferred_deliveries SET created_at=datetime('now', :age)"),
               {'age': f'-{minutes} minutes'})
    db.commit()


@pytest.mark.parametrize('path', ['daemon', 'orm'])
@pytest.mark.parametrize('channel', ['email', 'push'])
@pytest.mark.parametrize('kind', [AlertType.SPAGHETTI_DETECTED, AlertType.PRINT_COMPLETE,
                                  AlertType.MAINTENANCE_OVERDUE, AlertType.PRINTER_ERROR])
def test_one_channel_delivery_until_window_expires(review_db, delivery, path, channel, kind):
    send, calls, _ = delivery
    preference(review_db, kind, 3, channel)
    send(path, kind)
    age_receipts(review_db, 1)
    send(path, kind)
    assert calls.count((3, channel)) == 1
    age_receipts(review_db, 6)
    send(path, kind)
    assert calls.count((3, channel)) == 2
    assert review_db.execute(text('SELECT COUNT(*) FROM alerts WHERE user_id=3')).scalar_one() == 0


@pytest.mark.parametrize('first,second', [('email', 'push'), ('push', 'email')])
def test_new_channel_and_recipient_survive_another_users_in_app_duplicate(review_db, delivery, first, second):
    send, calls, _ = delivery
    kind = AlertType.SPAGHETTI_DETECTED
    preference(review_db, kind, 1, first, in_app=True)
    preference(review_db, kind, 3, first)
    send('daemon', kind)
    review_db.execute(text('UPDATE alert_preferences SET email=1,browser_push=1 WHERE user_id=3'))
    preference(review_db, kind, 2, first)
    send('daemon', kind)
    send('orm', kind)
    assert calls.count((3, first)) == calls.count((3, second)) == calls.count((2, first)) == 1
    # ORM vision alerts have always created a new in-app row. The daemon suppresses the repeat.
    assert calls.count((1, first)) == 2
    assert review_db.execute(text('SELECT COUNT(*) FROM alerts WHERE user_id=1')).scalar_one() == 2


@pytest.mark.parametrize('channel', ['email', 'push'])
def test_quiet_hours_record_one_pending_delivery_across_dispatchers(review_db, delivery, channel):
    send, calls, quiet = delivery
    kind = AlertType.JOB_APPROVED
    preference(review_db, kind, 3, channel)
    quiet[0] = True
    send('orm', kind)
    age_receipts(review_db, 1)
    send('daemon', kind)
    quiet[0] = False
    send('orm', kind)
    assert calls == []
    assert review_db.execute(text('SELECT user_id,channel,state FROM quiet_hours_deferred_deliveries')).all() == [
        (3, channel, 'pending')]


@pytest.mark.parametrize('database', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)])
def test_concurrent_channel_claims_and_rollback(request, database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy.orm import Session
    from core.alert_preferences import seed_attention_preferences

    engine = (request.getfixturevalue('pg_engine') if database == 'postgresql'
              else request.getfixturevalue('review_db').get_bind())
    kind = AlertType.FIRST_LAYER_ISSUE
    monkeypatch.setattr(alert_dispatcher, 'should_suppress_notification', lambda **_: False)

    def stage(db):
        plan = alert_dispatcher.stage_alert(db, kind, AlertSeverity.WARNING, 'Check the first layer',
                                            target_user_ids=[3])
        return plan.email_users

    with Session(engine) as db:
        seed_attention_preferences(db)
        preference(db, kind, 3, 'email')
        assert stage(db) == (3,)
        db.rollback()

    barrier = Barrier(2)
    def claim(_):
        with Session(engine) as db:
            barrier.wait(timeout=5)
            recipients = stage(db)
            db.commit()
            return recipients

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(claim, range(2))) == [(), (3,)]
