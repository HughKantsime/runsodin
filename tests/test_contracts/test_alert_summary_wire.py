"""Signed authenticated alert summary contract, isolated synthetic records."""
import asyncio

from sqlalchemy import text
from sqlalchemy.orm import Session
from tests.test_contracts.test_cert_E_notif_postgres import pg_engine
from tests.test_contracts.test_api_token_delegation_behavior import token_client, review_db
import pytest

# Exercises Pro/Enterprise-gated routes (cert-fix-G tier gates): run under a real signed license.
pytestmark = pytest.mark.usefixtures("pro_license")


def test_alert_summary_counts_only_current_principal_active_categories(token_client, review_db):
    from core.auth import create_access_token
    from modules.notifications.routes import alerts
    client, _ = token_client
    client.app.include_router(alerts.router)
    review_db.execute(text("DELETE FROM alerts"))
    for user, kind, read, dismissed in [(3,'print_failed',False,False),(3,'spool_low',False,False),(3,'maintenance_overdue',False,False),(3,'print_failed',True,False),(3,'print_failed',False,True),(1,'print_failed',False,False)]:
        review_db.execute(text("INSERT INTO alerts(user_id,alert_type,severity,title,is_read,is_dismissed) VALUES(:user,:kind,'warning','Synthetic owned summary',:read,:dismissed)"), dict(user=user,kind=kind,read=read,dismissed=dismissed))
    review_db.commit()
    response = client.get('/alerts/summary', headers={'Authorization':'Bearer '+create_access_token(data={'sub':'admin'})})
    assert response.status_code == 200
    assert response.json() == {'print_paused':0,'print_failed':1,'spool_low':1,'maintenance_overdue':1,'total':3}

    unread = client.get('/alerts/unread-count', headers={'Authorization':'Bearer '+create_access_token(data={'sub':'admin'})})
    assert unread.status_code == 200
    # Consistent with the summary and the default alert list: the dismissed (unread) row is not counted.
    assert unread.json() == {'unread_count':3}


@pytest.mark.parametrize('database', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)])
def test_database_alerts_stay_in_bell_but_do_not_count_as_maintenance(request, database):
    from modules.notifications.models import Alert
    from modules.notifications.routes.alerts import get_alert_summary, get_unread_count

    engine = (request.getfixturevalue('pg_engine') if database == 'postgresql'
              else request.getfixturevalue('review_db').get_bind())
    admin = {'id': 3, 'role': 'admin'}
    with Session(engine) as db:
        for metadata in ({'kind': 'maintenance_task'}, None, {'kind': 'backup_failed'}, {'kind': 'database_integrity'}, {'kind': 'disk_space_low'}):
            db.execute(Alert.__table__.insert().values(
                user_id=admin['id'], alert_type='maintenance_overdue', severity='warning',
                title='Synthetic alert', metadata_json=metadata))
        db.execute(Alert.__table__.insert().values(
            user_id=admin['id'], alert_type='system', severity='critical',
            title='Low disk space', metadata_json={'kind': 'disk_space_low'}))
        if database == 'sqlite':
            # PostgreSQL enforces lowercase labels on the native public.alerttype enum;
            # legacy upper-case rows exist only in upgraded SQLite databases.
            db.execute(text(
                "INSERT INTO alerts(user_id,alert_type,severity,title,is_read,is_dismissed) "
                "VALUES(:user,'MAINTENANCE_OVERDUE','warning','Synthetic legacy maintenance',:read,:dismissed)"
            ), dict(user=admin['id'], read=False, dismissed=False))
        summary = asyncio.run(get_alert_summary(admin, db))
        expected_maint = 3 if database == 'sqlite' else 2
        expected_unread = 7 if database == 'sqlite' else 6
        assert summary.model_dump() == {
            'print_paused': 0, 'print_failed': 0, 'spool_low': 0,
            'maintenance_overdue': expected_maint, 'total': expected_maint,
        }
        assert asyncio.run(get_unread_count(admin, db)) == {'unread_count': expected_unread}


def test_alert_summary_counts_legacy_uppercase_alert_types(review_db):
    from modules.notifications.routes.alerts import get_alert_summary, get_unread_count

    admin = {'id': 3, 'role': 'admin'}
    review_db.execute(text("DELETE FROM alerts"))
    for kind in ('PRINT_FAILED', 'SPOOL_LOW'):
        review_db.execute(text(
            "INSERT INTO alerts(user_id,alert_type,severity,title,is_read,is_dismissed) "
            "VALUES(:user,:kind,'warning','Synthetic legacy summary',:read,:dismissed)"
        ), dict(user=admin['id'], kind=kind, read=False, dismissed=False))
    review_db.commit()
    summary = asyncio.run(get_alert_summary(admin, review_db))
    assert summary.model_dump() == {'print_paused': 0, 'print_failed': 1, 'spool_low': 1, 'maintenance_overdue': 0, 'total': 2}
    assert asyncio.run(get_unread_count(admin, review_db)) == {'unread_count': 2}


def test_list_alerts_filters_include_legacy_uppercase_rows_and_reject_unknown(token_client, review_db):
    from core.auth import create_access_token
    from modules.notifications.routes import alerts

    client, _ = token_client
    client.app.include_router(alerts.router)
    headers = {'Authorization': 'Bearer ' + create_access_token(data={'sub': 'admin'})}
    review_db.execute(text("DELETE FROM alerts"))
    # PostgreSQL enforces lowercase labels on native public.alerttype and public.alertseverity
    # enums; legacy upper-case rows exist only in upgraded SQLite databases.
    for kind, severity, title in (
        ('maintenance_overdue', 'warning', 'Lowercase maintenance warning'),
        ('MAINTENANCE_OVERDUE', 'WARNING', 'Uppercase maintenance warning'),
        ('print_failed', 'critical', 'Lowercase failed critical'),
        ('PRINT_FAILED', 'CRITICAL', 'Uppercase failed critical'),
    ):
        review_db.execute(text(
            "INSERT INTO alerts(user_id,alert_type,severity,title,is_read,is_dismissed) "
            "VALUES(3,:kind,:severity,:title,0,0)"
        ), dict(kind=kind, severity=severity, title=title))
    review_db.commit()

    by_type = client.get('/alerts?alert_type=maintenance_overdue', headers=headers)
    assert by_type.status_code == 200
    assert {row['title'] for row in by_type.json()} == {
        'Lowercase maintenance warning',
        'Uppercase maintenance warning',
    }
    assert all(row['alert_type'] == 'maintenance_overdue' for row in by_type.json())

    by_severity = client.get('/alerts?severity=warning', headers=headers)
    assert by_severity.status_code == 200
    assert {row['title'] for row in by_severity.json()} == {
        'Lowercase maintenance warning',
        'Uppercase maintenance warning',
    }
    assert all(row['severity'] == 'warning' for row in by_severity.json())

    assert client.get('/alerts?alert_type=not_a_real_type', headers=headers).status_code == 422
    assert client.get('/alerts?severity=not_a_real_severity', headers=headers).status_code == 422


def test_admin_alert_producer_rejects_unknown_kind(review_db):
    from modules.system.backup_failure_alerts import stage_admin_alert

    with pytest.raises(ValueError, match='Unknown administrator database alert kind'):
        stage_admin_alert(review_db, 'Synthetic alert', '', {'kind': 'unknown'}, [3])


def test_analytics_producer_retains_zero_success_rate(token_client, review_db):
    from core.auth import create_access_token
    from modules.reporting.routes import analytics
    client, _ = token_client
    client.app.include_router(analytics.router)
    review_db.execute(text("INSERT INTO jobs(item_name,status,quantity,printer_id,charged_to_org_id,created_at) VALUES('Synthetic failed printer','failed',1,9,1,CURRENT_TIMESTAMP)"))
    review_db.commit()
    response = client.get('/analytics', headers={'Authorization':'Bearer '+create_access_token(data={'sub':'admin'})})
    assert response.status_code == 200
    row = next(row for row in response.json()['printer_stats'] if row['id']==9)
    assert row['success_rate']==0 and row['failed_jobs']==1


def test_analytics_daily_money_is_unknown_not_zero_for_unpriced_jobs(token_client, review_db):
    from core.auth import create_access_token
    from modules.reporting.routes import analytics
    client, _ = token_client
    client.app.include_router(analytics.router)
    review_db.execute(text("INSERT INTO jobs(item_name,status,quantity,charged_to_org_id,created_at) VALUES('Synthetic daily activity','completed',1,1,CURRENT_TIMESTAMP)"))
    review_db.commit()
    response = client.get('/analytics', headers={'Authorization':'Bearer '+create_access_token(data={'sub':'admin'})})
    assert response.status_code == 200
    daily = response.json()['jobs_by_date']
    assert daily
    assert all(set(row)=={'created','completed','revenue','cost'} for row in daily.values())
    # The completed job has no price, model or cost: its day's money is unknown, never a fabricated 0.
    priced_days = [row for row in daily.values() if row['completed']]
    assert priced_days and all(row['revenue'] is None and row['cost'] is None for row in priced_days)
