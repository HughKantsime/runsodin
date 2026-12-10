"""Contract test for the 2.10.0 demo scenario (ops/seed_demo_2100.py).

Seeds a fresh bootstrapped SQLite database through the real application (full app,
Enterprise licence from a throwaway issuer), then reads, as the seeded admin, every
endpoint the captured screens use: filament demand and the queue-shortage alert,
the order print progress with pieces still owed, serial numbers and packing, the
organisation budget, and the Timeline reservation. Each answers 200 with seeded rows.
"""
from __future__ import annotations

import secrets
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.schema import bootstrap_database

ROOT = Path(__file__).resolve().parents[2]
OPS_DIR = ROOT / "ops"
BACKEND_DIR = ROOT / "backend"
ADMIN = "demo-admin"
# A fresh value per run for the throwaway database; nothing is stored.
PASSWORD = secrets.token_urlsafe(18) + "aA1!"


def _app_on(db_path, monkeypatch):
    from core import db as core_db
    from core.config import settings

    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    bootstrap_database(engine, BACKEND_DIR)
    session_factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    monkeypatch.setattr(core_db, "engine", engine)
    monkeypatch.setattr(core_db, "SessionLocal", session_factory)
    monkeypatch.setattr(settings, "spoolman_url", "")
    monkeypatch.setattr(settings, "api_key", "")
    from core.app import create_app
    return create_app(), engine, session_factory


def test_demo_seed_2100_screens_read_seeded_rows(tmp_path, monkeypatch, enterprise_license):
    monkeypatch.syspath_prepend(str(OPS_DIR))
    import seed_demo_2100

    app, engine, session_factory = _app_on(tmp_path / "demo.db", monkeypatch)
    client = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    try:
        manifest, _ = seed_demo_2100.seed(client, ADMIN, PASSWORD, session_factory=session_factory)
        assert manifest["server_errors"] == []
        login = client.post("/api/auth/login", data={"username": ADMIN, "password": PASSWORD})
        assert login.status_code == 200
        client.cookies.clear()
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"

        def get(path, **params):
            response = client.get("/api" + path, params=params)
            assert response.status_code == 200, f"GET {path} -> {response.status_code}: {response.text[:300]}"
            return response.json()

        # Spools > Demand: short rows first, some rows with enough stock, order demand included.
        demand = get("/spools/demand")
        rows = demand["rows"]
        assert demand["includes_orders"] is True
        assert rows[0]["short"] and rows[0]["first_short_job"]
        assert rows[0]["shortfall_g"] == max(r["shortfall_g"] for r in rows)
        assert any(not r["short"] and not r["below_threshold_after"] for r in rows)
        assert any(r["owed_g"] > 0 for r in rows)
        assert any(r["daily_use_g"] is not None for r in rows)
        assert demand["unknown"] == []
        alerts = get("/alerts")
        short_titles = {r["color_name"] for r in rows if r["short"]}
        # Raised once for the farm and once for the studio, whose queue shares the stock.
        assert manifest["alerts_raised"] >= len(short_titles)
        assert {a["title"] for a in alerts if a["title"].startswith("Not enough")} == {
            f"Not enough {r['material']} {r['color_name']} for queued prints" for r in rows if r["short"]}

        # Orders: print progress with pieces made, in progress, lost and still owed.
        orders = get("/orders")
        assert {o["order_number"] for o in orders} == {"2101", "2102"}
        first = manifest["orders"][0]["id"]
        owed = get(f"/orders/{first}/owed")
        assert owed["can_queue"] is True
        components = [c for line in owed["items"] for c in line["components"]]
        assert all(c["completed"] and c["in_hand"] and c["owed"] for c in components)
        detail = get(f"/orders/{first}")
        assert detail["items"][0]["packed_count"] == len(manifest["packed_serials"]) > 0
        assert detail["items"][0]["packed_serials"] == manifest["packed_serials"]

        # Serial numbers: sequence, piece lookup, label designs.
        assert get("/serial-sequences", org_id=0)
        piece = get(f"/serials/{manifest['serials'][-1]}", details="true")
        assert piece["serial"] == manifest["serials"][-1]
        assert isinstance(get("/serials/labels/designs"), dict)

        # Settings > Organizations > Budget: spent and reserved against the limit.
        org = manifest["org"]["id"]
        assert any(o["id"] == org for o in get("/orgs"))
        budget = get(f"/orgs/{org}/settings", include_budget_usage="true")["budget_usage"]
        assert budget["amount"] == seed_demo_2100.ORG_BUDGET
        assert budget["spent"] > 0 and budget["reserved"] > 0 and budget["remaining"] > 0
        assert budget["unpriced_jobs"] == 0

        # Timeline: queued plates and the studio's reservation.
        timeline = get("/timeline")
        assert timeline["reservations_enabled"] is True
        assert [r["id"] for r in timeline["reservations"]] == [manifest["reservation"]]
        assert timeline["reservations"][0]["holder"] == seed_demo_2100.ORG_NAME
        assert len(timeline["slots"]) >= 10
        assert len(get("/printers")) == len(seed_demo_2100.PRINTERS)
    finally:
        client.close()
        engine.dispose()
        sys.modules.pop("seed_demo_2100", None)
