"""Piece numbers on the real schema, completion paths, and caller-owned transactions."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from importlib import import_module
import json
from threading import Barrier

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.schema import bootstrap_database
from core.traceability_evidence import capture_completion
from modules.jobs.routes.serial_sequences import router
from modules.jobs.serials import number_range
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_traceability import world

BASE = "/api/serial-sequences"
RULE = {"org_id": 1, "name": "Widgets", "prefix": "W-", "pad": 2}


@pytest.fixture
def farm(world):
    client, engine, user, license, policy = world
    client.app.include_router(router, prefix="/api")
    return client, engine, user, license


def create(client, **changes):
    response = client.post(BASE, json={**RULE, **changes})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def capture(engine, job=1):
    with engine.begin() as db:
        capture_completion(db, job)


def snapshot(engine, job=1):
    with engine.connect() as db:
        return json.loads(db.execute(text("SELECT snapshot FROM traceability_records WHERE job_id=:id"), {"id": job}).scalar_one())


@pytest.mark.parametrize("part,expected", [("", "99"), ("YYYY", "202699"), ("YYYYMM", "20261299"), ("YYYYMMDD", "2026120499")])
def test_date_parts_and_padding_overflow(part, expected):
    rule = {**RULE, "date_part": part, "reset": "never", "next_value": 99}
    values, following, _ = number_range(rule, date(2026, 12, 4), 2)
    assert values == ["W-" + expected, "W-" + expected[:-2] + "100"]
    assert following == 101


@pytest.mark.parametrize("reset,part,old", [("yearly", "YYYY", "2025"), ("monthly", "YYYYMM", "202611"), ("daily", "YYYYMMDD", "20261203")])
def test_period_change_preview_and_allocation(farm, monkeypatch, reset, part, old):
    client, engine, *_ = farm
    monkeypatch.setattr("modules.jobs.serials.local_day", lambda db: date(2026,12,4))
    monkeypatch.setattr("modules.jobs.routes.serial_sequences.local_day", lambda db: date(2026,12,4))
    draft = {**RULE, "reset": reset, "date_part": part, "next_value": 42}
    assert client.post(BASE, json={**draft, "date_part": ""}).status_code == 422
    key = create(client, **draft)
    with engine.begin() as db:
        db.execute(text("UPDATE serial_sequences SET period_key=:old"), {"old": old})
    preview = client.post(BASE + "/preview", params={"sequence_id":key}, json=draft).json()["serials"]
    assert len(preview) == 3 and preview[0].endswith("01")
    capture(engine)
    assert snapshot(engine)["serials"] == preview[:1]
    assert client.get(BASE + "?org_id=1").json()[0]["next_value"] == 2


@pytest.mark.parametrize("prefix", ["aB-_.09", "", "x" * 16, "x" * 17, "é", "a/b", "x\n"])
def test_prefix_and_draft_preview(farm, prefix):
    client, *_ = farm
    response = client.post(BASE + "/preview", json={**RULE, "prefix": prefix})
    if prefix in ("aB-_.09", "", "x" * 16):
        assert response.json()["serials"] == [prefix + n for n in ("01","02","03")]
    else:
        assert response.status_code == 422
    assert client.get(BASE + "?org_id=1").json() == []


def test_manual_and_monitor_transactions(farm):
    from core.job_terminal_observations import claim_terminal
    from modules.jobs.routes.jobs_lifecycle import complete_job
    client, engine, user, _ = farm
    create(client, org_id=None)
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET status='printing',quantity_on_bed=2 WHERE id=1"))
        db.execute(text("INSERT INTO print_jobs(id,printer_id,scheduled_job_id,status,started_at) "
                        "VALUES(12,1,2,'completed','2026-12-04 10:00:00')"))
    with Session(engine) as db:
        complete_job(1, current_user=user, db=db)
        complete_job(1, current_user=user, db=db)
    assert snapshot(engine)["serials"] == ["W-01", "W-02"]
    raw = engine.raw_connection()
    try:
        claim_terminal(raw, 12)
        raw.rollback()
        assert client.get(BASE).json()[0]["next_value"] == 3
        claim_terminal(raw, 12)
        claim_terminal(raw, 12)
        raw.commit()
    finally:
        raw.close()
    assert snapshot(engine, 2)["serials"] == ["W-03"]
    assert client.get("/api/jobs/1/serials").json()["serials"] == ["W-01", "W-02"]


def seed_order(db):
    db.execute(text("INSERT INTO products(id,name,org_id) VALUES(11,'Bracket',1)"))
    db.execute(text("INSERT INTO orders(id,org_id) VALUES(12,1)"))
    db.execute(text("INSERT INTO order_items(id,order_id,product_id,quantity,fulfilled_quantity) VALUES(13,12,11,1,0)"))
    db.execute(text("INSERT INTO models(id,name,org_id) VALUES(14,'Bracket',1)"))
    db.execute(text("UPDATE jobs SET order_item_id=13,model_id=14 WHERE id=1"))


@pytest.mark.parametrize("local,expected", [((), "shared"), (("all",), "all"), (("all","model"), "model"),
                                           (("all","model","product"), "product")])
def test_owner_before_scope_and_order_lookup(farm, monkeypatch, local, expected):
    from modules.jobs.serials import order_line_serials
    client, engine, user, _ = farm
    with engine.begin() as db:
        seed_order(db)
    from modules.organizations.services import EducationPolicyService
    from core.registry import registry
    monkeypatch.setattr(registry, "get_provider", lambda name: EducationPolicyService() if name == "EducationPolicyProvider" else None)
    create(client, org_id=None, prefix="shared")
    for kind in local:
        create(client, prefix=kind, scope_kind=kind, scope_id={"product":11, "model":14}.get(kind))
    capture(engine)
    serial = expected + "01"
    assert snapshot(engine)["serials"] == [serial]
    assert client.get("/api/serials/" + serial).json() == dict(serial=serial, job_id=1, attempt=0,
        piece_index=1, product_id=11, model_id=14, order_id=12, order_item_id=13)
    with Session(engine) as db:
        assert order_line_serials(db, 12, user) == {13:[serial]}
    user.update(role="operator", group_id=1, _auth_kind="user_api_token", _token_scopes=["read:jobs"])
    assert set(client.get("/api/serials/" + serial).json()) == {"serial", "job_id", "attempt", "piece_index"}


def test_permissions_and_raise_only_edits(farm):
    client, engine, user, _ = farm
    user.update(group_id=1)
    key = create(client)
    assert client.post(BASE, json=RULE).status_code == 409
    assert client.post(BASE, json={**RULE, "org_id":None}).status_code == 404
    assert client.put(f"{BASE}/{key}", json={"next_value":41}).status_code == 200
    assert client.put(f"{BASE}/{key}", json={"next_value":40}).status_code == 422
    capture(engine)
    assert client.get("/api/serials/W-41").status_code == 200
    user.update(_auth_kind="user_api_token", _token_scopes=["read:jobs"])
    assert client.get(BASE).status_code == 200
    assert client.post(BASE + "/preview", json=RULE).status_code == 200
    assert client.post(BASE, json=RULE).status_code == 403
    assert client.put(f"{BASE}/{key}", json={"active":False}).status_code == 403
    user.update(group_id=2)
    assert client.get("/api/serials/W-41").status_code == 404
    assert client.get("/api/jobs/1/serials").status_code == 404
    user.update(group_id=1, role="viewer")
    assert client.get("/api/jobs/1/serials").status_code == 403
    assert client.get("/api/serials/W-41").status_code == 403


@pytest.mark.parametrize("state", ["failed","cancelled","rejected"])
def test_only_completed_jobs(farm, state):
    client, engine, *_ = farm
    create(client)
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET status=:status WHERE id=1"), {"status":state})
    capture(engine)
    assert client.get(BASE + "?org_id=1").json()[0]["next_value"] == 1


def test_no_sequence_or_license(farm):
    client, engine, _, license = farm
    capture(engine)
    assert snapshot(engine)["serials"] == []
    key = create(client, org_id=None)
    license.has_feature.return_value = False
    capture(engine, 2)
    assert not snapshot(engine, 2).get("serials")
    for method, path in [("GET",BASE), ("POST",BASE), ("POST",BASE+"/preview"), ("PUT",f"{BASE}/{key}"),
                         ("GET","/api/jobs/2/serials"), ("GET","/api/serials/W-01")]:
        assert client.request(method,path, **({} if method=="GET" else {"json":RULE})).status_code == 403
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM piece_serials")).scalar_one() == 0


def test_excess_quantity_or_collision_rolls_back_whole_range(farm, caplog):
    client, engine, *_ = farm
    seq = create(client)
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET quantity_on_bed=1001 WHERE id=1"))
    capture(engine)
    assert "1,000" in snapshot(engine)["serial_assignment_error"]
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET charged_to_org_id=1 WHERE id=2"))
        db.execute(text("UPDATE serial_sequences SET next_value=2"))
    capture(engine, 2)
    assert client.put(f"{BASE}/{seq}", json={"active":False}).status_code == 200
    create(client)
    with engine.begin() as db:
        db.execute(text("INSERT INTO jobs(id,item_name,status,charged_to_org_id,quantity_on_bed) VALUES(3,'Clip','completed',1,2)"))
    capture(engine, 3)
    assert "already in use" in snapshot(engine, 3)["serial_assignment_error"]
    assert "No serials assigned" in caplog.text
    with engine.connect() as db:
        assert db.execute(text("SELECT serial FROM piece_serials")).all() == [("W-02",)]
        assert db.execute(text("SELECT next_value FROM serial_sequences WHERE active")).scalar_one() == 1


@pytest.mark.parametrize("native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_migrate_restart_rollback_and_concurrent_completions(native_engine, monkeypatch):
    from unittest.mock import Mock
    monkeypatch.setattr("license_manager.get_license", lambda: Mock(has_feature=lambda feature: feature == "traceability"))
    engine = native_engine
    migration = import_module("core.schema.migrations.081_serial_sequences")
    bootstrap_database(engine)
    with engine.begin() as db:
        db.exec_driver_sql("DROP TABLE piece_serials")
        db.exec_driver_sql("DROP TABLE serial_sequences")
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id=:id"), {"id":migration.MIGRATION_ID})
    assert bootstrap_database(engine)["applied"] == [migration.MIGRATION_ID]
    assert bootstrap_database(engine)["applied"] == []
    with engine.begin() as db:
        for owner in (1, 2):
            db.execute(text("INSERT INTO groups(id,name) VALUES(:id,:name)"), {"id":owner, "name":f"Group {owner}"})
            db.execute(text("""INSERT INTO serial_sequences(org_id,name,scope_kind,prefix,date_part,pad,next_value,reset,period_key,active)
                VALUES(:owner,'Parts','all',:prefix,'',2,1,'never','',TRUE)"""), {"owner":owner,"prefix":f"{owner}-"})
        for job in range(1,7):
            db.execute(text("INSERT INTO jobs(id,item_name,status,charged_to_org_id,quantity_on_bed) VALUES(:id,'Part','printing',:owner,2)"),
                       {"id":job, "owner":1 if job<=3 else 2})
    barrier = Barrier(6)
    def complete(job, rendezvous=True):
        with engine.connect() as db:
            if rendezvous:
                barrier.wait(timeout=15)
            db.execute(text("UPDATE jobs SET status='completed' WHERE id=:id"), {"id":job})
            capture_completion(db, job)
            if job == 1 and rendezvous:
                db.rollback()
            else:
                db.commit()
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(complete, range(1,7)))
    with engine.connect() as db:
        assert db.execute(text("SELECT status FROM jobs WHERE id=1")).scalar_one() == "printing"
        assert db.execute(text("SELECT COUNT(*) FROM piece_serials")).scalar_one() == 10
    complete(1, False)
    with engine.connect() as db:
        assert db.execute(text("SELECT serial FROM piece_serials ORDER BY serial")).scalars().all() == [
            f"{owner}-{n:02}" for owner in (1,2) for n in range(1,7)]


def test_old_physical_completion_cannot_number_a_new_attempt(farm):
    from core.job_terminal_observations import claim_terminal
    from core.print_attempts import bump_print_attempt, sqlalchemy_runner
    from tests.test_contracts.test_traceability_round2 import physical
    client, engine, *_ = farm
    create(client)
    with Session(engine) as db:
        physical(db)
        bump_print_attempt(sqlalchemy_runner(db), 1)
        claim_terminal(db, 1)
        db.commit()
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM piece_serials")).scalar_one() == 0
        assert db.execute(text("SELECT count(*) FROM traceability_records")).scalar_one() == 0
    capture(engine)
    assert snapshot(engine)["attempt"] == 1 and snapshot(engine)["serials"] == ["W-01"]


@pytest.mark.parametrize("pieces", [1, 1001])
def test_deferred_evidence_retains_original_allocation_decision(farm, pieces):
    from tests.test_contracts.test_traceability_round2 import physical
    client, engine, *_ = farm
    key = create(client)
    with Session(engine) as db:
        physical(db, "[1]")
        db.execute(text("UPDATE jobs SET quantity_on_bed=:n WHERE id=1"), {"n":pieces})
        capture_completion(db, 1)
        db.commit()
    assert client.put(f"{BASE}/{key}", json={"active":False}).status_code == 200
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET quantity_on_bed=3 WHERE id=1"))
    capture(engine)
    result = client.get("/api/jobs/1/traceability").json()
    assert result["captured_after_completion"]
    if pieces == 1:
        assert result["serials"] == ["W-01"]
    else:
        assert result["serials"] == [] and "1,000" in result["serial_assignment_error"]


def test_organization_namespaces_and_retention(farm):
    from sqlalchemy.exc import IntegrityError
    client, engine, user, _ = farm
    create(client)
    create(client, org_id=2)
    capture(engine)
    capture(engine, 2)
    assert client.get("/api/serials/W-01").status_code == 409
    assert client.get("/api/serials/W-01?org_id=2").json()["job_id"] == 2
    user.update(group_id=1)
    assert client.get("/api/serials/W-01").json()["job_id"] == 1
    assert client.get("/api/serials/W-01?org_id=2").status_code == 404
    with engine.begin() as db:
        db.exec_driver_sql("PRAGMA foreign_keys=ON")
        with pytest.raises(IntegrityError):
            db.exec_driver_sql("DELETE FROM jobs WHERE id=1")


def test_installation_date_uses_configured_farm_zone(farm, monkeypatch):
    from datetime import datetime, timezone
    from modules.jobs import serials
    client, engine, *_ = farm
    class Boundary(datetime):
        @classmethod
        def now(cls, tz):
            return cls(2027, 1, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(serials, "datetime", Boundary)
    with engine.begin() as db:
        db.execute(text("INSERT INTO system_config(key,value) VALUES('farm_timezone',:tz)"),
                   {"tz":json.dumps("America/New_York")})
    create(client, date_part="YYYYMMDD")
    capture(engine)
    assert snapshot(engine)["serials"] == ["W-2026123101"]


def test_order_detail_rechecks_visibility_for_each_jobs_pieces(farm):
    from modules.orders.routes.orders_crud import router as orders_router
    from tests.test_contracts.test_controlled_traceability_merge import mark_file
    client, engine, _, license = farm
    client.app.include_router(orders_router, prefix="/api")
    with engine.begin() as db:
        seed_order(db)
        db.execute(text("UPDATE orders SET status='pending'"))
    create(client)
    capture(engine)
    def line():
        response = client.get("/api/orders/12")
        assert response.status_code == 200, response.text
        return response.json()["items"][0]
    assert line()["serials"] == ["W-01"]
    license.has_feature.return_value = False
    assert "serials" not in line()
    license.has_feature.return_value = True
    mark_file(engine)
    assert "serials" not in line()
    assert client.get("/api/serials/W-01").status_code == 404


def test_installation_owned_uniqueness_includes_null_owner_and_scope(farm):
    client, engine, *_ = farm
    key = create(client, org_id=None)
    assert client.post(BASE, json={**RULE, "org_id":None}).status_code == 409
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET charged_to_org_id=NULL,quantity_on_bed=NULL WHERE id IN (1,2)"))
    capture(engine)
    assert snapshot(engine)["serials"] == ["W-01"]
    assert client.put(f"{BASE}/{key}", json={"active":False}).status_code == 200
    create(client, org_id=None)
    capture(engine, 2)
    assert "already in use" in snapshot(engine, 2)["serial_assignment_error"]
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM piece_serials WHERE org_id IS NULL")).scalar_one() == 1


def test_admin_changes_audited_and_preview_leaves_no_rows(farm):
    client, engine, *_ = farm
    with engine.connect() as db:
        before = db.execute(text("SELECT count(*) FROM audit_logs")).scalar_one()
    assert client.post(BASE + "/preview", json=RULE).status_code == 200
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM audit_logs")).scalar_one() == before
        assert db.execute(text("SELECT count(*) FROM serial_sequences")).scalar_one() == 0
    key = create(client)
    client.put(f"{BASE}/{key}", json={"active": False}).raise_for_status()
    with engine.connect() as db:
        assert db.execute(text("SELECT action FROM audit_logs WHERE entity_type='serial_sequence' ORDER BY id")).scalars().all() == [
            "serial_sequence.created", "serial_sequence.updated"]
