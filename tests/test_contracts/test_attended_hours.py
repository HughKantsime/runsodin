"""Pure-function table and /config contract tests for B135 Part A attended hours."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.attended_hours import (
    current_or_next_window,
    default_attended_hours,
    get_attended_hours,
    is_attended,
    next_attended,
    printer_ready_at,
    set_attended_hours,
    validate_attended_hours,
)
from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401


def _cfg(**overrides):
    base = default_attended_hours()
    base["enabled"] = True
    base.update(overrides)
    return base


# ---------------- Pure-function table ----------------

@pytest.mark.parametrize(
    "instant, cfg, zone, expected_attended, expected_next",
    [
        # Disabled: every instant is attended
        (
            datetime(2026, 10, 12, 3, 10, tzinfo=timezone.utc),
            {"enabled": False, "weekly": {"mon": [["09:00", "17:00"]]}},
            "UTC",
            True,
            datetime(2026, 10, 12, 3, 10, tzinfo=timezone.utc),
        ),
        # Weekly: before window, at start (inclusive), inside, at end (exclusive)
        (
            datetime(2026, 10, 12, 3, 10, tzinfo=timezone.utc),
            _cfg(weekly={"mon": [["05:00", "17:00"]]}),
            "UTC",
            False,
            datetime(2026, 10, 12, 5, 0, tzinfo=timezone.utc),
        ),
        (
            datetime(2026, 10, 12, 5, 0, tzinfo=timezone.utc),
            _cfg(weekly={"mon": [["05:00", "17:00"]]}),
            "UTC",
            True,
            datetime(2026, 10, 12, 5, 0, tzinfo=timezone.utc),
        ),
        (
            datetime(2026, 10, 12, 16, 59, tzinfo=timezone.utc),
            _cfg(weekly={"mon": [["05:00", "17:00"]]}),
            "UTC",
            True,
            datetime(2026, 10, 12, 16, 59, tzinfo=timezone.utc),
        ),
        (
            datetime(2026, 10, 12, 17, 0, tzinfo=timezone.utc),
            _cfg(weekly={"mon": [["05:00", "17:00"]], "tue": [["08:00", "16:00"]]}),
            "UTC",
            False,
            datetime(2026, 10, 13, 8, 0, tzinfo=timezone.utc),
        ),
        # Multiple windows in one day (between window 1 and window 2)
        (
            datetime(2026, 10, 12, 12, 30, tzinfo=timezone.utc),
            _cfg(weekly={"mon": [["08:00", "12:00"], ["13:30", "17:00"]]}),
            "UTC",
            False,
            datetime(2026, 10, 12, 13, 30, tzinfo=timezone.utc),
        ),
        # One-off visit on an otherwise unattended Saturday
        (
            datetime(2026, 10, 17, 10, 30, tzinfo=timezone.utc),
            _cfg(
                weekly={"mon": [["09:00", "17:00"]]},
                visits=[{"start": "2026-10-17T10:00:00Z", "end": "2026-10-17T13:00:00Z"}],
            ),
            "UTC",
            True,
            datetime(2026, 10, 17, 10, 30, tzinfo=timezone.utc),
        ),
        (
            datetime(2026, 10, 17, 8, 0, tzinfo=timezone.utc),
            _cfg(
                weekly={"mon": [["09:00", "17:00"]]},
                visits=[{"start": "2026-10-17T10:00:00Z", "end": "2026-10-17T13:00:00Z"}],
            ),
            "UTC",
            False,
            datetime(2026, 10, 17, 10, 0, tzinfo=timezone.utc),
        ),
        # One-off away cuts the weekly pattern
        (
            datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc),
            _cfg(
                weekly={"mon": [["09:00", "17:00"]]},
                away=[{"start": "2026-10-12T09:00:00Z", "end": "2026-10-12T12:00:00Z"}],
            ),
            "UTC",
            False,
            datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc),
        ),
        # One-off visit inside a multi-day absence still counts as attended
        (
            datetime(2026, 10, 13, 10, 30, tzinfo=timezone.utc),
            _cfg(
                weekly={"mon": [["09:00", "17:00"]], "tue": [["09:00", "17:00"]]},
                away=[{"start": "2026-10-12T00:00:00Z", "end": "2026-10-16T00:00:00Z"}],
                visits=[{"start": "2026-10-13T10:00:00Z", "end": "2026-10-13T11:00:00Z"}],
            ),
            "UTC",
            True,
            datetime(2026, 10, 13, 10, 30, tzinfo=timezone.utc),
        ),
        # DST spring-forward in America/New_York (2026-03-08: 02:00 EST -> 03:00 EDT)
        # 09:00 EDT is 13:00 UTC (whereas 09:00 EST the day before was 14:00 UTC).
        (
            datetime(2026, 3, 8, 12, 30, tzinfo=timezone.utc),
            _cfg(weekly={"sun": [["09:00", "17:00"]]}),
            "America/New_York",
            False,
            datetime(2026, 3, 8, 13, 0, tzinfo=timezone.utc),
        ),
        (
            datetime(2026, 3, 8, 13, 0, tzinfo=timezone.utc),
            _cfg(weekly={"sun": [["09:00", "17:00"]]}),
            "America/New_York",
            True,
            datetime(2026, 3, 8, 13, 0, tzinfo=timezone.utc),
        ),
        # Non-existent local start 02:30 on spring-forward day maps to transition 03:00 EDT = 07:00 UTC
        (
            datetime(2026, 3, 8, 6, 45, tzinfo=timezone.utc),
            _cfg(weekly={"sun": [["02:30", "05:00"]]}),
            "America/New_York",
            False,
            datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc),
        ),
        # DST fall-back in America/New_York (2026-11-01: 02:00 EDT -> 01:00 EST)
        # 09:00 EST is 14:00 UTC (whereas 09:00 EDT the day before was 13:00 UTC).
        (
            datetime(2026, 11, 1, 13, 30, tzinfo=timezone.utc),
            _cfg(weekly={"sun": [["09:00", "17:00"]]}),
            "America/New_York",
            False,
            datetime(2026, 11, 1, 14, 0, tzinfo=timezone.utc),
        ),
        (
            datetime(2026, 11, 1, 14, 0, tzinfo=timezone.utc),
            _cfg(weekly={"sun": [["09:00", "17:00"]]}),
            "America/New_York",
            True,
            datetime(2026, 11, 1, 14, 0, tzinfo=timezone.utc),
        ),
        # No window within 14 days -> None
        (
            datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc),
            _cfg(weekly={}),
            "UTC",
            False,
            None,
        ),
        # Visit 15 days in the future is outside the 14-day horizon -> None
        (
            datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc),
            _cfg(
                weekly={},
                visits=[{"start": "2026-10-28T10:00:00Z", "end": "2026-10-28T12:00:00Z"}],
            ),
            "UTC",
            False,
            None,
        ),
    ],
)
def test_attended_hours_pure_table(instant, cfg, zone, expected_attended, expected_next):
    assert is_attended(instant, cfg, zone) is expected_attended
    assert next_attended(instant, cfg, zone) == expected_next


def test_printer_ready_at_adds_bed_clear_only_when_enabled():
    end = datetime(2026, 10, 12, 3, 10, tzinfo=timezone.utc)
    disabled = default_attended_hours()
    assert printer_ready_at(end, disabled, "UTC") == end

    enabled = _cfg(weekly={"mon": [["05:00", "17:00"]]}, bed_clear_minutes=5)
    assert printer_ready_at(end, enabled, "UTC") == datetime(2026, 10, 12, 5, 5, tzinfo=timezone.utc)

    empty = _cfg(weekly={}, bed_clear_minutes=5)
    assert printer_ready_at(end, empty, "UTC") is None


def test_current_or_next_window_returns_active_and_upcoming_bounds():
    cfg = _cfg(weekly={"mon": [["09:00", "17:00"]]})
    assert current_or_next_window(datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc), cfg, "UTC") == (
        datetime(2026, 10, 12, 9, 0, tzinfo=timezone.utc),
        datetime(2026, 10, 12, 17, 0, tzinfo=timezone.utc),
        True,
    )
    assert current_or_next_window(datetime(2026, 10, 12, 7, 0, tzinfo=timezone.utc), cfg, "UTC") == (
        datetime(2026, 10, 12, 9, 0, tzinfo=timezone.utc),
        datetime(2026, 10, 12, 17, 0, tzinfo=timezone.utc),
        False,
    )
    assert current_or_next_window(datetime(2026, 10, 12, 7, 0, tzinfo=timezone.utc), default_attended_hours(), "UTC") is None


# ---------------- Validation & Pruning ----------------

@pytest.mark.parametrize(
    "bad_payload",
    [
        {"enabled": "yes"},
        {"bed_clear_minutes": -1},
        {"bed_clear_minutes": 121},
        {"bed_clear_minutes": True},
        {"weekly": {"funday": [["09:00", "17:00"]]}},
        {"weekly": {"mon": [["08:00", "09:00"], ["10:00", "11:00"], ["12:00", "13:00"], ["14:00", "15:00"], ["16:00", "17:00"]]}},
        {"weekly": {"mon": [["22:00", "06:00"]]}},  # crosses midnight
        {"weekly": {"mon": [["09:00", "09:00"]]}},  # zero length
        {"weekly": {"mon": [["25:00", "26:00"]]}},  # bad HH:MM
        {"visits": [{"start": "2026-10-12T12:00:00Z", "end": "2026-10-12T10:00:00Z"}]},
        {"away": [{"start": "not-a-date", "end": "2026-10-12T10:00:00Z"}]},
        {"unknown_key": 123},
    ],
)
def test_validate_attended_hours_rejects_invalid_payloads(bad_payload):
    with pytest.raises(ValueError):
        validate_attended_hours(bad_payload, now=datetime(2026, 10, 1, tzinfo=timezone.utc))


def test_validate_prunes_past_visits_and_absences():
    now = datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)
    cleaned = validate_attended_hours(
        {
            "enabled": True,
            "weekly": {"mon": [["09:00", "17:00"]]},
            "visits": [
                {"start": "2026-10-10T10:00:00Z", "end": "2026-10-10T12:00:00Z"},  # past -> pruned
                {"start": "2026-10-20T10:00:00Z", "end": "2026-10-20T12:00:00Z"},  # future -> kept
            ],
            "away": [
                {"start": "2026-10-15T08:00:00Z", "end": "2026-10-15T12:00:00Z"},  # ended at now -> pruned
                {"start": "2026-10-15T11:00:00Z", "end": "2026-10-15T14:00:00Z"},  # active -> kept
            ],
            "bed_clear_minutes": 10,
        },
        now=now,
    )
    assert cleaned["visits"] == [{"start": "2026-10-20T10:00:00Z", "end": "2026-10-20T12:00:00Z"}]
    assert cleaned["away"] == [{"start": "2026-10-15T11:00:00Z", "end": "2026-10-15T14:00:00Z"}]
    assert cleaned["bed_clear_minutes"] == 10


# ---------------- GET/PUT /config route contract ----------------

def _config_client(db, actor):
    from core.db import get_db
    from core.dependencies import get_current_user
    from modules.system.routes_config import router

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: actor
    return TestClient(app)


def test_config_attended_hours_roundtrip_and_permissions(review_db):  # noqa: F811
    superadmin = {"id": 10, "role": "admin", "group_id": None, "is_active": True}
    viewer = {"id": 1, "role": "viewer", "group_id": 1, "is_active": True}
    admin_client = _config_client(review_db, superadmin)
    viewer_client = _config_client(review_db, viewer)

    # Defaults: off, bed_clear_minutes=5
    res = viewer_client.get("/api/config")
    assert res.status_code == 200
    body = res.json()
    assert body["attended_hours"]["enabled"] is False
    assert body["attended_hours"]["bed_clear_minutes"] == 5
    assert body["attended_hours_window"] is None

    # Viewer cannot edit
    payload = {
        "enabled": True,
        "weekly": {"mon": [["09:00", "17:00"]], "tue": [["09:00", "17:00"]], "wed": [["09:00", "17:00"]],
                   "thu": [["09:00", "17:00"]], "fri": [["09:00", "17:00"]], "sat": [], "sun": []},
        "visits": [{"start": "2099-01-03T10:00:00Z", "end": "2099-01-03T13:00:00Z"}],
        "away": [],
        "bed_clear_minutes": 15,
    }
    assert viewer_client.put("/api/config", json={"attended_hours": payload}).status_code == 403

    # Superadmin invalid payload rejected (422)
    bad = {**payload, "weekly": {**payload["weekly"], "mon": [["22:00", "06:00"]]}}
    assert admin_client.put("/api/config", json={"attended_hours": bad}).status_code == 422

    # Superadmin valid save persists and is readable by viewer
    saved = admin_client.put("/api/config", json={"attended_hours": payload})
    assert saved.status_code == 200, saved.text
    after = viewer_client.get("/api/config").json()
    assert after["attended_hours"]["enabled"] is True
    assert after["attended_hours"]["bed_clear_minutes"] == 15
    assert after["attended_hours"]["weekly"]["mon"] == [["09:00", "17:00"]]
    assert after["attended_hours"]["visits"] == [{"start": "2099-01-03T10:00:00Z", "end": "2099-01-03T13:00:00Z"}]
    assert after["attended_hours_window"] is not None
    assert set(after["attended_hours_window"]) == {"start", "end", "active"}


def test_attendance_operations_registered_once_per_api_prefix():
    from collections import Counter
    from fastapi.routing import APIRoute
    from modules.system import register

    app = FastAPI()
    register(app, None)
    paths = app.openapi()["paths"]
    registered = Counter((route.path, method) for route in app.routes
                         if isinstance(route, APIRoute) for method in route.methods)
    for prefix in ["/api", "/api/v1"]:
        for kind in ["visits", "absences"]:
            for suffix in ["", "/remove"]:
                path = f"{prefix}/config/attended-hours/{kind}{suffix}"
                assert set(paths[path]) == {"post"}
                assert registered[path, "POST"] == 1


def test_partial_settings_and_individual_exceptions(review_db):
    admin = _config_client(review_db, {"id": 10, "role": "admin", "group_id": None})
    viewer = _config_client(review_db, {"id": 1, "role": "viewer", "group_id": 1})
    window = {"start": "2099-01-03T10:00:00Z", "end": "2099-01-03T13:00:00Z"}
    weekly = {"mon": [["09:00", "12:00"], ["11:00", "17:00"]]}
    assert admin.put("/api/config", json={"attended_hours": {"enabled": True, "weekly": weekly}}).is_success
    assert admin.put("/api/config", json={"attended_hours": {"bed_clear_minutes": 8}}).is_success
    assert admin.put("/api/config", json={"attended_hours": {"weekly": {"fri": [["10:00", "11:00"]]}}}).is_success
    cfg = admin.get("/api/config").json()["attended_hours"]
    assert cfg["enabled"] and cfg["weekly"]["mon"] == [["09:00", "17:00"]]
    for path, key in [("visits", "visits"), ("absences", "away")]:
        url = f"/api/config/attended-hours/{path}"
        for endpoint in [url, url + "/remove"]:
            operations = admin.app.openapi()["paths"][endpoint]
            assert set(operations) == {"post"}
            response_schema = operations["post"]["responses"]["200"]["content"]["application/json"]["schema"]
            assert response_schema["$ref"].endswith("/AttendedHoursResponse")
            assert viewer.post(endpoint, json=window).status_code == 403
            bad = {**window, "start": "2099-01-03T10:00:00"}
            res = admin.post(endpoint, json=bad)
            assert (res.status_code, res.json()["detail"]) == (400, "Give the time with a time zone offset.")
        assert admin.post(url, json=window).json()[key] == [window]
        assert admin.post(url, json=window).json()[key] == [window, window]
        equivalent = {"start": "2099-01-03T05:00:00-05:00", "end": "2099-01-03T13:00:00.000Z"}
        assert admin.post(url + "/remove", json=equivalent).json()[key] == [window]
        different_instant = {**window, "start": "2099-01-03T10:00:00.000001Z"}
        assert admin.post(url + "/remove", json=different_instant).status_code == 404
        assert admin.request("DELETE", url, json=window).status_code == 405
        response = admin.put("/api/config", json={"attended_hours": {key: [bad]}})
        assert (response.status_code, response.json()["detail"]) == (400, "Give the time with a time zone offset.")


def test_continuous_window_has_open_end(review_db):
    from core.attended_hours import set_attended_hours
    cfg = _cfg(weekly={day: [["00:00", "24:00"]] for day in default_attended_hours()["weekly"]})
    start, end, active = current_or_next_window(datetime(2026, 10, 12, tzinfo=timezone.utc), cfg)
    assert active and end is None
    set_attended_hours(review_db, cfg)
    review_db.commit()
    client = _config_client(review_db, {"role": "viewer", "group_id": 1})
    summary = client.get("/api/config").json()["attended_hours_window"]
    assert summary["active"] and summary["end"] is None


def test_concurrent_visits_retain_both_entries(review_db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy.orm import Session
    from core.attended_hours import get_attended_hours, set_attended_hours

    engine = review_db.get_bind()
    both_ready = Barrier(2)

    def add(day):
        with Session(engine) as db:
            window = {"start": f"2099-01-{day}T10:00:00Z", "end": f"2099-01-{day}T12:00:00Z"}
            both_ready.wait(timeout=5)
            set_attended_hours(db, {}, exception=("visits", window, False))
            db.commit()
            return window

    with ThreadPoolExecutor(2) as pool:
        expected = list(pool.map(add, ["10", "11"]))
    assert get_attended_hours(review_db)["visits"] == expected


def test_invalid_attendance_rejects_other_config_edits(review_db):
    client = _config_client(review_db, {"id": 10, "role": "admin", "group_id": None})
    before = client.get("/api/config").json()["farm_timezone"]
    response = client.put("/api/config", json={"farm_timezone": "Asia/Tokyo",
                                               "attended_hours": {"bed_clear_minutes": -1}})
    assert response.status_code == 422
    assert client.get("/api/config").json()["farm_timezone"] == before
    error, = response.json()["detail"]
    assert error["loc"] == ["body", "attended_hours"]
    assert error["type"] == "value_error"


@pytest.mark.parametrize("kind", ["visits", "absences"])
def test_unsuccessful_exception_edit_leaves_no_audit(review_db, kind):
    from sqlalchemy import text
    client = _config_client(review_db, {"id": 10, "role": "admin", "group_id": None})
    url = f"/api/config/attended-hours/{kind}"
    audits = text("SELECT COUNT(*) FROM audit_logs")
    before = review_db.scalar(audits)
    expired = {"start": "2000-01-01T00:00:00Z", "end": "2000-01-01T01:00:00Z"}
    response = client.post(url, json=expired)
    assert (response.status_code, response.json()["detail"]) == (400, "That time has already passed.")
    missing = {"start": "2099-01-01T00:00:00Z", "end": "2099-01-01T01:00:00Z"}
    assert client.post(url + "/remove", json=missing).status_code == 404
    assert review_db.scalar(audits) == before


def test_concurrent_save_exhaustion_is_a_conflict(review_db, monkeypatch):
    from sqlalchemy.sql.dml import Insert
    from types import SimpleNamespace
    execute = review_db.execute
    attempts = []

    def conflict(statement, *args, **kwargs):
        if isinstance(statement, Insert):
            attempts.append(statement)
            assert len(attempts) <= 5
            return SimpleNamespace(rowcount=0)
        return execute(statement, *args, **kwargs)

    monkeypatch.setattr(review_db, "execute", conflict)
    client = _config_client(review_db, {"id": 10, "role": "admin", "group_id": None})
    response = client.put("/api/config", json={"attended_hours": {"enabled": True}})
    assert (response.status_code, response.json()["detail"]) == (409, "The setting changed while saving. Try again.")
    assert len(attempts) == 5


@pytest.mark.parametrize("stored", [None, "broken-json"])
def test_save_overwrites_unreadable_existing_value(review_db, monkeypatch, stored):
    from sqlalchemy import text
    from sqlalchemy.sql.dml import Insert
    # Simulate a legacy nullable table on this fixture connection.
    review_db.execute(text("CREATE TEMP TABLE system_config (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)"))
    review_db.execute(text("INSERT INTO system_config (key,value) VALUES ('attended_hours',:value)"), {"value": stored})
    execute = review_db.execute

    def existing_row(statement, *args, **kwargs):
        assert not isinstance(statement, Insert), "existing rows must use the conditional UPDATE"
        return execute(statement, *args, **kwargs)

    monkeypatch.setattr(review_db, "execute", existing_row)
    assert set_attended_hours(review_db, {"enabled": True}) == {**default_attended_hours(), "enabled": True}
    assert get_attended_hours(review_db)["enabled"]
