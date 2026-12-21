"""The archive list selects completion days in the farm's time zone."""
import pytest
from sqlalchemy import text

from core.farm_time import set_farm_timezone
from tests.test_contracts.test_archive_reprint_behavior import reprint_client  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401


@pytest.mark.parametrize("day,before,first,last,after", [
    ("2026-03-08", "2026-03-08 04:59:59", "2026-03-08 05:00:00",
     "2026-03-09 03:59:59.999999", "2026-03-09 04:00:00"),
    ("2026-11-01", "2026-11-01 03:59:59", "2026-11-01 04:00:00",
     "2026-11-02 04:59:59.999999", "2026-11-02 05:00:00"),
])
def test_archive_completion_day(reprint_client, review_db, day, before, first, last, after):
    client, _, _ = reprint_client
    set_farm_timezone(review_db, "America/New_York")
    review_db.execute(text(
        "INSERT INTO print_archives(id,printer_id,print_name,status,org_id,ownership_state,completed_at) "
        "VALUES (:id,9,'Part','completed',1,'known',:at)"
    ), [{"id": i, "at": at} for i, at in enumerate([before, first, last, after], 201)])
    review_db.commit()

    def results(**params):
        response = client.get("/archives", params=params)
        assert response.status_code == 200, response.text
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
