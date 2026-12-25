"""Price the entire print, then offer a start without changing the queue."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from core.app_errors import register_error_handlers
from core.db import get_db
from core.db_compat import as_utc_datetime
from core.dependencies import get_current_user
from core.energy_tariff import MAX_EXACT_DAYS, interval_price
from core.farm_time import set_farm_timezone
from core.registry import registry
from modules.jobs import not_before, power_circuits
from modules.jobs.models import Job
from modules.jobs.routes import router
from tests.test_contracts.test_energy_tariff import NY, VERSION, setting
from tests.test_contracts.test_observed_print_name_match import both, native_engine, pg_engine, review_db
from tests.test_contracts.test_plate_cache_routes import mark_controlled
from tests.test_contracts.test_power_circuits import create
from tests.test_contracts.test_printer_availability import farm, queue

FRIDAY = datetime(2026, 1, 9, 18, tzinfo=NY).astimezone(timezone.utc)
HOUR = timedelta(hours=1)
URL = "/jobs/202/cheapest-start"


@pytest.mark.parametrize("limit,delay,price", [(None, 5, .12), (3, 3, .18)])
def test_friday(limit, delay, price):
    from core.cheapest_start import cheapest_start
    result = cheapest_start([VERSION], NY, FRIDAY, 6, .12, FRIDAY + limit*HOUR if limit else None)
    assert result.start == FRIDAY + delay*HOUR
    assert result.price_at_start == pytest.approx(price)
    assert result.price_now == pytest.approx(.27)


def test_now_wins_a_tie():
    from core.cheapest_start import cheapest_start
    result = cheapest_start([VERSION], NY, FRIDAY + 5.5*HOUR, 2, .12)
    assert result.start is None and result.price_now == .12


def test_weekend_discount():
    from core.cheapest_start import cheapest_start
    version = dict(VERSION, weekend=[{"start": "01:00", "end": "05:00", "price": .05}])
    result = cheapest_start([version], NY, FRIDAY, 2, .12)
    assert result.start == FRIDAY + 7*HOUR
    assert result.price_at_start == pytest.approx(.05)


@pytest.mark.parametrize("zone,start,minutes", [
    ("Asia/Kolkata", "2026-02-10T05:07Z", 23),
    ("Australia/Lord_Howe", "2026-07-10T05:07Z", 23),
    ("Asia/Kathmandu", "2026-02-10T05:07Z", 8),
    ("America/New_York", "2026-01-09T23:00Z", 30),
])
def test_local_grid_and_week_limit(zone, start, minutes):
    from core.cheapest_start import cheapest_start
    now = as_utc_datetime(start)
    with patch("core.cheapest_start.interval_price", wraps=interval_price) as price:
        cheapest_start([VERSION], ZoneInfo(zone), now, 2, .12, now + timedelta(days=30))
    starts = [call.args[2] for call in price.call_args_list]
    assert starts == [now] + [now + timedelta(minutes=minutes + 30*i) for i in range(336)]


@pytest.mark.parametrize("first", ["2026-03-08T06:30Z", "2026-11-01T05:30Z"])
def test_dst_uses_real_half_hours_and_tariff(first):
    from core.cheapest_start import cheapest_start
    now = as_utc_datetime(first)
    versions = [dict(VERSION, weekend=[{"start": "01:00", "end": "03:00", "price": .45}])]
    starts = [now + i*HOUR/2 for i in range(9)]
    expected = [interval_price(versions, NY, s, s + 2*HOUR, .12)[0] for s in starts]
    with patch("core.cheapest_start.interval_price", wraps=interval_price) as price:
        result = cheapest_start(versions, NY, now, 2, .12, starts[-1])
    assert [call.args[2] for call in price.call_args_list] == starts
    assert all(s.astimezone(NY).minute in (0, 30) for s in starts)
    assert result.price_now == expected[0]
    assert result.start == starts[expected.index(min(expected))]
    assert result.price_at_start == min(expected)


@pytest.fixture
def api(farm, monkeypatch):
    monkeypatch.setattr(not_before, "now_utc", lambda: FRIDAY.replace(tzinfo=None))
    set_farm_timezone(farm, NY.key)
    job = farm.get(Job, 202)
    job.charged_to_org_id, job.quantity, job.duration_hours = 1, 2, 3
    setting(farm, "energy_tariff", {"versions": [VERSION]})
    actor = {"id": 3, "role": "viewer", "group_id": 1, "_token_scopes": ["read:jobs"]}
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: farm
    app.dependency_overrides[get_current_user] = lambda: actor
    return TestClient(app), actor


@both
def test_viewer_visibility_and_license(api, tier_license):
    client, actor = api
    assert client.get(URL).status_code == 200
    actor["group_id"] = 99
    assert client.get(URL).status_code == 404
    actor["group_id"] = 1
    actor["_token_scopes"] = ["read:printers"]
    assert client.get(URL).status_code == 403
    actor["_token_scopes"] = ["read:jobs"]
    tier_license(None)
    response = client.get(URL)
    assert response.status_code == 403
    assert response.headers["X-ODIN-License-Feature"] == "auto_planning"


@both
def test_controlled_file_outside_viewer_audience_matches_cost(api, farm):
    client, actor = api
    job = farm.get(Job, 202)
    assert job.charged_to_org_id == actor["group_id"]
    mark_controlled(SimpleNamespace(db=farm), job.print_file_id, members=(1,))
    cost = client.get("/jobs/202/cost")
    suggestion = client.get(URL)
    assert suggestion.status_code == cost.status_code == 403
    assert suggestion.json()["detail"]["code"] == cost.json()["detail"]["code"] == "controlled_part_group_required"


@both
def test_job_list_and_detail_omit_education_ownership(api, farm):
    client, _ = api
    farm.get(Job, 13).status = "pending"
    farm.commit()
    jobs = {job["id"]: job for job in client.get("/jobs").json()}
    for job_id in (13, 202):
        assert "education_owned" not in jobs[job_id]
        detail = client.get(f"/jobs/{job_id}").json()
        assert detail["id"] == job_id
        assert "education_owned" not in detail


def read_only_get(client, farm, url):
    statements = []

    def record(conn, cursor, statement, *args):
        statements.append(statement.strip().upper())

    engine = farm.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        response = client.get(url)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status_code == 200, response.text
    assert statements and all(s.startswith("SELECT") and "FOR UPDATE" not in s for s in statements)
    return response.json()


@both
@pytest.mark.parametrize("status", ["pending", "submitted"])
def test_education_job_is_not_editable_before_waiting_check(api, farm, status):
    client, actor = api
    farm.get(Job, 13).status = status
    farm.commit()
    url = "/jobs/13/cheapest-start"
    assert read_only_get(client, farm, url) == {
        "reason": "not_editable", "start": None, "latest_start": None, "hours": None,
        "price_now": None, "price_at_start": None, "saving": None, "watts": None, "watts_source": None,
    }
    actor["group_id"] = 99
    assert client.get(url).status_code == 404


@both
def test_unavailable_education_policy_is_still_an_error(api, monkeypatch):
    client, _ = api
    monkeypatch.delitem(registry._providers, "EducationPolicyProvider")
    assert client.get(URL).status_code == 503


@both
def test_reason_precedence(api, farm, monkeypatch):
    client, _ = api
    job = farm.get(Job, 202)

    def check(reason):
        farm.commit()
        body = client.get(URL).json()
        assert body["reason"] == reason and body["start"] is None

    setting(farm, "energy_tariff", {"versions": []})
    job.status, job.quantity = "printing", None
    check("not_waiting")
    job.status = "pending"
    check("duration_unknown")
    job.quantity, job.duration_hours = 1, 24*MAX_EXACT_DAYS + 1
    check("too_long")
    job.duration_hours = 2
    job.due_date = (FRIDAY + 2*HOUR).replace(tzinfo=None)
    check("no_tariff")
    setting(farm, "energy_tariff", {"versions": [VERSION, dict(VERSION, weekday=[], effective_from="2026-01-01")]})
    check("no_tariff")
    setting(farm, "energy_tariff", {"versions": [VERSION]})
    check("no_slack")
    job.due_date = None
    monkeypatch.setattr(not_before, "now_utc", lambda: (FRIDAY + 6*HOUR).replace(tzinfo=None))
    check("now_is_cheapest")


@both
def test_saved_flat_rate_outside_tariff_bands(api, farm):
    client, _ = api
    # Ten hours from Friday 18:00: five at the weekday rate, then five at the saved flat rate.
    farm.get(Job, 202).duration_hours = 5
    setting(farm, "pricing_config", {"electricity_rate": .25, "printer_wattage": 200, "pricing_saved": True})
    result = read_only_get(client, farm, URL)
    assert result["price_now"] == pytest.approx(.275)
    assert result["price_at_start"] == pytest.approx(.25)
    assert result["saving"] == pytest.approx(.05)


@both
@pytest.mark.parametrize("source", ["circuit", "pricing", "unlicensed", "missing", "unsaved"])
def test_read_only_suggestion(api, farm, monkeypatch, source):
    client, _ = api
    job = farm.get(Job, 202)
    job.status = "scheduled"
    job.due_date = (FRIDAY + 9*HOUR).replace(tzinfo=None)
    farm.commit()
    if source in ("circuit", "unlicensed"):
        create(farm)
    if source == "unlicensed":
        monkeypatch.setattr(power_circuits, "enabled", lambda: False)
    if source != "missing":
        setting(farm, "pricing_config", {"electricity_rate": .12, "printer_wattage": 217,
                                         "pricing_saved": source != "unsaved"})

    def snapshot():
        return (farm.execute(text("SELECT * FROM jobs WHERE id=202")).one(),
                farm.execute(text("SELECT * FROM system_config ORDER BY key")).all())

    before = snapshot()
    result = read_only_get(client, farm, URL)
    assert snapshot() == before
    assert result["reason"] is None and result["hours"] == 6
    assert as_utc_datetime(result["latest_start"]) == as_utc_datetime(result["start"]) == FRIDAY + 3*HOUR
    assert result["price_now"] == pytest.approx(.27)
    assert result["price_at_start"] == pytest.approx(.18)
    if source in ("missing", "unsaved"):
        assert result["watts_source"] is result["watts"] is result["saving"] is None
    else:
        watts = 400 if source == "circuit" else 217
        assert result["watts_source"] == ("circuit" if source == "circuit" else "pricing")
        assert result["watts"] == watts
        assert result["saving"] == pytest.approx(watts / 1000 * 6 * .09)
