"""Archive reads and exports select completion days in the farm's time zone."""
import csv
import io
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from core.farm_time import FARM_TIMEZONE_KEY, set_farm_timezone
from core.models import SystemConfig
from core.scheduler_settings import BLACKOUT_KEY
from tests.test_contracts.test_archive_reprint_behavior import reprint_client  # noqa: F401
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db, review_session  # noqa: F401
from tests.test_contracts.test_license_enforcement_a import client_for


def test_unfiltered_archive_day_can_be_filtered_as_shown(reprint_client, review_db):
    client, _, _ = reprint_client
    set_farm_timezone(review_db, "America/New_York")
    review_db.execute(text("UPDATE print_archives SET completed_at='2026-03-09 03:59:00' WHERE id=101"))
    review_db.commit()

    data = client.get("/archives").json()
    assert data["farm_timezone"] == "America/New_York"
    completed = datetime.fromisoformat(data["items"][0]["completed_at"]).replace(tzinfo=timezone.utc)
    shown = completed.astimezone(ZoneInfo(data["farm_timezone"]))
    assert shown.strftime("%Y-%m-%d %H:%M") == "2026-03-08 23:59"
    day = shown.date().isoformat()
    filtered = client.get("/archives", params={"start_date": day, "end_date": day}).json()
    assert filtered["farm_timezone"] == data["farm_timezone"]
    assert [row["id"] for row in filtered["items"]] == [101]


def test_archive_falls_back_to_utc(reprint_client, review_db, monkeypatch):
    client, _, _ = reprint_client
    monkeypatch.delenv("TZ", raising=False)
    review_db.query(SystemConfig).filter(SystemConfig.key.in_((FARM_TIMEZONE_KEY, BLACKOUT_KEY))).delete()
    review_db.commit()
    response = client.get("/archives")
    assert response.status_code == 200
    assert response.json()["farm_timezone"] == "UTC"


@pytest.mark.parametrize("path", ["/archives", "/archives/log", "/archives/log/export"])
def test_archive_rejects_invalid_calendar_dates(reprint_client, pro_license, path):
    client, _, _ = reprint_client
    for field, value in (("start_date", "2026-02-30"), ("end_date", "abcd-ef-gh"), ("end_date", "2026-W10-7")):
        response = client.get(path, params={field: value})
        assert response.status_code == 422
        assert "YYYY-MM-DD" in response.json()["detail"]


@pytest.mark.parametrize("path", ["/archives", "/archives/log", "/archives/log/export"])
def test_archive_rejects_reversed_ranges(reprint_client, review_db, pro_license, path):
    client, _, _ = reprint_client
    set_farm_timezone(review_db, "America/New_York")
    review_db.commit()
    # March 8 ends just before 04:00 UTC on March 9 after the spring clock change.
    for start, end in (
        ("2026-03-09", "2026-03-08"),
        ("2026-03-09 04:00:00", "2026-03-08"),
        ("2026-03-09", "2026-03-09 03:59:59.999999"),
        ("2026-03-09 04:00:00.000001", "2026-03-09 04:00:00"),
    ):
        response = client.get(path, params={"start_date": start, "end_date": end})
        assert response.status_code == 422, (start, end)
        assert response.json()["detail"] == "The end date is before the start date."


@pytest.mark.parametrize("path", ["/archives", "/archives/log", "/archives/log/export"])
def test_archive_accepts_skipped_calendar_day(reprint_client, review_db, pro_license, path):
    client, _, _ = reprint_client
    set_farm_timezone(review_db, "Pacific/Apia")
    review_db.commit()
    response = client.get(path, params={"start_date": "2011-12-30", "end_date": "2011-12-30"})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_archive_zoned_timestamp_filters(native_engine):
    from modules.archives.routes import archives_crud

    with review_session(native_engine) as db:
        db.execute(text(
            "INSERT INTO print_archives(id,printer_id,print_name,status,org_id,ownership_state,completed_at) "
            "VALUES (101,9,'Part','completed',1,'known','2026-03-09 03:45:00')"
        ))
        db.commit()
        client = client_for(db, archives_crud.router)

        def results(**params):
            response = client.get("/archives", params=params)
            assert response.status_code == 200, response.text
            return [row["id"] for row in response.json()["items"]]

        assert results(start_date="2026-03-09T03:30:00Z") == [101]
        assert results(end_date="2026-03-09T03:50:00Z") == [101]
        assert results(end_date="2026-03-09T03:40:00Z") == []
        assert results(start_date="2026-03-09T05:45:00+02:00", end_date="2026-03-09T03:45:00Z") == [101]


@pytest.mark.parametrize("path", ["/archives", "/archives/log", "/archives/log/export"])
def test_archive_timestamp_bounds_remain_inclusive(reprint_client, review_db, pro_license, path):
    client, _, _ = reprint_client
    set_farm_timezone(review_db, "America/New_York")
    instant = "2026-03-09 03:59:00.123456"
    review_db.execute(text("UPDATE print_archives SET completed_at=:at WHERE id=101"), {"at": instant})
    review_db.commit()
    response = client.get(path, params={"start_date": instant, "end_date": instant})
    assert response.status_code == 200
    if path.endswith("/export"):
        assert [row["Completed"] for row in csv.DictReader(io.StringIO(response.text))] == [instant]
    else:
        assert [row["completed_at"] for row in response.json()["items"]] == [instant]


@pytest.mark.parametrize("path", ["/archives", "/archives/log", "/archives/log/export"])
@pytest.mark.parametrize("day,before,first,last,after", [
    ("2026-03-08", "2026-03-08 04:59:59", "2026-03-08 05:00:00",
     "2026-03-09 03:59:59.999999", "2026-03-09 04:00:00"),
    ("2026-11-01", "2026-11-01 03:59:59", "2026-11-01 04:00:00",
     "2026-11-02 04:59:59.999999", "2026-11-02 05:00:00"),
])
def test_archive_completion_day(reprint_client, review_db, pro_license, path, day, before, first, last, after):
    client, _, _ = reprint_client
    set_farm_timezone(review_db, "America/New_York")
    review_db.execute(text(
        "INSERT INTO print_archives(id,printer_id,print_name,status,org_id,ownership_state,completed_at) "
        "VALUES (:id,9,'Part','completed',1,'known',:at)"
    ), [{"id": i, "at": at} for i, at in enumerate([before, first, last, after], 201)])
    review_db.commit()

    def results(**params):
        response = client.get(path, params=params)
        assert response.status_code == 200, response.text
        if path.endswith("/export"):
            rows = csv.DictReader(io.StringIO(response.text))
            ids = {at: i for i, at in enumerate([before, first, last, after], 201)}
            return {ids[row["Completed"]] for row in rows}
        data = response.json()
        assert data["total"] == len(data["items"])
        return {row["id"] for row in data["items"]}

    assert results(start_date=day, end_date=day) == {202, 203}
    assert results(start_date=day) == {202, 203, 204}
    assert results(end_date=day) == {201, 202, 203}
    assert results(start_date=day, end_date=day, status="failed") == set()
    assert client.get("/archives", params={"end_date": day}).json()["farm_timezone"] == "America/New_York"
    # Existing callers may supply precise timestamps instead of calendar days.
    assert results(start_date=first, end_date=first) == {202}
    assert results(start_date=day, end_date=first) == {202}
    assert results(start_date=last, end_date=day) == {203}
