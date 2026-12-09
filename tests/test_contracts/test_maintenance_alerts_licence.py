"""B218: maintenance alerts run only while the licence has the maintenance feature.

Records stay on every tier (keep_existing_records): raised alerts stay listed, the
remembered stage is untouched, and a renewed licence picks up from the kept state.
"""
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_maintenance_behavior import maintenance_client
from tests.test_contracts.test_maintenance_notifications import _alerts, _hours

SKIP_LOG = "Maintenance alerts skipped: the licence does not include the maintenance feature"


@pytest.fixture
def run_pass(review_db, tmp_path, monkeypatch, tier_license):
    """One hourly pass under whatever licence tier_license last installed (none: Community)."""
    from modules.notifications import alert_dispatcher
    from modules.system import maintenance_alerts
    monkeypatch.setattr(maintenance_alerts, 'LOCK_PATH', tmp_path / 'maintenance.lock')
    monkeypatch.setattr(maintenance_alerts, '_unlicensed_skip_logged', False)
    delivered = []
    monkeypatch.setattr(alert_dispatcher, 'deliver_staged_alert', lambda db, plan: delivered.append(plan))
    monkeypatch.setattr(alert_dispatcher, 'should_suppress_notification', lambda org_id=None, db=None: False)

    def run():
        return maintenance_alerts.check_maintenance(session_factory=lambda: Session(review_db.get_bind()))
    run.delivered = delivered
    return run


def _raw_state(review_db):
    review_db.commit()
    return review_db.execute(text("SELECT value FROM system_config WHERE key='maintenance_alert_state'")).scalar()


def _stage_of(review_db, key):
    import json
    raw = _raw_state(review_db)
    return (json.loads(raw) if isinstance(raw, str) else raw or {}).get(key)


def test_community_pass_raises_nothing_and_leaves_state_byte_identical(maintenance_client, review_db, run_pass, tier_license):
    client, _ = maintenance_client
    tier_license(None)
    assert client.delete('/api/v1/maintenance/tasks/101').status_code in (200, 204)
    _hours(review_db, 2100)                     # past the 2000-hour default task
    # A kept state from before (stage and service marker) that a licensed pass would alert past.
    review_db.execute(text("INSERT INTO system_config(key,value) VALUES('maintenance_alert_state',"
                           "'{\"9:default\": \"ok\", \"svc:9:default\": \"\"}')"))
    review_db.commit()
    before = _raw_state(review_db)

    assert run_pass() == {"raised": 0}
    assert _alerts(review_db) == [] and run_pass.delivered == []
    assert _raw_state(review_db) == before


def test_community_pass_on_a_fresh_install_writes_no_state(maintenance_client, review_db, run_pass, tier_license):
    client, _ = maintenance_client
    tier_license(None)
    deleted = client.delete('/api/v1/maintenance/tasks/101')    # DELETE stays open on every tier
    assert deleted.status_code in (200, 204), deleted.text
    assert review_db.execute(text('SELECT 1 FROM maintenance_tasks WHERE id = 101')).first() is None
    _hours(review_db, 2100)
    run_pass()
    assert _alerts(review_db) == [] and run_pass.delivered == []
    assert _raw_state(review_db) is None


def test_lapsed_licence_raises_nothing_and_earlier_alert_stays_listed(maintenance_client, review_db, run_pass, tier_license):
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.notifications.routes.alerts import router as alerts_router

    tier_license("pro")
    _hours(review_db, 95)
    run_pass()                                  # first run noted while ok
    _hours(review_db, 99)                       # due soon while licensed: alerted
    run_pass()
    earlier = _alerts(review_db)
    assert earlier and {a['meta']['stage'] for a in earlier} == {'due_soon'}
    recipient = earlier[0]['user_id']

    _hours(review_db, 130)                      # the task is overdue...
    tier_license(None)                          # ...and the licence has lapsed: Community
    state_before = _raw_state(review_db)
    run_pass()
    assert _alerts(review_db) == earlier
    assert _raw_state(review_db) == state_before

    app = FastAPI()
    app.include_router(alerts_router, prefix='/api/v1')

    def request_db():
        with Session(review_db.get_bind()) as db:
            yield db
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: {'id': recipient, 'group_id': 1, 'role': 'admin', 'is_active': True}
    response = TestClient(app, raise_server_exceptions=False).get('/api/v1/alerts', params={'alert_type': 'maintenance_overdue'})
    assert response.status_code == 200, response.text
    listed = [a for a in response.json() if a.get('printer_id') == 9]
    assert len(listed) == sum(1 for a in earlier if a['user_id'] == recipient)


def test_lapse_then_renew_alerts_once_at_the_current_stage(maintenance_client, review_db, run_pass, tier_license):
    tier_license("pro")
    _hours(review_db, 95)
    run_pass()
    _hours(review_db, 99)                       # due soon while licensed
    run_pass()
    soon = _alerts(review_db)
    assert soon and {a['meta']['stage'] for a in soon} == {'due_soon'}
    assert _stage_of(review_db, '9:101') == 'due_soon'
    delivered_soon = len(run_pass.delivered)

    tier_license(None)                          # lapsed
    _hours(review_db, 101)                      # overdue while unlicensed
    run_pass(); run_pass()
    assert _alerts(review_db) == soon
    assert _stage_of(review_db, '9:101') == 'due_soon'
    assert len(run_pass.delivered) == delivered_soon

    tier_license("pro")                         # renewed
    assert run_pass() == {"raised": 1}
    alerts = _alerts(review_db)
    overdue = [a for a in alerts if a['meta']['stage'] == 'overdue']
    assert len(overdue) == len(soon)            # one overdue alert (one row per recipient)
    assert len({a['user_id'] for a in overdue}) == len(overdue)
    assert len(alerts) == len(soon) + len(overdue)
    assert len(run_pass.delivered) == delivered_soon + 1
    assert _stage_of(review_db, '9:101') == 'overdue'

    assert run_pass() == {"raised": 0}          # next licensed pass: nothing new
    assert len(_alerts(review_db)) == len(alerts)


def test_skip_is_logged_once_across_unlicensed_passes(maintenance_client, review_db, run_pass, tier_license, caplog):
    tier_license(None)
    _hours(review_db, 101)
    with caplog.at_level(logging.INFO, logger='odin.maintenance_alerts'):
        run_pass()
        run_pass()
    assert [r.getMessage() for r in caplog.records if r.name == 'odin.maintenance_alerts'].count(SKIP_LOG) == 1
    assert _alerts(review_db) == []
