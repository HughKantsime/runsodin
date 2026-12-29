"""Exercise the maintenance CSV and the history list against the same tenant data."""
import csv
import io

import pytest
from sqlalchemy import text

from core.models import AuditLog
from tests.test_contracts.test_maintenance_behavior import maintenance_client, review_db

PATH = "/api/v1/export/maintenance-logs"


@pytest.fixture
def history(maintenance_client, review_db, pro_license):
    from modules.reporting.routes import exports

    client, user = maintenance_client
    client.app.include_router(exports.router, prefix="/api/v1")
    user.update(role="operator", _token_scopes=["read"])
    review_db.execute(text("UPDATE printers SET name='@West' WHERE id=9"))
    review_db.execute(text("UPDATE maintenance_logs SET performed_at='2026-03-01 12:00:00'"))
    review_db.execute(text("""
        INSERT INTO maintenance_logs (printer_id, performed_at, task_name, performed_by, notes,
            cost, downtime_minutes, print_hours_at_service, print_count_at_service, filament_g_at_service)
        VALUES (9, '2026-03-02 00:00:00', 'Clean', NULL, NULL, 0, 0, NULL, NULL, NULL),
               (9, '2026-03-02 23:59:59.999999', '+Adjust', '-Alex', '=1+1', 2.5, 12, 123.5, 0, 100.5),
               (9, '2026-03-03 00:00:00', 'Inspect', NULL, NULL, 0, 0, 0, 0, 0),
               (10, '2026-03-02 12:00:00', 'Check belts', NULL, NULL, 0, 0, 0, 0, 0)
    """))
    review_db.commit()
    return client, user


def download(client, **params):
    response = client.get(PATH, params=params)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == "attachment; filename=maintenance_log_export.csv"
    return list(csv.reader(io.StringIO(response.text)))


def test_filtered_csv_and_audit(history, review_db):
    client, _ = history
    filters = dict(printer_id=9, date_from="2026-03-02", date_to="2026-03-02")
    assert download(client, **filters) == [
        ["Performed At", "Printer", "Printer ID", "Task", "Performed By", "Notes", "Cost",
         "Downtime (min)", "Print Hours At Service", "Print Count At Service", "Filament At Service (g)"],
        ["2026-03-02T23:59:59.999999", "'@West", "9", "'+Adjust", "'-Alex", "'=1+1",
         "2.5", "12", "123.5", "0", "100.5"],
        ["2026-03-02T00:00:00", "'@West", "9", "Clean", "", "", "0.0", "0", "", "", ""],
    ]
    event = review_db.query(AuditLog).filter_by(action="export.downloaded").one()
    assert event.details == {"export": "maintenance-logs", "filters": filters, "_writer": "system"}


def test_csv_matches_visible_printers_including_shared(history):
    client, user = history
    for role, group, expected in [
        ("operator", 1, {9, 10, 12}), ("operator", None, {12}),
        ("admin", 1, {9, 10, 12}), ("admin", None, {9, 10, 11, 12}),
    ]:
        user.update(role=role, group_id=group)
        logs = client.get("/api/v1/maintenance/logs").json()
        assert {int(row[2]) for row in download(client)[1:]} == {log["printer_id"] for log in logs} == expected
        if 11 not in expected:
            assert download(client, printer_id=11)[1:] == []


def test_export_continues_past_history_limit(history, review_db):
    client, _ = history
    review_db.execute(text("INSERT INTO maintenance_logs (printer_id, task_name, performed_at) "
                           "VALUES (10, :task, '2026-02-01 00:00:00')"),
                      [{"task": f"Task {i}"} for i in range(201)])
    review_db.commit()
    assert len(download(client, printer_id=10, date_to="2026-02-01")[1:]) == 201
    assert [row[3] for row in download(client, date_from="2026-03-03")[1:]] == ["Inspect"]


@pytest.mark.parametrize("params", [
    {"date_from": "20260301"}, {"date_to": "2026-02-30"}, {"date_to": "2026-03-01T00:00:00"},
    {"date_from": "2026-03-03", "date_to": "2026-03-02"},
])
def test_invalid_dates(history, params):
    assert history[0].get(PATH, params=params).status_code == 422


def test_denied_exports_are_not_audited_as_downloads(history, review_db, tier_license):
    client, user = history
    user.update(role="viewer")
    assert client.get(PATH).status_code == 403
    user.update(role="operator", _token_scopes=["read:jobs"])
    assert client.get(PATH).status_code == 403
    user.update(_token_scopes=["read"])
    tier_license(None)
    response = client.get(PATH)
    assert response.status_code == 403
    assert response.headers["X-ODIN-License-Feature"] == "csv_export"
    assert review_db.query(AuditLog).filter_by(action="export.downloaded").count() == 0
