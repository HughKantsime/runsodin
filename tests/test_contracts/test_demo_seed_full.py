"""Contract tests for the full demo seed (ops/seed_demo_full.py).

Runs the full demo seed against a fresh bootstrapped SQLite database (no network,
no real licence key) and verifies that every list endpoint used by the web app's
main pages returns HTTP 200 with seeded rows as an admin, plus verifies the
licence step's writable/unwritable handling and --no-license switch.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.auth import create_access_token
from core.db import get_db
from core.registry import registry
from core.schema import bootstrap_database

ROOT = Path(__file__).resolve().parents[2]
OPS_DIR = ROOT / "ops"
BACKEND_DIR = ROOT / "backend"


@pytest.mark.parametrize("missing", ["passlib", "bcrypt"])
def test_missing_password_dependency_stops_seed_before_wipe(tmp_path, monkeypatch, missing):
    monkeypatch.syspath_prepend(str(OPS_DIR))
    import seed_demo_full
    from passlib.context import CryptContext
    from passlib.exc import MissingBackendError

    if missing == "passlib":
        monkeypatch.setitem(sys.modules, "passlib.context", None)
    else:
        def unavailable(*args, **kwargs):
            raise MissingBackendError("no bcrypt backend")

        monkeypatch.setattr(CryptContext, "hash", unavailable)

    db_path = tmp_path / "existing.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE users (username TEXT)")
        db.execute("INSERT INTO users VALUES ('existing')")
        db.commit()
        with pytest.raises(SystemExit, match=missing):
            seed_demo_full.main(["--db", str(db_path), "--no-license"])
        assert db.execute("SELECT username FROM users").fetchall() == [("existing",)]


def _seed_fresh_db(db_path: Path, *, extra_args: tuple[str, ...] = ("--no-license",), env_overrides: dict | None = None):
    """Bootstrap a fresh SQLite database and run ops/seed_demo_full.py against it."""
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    bootstrap_database(engine, BACKEND_DIR)
    engine.dispose()

    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(BACKEND_DIR), str(OPS_DIR)]),
        "PYTHONUNBUFFERED": "1",
    }
    if env_overrides:
        env.update(env_overrides)
    result = subprocess.run(
        [sys.executable, str(OPS_DIR / "seed_demo_full.py"), "--db", str(db_path), *extra_args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return result


def _build_api_client(db_path: Path, monkeypatch):
    """Mount all routers for seeded domains against the seeded SQLite database."""
    from core import db as core_db
    from core.config import settings
    from modules.archives.routes import archives_crud, projects
    from modules.inventory.routes import conflicts, drying_logs, filament_library, rfid_onboarding, spools, stock
    from modules.jobs import recent_terminal, scheduler_routes
    from modules.jobs.routes import jobs_crud, presets
    from modules.models_library.routes import models_crud, print_files
    from modules.notifications.routes import alerts
    from modules.orders.routes import consumables, orders_crud, products
    from modules.organizations import routes_sessions, routes_users
    from modules.organizations.services import EducationPolicyService
    from modules.printers import camera_routes, routes_crud, routes_nozzle, routes_status
    from modules.reporting.routes import analytics, cost_per_print, exports
    from modules.system import profile_routes, routes_audit_integrity, routes_maintenance
    from modules.vision.routes import detections

    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    monkeypatch.setattr(core_db, "engine", engine)
    monkeypatch.setattr(core_db, "SessionLocal", SessionLocal)
    monkeypatch.setattr(settings, "spoolman_url", "")
    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())

    app = FastAPI()
    for router in (
        archives_crud.router,
        projects.router,
        camera_routes.router,
        detections.router,
        profile_routes.router,
        print_files.router,
        routes_crud.router,
        routes_status.router,
        routes_nozzle.router,
        recent_terminal.router,
        jobs_crud.router,
        presets.router,
        scheduler_routes.router,
        orders_crud.router,
        products.router,
        consumables.router,
        stock.router,
        conflicts.router,
        rfid_onboarding.router,
        spools.router,
        drying_logs.router,
        filament_library.router,
        models_crud.router,
        alerts.router,
        routes_users.router,
        routes_sessions.router,
        exports.router,
        analytics.router,
        cost_per_print.router,
        routes_maintenance.router,
        routes_audit_integrity.router,
    ):
        app.include_router(router, prefix="/api")

    def override_db():
        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    client = TestClient(app, raise_server_exceptions=False)
    token = create_access_token({"sub": "demo", "role": "admin"})
    client.headers["Authorization"] = f"Bearer {token}"
    return client, engine


def test_demo_seed_full_all_list_endpoints_return_200_with_rows(tmp_path, monkeypatch, enterprise_license):
    """Running the full demo seed populates rows every main list endpoint reads cleanly as admin."""
    db_path = tmp_path / "demo.db"
    result = _seed_fresh_db(db_path)
    assert result.returncode == 0, f"seed_demo_full.py failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"

    client, engine = _build_api_client(db_path, monkeypatch)
    try:
        list_endpoints = [
            "/api/printers",
            "/api/printers?active_only=true",
            "/api/jobs",
            "/api/jobs?status=pending&status=scheduled",
            "/api/jobs/recent-terminal",
            "/api/orders",
            "/api/alerts",
            "/api/alerts?alert_type=maintenance_overdue",
            "/api/alerts?severity=warning",
            "/api/models",
            "/api/models-with-pricing",
            "/api/spools",
            "/api/spools?status=active",
            "/api/spools/reorder",
            "/api/spools/low-stock",
            "/api/filaments",
            "/api/filaments/combined",
            "/api/filament-library",
            "/api/products",
            "/api/consumables",
            "/api/print-jobs",
            "/api/print-jobs?status=running",
            "/api/print-jobs/stats",
            "/api/users",
            "/api/maintenance/tasks",
            "/api/maintenance/logs",
            "/api/maintenance/status",
        ]
        for path in list_endpoints:
            resp = client.get(path)
            assert resp.status_code == 200, f"GET {path} returned {resp.status_code}: {resp.text[:500]}"
            data = resp.json()
            assert isinstance(data, list) and len(data) >= 1, f"GET {path} returned no seeded rows: {data!r}"

        # Use the same verifier as sign-in, without emitting credentials on failure.
        from core.auth import verify_password
        monkeypatch.syspath_prepend(str(OPS_DIR))
        from seed_demo_data import USERS
        with sqlite3.connect(db_path) as db:
            hashes = dict(db.execute("SELECT username, password_hash FROM users"))
        assert all(verify_password(password, hashes[name]) for name, password, _, _ in USERS)

        # Verify printers have non-null defaults and populated slots
        printers = client.get("/api/printers").json()
        first_printer_id = printers[0]["id"]
        for p in printers:
            assert isinstance(p["tags"], list)
            assert isinstance(p["timelapse_enabled"], bool)
            assert isinstance(p["shared"], bool)

        # Verify jobs have integer user IDs for submitted_by and valid lowercase statuses
        jobs = client.get("/api/jobs").json()
        user_ids = {u["id"] for u in client.get("/api/users").json()}
        for j in jobs:
            assert j["submitted_by"] in user_ids, f"unexpected submitted_by={j['submitted_by']!r}"
            assert j["status"] == j["status"].lower()

        # Verify detail / per-printer / aggregate endpoints for seeded tables
        slots_resp = client.get(f"/api/printers/{first_printer_id}/slots")
        assert slots_resp.status_code == 200 and len(slots_resp.json()) >= 1

        telemetry_resp = client.get(f"/api/printers/{first_printer_id}/telemetry")
        assert telemetry_resp.status_code == 200 and len(telemetry_resp.json()) >= 1

        nozzle_resp = client.get(f"/api/printers/{first_printer_id}/nozzle")
        assert nozzle_resp.status_code == 200 and nozzle_resp.json()["printer_id"] == first_printer_id

        nozzle_hist_resp = client.get(f"/api/printers/{first_printer_id}/nozzle/history")
        assert nozzle_hist_resp.status_code == 200 and len(nozzle_hist_resp.json()) >= 1

        bambu_printers = [p["id"] for p in printers if p.get("api_type") == "bambu"]
        hms_totals = []
        for pid in bambu_printers:
            r = client.get(f"/api/printers/{pid}/hms-history")
            assert r.status_code == 200, f"GET /api/printers/{pid}/hms-history -> {r.status_code}: {r.text[:300]}"
            hms_totals.append(r.json()["total"])
            assert bool(r.json()["entries"]) == bool(r.json()["total"])
        assert sum(hms_totals) >= 1, "expected at least one seeded HMS error on Bambu printers"

        order_id = client.get("/api/orders").json()[0]["id"]
        order_detail = client.get(f"/api/orders/{order_id}")
        assert order_detail.status_code == 200 and len(order_detail.json()["items"]) >= 1

        job_detail = client.get(f"/api/jobs/{jobs[0]['id']}")
        assert job_detail.status_code == 200

        timeline = client.get("/api/timeline")
        assert timeline.status_code == 200 and len(timeline.json()["printers"]) >= 1 and len(timeline.json()["slots"]) >= 1

        alert_summary = client.get("/api/alerts/summary")
        assert alert_summary.status_code == 200 and alert_summary.json()["total"] >= 1

        unread = client.get("/api/alerts/unread-count")
        assert unread.status_code == 200 and unread.json()["unread_count"] >= 1

        audit_logs = client.get("/api/audit-logs")
        assert audit_logs.status_code == 200 and audit_logs.json()["total"] >= 1 and len(audit_logs.json()["logs"]) >= 1

        audit_verify = client.get("/api/audit-logs/verify")
        assert audit_verify.status_code == 200 and audit_verify.json()["ok"] is True

        stats = client.get("/api/stats")
        assert stats.status_code == 200 and stats.json()["printers"]["total"] >= 1

        analytics_resp = client.get("/api/analytics")
        assert analytics_resp.status_code == 200 and analytics_resp.json()["printer_stats"]

        usage = client.get("/api/education/usage-report")
        assert usage.status_code == 200 and usage.json()["users"]

        accuracy = client.get("/api/analytics/time-accuracy")
        assert accuracy.status_code == 200
        assert accuracy.json()["total_jobs"] + accuracy.json()["jobs_with_unknown_estimate"] > 0

        inventory = client.get("/api/inventory/conflicts")
        assert inventory.status_code == 200 and inventory.json()["slots"]

        # These pages also read collections for which the demo creates no rows.
        # Keep checking their response shape if the seed later gains those records.
        for path, key in (
            ("/api/print-files", None), ("/api/presets", None), ("/api/cameras", None),
            ("/api/profiles", "profiles"), ("/api/projects", None),
            ("/api/archives", "items"), ("/api/archives/log", "items"),
            ("/api/timelapses", "timelapses"), ("/api/vision/detections", "items"),
            ("/api/analytics/cost-per-print", "rows"), ("/api/alerts?needs_you=true", None),
            ("/api/spools/rfid-onboarding", None), ("/api/spools/spoolman-link-conflicts", None),
            ("/api/sessions", None), ("/api/admin/sessions", None),
            ("/api/tokens?managed_square_setup=true", None),
        ):
            response = client.get(path)
            assert response.status_code == 200, path
            body = response.json()
            assert isinstance(body[key] if key else body, list), path

        failures = client.get("/api/analytics/failures")
        assert failures.status_code == 200 and failures.json()["total_completed"] >= 1
    finally:
        client.close()
        engine.dispose()


def _write_throwaway_key(path: Path) -> Ed25519PrivateKey:
    key = Ed25519PrivateKey.generate()
    path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return key


def test_demo_seed_license_writes_where_app_reads_it(tmp_path, monkeypatch):
    """When writable, the licence step writes where license_manager reads it."""
    if str(OPS_DIR) not in sys.path:
        sys.path.insert(0, str(OPS_DIR))
    import license_manager as lm
    import seed_demo_data

    key_path = tmp_path / "odin_private.pem"
    issuer = _write_throwaway_key(key_path)
    lic_dir = tmp_path / "lic-dir"
    lic_dir.mkdir()
    target = lic_dir / lm.LICENSE_FILENAME

    monkeypatch.setenv("LICENSE_DIR", str(lic_dir))
    monkeypatch.delenv("ODIN_LICENSE_FILE", raising=False)
    monkeypatch.setattr(lm, "LICENSE_DIR", str(lic_dir))
    monkeypatch.setattr(
        lm,
        "ODIN_PUBLIC_KEY",
        issuer.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode(),
    )
    monkeypatch.setattr(lm, "_cached_license", None)
    monkeypatch.setattr(lm, "_cached_mtime", 0)

    seed_demo_data.generate_license(key_path=str(key_path))

    assert target.is_file()
    assert lm._find_license_file() == str(target)
    info = lm.load_license()
    assert info.valid is True and info.tier == "enterprise"


def test_demo_seed_license_unwritable_prints_plain_line_and_exits_zero(tmp_path, monkeypatch, capsys):
    """When the licence target is not writable, the seed prints one plain line and exits 0 without chmod."""
    if str(OPS_DIR) not in sys.path:
        sys.path.insert(0, str(OPS_DIR))
    import seed_demo_data

    key_path = tmp_path / "odin_private.pem"
    _write_throwaway_key(key_path)

    readonly_dir = tmp_path / "readonly-data"
    readonly_dir.mkdir()
    target = readonly_dir / "odin.license"
    readonly_dir.chmod(0o555)
    try:
        if os.geteuid() == 0:
            # Root bypasses 0555 directory permissions; use a non-directory path component.
            blocker = tmp_path / "not-a-dir"
            blocker.write_text("x", encoding="utf-8")
            target = blocker / "odin.license"

        monkeypatch.setenv("ODIN_LICENSE_FILE", str(target))
        db_path = tmp_path / "demo-unwritable.db"
        result = _seed_fresh_db(
            db_path,
            extra_args=(),
            env_overrides={
                "ODIN_LICENSE_FILE": str(target),
                "ODIN_LICENSE_PRIVATE_KEY": str(key_path),
            },
        )
        assert result.returncode == 0, f"expected exit 0, got {result.returncode}\nSTDERR:\n{result.stderr}"
        assert not target.exists()
        matching_lines = [line for line in result.stdout.splitlines() if str(target) in line]
        assert len(matching_lines) == 1, f"expected one plain line mentioning {target}, got: {matching_lines!r}"
        if os.geteuid() != 0:
            assert stat.S_IMODE(readonly_dir.stat().st_mode) == 0o555
    finally:
        readonly_dir.chmod(0o755)
