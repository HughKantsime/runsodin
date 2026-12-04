"""Piece numbers on the real schema, completion paths, and caller-owned transactions."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from importlib import import_module
import json
from threading import Barrier

import pytest
from sqlalchemy import inspect, text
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


@pytest.mark.parametrize("part,expected", [("", "99"), ("YYYY", "2026-99"), ("YYYYMM", "202612-99"), ("YYYYMMDD", "20261204-99")])
def test_date_parts_and_padding_overflow(part, expected):
    rule = {**RULE, "date_part": part, "reset": "never", "next_value": 99}
    values, following, _ = number_range(rule, date(2026, 12, 4), 2)
    assert values == ["W-" + expected, "W-" + expected[:-2] + "100"]
    assert following == 101


@pytest.mark.parametrize("reset,part,old", [("yearly", "YYYY", "20251231"), ("monthly", "YYYYMM", "20261130"), ("daily", "YYYYMMDD", "20261203")])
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


@pytest.mark.parametrize("edit,expected", [
    ({"next_value": 42}, "42"), ({"next_value": 8}, "01"), ({"name": "Renamed"}, "01"),
])
def test_edit_daily_counter_after_rollover(farm, monkeypatch, edit, expected):
    client, engine, *_ = farm
    monkeypatch.setattr("modules.jobs.serials.local_day", lambda db: date(2026, 12, 4))
    monkeypatch.setattr("modules.jobs.routes.serial_sequences.local_day", lambda db: date(2026, 12, 4))
    key = create(client, reset="daily", date_part="YYYYMMDD", next_value=8)
    with engine.begin() as db:
        db.execute(text("UPDATE serial_sequences SET period_key='20261203'"))
    client.put(f"{BASE}/{key}", json=edit).raise_for_status()
    with engine.connect() as db:
        stored_day = db.execute(text("SELECT period_key FROM serial_sequences")).scalar_one()
        assert stored_day == ("20261204" if expected == "42" else "20261203")
    capture(engine)
    assert snapshot(engine)["serials"] == [f"W-20261204-{expected}"]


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
    packing = import_module("core.schema.migrations.084_serial_packing")
    bootstrap_database(engine)
    with engine.begin() as db:
        db.exec_driver_sql("DROP TABLE piece_serials")
        db.exec_driver_sql("DROP TABLE serial_sequences")
        db.execute(text("DELETE FROM odin_schema_migrations WHERE migration_id IN (:serial,:packing)"),
                   {"serial": migration.MIGRATION_ID, "packing": packing.MIGRATION_ID})
    assert bootstrap_database(engine)["applied"] == [migration.MIGRATION_ID, packing.MIGRATION_ID]
    assert bootstrap_database(engine)["applied"] == []
    if engine.dialect.name == "sqlite":
        with engine.connect() as db:
            foreign_keys = db.exec_driver_sql("PRAGMA foreign_key_list(piece_serials)").mappings()
            delete_rules = {fk["from"]: fk["on_delete"] for fk in foreign_keys}
    else:
        foreign_keys = inspect(engine).get_foreign_keys("piece_serials")
        delete_rules = {fk["constrained_columns"][0]: fk["options"]["ondelete"] for fk in foreign_keys}
    assert delete_rules == {
        "org_id": "CASCADE", "job_id": "RESTRICT", "sequence_id": "RESTRICT",
        "packed_order_id": "SET NULL", "packed_order_item_id": "SET NULL", "packed_by": "SET NULL"}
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
def test_deferred_capture_reuses_only_issued_serials(farm, pieces):
    from tests.test_contracts.test_traceability_round2 import physical
    client, engine, *_ = farm
    key = create(client)
    with Session(engine) as db:
        physical(db, "[1]")
        db.execute(text("UPDATE jobs SET quantity_on_bed=:n WHERE id=1"), {"n":pieces})
        capture_completion(db, 1)
        db.commit()
    with engine.begin() as db:
        assert db.execute(text("SELECT count(*) FROM system_config WHERE key LIKE 'serial-capture:%'")).scalar_one() == 0
        db.execute(text("UPDATE jobs SET quantity_on_bed=3 WHERE id=1"))
    if pieces == 1:
        assert client.put(f"{BASE}/{key}", json={"active":False}).status_code == 200
    capture(engine)
    result = client.get("/api/jobs/1/traceability").json()
    assert result["captured_after_completion"]
    if pieces == 1:
        assert result["serials"] == ["W-01"]
    else:
        assert result["serials"] == ["W-01", "W-02", "W-03"]
        assert not result.get("serial_assignment_error")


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
    assert snapshot(engine)["serials"] == ["W-20261231-01"]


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


@pytest.mark.parametrize("reset", ["daily", "monthly", "never"])
def test_timezone_change_keeps_last_allocation_day(farm, monkeypatch, reset):
    from datetime import datetime, timezone
    from modules.jobs import serials
    client, engine, *_ = farm

    class Boundary(datetime):
        @classmethod
        def now(cls, tz):
            return cls(2027, 1, 1, 1, tzinfo=timezone.utc)

    monkeypatch.setattr(serials, "datetime", Boundary)
    draft = {**RULE, "org_id": None, "date_part": "YYYYMMDD", "reset": reset}
    key = create(client, **draft)
    with engine.begin() as db:
        assert db.execute(text("SELECT period_key FROM serial_sequences")).scalar_one() == ""
        db.execute(text("INSERT INTO system_config(key,value) VALUES ('farm_timezone',:zone)"), {"zone": json.dumps("UTC")})
    capture(engine)
    with engine.begin() as db:
        assert db.execute(text("SELECT period_key FROM serial_sequences")).scalar_one() == "20270101"
        db.execute(text("UPDATE system_config SET value=:zone WHERE key='farm_timezone'"), {"zone": json.dumps("America/New_York")})
    for next_value in (2, 42):
        preview = client.post(BASE + "/preview", params={"sequence_id": key}, json={**draft, "next_value": next_value})
        assert preview.json()["serials"][0] == f"W-20270101-{next_value:02}"
    capture(engine, 2)
    assert snapshot(engine)["serials"] == ["W-20270101-01"]
    assert snapshot(engine, 2)["serials"] == ["W-20270101-02"]
    client.put(f"{BASE}/{key}", json={"next_value": 42}).raise_for_status()
    with engine.connect() as db:
        assert db.execute(text("SELECT period_key FROM serial_sequences")).scalar_one() == "20270101"


@pytest.mark.parametrize("org", [1, None])
def test_limit_and_edits_at_exhaustion(farm, org):
    client, engine, *_ = farm
    limit = 9007199254740991
    assert client.post(BASE, json={**RULE, "org_id": org, "next_value": limit + 1}).status_code == 422
    key = create(client, org_id=org, next_value=limit - 1)
    assert client.put(f"{BASE}/{key}", json={"next_value": limit + 1}).status_code == 422
    capture(engine)
    assert snapshot(engine)["serials"] == [f"W-{limit - 1}"]
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET charged_to_org_id=1,quantity_on_bed=2 WHERE id=2"))
    capture(engine, 2)
    assert snapshot(engine, 2)["serial_assignment_error"] == "No serials assigned: The counter has reached its limit."
    for edit in ({"name": "Finished"}, {"active": False}, {"next_value": limit}):
        result = client.put(f"{BASE}/{key}", json=edit)
        assert result.status_code == 200 and result.json()["next_value"] == limit


@pytest.mark.parametrize("pieces", [1, 2])
def test_allocation_can_issue_last_counter(farm, pieces):
    client, engine, *_ = farm
    limit = 9007199254740991
    first = limit - pieces + 1
    key = create(client, org_id=None, next_value=first)
    with engine.begin() as db:
        db.execute(text("UPDATE jobs SET quantity_on_bed=:pieces WHERE id=1"), {"pieces": pieces})
    capture(engine)
    assert snapshot(engine)["serials"] == [f"W-{n}" for n in range(first, limit + 1)]
    capture(engine, 2)
    assert snapshot(engine, 2)["serial_assignment_error"] == "No serials assigned: The counter has reached its limit."
    assert client.put(f"{BASE}/{key}", json={"next_value": limit}).status_code == 422
    result = client.put(f"{BASE}/{key}", json={"active": False})
    result.raise_for_status()
    assert result.json()["next_value"] == limit + 1


@pytest.mark.parametrize("org", [1, None])
def test_edit_locks_before_read_and_detects_changed_counter(farm, monkeypatch, org):
    from sqlalchemy import event
    from modules.jobs.routes import serial_sequences as routes
    client, engine, *_ = farm
    key = create(client, org_id=org)
    locks = []
    original = routes.lock_policy_scope

    def lock(db, owner):
        result = original(db, owner)
        locks.append(owner)
        return result

    monkeypatch.setattr(routes, "lock_policy_scope", lock)

    def advance_after_read(conn, cursor, statement, params, context, many):
        if statement.startswith("SELECT") and "serial_sequences.next_value" in statement:
            assert locks == [org]
            conn.exec_driver_sql("UPDATE serial_sequences SET next_value=100")

    event.listen(engine, "after_cursor_execute", advance_after_read)
    try:
        result = client.put(f"{BASE}/{key}", json={"name": "Overwritten", "next_value": 10})
    finally:
        event.remove(engine, "after_cursor_execute", advance_after_read)
    assert result.status_code == 409 and "changed" in result.json()["detail"]
    assert client.get(BASE, params={"org_id": org or 0}).json()[0]["name"] == RULE["name"]


def test_ungrouped_operator_reads_single_tenant_pieces(farm):
    from modules.orders.routes.orders_crud import router as orders_router
    client, engine, user, _ = farm
    client.app.include_router(orders_router, prefix="/api")
    with engine.begin() as db:
        seed_order(db)
        db.execute(text("UPDATE groups SET is_org=FALSE"))
        db.execute(text("UPDATE orders SET status='pending', org_id=NULL"))
        db.execute(text("UPDATE products SET org_id=NULL"))
        db.execute(text("UPDATE jobs SET charged_to_org_id=NULL WHERE id=1"))
    create(client, org_id=None)
    capture(engine)
    user.update(role="operator", group_id=None)
    assert client.get("/api/jobs/1/traceability").json()["serials"] == ["W-01"]
    assert client.get("/api/jobs/1/serials").json()["serials"] == ["W-01"]
    assert client.get("/api/serials/W-01").json()["serial"] == "W-01"
    assert client.get("/api/serials/W-01?org_id=0").json()["serial"] == "W-01"
    assert client.get("/api/orders/12").json()["items"][0]["serials"] == ["W-01"]
    with engine.begin() as db:
        db.execute(text("UPDATE groups SET is_org=TRUE WHERE id=2"))
    for path in ("/api/jobs/1/traceability", "/api/jobs/1/serials", "/api/serials/W-01"):
        assert client.get(path).status_code == 404
    assert "serials" not in client.get("/api/orders/12").json()["items"][0]


def test_platform_predicate_and_unauthorized_put(farm):
    from modules.jobs.routes.serial_sequences import SequenceChanges, update_sequence
    from fastapi import HTTPException
    client, engine, user, _ = farm
    user.update(group_id=0)
    key = create(client, org_id=None)
    capture(engine)
    assert client.get(BASE).json()[0]["id"] == key
    assert client.get("/api/serials/W-01").json()["job_id"] == 1
    user.update(role="operator", group_id=None)
    with Session(engine) as db:
        for sequence_id in (key, key + 1):
            with pytest.raises(HTTPException) as error:
                update_sequence(sequence_id, SequenceChanges(active=False), user, db)
            assert error.value.status_code == 403
    user.update(role="admin", group_id=1)
    denied = client.put(f"{BASE}/{key}", json={"active": False})
    missing = client.put(f"{BASE}/{key + 1}", json={"active": False})
    assert denied.status_code == missing.status_code == 404
    assert denied.json() == missing.json()


@pytest.mark.parametrize("old,linked", [(False, False), (True, False), (True, True)])
def test_link_finished_print_numbers_only_current_attempt_once(farm, old, linked):
    from core.print_attempts import bind_print_attempt, bump_print_attempt, sqlalchemy_runner
    from modules.jobs.routes.jobs_lifecycle import router as jobs_router
    client, engine, *_ = farm
    client.app.include_router(jobs_router, prefix="/api")
    create(client)
    with Session(engine) as db:
        db.execute(text("UPDATE jobs SET status='printing',quantity_on_bed=2 WHERE id=1"))
        db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(9,1,'completed','2020-01-01')"))
        if linked:
            db.execute(text("UPDATE print_jobs SET scheduled_job_id=1 WHERE id=9"))
            bind_print_attempt(sqlalchemy_runner(db), 9, 1)
        if old:
            bump_print_attempt(sqlalchemy_runner(db), 1)
        db.commit()
    for _ in range(2):
        response = client.post("/api/jobs/1/link-print", params={"print_job_id": 9})
        assert response.status_code == (409 if old and not linked else 200), response.text
    expected = [] if old else ["W-01", "W-02"]
    assert client.get(BASE, params={"org_id": 1}).json()[0]["next_value"] == 1 + len(expected)
    with engine.connect() as db:
        assert db.execute(text("SELECT serial FROM piece_serials ORDER BY piece_index")).scalars().all() == expected
    if not old:
        assert snapshot(engine)["serials"] == expected


def test_deleting_numbered_job_continues_sequence(farm):
    from modules.jobs.routes.jobs_crud import router as jobs_router
    from modules.jobs.routes.jobs_lifecycle import router as lifecycle_router
    client, engine, *_ = farm
    client.app.include_router(jobs_router, prefix="/api")
    client.app.include_router(lifecycle_router, prefix="/api")
    with engine.begin() as db:
        db.exec_driver_sql("PRAGMA foreign_keys=ON")
        db.execute(text("UPDATE printers SET is_active=TRUE WHERE id=1"))
        db.execute(text("UPDATE jobs SET quantity_on_bed=2 WHERE id=1"))
        db.execute(text("UPDATE jobs SET charged_to_org_id=1,status='printing' WHERE id=2"))
    create(client)
    capture(engine)
    assert snapshot(engine)["serials"] == ["W-01", "W-02"]
    response = client.delete("/api/jobs/1")
    assert response.status_code == 204, response.text
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM jobs WHERE id=1")).scalar_one() == 0
        assert db.execute(text("SELECT count(*) FROM traceability_records WHERE job_id=1")).scalar_one() == 0
        assert db.execute(text("SELECT count(*) FROM piece_serials WHERE job_id=1")).scalar_one() == 0
        assert db.execute(text("SELECT next_value FROM serial_sequences")).scalar_one() == 3
    client.post("/api/jobs/2/complete").raise_for_status()
    assert snapshot(engine, 2)["serials"] == ["W-03"]


def test_delivered_job_refuses_deletion_and_retains_piece_rows(farm):
    from modules.jobs.routes.jobs_crud import router as jobs_router
    client, engine, *_ = farm
    client.app.include_router(jobs_router, prefix="/api")
    with engine.begin() as db:
        db.exec_driver_sql("PRAGMA foreign_keys=ON")
        db.execute(text("UPDATE jobs SET quantity_on_bed=2 WHERE id=1"))
    create(client)
    capture(engine)
    client.post("/api/jobs/1/deliver").raise_for_status()
    pieces = text("SELECT * FROM piece_serials WHERE job_id=1 ORDER BY piece_index")
    with engine.connect() as db:
        before = db.execute(pieces).all()
    assert [row.serial for row in before] == ["W-01", "W-02"]
    response = client.delete("/api/jobs/1")
    assert response.status_code == 409
    assert response.json()["detail"] == "Delivered traceability records must be retained"
    with engine.connect() as db:
        assert db.execute(pieces).all() == before
        assert db.execute(text("SELECT delivered_at FROM traceability_records WHERE job_id=1")).scalar_one() is not None


@pytest.mark.parametrize("issued", [False, True])
@pytest.mark.parametrize("delivered", [False, True])
def test_org_deletion_follows_traceability_record(farm, issued, delivered):
    from modules.organizations.routes import router as org_router
    client, engine, *_ = farm
    client.app.include_router(org_router, prefix="/api")
    with engine.begin() as db:
        db.exec_driver_sql("PRAGMA foreign_keys=ON")
        db.execute(text("UPDATE groups SET is_org=TRUE WHERE id=1"))
    create(client, active=issued)
    capture(engine)
    assert snapshot(engine)["serials"] == (["W-01"] if issued else [])
    if delivered:
        client.post("/api/jobs/1/deliver").raise_for_status()
    response = client.delete("/api/orgs/1")
    assert response.status_code == (409 if delivered else 200), response.text
    if delivered:
        assert response.json()["detail"] == "Delivered traceability records must be retained"
    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM groups WHERE id=1")).scalar_one() == int(delivered)
        assert db.execute(text("SELECT count(*) FROM jobs WHERE id=1")).scalar_one() == int(delivered)
        assert db.execute(text("SELECT count(*) FROM traceability_records WHERE job_id=1")).scalar_one() == int(delivered)
        assert db.execute(text("SELECT serial FROM piece_serials")).scalars().all() == (["W-01"] if issued and delivered else [])
