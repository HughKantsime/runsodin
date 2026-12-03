"""F27 slice E1: spool hardware tag UID linking, lookup, reader scan, scope isolation, and last-scan memory."""
from __future__ import annotations

import base64
from concurrent.futures import Future, ThreadPoolExecutor
import json
import os
import re
import secrets
import subprocess
import sys
import textwrap
from pathlib import Path
from threading import Barrier, Event
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.api_token_policy import TAG_SCAN_SCOPE, VALID_SCOPES, is_tag_scan_only, token_scope_granted
from core.auth import hash_password
from core.db import get_db
from core.schema import bootstrap_database
from modules.inventory.models import FilamentLibrary, Spool, SpoolTag
from modules.inventory.spool_tags import (
    BAMBU_TAG_CONFLICT_DETAIL,
    LastScanStore,
    MAX_READERS_PER_ORG,
    MAX_TAGS_PER_SPOOL,
    clear_org_on_spool_tags,
    last_scan_store,
    normalize_tag_uid,
    validate_payload_b64,
)
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401
from tests.test_contracts.test_route_auth_census import PUBLIC

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# UID normalization & payload validation unit tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("04:a1:b2:c3", "04A1B2C3"),
        ("04-a1-b2-c3-d4-e5-f6", "04A1B2C3D4E5F6"),
        ("  e0 04 01 08 66 2f 6f bc  ", "E0040108662F6FBC"),
        ("0123456789abcdef0123", "0123456789ABCDEF0123"),  # 20 hex digits (max)
        ("deadbeef", "DEADBEEF"),  # 8 hex digits (min)
        ("AA:bb-cc DD", "AABBCCDD"),
    ],
)
def test_normalize_tag_uid_accepts_valid_inputs(raw, expected):
    assert normalize_tag_uid(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "1234567",  # 7 hex digits (too short)
        "0123456789ABCDEF01234",  # 21 hex digits (too long)
        "04:A1:B2:GG",  # non-hex
        "ﬀABCDEF",  # Unicode ligature uppercases to ASCII FF
        "04_A1_B2_C3",  # unsupported separator
        "04A1B2C3\n",  # control char
        12345678,  # non-string
        None,
    ],
)
def test_normalize_tag_uid_refuses_invalid_inputs(bad):
    with pytest.raises(ValueError):
        normalize_tag_uid(bad)


def test_validate_payload_b64_bounds():
    assert validate_payload_b64(None) is None
    exact_8kb = base64.b64encode(b"A" * 8192).decode()
    assert len(validate_payload_b64(exact_8kb)) == 8192
    over_8kb = base64.b64encode(b"A" * 8193).decode()
    with pytest.raises(ValueError):
        validate_payload_b64(over_8kb)
    with pytest.raises(ValueError):
        validate_payload_b64("not-valid-base64!!!")
    with pytest.raises(ValueError):
        validate_payload_b64(12345)


# ---------------------------------------------------------------------------
# Token scope policy unit tests
# ---------------------------------------------------------------------------

def test_tag_scan_scope_policy_is_strictly_explicit():
    assert TAG_SCAN_SCOPE in VALID_SCOPES
    assert token_scope_granted([TAG_SCAN_SCOPE], TAG_SCAN_SCOPE) is True
    assert token_scope_granted(["admin", TAG_SCAN_SCOPE], TAG_SCAN_SCOPE) is True
    assert token_scope_granted(["write:spools", TAG_SCAN_SCOPE], TAG_SCAN_SCOPE) is True

    # Broad scopes never imply write:tag_scan.
    for broad in (["admin"], ["write"], ["write:spools"], ["read:spools"], ["read"], ["agent:write"], ["write:production"]):
        assert token_scope_granted(broad, TAG_SCAN_SCOPE) is False

    # write:tag_scan implies nothing else.
    for other in ("read", "write", "admin", "read:spools", "write:spools", "read:printers", "write:jobs", "agent:read", "write:production"):
        assert token_scope_granted([TAG_SCAN_SCOPE], other) is False

    assert is_tag_scan_only([TAG_SCAN_SCOPE]) is True
    assert is_tag_scan_only([TAG_SCAN_SCOPE, "read"]) is False
    assert is_tag_scan_only(["write:spools"]) is False


# ---------------------------------------------------------------------------
# In-memory last-scan store unit tests (TTL, org isolation, 50-reader cap)
# ---------------------------------------------------------------------------

def test_last_scan_store_org_isolation_expiry_and_eviction():
    now = [1000.0]
    store = LastScanStore(ttl_seconds=60.0, max_readers=50, clock=lambda: now[0])

    store.record(1, "bench-a", "AABBCCDD")
    store.record(2, "bench-a", "11223344")

    assert store.get(1, "bench-a")["uid"] == "AABBCCDD"
    assert "matched_spool_id" not in store.get(1, "bench-a")
    assert store.get(2, "bench-a")["uid"] == "11223344"
    assert store.get(3, "bench-a") is None

    # Expires after 60 seconds.
    now[0] = 1061.0
    assert store.get(1, "bench-a") is None
    assert store.get(1) is None

    # 51st reader evicts the oldest (reader-01).
    now[0] = 2000.0
    for i in range(1, MAX_READERS_PER_ORG + 2):
        now[0] += 0.1
        store.record(1, f"reader-{i:02d}", f"{i:08X}")

    assert 2 not in store._by_org  # recording in org 1 reclaimed org 2 without a read
    assert store.get(1, "reader-01") is None
    assert store.get(1, "reader-02")["uid"] == f"{2:08X}"
    assert store.get(1, "reader-51")["uid"] == f"{51:08X}"
    all_readers = store.get(1)["readers"]
    assert len(all_readers) == MAX_READERS_PER_ORG
    assert all_readers[0]["reader_id"] == "reader-51"


# ---------------------------------------------------------------------------
# HTTP route integration fixture (in-memory SQLite + real routers/auth/audit)
# ---------------------------------------------------------------------------

@pytest.fixture
def tag_env(monkeypatch):
    from core.rate_limit import limiter
    from modules.inventory.routes.spools import router as spools_router
    from modules.inventory.routes.spool_tags import spools_tags_router, tag_scan_router
    from modules.organizations.routes_sessions import router as sessions_router

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    bootstrap_database(engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with engine.begin() as c:
        c.execute(text("INSERT INTO groups(id, name, is_org) VALUES (1, 'Org One', 1), (2, 'Org Two', 1)"))
        c.execute(text(
            "INSERT INTO users(id, username, email, password_hash, role, group_id, is_active) VALUES "
            "(1, 'super', 'super@test.local', 'x', 'admin', NULL, 1), "
            "(2, 'op1', 'op1@test.local', 'x', 'operator', 1, 1), "
            "(3, 'view1', 'view1@test.local', 'x', 'viewer', 1, 1), "
            "(4, 'op2', 'op2@test.local', 'x', 'operator', 2, 1), "
            "(5, 'view2', 'view2@test.local', 'x', 'viewer', 2, 1)"
        ))
        c.execute(text(
            "INSERT INTO filament_library(id, brand, name, material, color_hex, is_custom) "
            "VALUES (1, 'Prusament', 'PLA Galaxy Black', 'PLA', '3D3E3D', 1)"
        ))
        c.execute(text(
            "INSERT INTO spools(id, filament_id, qr_code, rfid_tag, initial_weight_g, remaining_weight_g, spool_weight_g, status, org_id) VALUES "
            "(10, 1, 'SPL-0010', NULL, 1000, 800, 250, 'active', 1), "
            "(11, 1, 'SPL-0011', 'B1B2B3B4B5B6B7B8', 1000, 900, 250, 'active', 1), "
            "(20, 1, 'SPL-0020', NULL, 1000, 700, 250, 'active', 2), "
            "(30, 1, 'SPL-0030', NULL, 1000, 600, 250, 'active', NULL)"
        ))

    app = FastAPI()
    app.state.limiter = limiter
    from slowapi import _rate_limit_exceeded_handler
    from slowapi.errors import RateLimitExceeded
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.include_router(spools_tags_router, prefix="/api")
    app.include_router(tag_scan_router, prefix="/api")
    app.include_router(spools_router, prefix="/api")
    app.include_router(sessions_router, prefix="/api")

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    last_scan_store.clear()
    limiter.reset()

    def session_headers(username: str, role: str):
        from core.auth import create_access_token
        token = create_access_token({"sub": username, "role": role})
        return {"Authorization": f"Bearer {token}"}

    def mint_token(user_id: int, scopes: list[str], name: str = "test-tok") -> dict[str, str]:
        raw = f"odin_{secrets.token_urlsafe(24)}"
        with engine.begin() as c:
            c.execute(
                text("INSERT INTO api_tokens(user_id, name, token_hash, token_prefix, scopes) VALUES (:u, :n, :h, :p, :s)"),
                {"u": user_id, "n": name, "h": hash_password(raw), "p": raw[:10], "s": json.dumps(scopes)},
            )
        return {"X-API-Key": raw}

    client = TestClient(app)
    try:
        yield {
            "client": client,
            "engine": engine,
            "SessionLocal": SessionLocal,
            "session": session_headers,
            "mint": mint_token,
            "limiter": limiter,
        }
    finally:
        last_scan_store.clear()
        limiter.reset()
        engine.dispose()


def test_link_list_unlink_audit_and_spool_payloads(tag_env):
    client = tag_env["client"]
    op1 = tag_env["session"]("op1", "operator")
    view1 = tag_env["session"]("view1", "viewer")

    # Viewer cannot link.
    assert client.post("/api/spools/10/tags", headers=view1, json={"uid": "04:a1:b2:c3"}).status_code == 403

    # Operator links with separators & lowercase; stored normalized.
    res = client.post("/api/spools/10/tags", headers=op1, json={"uid": "04:a1:b2:c3", "label": "Rim sticker"})
    assert res.status_code == 201
    assert res.json() == {"uid": "04A1B2C3", "label": "Rim sticker"}

    # List tags endpoint, spool list, spool detail all return tags.
    assert client.get("/api/spools/10/tags", headers=view1).json() == [{"uid": "04A1B2C3", "label": "Rim sticker"}]
    detail = client.get("/api/spools/10", headers=view1).json()
    assert detail["tags"] == [{"uid": "04A1B2C3", "label": "Rim sticker"}]
    listing = client.get("/api/spools", headers=view1).json()
    by_id = {s["id"]: s for s in listing}
    assert by_id[10]["tags"] == [{"uid": "04A1B2C3", "label": "Rim sticker"}]
    assert by_id[11]["tags"] == []

    # Unlink accepts un-normalized UID too.
    del_res = client.delete("/api/spools/10/tags/04-a1-b2-c3", headers=op1)
    assert del_res.status_code == 200
    assert client.get("/api/spools/10/tags", headers=view1).json() == []
    assert client.delete("/api/spools/10/tags/04A1B2C3", headers=op1).status_code == 404

    # Audit log recorded both link and unlink with UID.
    with tag_env["engine"].connect() as c:
        rows = c.execute(text("SELECT action, entity_id, details FROM audit_logs WHERE action LIKE 'spool.tag_%' ORDER BY id")).all()
    assert [r[0] for r in rows] == ["spool.tag_linked", "spool.tag_unlinked"]
    assert "04A1B2C3" in str(rows[0][2]) and "04A1B2C3" in str(rows[1][2])


def test_ten_tag_cap_conflicts_and_bambu_rfid_refusal(tag_env):
    client = tag_env["client"]
    op1 = tag_env["session"]("op1", "operator")
    op2 = tag_env["session"]("op2", "operator")

    # Bambu rfid_tag on spool 11 is refused (even with separators/lowercase, and from another org).
    for hdrs, sid in ((op1, 10), (op2, 20)):
        r = client.post(f"/api/spools/{sid}/tags", headers=hdrs, json={"uid": "b1:b2:b3:b4:b5:b6:b7:b8"})
        assert r.status_code == 409
        assert r.json()["detail"] == BAMBU_TAG_CONFLICT_DETAIL

    # Link 10 tags on spool 10; 11th is refused.
    for i in range(MAX_TAGS_PER_SPOOL):
        r = client.post("/api/spools/10/tags", headers=op1, json={"uid": f"AA00000{i}"})
        assert r.status_code == 201
    r11 = client.post("/api/spools/10/tags", headers=op1, json={"uid": "AA000099"})
    assert r11.status_code == 409

    # UID in use: visible holder is named; hidden holder gets neutral wording.
    same_org = client.post("/api/spools/11/tags", headers=op1, json={"uid": "aa-00-00-00"})
    assert same_org.status_code == 409
    assert "spool #10 (SPL-0010)" in same_org.json()["detail"]

    other_org = client.post("/api/spools/20/tags", headers=op2, json={"uid": "aa:00:00:00"})
    assert other_org.status_code == 409
    assert "a spool in another organization" in other_org.json()["detail"]
    assert "SPL-0010" not in other_org.json()["detail"]
    assert "#10" not in other_org.json()["detail"]


def test_cross_org_link_returns_404_before_locking(tag_env):
    statements = []

    @event.listens_for(tag_env["engine"], "before_execute")
    def capture_statement(conn, clauseelement, multiparams, params, execution_options):
        # Capture before SQLite's dialect strips FOR UPDATE.
        statements.append(str(clauseelement))

    response = tag_env["client"].post("/api/spools/10/tags", headers=tag_env["session"]("op2", "operator"),
                                      json={"uid": "11223344"})
    assert response.status_code == 404
    assert any("FROM spools" in statement for statement in statements)
    assert all("FOR UPDATE" not in statement for statement in statements)


def test_lookup_list_filter_org_isolation_archive_cascade_and_org_change(tag_env):
    client = tag_env["client"]
    op1 = tag_env["session"]("op1", "operator")
    view1 = tag_env["session"]("view1", "viewer")
    op2 = tag_env["session"]("op2", "operator")
    view2 = tag_env["session"]("view2", "viewer")

    assert client.post("/api/spools/10/tags", headers=op1, json={"uid": "DE:AD:BE:EF", "label": "Primary"}).status_code == 201

    # Org 1 viewer can lookup and filter.
    lu = client.get("/api/spools/lookup-tag/de-ad-be-ef", headers=view1)
    assert lu.status_code == 200
    body = lu.json()
    assert body["id"] == 10
    assert body["qr_code"] == "SPL-0010"
    assert body["brand"] == "Prusament"
    assert body["tags"] == [{"uid": "DEADBEEF", "label": "Primary"}]

    filtered = client.get("/api/spools?tag=de:ad:be:ef", headers=view1)
    assert filtered.status_code == 200
    assert [s["id"] for s in filtered.json()] == [10]

    # Unknown UID and another org's UID are indistinguishable (404 / empty list).
    assert client.get("/api/spools/lookup-tag/CAFEBABE", headers=view1).status_code == 404
    assert client.get("/api/spools/lookup-tag/DEADBEEF", headers=view2).status_code == 404
    assert client.get("/api/spools?tag=CAFEBABE", headers=view1).json() == []
    assert client.get("/api/spools?tag=DEADBEEF", headers=view2).json() == []
    assert client.get("/api/spools/10/tags", headers=view2).status_code == 404
    assert client.post("/api/spools/10/tags", headers=op2, json={"uid": "11223344"}).status_code == 404
    assert client.delete("/api/spools/10/tags/DEADBEEF", headers=op2).status_code == 404

    # Shared spool (org_id=None) cannot be modified by an org member (403).
    assert client.post("/api/spools/30/tags", headers=op1, json={"uid": "11223344"}).status_code == 403

    # Archiving keeps tags.
    assert client.delete("/api/spools/10", headers=op1).status_code == 200
    assert client.get("/api/spools/10/tags", headers=view1).json() == [{"uid": "DEADBEEF", "label": "Primary"}]

    # Changing a spool's organisation carries its tags' org_id (ORM update and org-delete helper).
    with tag_env["SessionLocal"]() as db:
        spool10 = db.get(Spool, 10)
        spool10.org_id = 2
        db.commit()
        tag_row = db.query(SpoolTag).filter_by(uid="DEADBEEF").one()
        assert tag_row.org_id == 2
        clear_org_on_spool_tags(db, 2)
        db.commit()
        db.refresh(tag_row)
        assert tag_row.org_id is None

    # Deleting the spool cascades and deletes its tags.
    with tag_env["engine"].begin() as c:
        c.execute(text("DELETE FROM spools WHERE id = 10"))
        assert c.execute(text("SELECT COUNT(*) FROM spool_tags WHERE uid = 'DEADBEEF'")).scalar_one() == 0


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_tag_list_filter_is_refused(tag_env, blank):
    response = tag_env["client"].get("/api/spools", params={"tag": blank},
                                     headers=tag_env["session"]("view1", "viewer"))
    assert response.status_code == 422


def test_operator_scan_token_is_independent_of_session_edit_grant(tag_env):
    from core.models import SystemConfig
    with tag_env["SessionLocal"]() as db:
        db.merge(SystemConfig(key="rbac_permissions", value={"action_access": {"spools.edit": ["admin"]}}))
        db.commit()
    client = tag_env["client"]
    session = tag_env["session"]("op1", "operator")
    token = tag_env["mint"](2, [TAG_SCAN_SCOPE])
    assert client.post("/api/tags/scan", headers=session, json={"uid": "CAFEBABE"}).status_code == 403
    assert client.post("/api/tags/scan", headers=token, json={"uid": "CAFEBABE"}).status_code == 200


def test_last_scan_matches_current_spool_org_for_each_caller(tag_env):
    client = tag_env["client"]
    editor = tag_env["session"]("op1", "operator")
    admin = tag_env["session"]("super", "admin")
    unassigned = tag_env["session"]("op2", "operator")
    tag = {"uid": "CAFEBABE"}
    assert client.post("/api/spools/10/tags", headers=editor, json=tag).status_code == 201
    for actor in (editor, admin):
        assert client.post("/api/tags/scan", headers=actor, json={**tag, "reader_id": "default"}).json()["matched_spool_id"] == 10
    with tag_env["engine"].begin() as c:
        c.execute(text("UPDATE spools SET org_id=2 WHERE id=10"))
        c.execute(text("UPDATE users SET group_id=NULL WHERE id=4"))
    for actor, visible in ((editor, None), (unassigned, None), (admin, 10)):
        latest = client.get("/api/tags/last-scan", headers=actor).json()
        assert latest["uid"] == "CAFEBABE"
        assert latest["matched_spool_id"] == latest["readers"][0]["matched_spool_id"] == visible
        single = client.get("/api/tags/last-scan?reader_id=default", headers=actor).json()
        assert single["matched_spool_id"] == visible


def test_scan_route_scopes_minting_last_scan_and_rate_limit(tag_env):
    client = tag_env["client"]
    op1 = tag_env["session"]("op1", "operator")
    view1 = tag_env["session"]("view1", "viewer")
    op2 = tag_env["session"]("op2", "operator")
    super_hdr = tag_env["session"]("super", "admin")

    # Link tag on org 1 spool 10.
    assert client.post("/api/spools/10/tags", headers=op1, json={"uid": "04112233"}).status_code == 201

    # Minting: viewer refused (403); operator and admin allowed (200).
    assert client.post("/api/tokens", headers=view1, json={"name": "Reader", "scopes": [TAG_SCAN_SCOPE]}).status_code == 403
    minted_op = client.post("/api/tokens", headers=op1, json={"name": "Bench reader", "scopes": [TAG_SCAN_SCOPE]})
    assert minted_op.status_code == 200 and minted_op.json()["scopes"] == [TAG_SCAN_SCOPE]
    minted_admin = client.post("/api/tokens", headers=super_hdr, json={"name": "Admin reader", "scopes": [TAG_SCAN_SCOPE]})
    assert minted_admin.status_code == 200

    # Broad tokens WITHOUT write:tag_scan are refused on POST /api/tags/scan.
    for scopes in (["admin"], ["write"], ["write:spools"], ["read:spools"]):
        tok = tag_env["mint"](1, scopes)
        assert client.post("/api/tags/scan", headers=tok, json={"uid": "04112233"}).status_code == 403

    # Broad token WITH write:tag_scan is accepted.
    combo = tag_env["mint"](2, ["write:spools", TAG_SCAN_SCOPE])
    assert client.post("/api/tags/scan", headers=combo, json={"uid": "04112233", "reader_id": "bench-combo"}).status_code == 200

    # Viewer session cannot scan or read last-scan.
    assert client.post("/api/tags/scan", headers=view1, json={"uid": "04112233"}).status_code == 403
    assert client.get("/api/tags/last-scan", headers=view1).status_code == 403

    # Dedicated write:tag_scan token scans matched, unknown, and other-org tags.
    reader_tok1 = {"X-API-Key": minted_op.json()["token"]}
    reader_tok2 = tag_env["mint"](4, [TAG_SCAN_SCOPE], name="Org2 reader")

    matched = client.post("/api/tags/scan", headers=reader_tok1, json={
        "uid": "04:11:22:33",
        "reader_id": "bench-1",
        "format": "openprinttag",
        "payload_b64": base64.b64encode(b"hello").decode(),
    })
    assert matched.status_code == 200
    mbody = matched.json()
    assert mbody["uid"] == "04112233"
    assert "tag_error" in mbody and "tag" not in mbody
    assert mbody["known"] is True
    assert mbody["matched_spool_id"] == 10
    assert mbody["spool"]["qr_code"] == "SPL-0010"
    assert mbody["spool"]["tags"] == [{"uid": "04112233", "label": None}]

    # Unknown tag.
    unknown = client.post("/api/tags/scan", headers=reader_tok1, json={"uid": "CAFEBABE", "reader_id": "bench-2"})
    assert unknown.status_code == 200
    assert unknown.json() == {"uid": "CAFEBABE", "matched_spool_id": None, "spool": None, "known": False}

    # Tag held in org 1 scanned by org 2 reader: known=False (no leak).
    other = client.post("/api/tags/scan", headers=reader_tok2, json={"uid": "04112233", "reader_id": "org2-bench"})
    assert other.status_code == 200
    assert other.json() == {"uid": "04112233", "matched_spool_id": None, "spool": None, "known": False}

    # Oversized or non-base64 payload refused (422).
    over = base64.b64encode(b"x" * 8193).decode()
    assert client.post("/api/tags/scan", headers=reader_tok1, json={"uid": "04112233", "payload_b64": over}).status_code == 422
    assert client.post("/api/tags/scan", headers=reader_tok1, json={"uid": "04112233", "payload_b64": "%%%bad%%%"}).status_code == 422

    # Last scan appears for the same organisation only.
    ls1 = client.get("/api/tags/last-scan?reader_id=bench-1", headers=op1)
    assert ls1.status_code == 200
    assert ls1.json()["uid"] == "04112233"
    assert ls1.json()["matched_spool_id"] == 10

    assert client.get("/api/tags/last-scan?reader_id=bench-1", headers=op2).json() is None
    assert client.get("/api/tags/last-scan?reader_id=org2-bench", headers=op2).json()["uid"] == "04112233"

    # Without reader_id returns latest scan plus active readers list.
    match_queries = []
    def count_match_queries(conn, cursor, statement, *args):
        if "spool_tags" in statement.lower():
            match_queries.append(statement)
    event.listen(tag_env["engine"], "before_cursor_execute", count_match_queries)
    try:
        all_org1 = client.get("/api/tags/last-scan", headers=op1).json()
    finally:
        event.remove(tag_env["engine"], "before_cursor_execute", count_match_queries)
    assert len(match_queries) == 1
    assert all_org1["reader_id"] == "bench-2"
    assert {r["reader_id"] for r in all_org1["readers"]} >= {"bench-1", "bench-2"}

    # Dedicated write:tag_scan token is refused on every non-scan route here too.
    assert client.get("/api/spools", headers=reader_tok1).status_code == 403
    assert client.get("/api/spools/10/tags", headers=reader_tok1).status_code == 403
    assert client.post("/api/spools/10/tags", headers=reader_tok1, json={"uid": "99887766"}).status_code == 403
    assert client.get("/api/tags/last-scan", headers=reader_tok1).status_code == 403
    assert client.get("/api/tokens", headers=reader_tok1).status_code == 403

    # Rate limit triggers 429 per token after 60 requests in a minute, without blocking another token.
    tag_env["limiter"].reset()
    tok_rl_a = tag_env["mint"](2, [TAG_SCAN_SCOPE], name="RL-A")
    tok_rl_b = tag_env["mint"](2, [TAG_SCAN_SCOPE], name="RL-B")
    statuses = [client.post("/api/tags/scan", headers=tok_rl_a, json={"uid": "AABBCCDD"}).status_code for _ in range(61)]
    assert statuses[:60] == [200] * 60
    assert statuses[60] == 429
    # Independent per-token bucket: token B is still allowed.
    assert client.post("/api/tags/scan", headers=tok_rl_b, json={"uid": "AABBCCDD"}).status_code == 200


def test_caught_integrity_error_race_returns_409(tag_env):
    # Commit the other link after the route's lookup, just before its INSERT.
    @event.listens_for(tag_env["SessionLocal"], "before_flush", once=True)
    def insert_winner(*args):
        with tag_env["engine"].begin() as c:
            c.execute(text("INSERT INTO spool_tags(uid,spool_id,org_id) VALUES('FACEB00C',10,1)"))

    response = tag_env["client"].post("/api/spools/11/tags", headers=tag_env["session"]("op1", "operator"),
                                      json={"uid": "FACEB00C"})
    assert response.status_code == 409
    assert "spool #10 (SPL-0010)" in response.json()["detail"]
    with tag_env["SessionLocal"]() as db:
        assert db.query(SpoolTag).filter_by(uid="FACEB00C").one().spool_id == 10


def test_conflicting_insert_after_spool_deleted_returns_404(tag_env):
    from fastapi import HTTPException
    from modules.inventory.routes.spool_tags import LinkSpoolTagRequest, link_spool_tag
    with tag_env["SessionLocal"]() as db:
        @event.listens_for(db, "before_flush", once=True)
        def delete_before_insert(*args):
            with tag_env["engine"].begin() as c:
                c.execute(text("DELETE FROM spools WHERE id=10"))
        with pytest.raises(HTTPException) as caught:
            link_spool_tag(10, LinkSpoolTagRequest(uid="FACEB00C"),
                           current_user={"id": 2, "role": "operator", "group_id": 1}, db=db)
        assert (caught.value.status_code, caught.value.detail) == (404, "Spool not found")


@pytest.fixture
def racing_links(native_engine):
    from fastapi import HTTPException
    from modules.inventory.routes.spool_tags import LinkSpoolTagRequest, link_spool_tag
    bootstrap_database(native_engine)
    sessions = sessionmaker(bind=native_engine, autoflush=False)
    with native_engine.begin() as c:
        c.execute(text("INSERT INTO groups(id, name, is_org) VALUES (1, 'Race Org', TRUE)"))
        c.execute(text("INSERT INTO users(id, username, email, password_hash, role, group_id, is_active) VALUES (1, 'racer', 'r@test.local', 'x', 'operator', 1, TRUE)"))
        c.execute(text("INSERT INTO filament_library(id, brand, name, material, is_custom) VALUES (1, 'Race', 'PLA', 'PLA', TRUE)"))
        c.execute(text("INSERT INTO spools(id, filament_id, qr_code, org_id) VALUES (1, 1, 'SPL-R1', 1), (2, 1, 'SPL-R2', 1)"))
    actor = {"id": 1, "username": "racer", "role": "operator", "group_id": 1}

    def attempt(spool_id, uid, hook=None):
        with sessions() as db:
            if hook:
                hook(db)
            try:
                link_spool_tag(spool_id, LinkSpoolTagRequest(uid=uid), current_user=actor, db=db)
                return 201
            except HTTPException as exc:
                return exc.status_code
    return attempt


@pytest.mark.parametrize("native_engine", ["sqlite"], indirect=True)
def test_sqlite_concurrent_links_respect_ten_tag_cap(native_engine, racing_links):
    with native_engine.begin() as c:
        c.execute(text("INSERT INTO spool_tags(uid,spool_id) VALUES (:uid,1)"),
                  [{"uid": f"{i:08X}"} for i in range(9)])

    ready = Barrier(2, timeout=10)

    def wait_after_first_count(db):
        event.listen(db, "before_flush", lambda *args: ready.wait(), once=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(racing_links, 1, uid, wait_after_first_count) for uid in ("AABBCC01", "AABBCC02")]
        statuses = sorted(result.result() for result in results)
    with native_engine.connect() as c:
        count = c.scalar(text("SELECT COUNT(*) FROM spool_tags WHERE spool_id=1"))
    assert (statuses, count) == ([201, 409], 10)


@pytest.mark.postgresql
@pytest.mark.parametrize("native_engine", ["postgresql"], indirect=True)
def test_racing_links_create_one_row_postgresql(native_engine, racing_links):
    ready = Barrier(2, timeout=10)
    def wait_before_insert(db):
        event.listen(db, "before_flush", lambda *args: ready.wait(), once=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(racing_links, sid, "AABBCCDDEEFF", wait_before_insert) for sid in (1, 2)]
        assert sorted(r.result() for r in results) == [201, 409]
    with native_engine.connect() as c:
        assert c.execute(text("SELECT COUNT(*) FROM spool_tags WHERE uid = 'AABBCCDDEEFF'")).scalar_one() == 1


@pytest.mark.postgresql
@pytest.mark.parametrize("native_engine", ["postgresql"], indirect=True)
def test_concurrent_links_respect_ten_tag_cap(native_engine, racing_links):
    with native_engine.begin() as c:
        c.execute(text("INSERT INTO spool_tags(uid,spool_id) VALUES (:uid,1)"),
                  [{"uid": f"{i:08X}"} for i in range(9)])
    first_counted, release = Event(), Event()
    def pause_first(db):
        def before_insert(*args):
            first_counted.set()
            assert release.wait(15)
        event.listen(db, "before_flush", before_insert, once=True)
    second_pid = Future()
    def identify_second(db):
        second_pid.set_result(db.scalar(text("SELECT pg_backend_pid()")))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(racing_links, 1, "AABBCC01", pause_first)
        try:
            assert first_counted.wait(10)
            second = pool.submit(racing_links, 1, "AABBCC02", identify_second)
            pid = second_pid.result(timeout=10)
            deadline = time.monotonic() + 10
            with native_engine.connect() as c:
                while not c.scalar(text("SELECT pg_blocking_pids(:pid)"), {"pid": pid}):
                    assert not second.done(), "second writer passed the uncommitted cap check"
                    assert time.monotonic() < deadline, "second writer never waited for the spool"
                    time.sleep(0.02)
        finally:
            release.set()
        assert (first.result(), second.result()) == (201, 409)
    with native_engine.connect() as c:
        assert c.scalar(text("SELECT COUNT(*) FROM spool_tags WHERE spool_id=1")) == 10


_SCOPE_WALK_PROBE = textwrap.dedent('''
import json, os, re, secrets, sys
from pathlib import Path
from sqlalchemy import create_engine, text
from core.schema import bootstrap_database
engine = create_engine(os.environ['DATABASE_URL'])
bootstrap_database(engine, Path('.'))
from core.auth import hash_password
raw = 'odin_' + secrets.token_urlsafe(32)
with engine.begin() as c:
    c.execute(text("INSERT INTO users(id,username,email,password_hash,role,is_active) VALUES(1,'admin','a@example.test','x','admin',1)"))
    c.execute(text("INSERT INTO filament_library(id,brand,name,material,is_custom) VALUES(1,'Test','PLA','PLA',TRUE)"))
    c.execute(text("INSERT INTO spools(id,filament_id,qr_code) VALUES(1,1,'SPL-0001')"))
    c.execute(text("INSERT INTO spool_tags(uid,spool_id) VALUES('AABBCCDD',1)"))
    c.execute(text("INSERT INTO api_tokens(user_id,name,token_hash,token_prefix,scopes) VALUES(1,'Reader',:h,:p,:s)"),
              {'h': hash_password(raw), 'p': raw[:10], 's': json.dumps(['write:tag_scan'])})
from core.app import create_app
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
public = set(json.loads(sys.argv[1]))
app = create_app()
client = TestClient(app, raise_server_exceptions=False)
scan_status = client.post('/api/tags/scan', headers={'X-API-Key': raw}, json={'uid': '04A1B2C3'}).status_code
results = {}
for route in app.routes:
    if not isinstance(route, APIRoute):
        continue
    for method in sorted(route.methods - {'HEAD'}):
        key = method + ' ' + route.path.replace('/api/v1/', '/api/')
        if key in public or key == 'POST /api/tags/scan':
            continue
        path = re.sub(r'\\{[^}:]+(:[^}]+)?\\}', '1', route.path)
        if key == "DELETE /api/spools/{spool_id}/tags/{uid}":
            path = route.path.replace("{spool_id}", "1").replace("{uid}", "AABBCCDD")
        with_token = client.request(method, path, headers={'X-API-Key': raw}, json={}).status_code
        anonymous = client.request(method, path, json={}).status_code
        results[key + ' ' + route.path] = [with_token, anonymous]
print('TAGSCAN=' + json.dumps({'scan_status': scan_status, 'results': results}))
''')


def test_tag_scan_only_token_is_refused_on_every_route_but_scan(tmp_path):
    """Walk the full live app route table: a write:tag_scan-only token can call ONLY POST /api/tags/scan."""
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{tmp_path}/tag_scope.db",
        "JWT_SECRET_KEY": "tag-scope-test-key-only",
        "PYTHONPATH": str(ROOT / "backend"),
        "ODIN_DISABLE_BACKGROUND": "1",
    }
    env.pop("API_KEY", None)
    result = subprocess.run(
        [sys.executable, "-c", _SCOPE_WALK_PROBE, json.dumps(sorted(PUBLIC))],
        cwd=ROOT / "backend",
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    payload = json.loads(next(line for line in result.stdout.splitlines() if line.startswith("TAGSCAN="))[8:])
    assert payload["scan_status"] == 200
    statuses = payload["results"]
    create = [codes for route, codes in statuses.items() if route.startswith("POST /api/tags/create-from-scan ")]
    assert create and all(codes[0] == 403 for codes in create)
    unlink = [codes for route, codes in statuses.items() if route.startswith("DELETE /api/spools/{spool_id}/tags/{uid} ")]
    assert unlink and all(codes[0] == 403 for codes in unlink)
    assert len(statuses) > 300
    accepted = {
        route: codes for route, codes in statuses.items()
        if codes[0] not in (401, 403) and codes[0] != codes[1]
    }
    assert accepted == {}, f"write:tag_scan-only token accepted on {len(accepted)} routes: {sorted(accepted.items())[:40]}"
