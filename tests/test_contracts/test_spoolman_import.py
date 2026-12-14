"""F27 slice B (Spoolman import) and B189 (use spool with unknown remaining weight)."""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.app_errors import register_error_handlers
from core.config import settings
from core.db import get_db
from core.dependencies import get_current_user
from core.middleware.dry_run import dry_run_middleware
from core.spoolman_client import SpoolmanRowLimitError, fetch_filaments, fetch_spools
from modules.inventory.spoolman_projection import project_filament, project_spool
from modules.inventory.models import FilamentLibrary, Spool
from modules.inventory.routes import spoolman as spoolman_routes
from modules.inventory.routes import spools as spools_routes
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db, review_session  # noqa: F401

OPERATOR_ORG1 = {"id": 4, "username": "op1", "role": "operator", "group_id": 1, "is_active": True}
OPERATOR_ORG2 = {"id": 6, "username": "op2", "role": "operator", "group_id": 2, "is_active": True}
VIEWER_ORG1 = {"id": 5, "username": "view1", "role": "viewer", "group_id": 1, "is_active": True}


class FakeSpoolman:
    """Local HTTP Spoolman double supporting limit/offset paging and PUT /use."""

    def __init__(self, spools=None, filaments=None):
        self.spools: list[dict] = list(spools or [])
        self.filaments: list[dict] = list(filaments or [])
        self.requests: list[tuple[str, str, object]] = []
        self.use_event = threading.Event()
        self.use_calls: list[tuple[int, dict]] = []
        peer = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, body):
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parsed = urlsplit(self.path)
                qs = parse_qs(parsed.query)
                peer.requests.append(("GET", self.path, None))
                if parsed.path in ("/api/v1/spool", "/api/v1/filament"):
                    items = peer.spools if parsed.path == "/api/v1/spool" else peer.filaments
                    if "limit" in qs or "offset" in qs:
                        offset = int(qs.get("offset", ["0"])[0])
                        limit = int(qs.get("limit", [str(len(items))])[0])
                        return self._send(200, items[offset:offset + limit])
                    return self._send(200, items)
                return self._send(404, {"detail": "Not Found"})

            def do_PUT(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                peer.requests.append(("PUT", self.path, body))
                parts = self.path.strip("/").split("/")
                if len(parts) == 5 and parts[:3] == ["api", "v1", "spool"] and parts[4] == "use":
                    peer.use_calls.append((int(parts[3]), body))
                    peer.use_event.set()
                    return self._send(200, {"id": int(parts[3])})
                return self._send(404, {"detail": "Not Found"})

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _make_spool(
    sid: int,
    *,
    fil_id: int | None = 100,
    vendor_name: str | None = "Prusament",
    vendor_tare: float | None = None,
    fil_name: str | None = "Jet Black",
    material: str | None = "PLA",
    fil_weight: float | None = 1000.0,
    fil_tare: float | None = 200.0,
    initial_weight: float | None = 1000.0,
    spool_weight: float | None = None,
    used_weight: float | None = 250.0,
    remaining_weight: float | None = 750.0,
    price: float | None = 29.99,
    location: str | None = "Shelf A",
    lot_nr: str | None = "LOT-42",
    comment: str | None = "Primary roll",
    archived: bool = False,
    color_hex: str | None = "112233FF",
    multi_color_hexes: str | None = None,
    multi_color_direction: str | None = None,
    density: float | None = 1.24,
    diameter: float | None = 1.75,
    extruder_temp: int | None = 215,
    bed_temp: int | None = 60,
    article_number: str | None = "ART-99",
    external_id: str | None = "ext-99",
    include_filament: bool = True,
) -> dict:
    filament = None
    if include_filament:
        filament = {
            "id": fil_id,
            "name": fil_name,
            "vendor": {"name": vendor_name, "empty_spool_weight": vendor_tare},
            "material": material,
            "price": 24.5,
            "density": density,
            "diameter": diameter,
            "weight": fil_weight,
            "spool_weight": fil_tare,
            "article_number": article_number,
            "settings_extruder_temp": extruder_temp,
            "settings_bed_temp": bed_temp,
            "color_hex": color_hex,
            "multi_color_hexes": multi_color_hexes,
            "multi_color_direction": multi_color_direction,
            "external_id": external_id,
            "secret_upstream_only": "UPSTREAM-SECRET-BODY",
        }
    return {
        "id": sid,
        "filament": filament,
        "initial_weight": initial_weight,
        "spool_weight": spool_weight,
        "used_weight": used_weight,
        "remaining_weight": remaining_weight,
        "price": price,
        "location": location,
        "lot_nr": lot_nr,
        "comment": comment,
        "archived": archived,
        "first_used": "2026-01-01T00:00:00Z",
        "last_used": "2026-01-05T00:00:00Z",
        "registered": "2026-01-01T00:00:00Z",
        "extra_unprojected": "UPSTREAM-SECRET-BODY",
    }


@pytest.fixture
def peer(monkeypatch):
    from tests.support.loopback_devices import allow_loopback_devices
    allow_loopback_devices(monkeypatch)
    monkeypatch.delenv("ODIN_ITAR_MODE", raising=False)
    fake = FakeSpoolman()
    monkeypatch.setattr(settings, "spoolman_url", fake.url)
    yield fake
    fake.close()


def _make_client(binding, user=OPERATOR_ORG1):
    app = FastAPI()
    register_error_handlers(app)
    app.middleware("http")(dry_run_middleware)
    app.include_router(spoolman_routes.router, prefix="/api")
    app.include_router(spools_routes.router, prefix="/api")

    def _db():
        with Session(binding) as session:
            yield session

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


@pytest.fixture
def api(review_db, peer):
    binding = review_db.get_bind()
    with _make_client(binding) as client:
        yield client, binding, peer


# ---------------------------------------------------------------- Paging & hard cap

def test_paging_reads_1201_spools_across_three_pages_and_filaments_too(peer):
    peer.spools = [_make_spool(i, fil_id=1) for i in range(1, 1202)]
    peer.filaments = [
        {"id": i, "name": f"Fil {i}", "material": "PLA", "vendor": {"name": "V"}}
        for i in range(1, 1202)
    ]

    spools = fetch_spools(timeout=10, project=project_spool)
    assert len(spools) == 1201
    spool_gets = [path for method, path, _ in peer.requests if method == "GET" and path.startswith("/api/v1/spool")]
    assert spool_gets == [
        "/api/v1/spool?limit=500&offset=0&sort=id%3Aasc",
        "/api/v1/spool?limit=500&offset=500&sort=id%3Aasc",
        "/api/v1/spool?limit=500&offset=1000&sort=id%3Aasc",
    ]

    filaments = fetch_filaments(timeout=10, project=project_filament)
    assert len(filaments) == 1201
    fil_gets = [path for method, path, _ in peer.requests if method == "GET" and path.startswith("/api/v1/filament")]
    assert len(fil_gets) == 3


def test_paging_hard_cap_20000_refuses_with_plain_error(api):
    client, _, peer = api
    peer.spools = [{"id": i, "initial_weight": 1000} for i in range(1, 20_002)]

    with pytest.raises(SpoolmanRowLimitError, match="20,000"):
        fetch_spools(timeout=10, project=project_spool)

    resp = client.post("/api/spoolman/import/preview")
    assert resp.status_code == 400
    assert "20,000" in resp.json()["detail"]


# ---------------------------------------------------------------- Preview writes nothing & classification

def test_preview_writes_nothing_and_classifies_all_states(api):
    client, binding, peer = api
    with Session(binding) as db:
        # Linked in org 1 (visible to OPERATOR_ORG1)
        f_linked = FilamentLibrary(brand="B", name="LinkedFil", material="PLA", is_custom=True, spoolman_filament_id=501)
        # Existing matched by spoolman_filament_id
        f_by_id = FilamentLibrary(brand="OtherBrand", name="DifferentName", material="ABS", is_custom=True, spoolman_filament_id=601)
        # Existing matched by exact case-insensitive stripped triple
        f_by_triple = FilamentLibrary(brand="Overture", name="Clear", material="PETG", is_custom=True)
        # Ambiguous triple (two library rows share the same triple -> must create a new filament)
        f_amb1 = FilamentLibrary(brand="Ambig", name="White", material="PLA", is_custom=True)
        f_amb2 = FilamentLibrary(brand="ambig ", name=" white", material="pla", is_custom=True)
        db.add_all([f_linked, f_by_id, f_by_triple, f_amb1, f_amb2])
        db.flush()
        db.execute(text(
            "INSERT INTO spools(id,filament_id,qr_code,initial_weight_g,remaining_weight_g,spool_weight_g,status,spoolman_spool_id,org_id) "
            "VALUES(9001,:f,'SPL-ORG1',1000,800,250,'active',1,1),"
            "(9002,:f,'SPL-SECRET-ORG2',1000,800,250,'active',2,2)"
        ), {"f": f_linked.id})
        db.commit()
        f_by_id_pk = f_by_id.id
        f_by_triple_pk = f_by_triple.id

    peer.spools = [
        _make_spool(1, fil_id=501, comment="ORG1-LINKED"),
        _make_spool(2, fil_id=502, comment="ORG2-PRIVATE-COMMENT", fil_name="ORG2-PRIVATE-FILAMENT"),
        _make_spool(3, fil_id=601, vendor_name="Ignored", fil_name="Ignored", material="PLA"),
        _make_spool(4, fil_id=602, vendor_name=" overture ", fil_name=" CLEAR ", material=" petg "),
        _make_spool(5, fil_id=603, vendor_name="Ambig", fil_name="White", material="PLA"),
        _make_spool(6, fil_id=604, archived=True),
        _make_spool(7, include_filament=False),
        _make_spool(8, fil_id=605, initial_weight=None, fil_weight=None),
    ]

    with Session(binding) as db:
        before = (
            db.execute(text("SELECT COUNT(*) FROM spools")).scalar_one(),
            db.execute(text("SELECT COUNT(*) FROM filament_library")).scalar_one(),
            db.execute(text("SELECT COUNT(*) FROM audit_logs")).scalar_one(),
            db.execute(text("SELECT COUNT(*) FROM spool_usage")).scalar_one(),
        )

    resp = client.post("/api/spoolman/import/preview")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    # Writes nothing
    with Session(binding) as db:
        after = (
            db.execute(text("SELECT COUNT(*) FROM spools")).scalar_one(),
            db.execute(text("SELECT COUNT(*) FROM filament_library")).scalar_one(),
            db.execute(text("SELECT COUNT(*) FROM audit_logs")).scalar_one(),
            db.execute(text("SELECT COUNT(*) FROM spool_usage")).scalar_one(),
        )
    assert after == before

    # Never leaks upstream-only fields or other org's linked spool details
    raw_text = json.dumps(body)
    assert "UPSTREAM-SECRET-BODY" not in raw_text
    assert "SPL-SECRET-ORG2" not in raw_text
    assert "ORG2-PRIVATE-COMMENT" not in raw_text
    assert "ORG2-PRIVATE-FILAMENT" not in raw_text
    assert "9002" not in raw_text

    assert body["totals"]["linked"] == 1
    assert body["totals"]["linked_elsewhere"] == 1
    assert [r["spoolman_spool_id"] for r in body["linked"]] == [1]
    assert body["linked"][0]["odin_qr_code"] == "SPL-ORG1"

    new_by_id = {r["spoolman_spool_id"]: r for r in body["new"]}
    assert set(new_by_id) == {3, 4, 5}
    assert new_by_id[3]["filament_action"] == "existing" and new_by_id[3]["existing_filament_id"] == f_by_id_pk
    assert new_by_id[4]["filament_action"] == "existing" and new_by_id[4]["existing_filament_id"] == f_by_triple_pk
    assert new_by_id[5]["filament_action"] == "create" and new_by_id[5]["existing_filament_id"] is None

    skipped_by_id = {r["spoolman_spool_id"]: r["reason_code"] for r in body["skipped"]}
    assert skipped_by_id == {6: "archived", 7: "no_filament", 8: "no_initial_weight"}

    # include_archived=True moves spool 6 from skipped to new
    resp_arch = client.post("/api/spoolman/import/preview", json={"include_archived": True})
    assert resp_arch.status_code == 200
    arch_new = {r["spoolman_spool_id"]: r for r in resp_arch.json()["new"]}
    assert 6 in arch_new and arch_new[6]["archived"] is True


# ---------------------------------------------------------------- Weights & tare fallbacks

def test_weight_fallback_chain_clamp_and_vendor_tare(api):
    client, binding, peer = api
    peer.spools = [
        # Spool initial & spool tare win; used_weight overrides remaining_weight
        _make_spool(10, fil_id=701, initial_weight=800.0, fil_weight=1000.0,
                    spool_weight=150.0, fil_tare=200.0, vendor_tare=220.0,
                    used_weight=300.0, remaining_weight=999.0),
        # Fallback to filament.weight and filament.spool_weight; used > initial clamps to 0
        _make_spool(11, fil_id=702, initial_weight=None, fil_weight=750.0,
                    spool_weight=None, fil_tare=180.0, vendor_tare=220.0,
                    used_weight=900.0, remaining_weight=50.0),
        # Fallback to vendor.empty_spool_weight (also applied to created filament)
        _make_spool(12, fil_id=703, initial_weight=1000.0,
                    spool_weight=None, fil_tare=None, vendor_tare=210.0,
                    used_weight=0.0, remaining_weight=1000.0),
        # Fallback to ODIN default 250g when no tare anywhere; refill 0g tare respected
        _make_spool(13, fil_id=704, initial_weight=1000.0,
                    spool_weight=None, fil_tare=None, vendor_tare=None,
                    used_weight=100.0, remaining_weight=None),
        _make_spool(14, fil_id=705, initial_weight=1000.0,
                    spool_weight=0.0, fil_tare=200.0, vendor_tare=210.0,
                    used_weight=50.0, remaining_weight=950.0),
    ]

    preview = client.post("/api/spoolman/import/preview").json()
    by_id = {r["spoolman_spool_id"]: r for r in preview["new"]}
    assert (by_id[10]["initial_weight_g"], by_id[10]["spool_weight_g"], by_id[10]["remaining_weight_g"]) == (800.0, 150.0, 500.0)
    assert (by_id[11]["initial_weight_g"], by_id[11]["spool_weight_g"], by_id[11]["remaining_weight_g"]) == (750.0, 180.0, 0.0)
    assert (by_id[12]["initial_weight_g"], by_id[12]["spool_weight_g"], by_id[12]["remaining_weight_g"]) == (1000.0, 210.0, 1000.0)
    assert (by_id[13]["initial_weight_g"], by_id[13]["spool_weight_g"], by_id[13]["remaining_weight_g"]) == (1000.0, 250.0, 900.0)
    assert (by_id[14]["initial_weight_g"], by_id[14]["spool_weight_g"], by_id[14]["remaining_weight_g"]) == (1000.0, 0.0, 950.0)

    confirm = client.post("/api/spoolman/import", json={"snapshot": preview["snapshot"]})
    assert confirm.status_code == 200, confirm.text
    with Session(binding) as db:
        fil_vendor_tare = db.query(FilamentLibrary).filter(FilamentLibrary.spoolman_filament_id == 703).one()
        assert fil_vendor_tare.empty_spool_weight_g == 210.0
        fil_no_tare = db.query(FilamentLibrary).filter(FilamentLibrary.spoolman_filament_id == 704).one()
        assert fil_no_tare.empty_spool_weight_g is None


# ---------------------------------------------------------------- Confirm, subset, refusal, 409, repeat, audit, sync

def test_confirm_subset_refusal_stale_409_repeat_and_audit(api):
    client, binding, peer = api
    peer.spools = [
        _make_spool(20, fil_id=801, multi_color_hexes="#aa1122,bb3344ff", multi_color_direction="coaxial"),
        _make_spool(21, fil_id=802, fil_name="Signal Red", material="PETG", archived=True),
        _make_spool(22, fil_id=803, fil_name="Galaxy Blue", material="PLA"),
    ]

    preview = client.post("/api/spoolman/import/preview").json()
    snap = preview["snapshot"]

    # An ID outside preview's new rows (archived 21, unknown 999) is refused and writes nothing
    for bad_ids in ([21], [999], [20, 21]):
        bad = client.post("/api/spoolman/import", json={"snapshot": snap, "spool_ids": bad_ids})
        assert bad.status_code == 400
    with Session(binding) as db:
        assert db.execute(text("SELECT COUNT(*) FROM spools")).scalar_one() == 0

    # Subset import of only spool 20
    res = client.post("/api/spoolman/import", json={"snapshot": snap, "spool_ids": [20]})
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["created_spools"] == 1
    assert out["created_filaments"] == 1

    with Session(binding) as db:
        sp = db.query(Spool).filter(Spool.spoolman_spool_id == 20).one()
        assert sp.qr_code.startswith("SPL-")
        assert sp.status.value == "active"
        assert sp.storage_location == "Shelf A"
        assert sp.lot_number == "LOT-42"
        assert sp.price == pytest.approx(29.99)
        assert sp.notes == "Primary roll"
        assert sp.org_id == 1
        assert sp.remaining_weight_g == 750.0

        fil = db.get(FilamentLibrary, sp.filament_id)
        assert fil.is_custom is True
        assert fil.spoolman_filament_id == 801
        assert fil.color_hex == "112233"
        assert fil.nozzle_temp_min_c == 215 and fil.nozzle_temp_max_c == 215
        assert fil.bed_temp_min_c == 60 and fil.bed_temp_max_c == 60
        assert fil.density_g_cm3 == 1.24 and fil.diameter_mm == 1.75
        assert fil.article_number == "ART-99"
        assert fil.multi_color_hexes == ["AA1122", "BB3344"]
        assert fil.multi_color_direction == "coaxial"

        # No spool_usage rows written for opening balance; exactly one audit row without raw body
        assert db.execute(text("SELECT COUNT(*) FROM spool_usage")).scalar_one() == 0
        audit = db.execute(text("SELECT details FROM audit_logs WHERE action='spoolman.imported'")).scalars().all()
        assert len(audit) == 1
        assert "UPSTREAM-SECRET-BODY" not in str(audit[0])
        # Unselected filament 803 was NOT created
        assert db.query(FilamentLibrary).filter(FilamentLibrary.spoolman_filament_id == 803).first() is None

    # The partial import changed the classification. Refresh to import the remaining spool.
    assert client.post("/api/spoolman/import", json={"snapshot": snap}).status_code == 409
    snap = client.post("/api/spoolman/import/preview").json()["snapshot"]
    res2 = client.post("/api/spoolman/import", json={"snapshot": snap})
    assert res2.status_code == 200
    assert res2.json()["created_spools"] == 1

    repeat = client.post("/api/spoolman/import", json={"snapshot": snap})
    assert repeat.status_code == 409
    assert repeat.json()["detail"] == "Spoolman changed since the preview. Preview again."
    with Session(binding) as db:
        assert db.query(Spool).count() == 2
        assert db.query(FilamentLibrary).filter(FilamentLibrary.spoolman_filament_id.isnot(None)).count() == 2
    snap = client.post("/api/spoolman/import/preview").json()["snapshot"]

    # Changed upstream gives 409 and writes nothing
    peer.spools.append(_make_spool(23, fil_id=804))
    stale = client.post("/api/spoolman/import", json={"snapshot": snap})
    assert stale.status_code == 409
    assert stale.json()["detail"] == "Spoolman changed since the preview. Preview again."
    with Session(binding) as db:
        assert db.query(Spool).filter(Spool.spoolman_spool_id == 23).first() is None

    # include_archived=True creates archived spool with status 'archived'
    arch_preview = client.post("/api/spoolman/import/preview", json={"include_archived": True}).json()
    arch_confirm = client.post(
        "/api/spoolman/import",
        json={"snapshot": arch_preview["snapshot"], "spool_ids": [21], "include_archived": True},
    )
    assert arch_confirm.status_code == 200, arch_confirm.text
    with Session(binding) as db:
        assert db.query(Spool).filter(Spool.spoolman_spool_id == 21).one().status.value == "archived"

    # POST /api/spoolman/sync keeps its reply shape and points to import
    sync_resp = client.post("/api/spoolman/sync")
    assert sync_resp.status_code == 200
    sync_data = sync_resp.json()
    assert sync_data["success"] is True and sync_data["spools_found"] == 4 and sync_data["slots_updated"] == 0
    assert "Import from Spoolman" in sync_data["message"]


# ---------------------------------------------------------------- Never overwrites existing spool or filament

def test_existing_odin_spool_and_filament_are_byte_identical_after_import(api):
    client, binding, peer = api
    with Session(binding) as db:
        existing_fil = FilamentLibrary(
            brand="Prusament", name="Galaxy Black", material="PLA",
            color_hex="000000", density_g_cm3=1.24, diameter_mm=1.75,
            net_weight_g=1000.0, empty_spool_weight_g=200.0,
            nozzle_temp_min_c=205, nozzle_temp_max_c=225, is_custom=True,
        )
        db.add(existing_fil)
        db.flush()
        db.execute(text(
            "INSERT INTO spools(id,filament_id,qr_code,initial_weight_g,remaining_weight_g,spool_weight_g,"
            "price,storage_location,lot_number,notes,status,spoolman_spool_id,org_id) "
            "VALUES(9100,:f,'SPL-KEEP',1000,650,200,19.99,'Bin 1','OLD-LOT','Keep me','active',30,1)"
        ), {"f": existing_fil.id})
        db.commit()
        fil_id = existing_fil.id

        fil_before = dict(db.execute(text("SELECT * FROM filament_library WHERE id=:id"), {"id": fil_id}).mappings().one())
        spool_before = dict(db.execute(text("SELECT * FROM spools WHERE id=9100")).mappings().one())

    peer.spools = [
        # Mentions already-linked spool 30 with completely different values
        _make_spool(30, fil_id=901, vendor_name="Prusament", fil_name="Galaxy Black", material="PLA",
                    initial_weight=500.0, used_weight=400.0, price=99.99, location="Changed", lot_nr="NEW", comment="Overwrite?"),
        # New spool 31 matching existing_fil by exact triple with different filament specs
        _make_spool(31, fil_id=902, vendor_name="Prusament", fil_name="Galaxy Black", material="PLA",
                    density=1.99, diameter=2.85, extruder_temp=290, color_hex="FFFFFF"),
    ]

    preview = client.post("/api/spoolman/import/preview").json()
    res = client.post("/api/spoolman/import", json={"snapshot": preview["snapshot"]})
    assert res.status_code == 200
    assert res.json()["created_spools"] == 1
    assert res.json()["created_filaments"] == 0

    with Session(binding) as db:
        fil_after = dict(db.execute(text("SELECT * FROM filament_library WHERE id=:id"), {"id": fil_id}).mappings().one())
        spool_after = dict(db.execute(text("SELECT * FROM spools WHERE id=9100")).mappings().one())
    assert fil_after == fil_before
    assert spool_after == spool_before


# ---------------------------------------------------------------- Invalid types/bounds & control characters

def test_out_of_bounds_values_become_null_and_control_char_refuses_only_that_row(api):
    client, binding, peer = api
    bad_fields = _make_spool(
        40, fil_id=910,
        density=99.0,           # > 25 -> ignored
        diameter="1.75",        # wrong type -> ignored
        extruder_temp=700,      # > 600 -> ignored
        bed_temp=-5,            # < 0 -> ignored
        price=-10.0,            # < 0 -> ignored
        color_hex="ZZZZZZ",     # invalid hex -> ignored
        multi_color_hexes="112233,445566",
        multi_color_direction="diagonal",  # invalid direction -> pair cleared & ignored
    )
    bad_fields["archived"] = "no"  # wrong type -> ignored, treated as False

    control_char_row = _make_spool(41, fil_id=911, fil_name="Bad\x00Name")
    clean_row = _make_spool(42, fil_id=912, fil_name="  Clean PLA  ", vendor_name="  BrandX  ", location="  Rack 2  ")
    peer.spools = [bad_fields, control_char_row, clean_row]

    preview = client.post("/api/spoolman/import/preview").json()
    assert preview["ignored_values"] >= 8
    assert [r["spoolman_spool_id"] for r in preview["new"]] == [40, 42]
    assert [r["spoolman_spool_id"] for r in preview["skipped"]] == [41]
    assert preview["skipped"][0]["reason_code"] == "refused_text"
    assert "Bad\x00Name" not in json.dumps(preview)

    res = client.post("/api/spoolman/import", json={"snapshot": preview["snapshot"]})
    assert res.status_code == 200
    assert res.json()["created_spools"] == 2

    with Session(binding) as db:
        fil40 = db.query(FilamentLibrary).filter(FilamentLibrary.spoolman_filament_id == 910).one()
        assert fil40.density_g_cm3 is None
        assert fil40.diameter_mm is None
        assert fil40.nozzle_temp_min_c is None and fil40.nozzle_temp_max_c is None
        assert fil40.bed_temp_min_c is None and fil40.bed_temp_max_c is None
        assert fil40.color_hex is None
        assert fil40.multi_color_hexes is None and fil40.multi_color_direction is None

        sp42 = db.query(Spool).filter(Spool.spoolman_spool_id == 42).one()
        assert sp42.storage_location == "Rack 2"
        assert sp42.filament.brand == "BrandX"
        assert sp42.filament.name == "Clean PLA"


# ---------------------------------------------------------------- RBAC & manual use push-back

def test_viewer_is_refused_on_preview_and_confirm(review_db, peer):
    binding = review_db.get_bind()
    peer.spools = [_make_spool(50, fil_id=920)]
    with _make_client(binding, user=VIEWER_ORG1) as viewer:
        assert viewer.post("/api/spoolman/import/preview").status_code == 403
        assert viewer.post("/api/spoolman/import", json={"snapshot": "abc"}).status_code == 403


def test_manual_use_on_imported_spool_sends_nothing_to_spoolman(api):
    client, binding, peer = api
    peer.spools = [_make_spool(60, fil_id=930, initial_weight=1000.0, used_weight=200.0)]

    preview = client.post("/api/spoolman/import/preview").json()
    confirm = client.post("/api/spoolman/import", json={"snapshot": preview["snapshot"]})
    assert confirm.status_code == 200
    odin_spool_id = confirm.json()["spool_ids"][0]

    peer.requests.clear()
    use_resp = client.post(f"/api/spools/{odin_spool_id}/use", json={"weight_used_g": 17.5, "notes": "test"})
    assert use_resp.status_code == 200, use_resp.text
    assert use_resp.json()["remaining_weight_g"] == 782.5
    assert not peer.use_event.wait(0.5)
    assert peer.requests == []


# ---------------------------------------------------------------- Concurrency (PostgreSQL)

@pytest.mark.postgresql
@pytest.mark.parametrize("native_engine", ["postgresql"], indirect=True)
def test_concurrent_confirms_on_same_snapshot_create_each_spool_once(native_engine, peer):
    with review_session(native_engine) as db:
        binding = db.get_bind()
        peer.spools = [
            _make_spool(70, fil_id=940),
            _make_spool(71, fil_id=940),
            _make_spool(72, fil_id=941),
        ]
        with _make_client(binding) as c:
            snap = c.post("/api/spoolman/import/preview").json()["snapshot"]

        barrier = threading.Barrier(2)
        results: list[tuple[int, dict]] = []

        def worker():
            with _make_client(binding) as c:
                barrier.wait()
                resp = c.post("/api/spoolman/import", json={"snapshot": snap})
                results.append((resp.status_code, resp.json()))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        assert len(results) == 2
        assert sorted(code for code, _ in results) == [200, 409], results
        assert sum(body["created_spools"] for code, body in results if code == 200) == 3
        assert sum(body["created_filaments"] for code, body in results if code == 200) == 2
        with Session(binding) as check:
            assert check.execute(text("SELECT COUNT(*) FROM spools WHERE spoolman_spool_id IN (70, 71, 72)")).scalar_one() == 3
            assert check.execute(text("SELECT COUNT(*) FROM filament_library WHERE spoolman_filament_id IN (940, 941)")).scalar_one() == 2


# ---------------------------------------------------------------- B189: NULL remaining_weight_g refusal

@pytest.mark.parametrize("method", ["post", "patch"])
@pytest.mark.parametrize("payload", [{"weight_used_g": 25.0}, {"grams": 25.0}, {"length_mm": 5000.0}])
@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("density", [1.24, None])
def test_b189_use_spool_with_null_remaining_weight_refused_409_without_writes(review_db, method, payload, dry_run, density):
    binding = review_db.get_bind()
    client = _make_client(binding)
    with Session(binding) as db:
        fil = FilamentLibrary(brand="Synth", name="NullWeightPLA", material="PLA", density_g_cm3=density, diameter_mm=1.75, is_custom=True)
        db.add(fil)
        db.flush()
        db.execute(text(
            "INSERT INTO spools(id,filament_id,qr_code,initial_weight_g,remaining_weight_g,spool_weight_g,status,org_id) "
            "VALUES(9200,:f,'SPL-NULLWT',1000,NULL,250,'active',1)"
        ), {"f": fil.id})
        db.commit()

    headers = {"X-Dry-Run": "true"} if dry_run else {}
    resp = getattr(client, method)("/api/spools/9200/use", json=payload, headers=headers)
    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"] == "This spool has no known remaining weight. Weigh it first."

    with Session(binding) as db:
        assert db.execute(text("SELECT remaining_weight_g FROM spools WHERE id=9200")).scalar_one() is None
        assert db.execute(text("SELECT COUNT(*) FROM spool_usage WHERE spool_id=9200")).scalar_one() == 0
        assert db.execute(text("SELECT COUNT(*) FROM audit_logs WHERE action='use' AND entity_id=9200")).scalar_one() == 0


@pytest.fixture
def import_api(review_db, monkeypatch):
    """Exercise the routes with a deterministic in-process upstream response."""
    from core import spoolman_client
    rows = []
    response = Mock(status_code=200)
    response.json.side_effect = lambda: rows
    monkeypatch.setattr(spoolman_client, "spoolman_request", Mock(return_value=response))
    monkeypatch.setattr(settings, "spoolman_url", "http://spoolman.test")
    with _make_client(review_db.get_bind()) as client:
        yield client, review_db, rows


@pytest.mark.parametrize("ids", [[True], ["1"], [0], [2**31], [1] * 20001],
                         ids=["boolean", "string", "zero", "out-of-range", "too-many"])
def test_selected_ids_are_bounded_json_integers(import_api, ids):
    client, _, _ = import_api
    assert client.post("/api/spoolman/import", json={"snapshot": "s", "spool_ids": ids}).status_code == 422


def test_confirm_reads_current_weights_but_rejects_odin_unlink(import_api):
    client, db, rows = import_api
    rows.append(_make_spool(1))
    snapshot = client.post("/api/spoolman/import/preview").json()["snapshot"]
    rows[0].update(used_weight=450, remaining_weight=555, first_used="later", last_used="later", registered="later")
    response = client.post("/api/spoolman/import", json={"snapshot": snapshot})
    assert response.status_code == 200
    spool = db.query(Spool).filter_by(spoolman_spool_id=1).one()
    assert spool.remaining_weight_g == 550
    rows.append(rows[0].copy())
    preview = client.post("/api/spoolman/import/preview").json()
    assert [r["reason_code"] for r in preview["skipped"]] == ["duplicate_id"]
    spool.spoolman_spool_id = None
    db.commit()
    assert client.post("/api/spoolman/import", json={"snapshot": preview["snapshot"]}).status_code == 409
    assert db.query(Spool).count() == 1


def test_material_required_and_multiline_notes_preserved(import_api):
    client, db, rows = import_api
    db.add(FilamentLibrary(brand="Prusament", name="Jet Black", material="PLA", is_custom=True))
    db.commit()
    rows.extend([_make_spool(1, material=None), _make_spool(2, fil_name=None, vendor_name=None,
                 material="PETG", comment="line one\nline two\tend"), _make_spool(3, location="a\nb"),
                 _make_spool(4, comment="a\x00b"), {"id": 5, "filament": {}}])
    preview = client.post("/api/spoolman/import/preview").json()
    assert [(r["spoolman_spool_id"], r["reason_code"]) for r in preview["skipped"]] == [
        (1, "no_material"), (3, "refused_text"), (4, "refused_text"), (5, "no_material")]
    assert preview["skipped"][0]["reason"] == "No material on the filament in Spoolman."
    assert client.post("/api/spoolman/import", json={"snapshot": preview["snapshot"]}).status_code == 200
    spool = db.query(Spool).one()
    assert (spool.filament.brand, spool.filament.name, spool.notes) == ("Unknown", "PETG", "line one\nline two\tend")


def test_enormous_numbers_are_counted(import_api):
    client, _, rows = import_api
    huge = 10**400
    rows.append(_make_spool(1, density=huge, extruder_temp=huge, fil_id=huge))
    preview = client.post("/api/spoolman/import/preview").json()
    assert preview["ignored_values"] == 3
    filament, = preview["filaments_to_create"]
    assert all(filament[key] is None for key in ("density_g_cm3", "nozzle_temp_min_c", "spoolman_filament_id"))


@pytest.mark.parametrize("pages,error", [
    ([[{"id": 1}, None], [None, None]], SpoolmanRowLimitError),
    ([[{"id": 1}, {"id": 2}], {"bad": True}], ValueError),
    ([[{"id": 1}, {"id": 2}], [{"id": 1}]], ValueError),
])
def test_bad_pages_cannot_return_partial_inventory(monkeypatch, pages, error):
    from core import spoolman_client
    response = Mock(status_code=200)
    response.json.side_effect = pages
    monkeypatch.setattr(spoolman_client, "spoolman_request", Mock(return_value=response))
    with pytest.raises(error):
        fetch_spools(page_size=2, max_rows=3)


def test_paged_404_does_not_retry_bare_endpoint(monkeypatch):
    from core import spoolman_client
    response = Mock(status_code=404)
    response.raise_for_status.side_effect = requests.HTTPError()
    request = Mock(return_value=response)
    monkeypatch.setattr(spoolman_client, "spoolman_request", request)
    with pytest.raises(requests.HTTPError):
        fetch_spools()
    request.assert_called_once()


def test_preview_and_confirm_db_work_share_one_worker_per_request(import_api, monkeypatch):
    import asyncio
    client, _, rows = import_api
    rows.append(_make_spool(1))
    threads = []
    for name in ("get_spoolman_url", "build_import_preview", "confirm_spoolman_import"):
        original = getattr(spoolman_routes, name)
        def checked(*args, original=original, **kwargs):
            with pytest.raises(RuntimeError, match="no running event loop"):
                asyncio.get_running_loop()
            threads.append(threading.get_ident())
            return original(*args, **kwargs)
        monkeypatch.setattr(spoolman_routes, name, checked)
    snapshot = client.post("/api/spoolman/import/preview").json()["snapshot"]
    assert client.post("/api/spoolman/import", json={"snapshot": snapshot}).status_code == 200
    assert len(threads) == 4
    assert threads[0] == threads[1] and threads[2] == threads[3]


@pytest.mark.postgresql
@pytest.mark.parametrize("native_engine", ["postgresql"], indirect=True)
def test_confirm_7000_candidates_holds_one_advisory_lock(native_engine, monkeypatch):
    from itertools import count
    import uuid
    from modules.inventory import spoolman_import
    # Keep the locking test independent of collisions in the eight-digit QR suffix.
    sequence = count(1)
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=next(sequence) << 96, version=4))
    rows = [project_spool(_make_spool(i)) for i in range(1, 7001)]
    with review_session(native_engine) as db:
        preview = spoolman_import.build_import_preview(db, OPERATOR_ORG1, rows)
        classify = spoolman_import.classify_spoolman_spools

        def check_gate(db, *args, **kwargs):
            locks = db.execute(text(
                "SELECT classid, objid, mode FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()"
            )).all()
            assert locks == [(spools_routes.SPOOLMAN_LINK_LOCK_CLASS, 0, "ExclusiveLock")]
            return classify(db, *args, **kwargs)

        monkeypatch.setattr(spoolman_import, "classify_spoolman_spools", check_gate)
        result = spoolman_import.confirm_spoolman_import(db, OPERATOR_ORG1, rows, snapshot=preview["snapshot"])
        assert result["created_spools"] == 7000


@pytest.mark.postgresql
@pytest.mark.parametrize("native_engine", ["postgresql"], indirect=True)
def test_manual_link_waits_for_import_and_returns_conflict(native_engine, peer, monkeypatch):
    from modules.inventory import spoolman_import
    with review_session(native_engine) as db:
        filament = FilamentLibrary(brand="Fixture", name="Manual", material="PLA", is_custom=True)
        db.add(filament)
        db.commit()
        filament_id = filament.id
        peer.spools = [_make_spool(101)]

        holding_gate = threading.Event()
        finish_import = threading.Event()
        classify = spoolman_import.classify_spoolman_spools

        def pause_import(*args, **kwargs):
            holding_gate.set()
            assert finish_import.wait(15)
            return classify(*args, **kwargs)

        with _make_client(native_engine) as importer, _make_client(native_engine) as manual, ThreadPoolExecutor(2) as pool:
            snapshot = importer.post("/api/spoolman/import/preview").json()["snapshot"]
            monkeypatch.setattr(spoolman_import, "classify_spoolman_spools", pause_import)
            importing = pool.submit(importer.post, "/api/spoolman/import", json={"snapshot": snapshot})
            try:
                assert holding_gate.wait(5)
                linking = pool.submit(manual.post, "/api/spools", json={
                    "filament_id": filament_id, "spoolman_spool_id": 101,
                })
                waiting = text("SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' "
                               "AND classid=:cls AND objid=0 AND mode='ShareLock' AND NOT granted)")
                deadline = time.monotonic() + 5
                while not db.scalar(waiting, {"cls": spools_routes.SPOOLMAN_LINK_LOCK_CLASS}):
                    assert time.monotonic() < deadline, "Manual link never waited on the import gate"
                    time.sleep(0.01)
            finally:
                finish_import.set()
            assert importing.result(timeout=5).status_code == 200
            response = linking.result(timeout=5)
            assert response.status_code == 409
            assert "already linked" in response.json()["detail"]
            assert db.query(Spool).filter_by(spoolman_spool_id=101).count() == 1


def test_import_does_not_write_to_seal_storage(import_api):
    from sqlalchemy import event
    client, db, rows = import_api
    rows.append(_make_spool(5))
    snapshot = client.post("/api/spoolman/import/preview").json()["snapshot"]
    writes = []

    def record_write(conn, cursor, statement, parameters, context, executemany):
        if "system_config" in statement.lower() and not statement.lstrip().upper().startswith("SELECT"):
            writes.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record_write)
    try:
        assert client.post("/api/spoolman/import", json={"snapshot": snapshot}).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", record_write)
    assert writes == []
    assert db.execute(text("SELECT COUNT(*) FROM filament_delivery_outbox")).scalar_one() == 0


def test_core_spoolman_transport_has_no_inventory_imports():
    import ast
    import inspect
    from core import spoolman_client
    tree = ast.parse(inspect.getsource(spoolman_client))
    assert not any(isinstance(node, ast.ImportFrom) and (node.module or "").startswith("modules.inventory")
                   for node in ast.walk(tree))


@pytest.mark.parametrize("change", ["filament target", "filament fields", "opening weight", "notes"])
def test_confirm_refuses_changed_import_decisions(import_api, change):
    client, db, rows = import_api
    rows.append(_make_spool(1))
    snapshot = client.post("/api/spoolman/import/preview").json()["snapshot"]
    if change == "filament target":
        db.add(FilamentLibrary(brand="Prusament", name="Jet Black", material="PLA", is_custom=True))
        db.commit()
    elif change == "filament fields":
        rows[0]["filament"]["density"] = 1.8
    elif change == "opening weight":
        rows[0]["initial_weight"] += 1
    else:
        rows[0]["comment"] = "New notes"
    assert client.post("/api/spoolman/import", json={"snapshot": snapshot}).status_code == 409
    assert db.query(Spool).count() == 0


def test_malformed_second_page_returns_502_instead_of_an_import_preview(import_api, monkeypatch):
    from core import spoolman_client
    client, _, _ = import_api
    response = Mock(status_code=200)
    response.json.side_effect = [[{"id": sid} for sid in range(1, 501)], {"upstream": "private details"}]
    monkeypatch.setattr(spoolman_client, "spoolman_request", Mock(return_value=response))
    result = client.post("/api/spoolman/import/preview")
    assert result.status_code == 502
    assert "private details" not in result.text


@pytest.mark.parametrize("manual", [True, False], ids=["manual", "import"])
def test_qr_allocation_retries_collisions(import_api, monkeypatch, manual):
    import uuid
    client, db, rows = import_api
    filament = FilamentLibrary(brand="Fixture", name="Existing", material="PLA")
    db.add(filament)
    db.flush()
    filament_id = filament.id
    db.add(Spool(filament_id=filament_id, qr_code="SPL-AAAAAAAA"))
    db.commit()

    candidates = ["aaaaaaaa", "bbbbbbbb"] if manual else ["aaaaaaaa", "bbbbbbbb", "bbbbbbbb", "cccccccc"]
    generator = Mock()
    generator.uuid4.side_effect = [uuid.UUID(hex=c + "0" * 24) for c in candidates]
    from modules.inventory import spool_insert
    monkeypatch.setattr(spool_insert, "uuid", generator)
    if manual:
        result = client.post("/api/spools", json={"filament_id": filament_id})
        expected = ["SPL-AAAAAAAA", "SPL-BBBBBBBB"]
    else:
        rows.extend([_make_spool(1), _make_spool(2)])
        snapshot = client.post("/api/spoolman/import/preview").json()["snapshot"]
        result = client.post("/api/spoolman/import", json={"snapshot": snapshot})
        expected = ["SPL-AAAAAAAA", "SPL-BBBBBBBB", "SPL-CCCCCCCC"]
    assert result.status_code == 200
    assert [row.qr_code for row in db.query(Spool).order_by(Spool.id)] == expected


def test_import_clears_only_recycled_ids_seal(import_api):
    from core.models import SystemConfig
    from core.spool_seals import seal_key
    client, db, rows = import_api
    next_id = db.scalar(text("SELECT COALESCE(MAX(id), 0) + 1 FROM spools"))
    db.add_all([SystemConfig(key=seal_key(i), value=True) for i in (next_id, next_id + 1)])
    db.commit()
    rows.append(_make_spool(1))
    snapshot = client.post("/api/spoolman/import/preview").json()["snapshot"]
    result = client.post("/api/spoolman/import", json={"snapshot": snapshot})
    assert result.json()["spool_ids"] == [next_id]
    assert db.get(SystemConfig, seal_key(next_id)) is None
    assert db.get(SystemConfig, seal_key(next_id + 1)) is not None


def test_import_normalizes_carriage_returns_only_in_comments(import_api):
    client, db, rows = import_api
    rows.extend([_make_spool(1, comment="one\r\ntwo\rthree"), _make_spool(2, location="a\rb")])
    preview = client.post("/api/spoolman/import/preview").json()
    assert [(r["spoolman_spool_id"], r["reason_code"]) for r in preview["skipped"]] == [(2, "refused_text")]
    assert client.post("/api/spoolman/import", json={"snapshot": preview["snapshot"]}).status_code == 200
    assert db.query(Spool).one().notes == "one\ntwo\nthree"


def test_invisible_repeats_only_increment_linked_elsewhere(import_api):
    client, db, rows = import_api
    filament = FilamentLibrary(brand="Fixture", name="Private", material="PLA")
    db.add(filament)
    db.flush()
    db.add(Spool(filament_id=filament.id, org_id=2, spoolman_spool_id=81))
    db.commit()
    rows.extend([_make_spool(81), _make_spool(81, initial_weight="invalid")])
    preview = client.post("/api/spoolman/import/preview").json()
    assert preview["totals"]["linked_elsewhere"] == 2
    assert preview["new"] == preview["linked"] == preview["skipped"] == []
    assert preview["ignored_values"] == 0


def test_repeated_page_without_first_id_returns_502(import_api, monkeypatch):
    from core import spoolman_client
    client, _, _ = import_api
    page = [{}] + [{"id": sid} for sid in range(1, 500)]
    response = Mock()
    response.json.side_effect = [page, page, []]
    monkeypatch.setattr(spoolman_client, "spoolman_request", Mock(return_value=response))
    assert client.post("/api/spoolman/import/preview").status_code == 502
    assert response.json.call_count == 2


@pytest.mark.parametrize("last_page", [
    [{"id": 1, "comment": "changed"}, {"id": 2}],
], ids=["different-first-row"])
def test_distinct_pages_can_start_with_same_id(monkeypatch, last_page):
    from core import spoolman_client
    first_page = [{"id": 1}, {"id": 1, "comment": "duplicate upstream ID"}]
    response = Mock()
    response.json.side_effect = [first_page, last_page, []]
    monkeypatch.setattr(spoolman_client, "spoolman_request", Mock(return_value=response))
    assert fetch_spools(page_size=2, project=project_spool) == [
        project_spool(row) for row in first_page + last_page
    ]


@pytest.mark.parametrize("confirm", [False, True], ids=["preview", "confirm"])
def test_import_releases_config_read_before_fetch(import_api, monkeypatch, confirm):
    from core.spoolman_settings import set_spoolman_url
    client, db, rows = import_api
    rows.append(_make_spool(1))
    snapshot = client.post("/api/spoolman/import/preview").json()["snapshot"]
    monkeypatch.setattr(settings, "spoolman_url", "")
    set_spoolman_url(db, "http://spoolman.test")
    db.commit()

    pool = db.get_bind().pool
    fetch = spoolman_routes._fetch_spools

    def check_then_fetch(**kwargs):
        assert pool.checkedout() == 0
        return fetch(**kwargs)

    monkeypatch.setattr(spoolman_routes, "_fetch_spools", check_then_fetch)
    result = (client.post("/api/spoolman/import", json={"snapshot": snapshot}) if confirm
              else client.post("/api/spoolman/import/preview"))
    assert result.status_code == 200


@pytest.mark.parametrize("row,reason", [({"id": 1}, "no_filament"), ({"id": 1, "filament": {}}, "no_material")])
def test_missing_and_empty_filament_skip_reasons(import_api, row, reason):
    client, _, rows = import_api
    rows.append(row)
    skipped, = client.post("/api/spoolman/import/preview").json()["skipped"]
    assert skipped["reason_code"] == reason
