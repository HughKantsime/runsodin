"""Electricity and carbon across local days, configuration changes and attempts."""
import csv
import io
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event, text

from core.db_compat import as_utc_datetime
from core.energy_settings import histories
from core.energy_tariff import average_price, carbon_grams, price_pieces, weekly_average
from tests.test_contracts.test_cost_actual import cost_client, cost_db, review_db, restrict_historical_file
from tests.test_contracts.test_archive_reprint_behavior import reprint_client
from tests.test_contracts.test_cert_D_jobsC_wire import wire_client
from tests.test_contracts.test_telemetry_timelapse_energy_claim_acceptance import metered, _archive, _energy

BAND = {"start": "07:00", "end": "23:00", "price": .30}
WEEK = {"weekday": [BAND], "weekend": []}
VERSION = {"effective_from": "2025-01-01", **WEEK}
NY = ZoneInfo("America/New_York")
START, END = "2026-01-10T02:00Z", "2026-01-10T08:00Z"  # Friday 21:00 to Saturday 03:00


def setting(db, key, value):
    from core.models import SystemConfig
    db.merge(SystemConfig(key=key, value=value))
    db.commit()


def test_friday_to_saturday_and_monday():
    assert average_price([VERSION], NY, START, END, .12) == pytest.approx(.18)
    end = "2026-01-12T17:00Z"  # Monday noon
    segments = list(price_pieces([VERSION], NY, START, end, .12))
    assert sum(seconds for seconds, _, covered in segments if covered) == 7 * 3600
    assert sum(s for s, _, _ in segments) == (as_utc_datetime(end) - as_utc_datetime(START)).total_seconds()


def test_multiple_bands_use_real_minutes_in_any_input_order():
    version = dict(VERSION, weekday=[{"start": "12:30", "end": "15:00", "price": .4},
                                    {"start": "10:00", "end": "12:30", "price": .2}])
    assert average_price([version], NY, "2026-01-12T15:00Z", "2026-01-12T20:00Z", .12) == pytest.approx(.30)


@pytest.mark.parametrize(("zone", "date", "hours"), [
    ("America/New_York", "2026-11-01", 3), ("America/New_York", "2026-03-08", 1),
    ("Australia/Sydney", "2026-04-05", 3), ("Australia/Sydney", "2026-10-04", 1),
    ("UTC", "2026-11-01", 2)])
def test_dst_prices_real_seconds(zone, date, hours):
    tz = ZoneInfo(zone)
    version = dict(VERSION, weekend=[{"start": "01:00", "end": "03:00", "price": 1}])
    start = datetime.fromisoformat(date).replace(tzinfo=tz)
    end = start.replace(hour=5)
    pieces = list(price_pieces([version], tz, start, end, 0))
    assert sum(seconds for seconds, _, used in pieces if used) == hours * 3600
    assert sum(seconds for seconds, _, _ in pieces) == (as_utc_datetime(end) - as_utc_datetime(start)).total_seconds()


@pytest.mark.parametrize("versions,start,end", [
    ([], START, END), ([dict(VERSION, weekday=[])], START, END),
    ([VERSION], END, "2026-01-10T12:00Z"), ([VERSION], None, END), ([VERSION], START, None),
    ([VERSION], START, START), ([VERSION], "2024-06-01", "2024-06-02")])
def test_flat_is_exact(versions, start, end):
    assert average_price(versions, NY, start, end, .12345) == .12345


@pytest.fixture
def settings_client(cost_client, cost_db):
    from core.db import get_db
    from sqlalchemy.orm import Session
    from core.dependencies import get_current_user
    from modules.printers.routes_smart_plug import router
    from modules.reporting.routes.exports import router as exports
    from modules.jobs.routes.presets import router as prints
    def request_db():
        with Session(cost_db.get_bind(), autoflush=False) as db:
            yield db

    cost_client.app.dependency_overrides[get_db] = request_db
    principal = {"id": 3, "role": "admin", "group_id": None, "is_active": True}
    cost_client.app.include_router(router)
    cost_client.app.include_router(exports)
    cost_client.app.include_router(prints)
    cost_client.app.dependency_overrides[get_current_user] = lambda: principal
    return cost_client, principal


def test_settings_validation(settings_client, cost_db):
    client, who = settings_client
    path = "/settings/energy-tariff"
    for bad, explanation in [
        ({**WEEK, "weekday": [BAND] * 7}, "six weekday"),
        ({**WEEK, "weekday": [BAND, BAND]}, "Weekday band 2"),
        *[({**WEEK, "weekday": [{**BAND, **change}]}, "Weekday band 1")
          for change in [{"start": "23:00"}, {"end": "06:00"}, {"end": "15:15"}, {"price": -1},
                         {"price": float("nan")}, {"price": 10**400}]],
        ({"g_co2e_per_kwh": 5001}, "carbon intensity"), ({"g_co2e_per_kwh": 10**400}, "carbon intensity"),
        ([], "Enter weekday")]:
        res = client.put(path, content=json.dumps(bad), headers={"Content-Type": "application/json"})
        assert res.status_code == 422 and explanation in res.json()["detail"]
    for role in ("operator", "viewer"):
        who["role"] = role
        assert client.get(path).status_code == 200
        assert client.put(path, json=WEEK).status_code == 403
    who.update(role="admin", _auth_kind="user_api_token", _token_scopes=["read:printers"])
    assert client.get(path).status_code == 200
    assert client.put(path, json=WEEK).status_code == 403
    assert histories(cost_db) == ([], [])


def test_atomic_save_idempotence_and_limit(settings_client, cost_db):
    client, _ = settings_client
    path = "/settings/energy-tariff"
    assert client.get(path).json()["g_co2e_per_kwh"] is None
    data = dict(WEEK, g_co2e_per_kwh=400)
    resp = client.put(path, json=data)
    assert resp.status_code == 200
    assert resp.json()["g_co2e_per_kwh"] == 400 and resp.json()["weekday"] == [BAND]
    assert resp.json()["weekly_average"] == pytest.approx({
        "energy_cost_per_kwh": weekly_average(WEEK, .12), "electricity_rate": weekly_average(WEEK, .20)})
    assert client.put(path, json=data).json() == resp.json()
    tariffs, carbon = histories(cost_db)
    assert len(tariffs) == len(carbon) == 1 and tariffs[0]["effective_from"] == carbon[0]["effective_from"]
    setting(cost_db, "grid_carbon_intensity", {"versions": carbon * 500})
    assert client.put(path, json=data).status_code == 200
    assert client.put(path, json={"weekday": [], "weekend": [], "g_co2e_per_kwh": 0}).status_code == 409
    assert histories(cost_db)[0] == tariffs


def test_save_history_and_attempt_pricing(settings_client, cost_db, monkeypatch):
    from core import energy_settings
    client, _ = settings_client
    class Clock(datetime):
        stamp = "2026-01-01T00:00Z"

        @classmethod
        def now(cls, tz):
            return datetime.fromisoformat(cls.stamp)

    monkeypatch.setattr(energy_settings, "datetime", Clock)
    setting(cost_db, "farm_timezone", "America/New_York")
    from tests.test_contracts.test_cost_actual import PRICING
    setting(cost_db, "pricing_config", dict(PRICING, printer_wattage=150, electricity_rate=.12, printer_cost=0))
    cost_db.execute(text("UPDATE print_jobs SET started_at=:s,ended_at=:e,print_duration_seconds=21600 WHERE id=9006"),
                    {"s": START, "e": END})
    cost_db.execute(text("INSERT INTO job_timeline_events(id, job_id, kind, occurred_at) VALUES "
                         "('p',806,'paused','2026-01-10 02:30:00'),('r',806,'resumed','2026-01-10 06:00:00')"))
    cost_db.commit()
    path = "/settings/energy-tariff"
    assert client.put(path, json=dict(WEEK, g_co2e_per_kwh=400)).status_code == 200
    original = client.get("/jobs/806/cost").json()
    assert original["machine"]["electricity"] == {"amount": .16, "basis": "time_of_day"}
    assert original["machine"]["rate_per_hour"] == .027
    assert original["energy"] == {"kwh": .9, "carbon_g": 360, "source": "nominal", "complete": True}
    Clock.stamp = "2026-01-12T16:00Z"  # Monday 11:00
    assert client.put(path, json={"weekday": [], "weekend": [], "g_co2e_per_kwh": None}).status_code == 200
    assert client.get("/jobs/806/cost").json() == original
    tariffs, carbon = histories(cost_db)
    assert average_price(tariffs, NY, "2026-01-12T15:00Z", "2026-01-12T17:00Z", .12) == pytest.approx(.21)
    assert carbon_grams(carbon, Clock.stamp, 1) is None
    assert carbon_grams(carbon, "2025-12-31", 1) is None
    setting(cost_db, "farm_timezone", "UTC")
    reread = client.get("/jobs/806/cost").json()
    assert reread["machine"]["electricity"] == {"amount": .11, "basis": "flat"}
    assert reread["energy"] == original["energy"]


def test_visible_archive_wins_and_hidden_uses_nominal(cost_client, cost_db):
    setting(cost_db, "grid_carbon_intensity", {"versions": [{"effective_from": "2025-01-01", "g_co2e_per_kwh": 400}]})
    cost_db.execute(text("UPDATE print_archives SET energy_kwh=.84 WHERE print_job_id=9001"))
    cost_db.commit()
    assert cost_client.get("/jobs/801/cost").json()["energy"] == {
        "kwh": 1.34, "carbon_g": 536, "source": "mixed", "complete": True}
    restrict_historical_file(cost_db, 9001)
    cost_db.commit()
    assert cost_client.get("/jobs/801/cost").json()["energy"] == {
        "kwh": .75, "carbon_g": 300, "source": "nominal", "complete": True}
    cost_db.execute(text("DELETE FROM system_config WHERE key='pricing_config'"))
    cost_db.commit()
    assert cost_client.get("/jobs/801/cost").json()["energy"] is None
    cost_db.execute(text("UPDATE print_archives SET energy_kwh=.84 WHERE print_job_id=9002"))
    cost_db.commit()
    assert cost_client.get("/jobs/801/cost").json()["energy"] == {
        "kwh": .84, "carbon_g": 336, "source": "measured", "complete": False}


def test_meter_writes_once_and_zone_change_preserves_cost(metered, review_db):
    plug, reading = metered

    @event.listens_for(review_db.get_bind(), "checkout")
    def freeze_sql_clock(raw, *_):
        raw.create_function("current_timestamp", 0, lambda: END)

    setting(review_db, "energy_tariff", {"versions": [VERSION]})
    setting(review_db, "energy_cost_per_kwh", .12)
    setting(review_db, "farm_timezone", "America/New_York")
    review_db.execute(text("UPDATE print_jobs SET started_at=:s,ended_at=:e WHERE id=993"), {"s": START, "e": END})
    _archive(review_db)
    plug.record_energy_start(9, 993)
    reading["total"] += .84
    assert plug.record_energy_for_print(9, 993) == .84
    assert _energy(review_db)[0] == (.84, .1512)
    setting(review_db, "farm_timezone", "UTC")
    assert plug.record_energy_for_print(9, 993) is None
    assert _energy(review_db)[0] == (.84, .1512)


def test_estimate_uses_planned_start_or_clock_week(cost_db):
    from modules.models_library.services import calculate_job_cost, DEFAULT_PRICING_CONFIG
    config = dict.fromkeys(DEFAULT_PRICING_CONFIG, 0)
    config.update(printer_lifespan=1000, spool_weight=1000, electricity_rate=.12, printer_wattage=1000)
    setting(cost_db, "pricing_config", config)
    setting(cost_db, "farm_timezone", "America/New_York")
    def estimate(start):
        return calculate_job_cost(cost_db, print_hours=6, planned_start=start)[0]
    assert estimate(START) == .72
    setting(cost_db, "energy_tariff", {"versions": [VERSION]})
    assert estimate(START) == 1.08
    assert estimate("2026-01-12T13:00Z") == 1.80
    assert estimate(None) == round(weekly_average(WEEK, .12) * 6, 2)


def test_csv_and_print_list(settings_client, cost_db, tier_license):
    client, _ = settings_client
    path = "/export/jobs"
    tier_license(None)
    assert client.get(path).status_code in (402, 403)
    tier_license("pro")
    def rows():
        response = client.get(path)
        assert response.status_code == 200
        return list(csv.reader(io.StringIO(response.text)))
    before = rows()
    setting(cost_db, "energy_tariff", {"versions": [VERSION]})
    cost_db.execute(text("UPDATE print_archives SET energy_kwh=.84 WHERE print_job_id=9006"))
    cost_db.commit()
    after = rows()
    # Time-of-day prices alone add the energy column and no carbon column (B217 g).
    assert [row[:-1] for row in after] == before
    assert after[0][-1] == "Energy (kWh, estimate)"
    assert not any("Carbon" in header for header in after[0])
    assert {len(row) for row in after} == {len(before[0]) + 1}
    assert next(row for row in after if row[0] == "802")[-1] == ""
    assert next(row for row in after if row[0] == "806")[-1] == "0.84"
    assert client.get("/jobs/806/cost").json()["energy"]["carbon_g"] is None
    setting(cost_db, "grid_carbon_intensity", {"versions": [{"effective_from": "2025-01-01", "g_co2e_per_kwh": 400}]})
    both = rows()
    assert [row[:-2] for row in both] == before
    assert both[0][-2:] == ["Energy (kWh, estimate)", "Carbon (g CO2e, estimate)"]
    assert next(row for row in both if row[0] == "802")[-2:] == ["", ""]
    assert next(row for row in both if row[0] == "806")[-2:] == ["0.84", "336.0"]
    # A carbon intensity without time-of-day prices still gives both columns.
    cost_db.execute(text("DELETE FROM system_config WHERE key='energy_tariff'"))
    cost_db.commit()
    carbon_only = rows()
    assert carbon_only[0][-2:] == ["Energy (kWh, estimate)", "Carbon (g CO2e, estimate)"]
    assert next(row for row in carbon_only if row[0] == "806")[-2:] == ["0.84", "336.0"]
    print_row = next(row for row in client.get("/print-jobs").json() if row["id"] == 9006)
    assert print_row["carbon_g"] == 336


@pytest.fixture
def priced_queue(wire_client):
    client, actor, db = wire_client
    actor["role"] = "admin"
    from modules.models_library.services import DEFAULT_PRICING_CONFIG
    config = dict(DEFAULT_PRICING_CONFIG, printer_wattage=1000, printer_cost=0,
                  hourly_rate=0, failure_rate=0, packaging_cost=0)
    setting(db, "pricing_config", config)
    setting(db, "farm_timezone", "America/New_York")
    setting(db, "energy_tariff", {"versions": [VERSION]})
    db.execute(text("UPDATE models SET build_time_hours=6,color_requirements='{}' WHERE id=101"))
    db.commit()
    return client, actor, db


def test_queued_job_uses_earliest_start_and_keeps_estimate_when_moved(priced_queue):
    client, _, _ = priced_queue
    payload = {"item_name": "Six-hour print", "model_id": 101, "printer_id": 9, "not_before": START}
    for route, body in (("/jobs", payload), ("/jobs/bulk", [payload])):
        response = client.post(route, json=body)
        assert response.status_code == 201, response.text
        job = response.json()[0] if route.endswith("bulk") else response.json()
        assert job["estimated_cost"] == 1.08
        moved = client.patch(f"/jobs/{job['id']}", json={"scheduled_start": "2026-01-12T13:00Z"})
        assert moved.status_code == 200
        assert moved.json()["estimated_cost"] == 1.08


@pytest.mark.parametrize("body", [{"g_co2e_per_kwh": None}, {"weekday": [], "weekend": []}])
def test_first_empty_save_leaves_storage_and_export_untouched(settings_client, cost_db, tier_license, body):
    client, _ = settings_client
    tier_license("pro")
    before = client.get("/export/jobs")
    assert before.status_code == 200
    assert client.put("/settings/energy-tariff", json=body).status_code == 200
    after = client.get("/export/jobs")
    assert after.status_code == 200 and after.content == before.content
    assert not cost_db.execute(text(
        "SELECT key FROM system_config WHERE key IN ('energy_tariff', 'grid_carbon_intensity')"
    )).all()


@pytest.mark.parametrize("day,other", [("weekday", "weekend"), ("weekend", "weekday")])
def test_single_day_edit_preserves_other_current_bands(settings_client, cost_db, day, other):
    client, _ = settings_client
    path = "/settings/energy-tariff"
    assert client.put(path, json={day: [BAND], other: [BAND]}).status_code == 200
    updated = client.put(path, json={day: []})
    assert updated.status_code == 200
    assert updated.json()[other] == [BAND] and updated.json()[day] == []
    assert client.put(path, json={day: []}).json() == updated.json()
    assert len(histories(cost_db)[0]) == 2


def test_midnight_band_prices_inside_and_across_weekend():
    version = dict(VERSION, weekday=[{"start": "18:00", "end": "24:00", "price": .30}])
    assert average_price([version], NY, "2026-01-10T03:00Z", "2026-01-10T04:00Z", .12) == .30
    assert average_price([version], NY, "2026-01-10T04:00Z", "2026-01-10T06:00Z", .12) == pytest.approx(.21)


def test_save_orders_adjacent_bands_and_prices_the_shared_edge(settings_client):
    client, _ = settings_client
    early = dict(BAND, start="00:00", end="07:00", price=.10)
    res = client.put("/settings/energy-tariff", json=dict(WEEK, weekday=[BAND, early]))
    assert res.status_code == 200 and res.json()["weekday"] == [early, BAND]
    version = dict(VERSION, weekday=res.json()["weekday"])
    assert average_price([version], NY, "2026-01-12T11:30Z", "2026-01-12T12:30Z", .12) == pytest.approx(.20)


def test_large_model_estimate_skips_daily_walk(priced_queue, monkeypatch):
    from core import energy_tariff
    from modules.models_library.services import calculate_job_cost
    _, _, db = priced_queue
    db.execute(text("UPDATE models SET build_time_hours=5e7 WHERE id=101"))
    monkeypatch.setattr(energy_tariff, "_day_pieces", lambda *args: pytest.fail("walked days"))
    assert calculate_job_cost(db, model_id=101, planned_start=START)[0] == round(5e7 * weekly_average(WEEK, .12), 2)


def test_exactly_62_days_still_prices_tariff_changes():
    start = as_utc_datetime("2026-01-01")
    band = {"start": "00:00", "end": "24:00", "price": .5}
    versions = [{"effective_from": start + timedelta(days=31), "weekday": [band], "weekend": [band]}]
    end = start + timedelta(days=62)
    assert average_price(versions, NY, start, end, .1) == pytest.approx(.3)
    assert average_price(versions, NY, start, end + timedelta(seconds=1), .1) == .1


@pytest.mark.parametrize("first,basis,price", [
    ("1969-01-01", "time_of_day", weekly_average(WEEK, .20)), ("1971-01-01", "flat", .20)])
def test_long_attempt_uses_only_version_at_start(cost_client, cost_db, monkeypatch, first, basis, price):
    from core import energy_tariff
    setting(cost_db, "energy_tariff", {"versions": [dict(VERSION, effective_from=first), dict(VERSION, weekday=[])]})
    cost_db.execute(text("UPDATE print_jobs SET started_at='1970-01-01', print_duration_seconds=72000 WHERE id=9006"))
    cost_db.commit()
    monkeypatch.setattr(energy_tariff, "_day_pieces", lambda *args: pytest.fail("walked days"))
    assert cost_client.get("/jobs/806/cost").json()["machine"]["electricity"] == {
        "basis": basis, "amount": round(20 * .25 * price, 2)}


def test_changelog_has_both_energy_feature_bullets():
    from pathlib import Path
    lines = (Path(__file__).resolve().parents[2] / "CHANGELOG.md").read_text().splitlines()
    assert ("- Administrators can enter electricity prices by time of day for weekdays and weekends. "
            "Job costs use the price at the time each print actually ran; your flat price still applies to any other time.") in lines
    assert ("- Enter your grid's carbon intensity to see an estimated carbon footprint for prints with a known energy use "
            "from then on, in the job cost, the jobs export and the Analytics energy summary.") in lines
    assert not any("carbon footprint for each print" in line for line in lines)


def test_staged_estimate_prefers_scheduled_start_to_due_hold(priced_queue, monkeypatch):
    from modules.jobs import not_before
    from modules.jobs.models import Job

    _, _, db = priced_queue
    monkeypatch.setattr(not_before, "now_utc", lambda: datetime(2026, 1, 1))
    job = Job(item_name="Planned print", model_id=101, quantity=1, due_date=datetime(2026, 1, 11, 18),
              scheduled_start=datetime(2026, 1, 12, 13))
    db.add(job)
    not_before.apply_priced_due_hold(db, job, enabled=True)
    db.flush()
    db.refresh(job)
    assert job.not_before.date() < job.scheduled_start.date()
    assert job.estimated_cost == 1.80


def test_staged_due_hold_without_a_model_still_sets_start(priced_queue, monkeypatch):
    from modules.jobs import not_before
    from modules.jobs.models import Job

    _, _, db = priced_queue
    monkeypatch.setattr(not_before, "now_utc", lambda: datetime(2026, 1, 1))
    db.execute(text("UPDATE printers SET bed_clear_minutes=0 WHERE id=9"))
    job = Job(item_name="Unpriced print", printer_id=9, quantity=1, duration_hours=2,
              due_date=datetime(2026, 1, 12, 19))
    db.add(job)
    not_before.apply_priced_due_hold(db, job, enabled=True)
    db.flush()
    db.refresh(job)
    assert job.not_before == datetime(2026, 1, 12, 17)
    assert job.estimated_cost is None and job.suggested_price is None


@pytest.mark.parametrize("path", ["/jobs", "/jobs/bulk"])
def test_due_hold_prices_from_staged_start(priced_queue, monkeypatch, path):
    from modules.jobs import not_before
    client, _, db = priced_queue
    monkeypatch.setattr(not_before, "now_utc", lambda: datetime(2026, 1, 1))
    db.execute(text("UPDATE printers SET bed_clear_minutes=0 WHERE id=9"))
    db.commit()
    body = {"item_name": "Held print", "model_id": 101, "printer_id": 9,
            "due_date": "2026-01-12T19:00Z", "hold_start_until_due": True}
    bulk = path.endswith("bulk")
    response = client.post(path, json=[body] if bulk else body)
    assert response.status_code == 201, response.text
    job = response.json()[0] if bulk else response.json()
    assert job["not_before"] == "2026-01-12T13:00:00"
    assert job["estimated_cost"] == 1.80
