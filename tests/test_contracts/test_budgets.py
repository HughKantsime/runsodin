"""Monthly budget contracts across the creation routes and both supported databases."""
import ast
import json
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Event

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from core import db_compat
from core.budgets import admit_budget, budget_state
from core.errors import OdinError
from core.farm_time import set_farm_timezone
from tests.test_contracts.test_api_token_delegation_behavior import token_client
from tests.test_contracts.test_slicer_receiver import receiver, mint, upload
from tests.test_contracts.test_education_classes_migration import native_engine
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_education_submission_quota import approve
from tests.test_contracts.test_idempotency_postgres import pg_engine
from tests.test_contracts.test_job_approval_notification_behavior import approval_client, signed_license


both_databases = pytest.mark.parametrize("native_engine", [
    "sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql),
], indirect=True)


@pytest.fixture
def review_db(native_engine, monkeypatch):
    monkeypatch.setattr(db_compat, "IS_SQLITE", native_engine.dialect.name == "sqlite")
    with review_session(native_engine) as db:
        yield db


def set_budget(db, amount, mode="block", org=1):
    settings = json.dumps({"budget_amount": amount, "budget_mode": mode})
    if org is None:
        db.execute(text("INSERT INTO system_config(key,value) VALUES('budget_unscoped',:s) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value"), {"s": settings})
    else:
        db.execute(text("UPDATE groups SET settings_json=:s WHERE id=:org"), {"s": settings, "org": org})
    db.commit()


def test_admission_census():
    root = Path(__file__).resolve().parents[2] / "backend"
    # Cover raw SQL, ORM constructors/inserts, and callers of the shared creators.
    creators = {"Job", "insert_job", "stage_values", "_stage_prospective_queue_values",
                "_stage_prospective_queue_job", "stage_job", "build_repeated_job"}
    insert_sql = re.compile(r"\binsert\s+(?:or\s+\w+\s+)?into\s+[`\"]?jobs\b", re.I)
    exceptions = {
        "archives_crud.reprint_archive": "archive reprint has no estimate",
        "orders_crud._create_order_job": "order BOM jobs have no estimate",
        "observed_jobs.link_ended_print": "observed history after the physical print, no estimate",
        "seed_edu_sandbox.seed_connection": "synthetic Education sandbox seed",
        "seed_release_gate._ensure_domain_graph": "synthetic release fixture",
        "seed_demo_full.main": "synthetic demo farm seed",
        "repeat.build_repeated_job": "constructed here, admitted by repeat_job",
        "queue_creation._stage_prospective_queue_values": "provider stages its caller's admitted values",
        "queue_creation_provider.stage_values": "provider delegates to queue_creation",
        "queue_creation_provider.stage_job": "provider delegates to queue_creation",
        "job_identity.insert_job": "allocates an identity for its raw SQL caller",
        "print_files.store_print_file": "stage_job callback runs the slicer model schedule",
    }
    observed_exceptions = set()
    quota_sites = set()

    class Census(ast.NodeVisitor):
        site = None

        def visit_FunctionDef(self, node):
            previous = self.site
            self.site = f"{path.stem}.{node.name}"
            self.generic_visit(node)
            self.site = previous

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            name = getattr(node.func, "id", getattr(node.func, "attr", None))
            if name:
                calls.setdefault(self.site, []).append(name)
            if (name == "insert" and (any(ast.unparse(a) in {"Job", "Job.__table__"} for a in node.args)
                                      or ast.unparse(node.func) == "Job.__table__.insert")):
                calls[self.site].append("Job")
            self.generic_visit(node)

        def visit_Constant(self, node):
            if isinstance(node.value, str) and insert_sql.search(node.value):
                calls.setdefault(self.site, []).append("insert_job")

    runtime = (p for p in root.rglob("*.py")
               if not {"schema", "migrations", "tests"}.intersection(p.relative_to(root).parts))
    for path in (*runtime, root.parent / "ops/seed_demo_full.py"):
        calls = {}
        Census().visit(ast.parse(path.read_text()))
        for site, names in calls.items():
            if "charge_job_quota" in names and path.is_relative_to(root / "modules"):
                assert [n for n in names if n in {"admit_budget", "charge_job_quota"}] == [
                    "admit_budget", "charge_job_quota"], site
                quota_sites.add(site.split(".")[-1])
            if creators.intersection(names) and "admit_budget" not in names:
                assert site in exceptions, site
                observed_exceptions.add(site)
    assert observed_exceptions == set(exceptions)
    assert quota_sites == {"create_job", "create_jobs_bulk", "create_jobs_batch", "repeat_job",
                           "schedule_from_preset", "stage_model_schedule", "schedule_generic_file",
                           "_queue_uploaded", "queue", "_charge_student_quota"}


@both_databases
def test_month_state_and_release(review_db):
    db = review_db
    set_budget(db, 100)
    set_farm_timezone(db, "America/New_York")
    db.execute(text("INSERT INTO finance_currency_settings(owner_scope,owner_key,currency) "
                    "VALUES('global',0,'USD'),('org',1,'EUR')"))
    insert = text("INSERT INTO jobs(id,item_name,status,charged_to_org_id,estimated_cost,created_at) "
                  "VALUES(:id,'Test part',:status,:org,:price,:created)")
    for index, status in enumerate(("submitted", "pending", "scheduled", "printing", "paused", "completed", "failed",
                                   "cancelled", "rejected")):
        db.execute(insert, dict(id=100+index, status=status, org=1, price=2, created="2026-03-01 05:00:00"))
    for index, (org, cost, when) in enumerate([
        (1, 20, "2026-03-01 04:59:59"), (1, 20, "2026-04-01 04:00:00"), (2, 31, "2026-03-02 00:00:00"),
        (None, 9, "2026-03-02 00:00:00"), (1, None, "2026-04-01 03:59:59"),
    ]):
        db.execute(insert, dict(id=200+index, status="pending", org=org, price=cost, created=when))
    db.commit()
    statements = []
    def count(conn, cursor, sql, params, context, many):
        statements.append(sql.lower())
    event.listen(db.get_bind(), "before_cursor_execute", count)
    try:
        march = date(2026, 3, 1)
        state = budget_state(db, 1, march)
        assert state == dict(amount=100, mode="block", spent=4, reserved=10, remaining=86, unpriced_jobs=1, currency="EUR")
        assert sum("from jobs" in s for s in statements) == 1 and len(statements) <= 5
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", count)
    assert budget_state(db, None, march)["reserved"] == 9
    assert budget_state(db, 2, march)["currency"] == "USD"
    assert budget_state(db, 2, march)["reserved"] == 31
    db.execute(text("UPDATE jobs SET status='cancelled' WHERE id=101"))
    db.execute(text("UPDATE jobs SET status='rejected' WHERE id=100"))
    db.execute(text("DELETE FROM jobs WHERE id=102"))
    db.execute(text("UPDATE jobs SET status='failed' WHERE id=104"))
    state = budget_state(db, 1, march)
    assert (state["spent"], state["reserved"], state["remaining"]) == (6, 2, 92)


@pytest.mark.parametrize("org", [None, 1])
@both_databases
def test_concurrent_creations(review_db, tier_license, org):
    tier_license("education")
    set_budget(review_db, 10, org=org)
    engine = review_db.get_bind()
    insert = text("INSERT INTO jobs(item_name,status,estimated_cost,charged_to_org_id) "
                  "VALUES('Part','pending',6,:org)")
    reading = Event()

    def create_second():
        with Session(engine) as db:
            # Signal when the competing transaction reaches the database. The
            # first creator keeps its reservation uncommitted until then.
            event.listen(db.connection(), "before_cursor_execute", lambda *args: reading.set(), once=True)
            try:
                admit_budget(db, {"id": 1}, org, 6)
                db.execute(insert, {"org": org})
                db.commit()
                return 201
            except OdinError as error:
                assert error.code.value == "quota_exceeded"
                return error.status

    with ThreadPoolExecutor(max_workers=1) as pool:
        with Session(engine) as first:
            admit_budget(first, {"id": 1}, org, 6)
            first.execute(insert, {"org": org})
            contender = pool.submit(create_second)
            assert reading.wait(timeout=10)
            with pytest.raises(TimeoutError):
                contender.result(timeout=0.1)
            first.commit()
        assert contender.result(timeout=10) == 429
    assert budget_state(review_db, org)["reserved"] == 6


@pytest.fixture
def api(approval_client):
    from modules.organizations import routes, routes_sessions
    client, actor = approval_client
    for module in (routes, routes_sessions):
        client.app.include_router(module.router, prefix="/api/v1")
    return client, actor


@both_databases
def test_settings_scope_license_and_audit(api, review_db, signed_license):
    client, user = api
    user.update(role="admin", id=3)
    org = "/api/v1/orgs/1/settings"
    other = "/api/v1/orgs/2/settings"
    current = "/api/v1/budgets/current"
    unscoped = "/api/v1/admin/budgets/unscoped"
    assert client.get(org).json()["budget_mode"] == "warn"
    for invalid in ({"budget_amount": True}, {"budget_amount": -1}, {"budget_amount": 0},
                    {"budget_amount": "7"}, {"budget_mode": "stop"}):
        assert client.put(org, json=invalid).status_code == 422
    assert client.put(org, json={"budget_amount": 35, "budget_mode": "block"}).json()["budget_amount"] == 35
    assert client.get(other, params={"include_budget_usage": True}).status_code == 404
    assert client.get(other).status_code == client.put(other, json={"budget_amount": 3}).status_code == 404
    assert client.put(unscoped, json={"budget_amount": 4}).status_code == client.get(unscoped).status_code == 403
    user.update(role="viewer")
    assert client.get(current, params={"org_id": 2}).json()["amount"] == 35
    user.update(role="admin", group_id=None)
    assert client.get(org, params={"include_budget_usage": True}).json()["budget_usage"]["amount"] == 35
    assert client.get(current).json()["amount"] is None
    assert client.put(unscoped, json={"budget_amount": 12}).json() == {"budget_mode": "warn", "budget_amount": 12}
    assert client.get(unscoped).json()["budget_amount"] == 12
    assert client.get(current).json()["amount"] == 12
    assert review_db.scalar(text("SELECT COUNT(*) FROM audit_logs WHERE action='budget_updated'")) == 2
    signed_license(tier="pro", features=["user_groups"])
    assert client.get(current).status_code == client.get(unscoped).status_code == 403
    assert client.put(unscoped, json={"budget_amount": None}).status_code == 403
    assert "budget_amount" not in client.get(org).json()
    assert client.get(org, params={"include_budget_usage": True}).status_code == 403
    assert client.put(org, json={"budget_amount": None}).status_code == 403
    assert admit_budget(review_db, user, 1, 1000) == {}


@pytest.mark.parametrize("kind", ["single", "bulk", "batch", "repeat", "preset", "model"])
@both_databases
def test_priced_creation_routes(api, review_db, kind, monkeypatch):
    from core.registry import registry
    from modules.jobs import register_providers
    from modules.jobs.routes import presets
    from modules.models_library.routes import models_crud
    from modules.models_library import services
    from modules.jobs.models import Job, PrintPreset
    from modules.models_library.models import Model
    from modules.printers.models import Printer
    client, actor = api
    actor.update(role="admin", id=3)
    register_providers(registry)
    for module in (presets, models_crud):
        client.app.include_router(module.router, prefix="/api/v1")
    for module in (services, models_crud):
        monkeypatch.setattr(module, "calculate_job_cost", lambda *a, **kw: (6, 8, 25))
    db = review_db
    db.add_all([Model(id=90, name="Bracket", org_id=1), Printer(id=90, name="Printer", org_id=1, is_active=True)])
    db.flush()
    db.add_all([PrintPreset(id=90, name="Bracket", model_id=90),
                Job(id=90, item_name="Original", model_id=90, charged_to_org_id=1, estimated_cost=6, status="cancelled")])
    db.commit()
    job = {"item_name": "Bracket", "model_id": 90}
    endpoint, body, new_rows = {
        "single": ("jobs", job, 1), "bulk": ("jobs/bulk", [job, job], 2),
        "batch": ("jobs/batch", {"item_name": "Bracket", "model_id": 90, "printer_ids": [9, 90]}, 2),
        "repeat": ("jobs/90/repeat", {}, 1), "preset": ("presets/90/schedule", {}, 1),
        "model": ("models/90/schedule", {}, 1),
    }[kind]
    before = db.scalar(text("SELECT COUNT(*) FROM jobs"))
    # Set a limit that would admit the first member of a pair.
    limit = 7 if new_rows == 2 else 5
    set_budget(db, limit)
    def create():
        return client.post("/api/v1/" + endpoint, json=body)
    refusal = create()
    assert refusal.status_code == 429, refusal.text
    message = refusal.json()["detail"]
    assert "this print is about " + str(6 * new_rows) in message
    assert db.scalar(text("SELECT COUNT(*) FROM jobs")) == before
    set_budget(db, limit, "warn")
    allowed = create()
    assert allowed.status_code in (200, 201), allowed.text
    rows = allowed.json() if new_rows == 2 else [allowed.json()]
    assert len(rows) == new_rows and all(row["budget_warning"] == message for row in rows)
    assert budget_state(db, 1)["reserved"] == 6 * new_rows
    set_budget(db, None)
    allowed = create()
    assert allowed.status_code in (200, 201), allowed.text
    rows = allowed.json() if new_rows == 2 else [allowed.json()]
    assert all("budget_warning" not in row for row in rows)


@pytest.mark.parametrize("amount,mode,status", [(6, "block", 200), (5, "warn", 200), (5, "block", 429)])
@both_databases
def test_education_approval_rechecks_existing_reservation(review_db, approve, amount, mode, status):
    db = review_db
    db.execute(text("UPDATE jobs SET estimated_cost=6 WHERE id=13"))
    set_budget(db, amount, mode)
    assert budget_state(db, 1)["reserved"] == 6
    result = approve()
    assert result.status_code == status, result.text
    if status == 429:
        assert result.json()["detail"].startswith("Approving this would go over the ")
        assert db.scalar(text("SELECT status FROM jobs WHERE id=13")) == "submitted"
    else:
        assert ("budget_warning" in result.json()) == (mode == "warn")
    assert budget_state(db, 1)["reserved"] == 6


@both_databases
def test_unpriced_file_and_upload_routes(api, review_db, token_client, tmp_path, monkeypatch):
    from zipfile import ZipFile
    from modules.models_library.routes import print_files
    client, actor = api
    actor.update(role="admin", id=3)
    client.app.include_router(print_files.router, prefix="/api/v1")
    _, issue = token_client
    headers = issue(["admin"])
    monkeypatch.setenv("PRINT_FILE_STORAGE_ROOT", str(tmp_path))
    path = tmp_path / "bracket.3mf"
    with ZipFile(path, "w") as package:
        package.writestr("Metadata/plate_1.gcode", "; budget fixture")
    db = review_db
    db.execute(text("UPDATE jobs SET estimated_cost=10 WHERE id=13"))
    for mode_index, mode in enumerate(("warn", "block")):
        set_budget(db, 1, mode)
        assert admit_budget(db, actor, 1, 0) == {}  # A priced, free print also adds nothing.
        for index, studio in enumerate((False, True)):
            file_id = 300 + mode_index * 2 + index
            db.execute(text("INSERT INTO print_files(id,filename,original_filename,stored_path,org_id) "
                            "VALUES(:id,'bracket.3mf','bracket.3mf',:path,1)"), {"id": file_id, "path": str(path)})
            db.commit()
            if studio:
                async def stored(**kwargs):
                    return {"id": file_id, "model_id": None, "project_name": "Bracket"}
                monkeypatch.setattr(print_files, "upload_3mf", stored)
                response = client.post("/api/v1/prints", headers=headers, data={"target_printer_id": 9},
                                       files={"file": ("bracket.3mf", path.read_bytes())})
            else:
                response = client.post(f"/api/v1/print-files/{file_id}/schedule")
            assert response.status_code in (200, 201), response.text
            assert "budget_warning" not in response.json()
            state = budget_state(db, 1)
            assert state["reserved"] == 10 and state["unpriced_jobs"] == mode_index * 2 + index + 1


@both_databases
def test_education_upload_reserves_from_submission(review_db, tier_license, tmp_path, monkeypatch):
    from io import BytesIO
    from uuid import uuid4
    from modules.organizations.education_submission_service import process_sliced_3mf_submission
    from tests.test_contracts.test_education_review_workflow import _principal
    from tests.test_contracts.test_education_submission_upload import _ample_disk, _sliced_3mf
    tier_license("education", features=["education_workflows"])
    _ample_disk(monkeypatch)
    db = review_db
    db.execute(text("UPDATE jobs SET estimated_cost=8 WHERE id=13"))
    set_budget(db, 5)
    result = process_sliced_3mf_submission(db, source=BytesIO(_sliced_3mf()), original_filename="Part.3mf",
                                         operation_id=str(uuid4()), principal=_principal(1), cost_center_id=7,
                                         storage_root=tmp_path / "uploads")
    assert result["status"] == "submitted"
    state = budget_state(db, 1)
    assert state["reserved"] == 8 and state["unpriced_jobs"] == 1


@both_databases
def test_unpriced_replenishment_while_over_budget(review_db, tier_license, monkeypatch):
    from modules.orders import replenishment_queue as queue
    from modules.jobs.models import Job
    db = review_db
    tier_license("enterprise")
    recipe = "a" * 32
    db.execute(text("INSERT INTO products(id,name,org_id) VALUES(90,'Bracket',1)"))
    db.execute(text("UPDATE jobs SET estimated_cost=10 WHERE id=13"))
    db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,'{}')"), {"key": queue.assortment.key(1)})
    monkeypatch.setattr(queue.replenishment, "full_view", lambda *a: True)
    monkeypatch.setattr(queue.replenishment, "stock", lambda *a: {"error": None, "revision": None})
    row = {"product_id": 90, "status": "ready", "plates_needed": 2, "on_hand": {"quantity": 0, "read_at": None},
           "recipe": {"id": recipe, "pieces_per_plate": 1, "hours_per_plate": 1}}
    monkeypatch.setattr(queue.replenishment, "build", lambda *a, **kw: ([row], None))
    monkeypatch.setattr(queue.evidence, "load_recipe", lambda *a: {"name": "Bracket", "payload": {
        "model_id": None, "print_file_id": None, "payload_sha256": None, "plate_index": None}})
    monkeypatch.setattr(queue, "plate_source", lambda *a: ({"id": 9}, None))
    for index, mode in enumerate(("warn", "block")):
        set_budget(db, 1, mode)
        request = queue.QueueRequest(items=[queue.QueueItem(product_id=90, recipe_id=recipe, plates=2)])
        result = queue.queue(db, {"id": 3, "role": "admin", "group_id": 1}, request)
        ids = result["queued"][0]["job_ids"]
        assert len(ids) == 2 and all(db.get(Job, jid).estimated_cost is None for jid in ids)
        assert budget_state(db, 1)["unpriced_jobs"] == (index + 1) * 2


@both_databases
def test_slicer_forwards_budget_decision(receiver, review_db, tier_license, monkeypatch):
    from modules.models_library.routes import models_crud
    tier_license("enterprise")
    key = mint(receiver, arrival="queue")
    monkeypatch.setattr(models_crud, "calculate_job_cost", lambda *a, **kw: (6, 8, 25))
    set_budget(review_db, 5, "warn")
    response = upload(receiver, key)
    assert response.status_code == 201, response.text
    warning = response.json()["budget_warning"]
    assert warning.startswith("This would go over the ")
    set_budget(review_db, 5, "block")
    response = upload(receiver, key, filename="second.gcode", payload=b"G28\nG1 X10\n")
    assert response.status_code == 429 and "This would go over the " in response.text
    assert budget_state(review_db, 1)["reserved"] == 6


@pytest.mark.parametrize("route,old,new", [("resubmit", "rejected", "submitted"), ("reset", "cancelled", "pending")])
@both_databases
def test_reopen_uses_original_month_and_counts_job_once(api, review_db, route, old, new):
    client, user = api
    user.update(role="admin", id=3, group_id=None)
    db = review_db
    db.execute(text("INSERT INTO jobs(id,item_name,status,submitted_by,charged_to_org_id,estimated_cost,created_at) "
                    "VALUES(801,'Old print',:old,3,1,6,'2020-03-12'),"
                    "(802,'Replacement','pending',3,1,4,'2020-03-13')"), {"old": old})
    path = f"/api/v1/jobs/801/{route}"
    set_budget(db, 9)
    refusal = client.post(path)
    assert refusal.status_code == 429, refusal.text
    standard = "This would go over the March budget (5.00 left, this print is about 6.00)."
    assert refusal.json()["detail"] == ("Approving this would go over the March budget." if route == "resubmit" else standard)
    assert db.scalar(text("SELECT status FROM jobs WHERE id=801")) == old
    set_budget(db, 9, "warn")
    allowed = client.post(path)
    assert allowed.status_code == 200 and allowed.json()["budget_warning"] == standard
    assert db.scalar(text("SELECT status FROM jobs WHERE id=801")) == new
    db.execute(text("UPDATE jobs SET status=:old WHERE id=801"), {"old": old})
    set_budget(db, 10)
    exact = client.post(path)
    assert exact.status_code == 200 and "budget_warning" not in exact.json()


@both_databases
def test_due_held_bulk_uses_final_total(api, review_db, monkeypatch):
    from modules.models_library import services
    from modules.models_library.models import Model
    client, user = api
    user.update(role="admin", id=3)
    db = review_db
    db.add(Model(id=90, name="Bulk", org_id=1))
    monkeypatch.setattr(services, "calculate_job_cost",
                        lambda db, *, model_id, planned_start: (6 if planned_start else 3, 8, 25))
    held = {"item_name": "Held", "model_id": 90, "hold_start_until_due": True,
            "due_date": (datetime.now(timezone.utc) + timedelta(days=4)).isoformat()}
    body = [held, {"item_name": "Ordinary", "model_id": 90}]
    set_budget(db, 8)
    def rows():
        return [db.scalar(text(f"SELECT COUNT(*) FROM {table}"))
                for table in ("jobs", "cost_identities", "audit_logs", "quota_usage")]
    before = rows()
    blocked = client.post("/api/v1/jobs/bulk", json=body)
    assert blocked.status_code == 429, blocked.text
    assert rows() == before
    message = blocked.json()["detail"]
    assert "8.00 left, this print is about 9.00" in message
    set_budget(db, 8, "warn")
    created = client.post("/api/v1/jobs/bulk", json=body)
    assert created.status_code == 201, created.text
    assert [row["estimated_cost"] for row in created.json()] == [6, 3]
    assert all(row["budget_warning"] == message for row in created.json())
    assert budget_state(db, 1)["reserved"] == 9


@pytest.mark.parametrize("staged_booking", [False, True])
@both_databases
def test_dry_run_budget(api, review_db, monkeypatch, staged_booking):
    from modules.models_library import services
    from modules.models_library.models import Model
    client, user = api
    user.update(role="admin", id=3)
    db = review_db
    db.add(Model(id=90, name="Preview", org_id=1))
    from modules.jobs.routes import jobs_crud
    stage = jobs_crud._stage_prospective_queue_job
    scheduled = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1)
    def stage_with_booking(db, job, actor):
        stage(db, job, actor)
        job.scheduled_start = scheduled
    if staged_booking:
        monkeypatch.setattr(jobs_crud, "_stage_prospective_queue_job", stage_with_booking)
    # A staged booking takes precedence over the requested due hold.
    def priced(db, *, model_id, planned_start):
        final_start = planned_start == scheduled if staged_booking else planned_start is not None
        return (6 if final_start else 3, 8, 25)
    monkeypatch.setattr(services, "calculate_job_cost", priced)
    payload = {"item_name": "Preview", "model_id": 90, "hold_start_until_due": True,
               "due_date": (datetime.now(timezone.utc) + timedelta(days=4)).isoformat()}
    set_budget(db, 5)
    before = db.scalar(text("SELECT COUNT(*) FROM jobs"))
    blocked = client.post("/api/v1/jobs", json=payload, headers={"X-Dry-Run": "true"})
    real = client.post("/api/v1/jobs", json=payload)
    assert blocked.status_code == real.status_code == 429
    assert blocked.json()["detail"] == real.json()["detail"]
    set_budget(db, 5, "warn")
    preview = client.post("/api/v1/jobs", json=payload, headers={"X-Dry-Run": "true"})
    assert preview.json()["dry_run"] and preview.json()["budget_warning"] == real.json()["detail"]
    assert preview.json()["would_execute"]["estimated_cost"] == 6
    assert db.scalar(text("SELECT COUNT(*) FROM jobs")) == before
    set_budget(db, 6)
    actual = client.post("/api/v1/jobs", json=payload)
    assert actual.status_code == 201, actual.text
    assert actual.json()["estimated_cost"] == 6 and "budget_warning" not in actual.json()
    assert budget_state(db, 1)["reserved"] == 6


@both_databases
def test_ordinary_group_sees_unscoped_read_only_budget(api, review_db, monkeypatch):
    from modules.models_library import services
    from modules.models_library.models import Model
    client, user = api
    user.update(role="admin", id=3)
    review_db.execute(text("UPDATE groups SET is_org=FALSE WHERE id=1"))
    review_db.add(Model(id=90, name="Group print", org_id=1))
    review_db.execute(text("INSERT INTO jobs(item_name,status,estimated_cost,charged_to_org_id) "
                           "VALUES('Other org','pending',42,2)"))
    monkeypatch.setattr(services, "calculate_job_cost", lambda *a, **kw: (10, 12, 25))
    set_budget(review_db, 17, org=None)
    response = client.get("/api/v1/budgets/current").json()
    assert response["amount"] == 17 and response["can_edit"] is False
    payload = {"item_name": "Group print", "model_id": 90}
    job = client.post("/api/v1/jobs", json=payload)
    assert job.status_code == 201, job.text
    assert review_db.scalar(text("SELECT charged_to_org_id FROM jobs WHERE id=:id"), {"id": job.json()["id"]}) == 1
    state = client.get("/api/v1/budgets/current").json()
    assert (state["reserved"], state["remaining"]) == (10, 7)
    refused = client.post("/api/v1/jobs", json=payload)
    assert refused.status_code == 429 and "7.00 left" in refused.json()["detail"]


@both_databases
def test_status_classification_includes_legacy_values(review_db):
    from core.base import JobStatus
    expected_reserved = {"submitted", "pending", "scheduled", "printing", "paused"}
    assert {s.value for s in JobStatus} == expected_reserved | {"completed", "failed", "cancelled", "rejected"}
    db = review_db
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("ALTER TYPE jobstatus ADD VALUE IF NOT EXISTS 'waiting_plate_clear'"))
        db.commit()
    before = budget_state(db, 1)["unpriced_jobs"]
    db.execute(text("INSERT INTO jobs(item_name,status,estimated_cost,charged_to_org_id) "
                    "VALUES('Legacy','waiting_plate_clear',3,1),('Legacy','waiting_plate_clear',NULL,1)"))
    state = budget_state(db, 1)
    assert state["reserved"] == 3 and state["unpriced_jobs"] == before + 1


@pytest.mark.parametrize("org", [1, None])
@both_databases
def test_absent_budget_adds_no_new_lock(api, review_db, org, monkeypatch):
    from core.quota import charge_job_quota
    from modules.models_library import services
    from modules.models_library.models import Model
    client, actor = api
    actor.update(id=3, group_id=org, role="admin", quota_jobs=1)
    review_db.add(Model(id=90, name="Quota refusal", org_id=org))
    charge_job_quota(review_db, actor)
    review_db.commit()
    monkeypatch.setattr(services, "calculate_job_cost", lambda *a, **kw: (6, 8, 25))
    statements = []
    def record(conn, cursor, sql, params, context, many):
        statements.append(" ".join(sql.lower().split()))
    connection = review_db.connection()
    event.listen(connection, "before_cursor_execute", record)
    try:
        assert admit_budget(review_db, {"id": 3}, org, 6) == {}
    finally:
        event.remove(connection, "before_cursor_execute", record)
    assert len(statements) == 1 and statements[0].startswith("select")
    # An already-exhausted user never reaches a jobs INSERT.
    engine = review_db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        refused = client.post("/api/v1/jobs", json={"item_name": "Quota refusal", "model_id": 90})
        assert refused.status_code == 429 and "Print quota exceeded" in refused.json()["detail"]
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert not any(sql.startswith("insert into jobs") for sql in statements)
    assert not any("lock " in sql or "for update" in sql or "for no key update" in sql
                   or "advisory" in sql or sql.startswith("update ") for sql in statements)


@both_databases
def test_creation_racing_first_unscoped_save_is_counted(review_db, tier_license):
    from modules.organizations.routes_sessions import set_unscoped_budget
    tier_license("enterprise")
    engine = review_db.get_bind()
    with Session(engine) as creator, Session(engine) as admin:
        assert admit_budget(creator, {}, None, 6) == {}
        # The first save completes while the admitted creator's transaction is open.
        statements = []
        event.listen(admin.connection(), "before_cursor_execute",
                     lambda conn, cursor, sql, *args: statements.append(sql.strip().lower()))
        if engine.dialect.name == "postgresql":
            admin.execute(text("SET LOCAL lock_timeout = '2s'"))
        set_unscoped_budget({"budget_amount": 1, "budget_mode": "block"},
                            {"role": "admin", "id": 3, "group_id": None}, admin)
        assert not any(sql.startswith("lock table") for sql in statements)
        creator.execute(text("INSERT INTO jobs(item_name,status,estimated_cost) VALUES('Part','pending',6)"))
        creator.commit()
    state = budget_state(review_db, None)
    assert (state["amount"], state["reserved"], state["remaining"]) == (1, 6, -5)


@both_databases
def test_slicer_and_web_create_in_same_user_lock_order(receiver, api, review_db, monkeypatch):
    from core import budgets
    from modules.models_library import services
    from modules.models_library.routes import models_crud, print_files, slicer
    from modules.models_library.models import Model
    web, actor = api
    actor.update(id=3, role="admin", quota_jobs=100)
    review_db.execute(text("UPDATE users SET quota_jobs=100 WHERE id=3"))
    review_db.add(Model(id=90, name="Web print", org_id=1))
    review_db.flush()
    if review_db.get_bind().dialect.name == "postgresql":
        # review_session inserts explicit IDs, which do not advance PostgreSQL sequences.
        for table in ("jobs", "models", "print_files"):
            review_db.execute(text(f"SELECT setval(pg_get_serial_sequence(:table,'id'), MAX(id)) FROM {table}"),
                              {"table": table})
    review_db.commit()
    for module in (services, models_crud):
        monkeypatch.setattr(module, "calculate_job_cost", lambda *args, **kwargs: (6, 8, 25))
    key = mint(receiver, arrival="queue")
    engine = review_db.get_bind()
    # Both requests reach admission before either can finish. Starting HTTP calls
    # together alone would let the web request finish during slicer authentication.
    meet = Barrier(2, timeout=10)
    prepare = budgets.admission_settings
    def overlap(*args, **kwargs):
        meet.wait()
        return prepare(*args, **kwargs)
    for module in (budgets, print_files):
        monkeypatch.setattr(module, "admission_settings", overlap)

    # Surface the underlying error kind without exposing a token or SQL parameters.
    failures = []
    refusal = slicer.refusal
    def capture_refusal(exc, *args, **kwargs):
        failures.append((type(exc).__name__, getattr(getattr(exc, "orig", None), "sqlstate", None)))
        return refusal(exc, *args, **kwargs)
    monkeypatch.setattr(slicer, "refusal", capture_refusal)

    def check_order(conn, cursor, statement, params, context, many):
        sql = " ".join(statement.lower().split())
        if "insert into quota_usage" in sql:
            assert not conn.info.get("already_audited"), "Quota charge after audit append"
            assert not conn.info.get("locked_user"), "Quota charge after slicer user lock"
        if sql.startswith("insert into audit_logs"):
            conn.info["already_audited"] = True
        if ("from users" in sql and "for update" in sql) or sql.startswith("update users set id=id"):
            conn.info["locked_user"] = True
        if ("from groups" in sql and "for no key update" in sql) or sql.startswith("update groups set settings_json=settings_json"):
            assert amount is not None, "Scoped creation locked a disabled budget"
            conn.info["budget_first"] = True
        if amount and (("from users" in sql and "for update" in sql) or sql.startswith("update users set id=id")
                       or "insert into quota_usage" in sql):
            assert conn.info.get("budget_first"), sql
    def clear(conn):
        for key in ("budget_first", "already_audited", "locked_user"):
            conn.info.pop(key, None)
    event.listen(engine, "before_cursor_execute", check_order)
    event.listen(engine, "begin", clear)
    try:
        for amount in (None, 1000):
            set_budget(review_db, amount)
            with ThreadPoolExecutor(max_workers=2) as pool:
                for index in range(8):
                    def slicer_request():
                        return upload(receiver, key, f"part-{amount}-{index}.gcode",
                                      f"G28\n; {amount}-{index}\n".encode())
                    other = pool.submit(slicer_request)
                    created = web.post("/api/v1/jobs", json={"item_name": "Web print", "model_id": 90})
                    assert created.status_code == 201, created.text
                    queued = other.result(timeout=15)
                    assert queued.status_code == 201, (queued.text, failures)
    finally:
        event.remove(engine, "before_cursor_execute", check_order)
        event.remove(engine, "begin", clear)
    assert budget_state(review_db, 1)["reserved"] == 32 * 6


@both_databases
def test_slicer_duplicate_keeps_priority_over_exhausted_quota(receiver, review_db):
    key = mint(receiver, arrival="queue")
    review_db.execute(text("UPDATE users SET quota_jobs=1 WHERE id=3"))
    review_db.commit()
    assert upload(receiver, key).status_code == 201
    duplicate = upload(receiver, key)
    assert duplicate.status_code == 409 and "existing job" in duplicate.text
    assert review_db.scalar(text("SELECT jobs_used FROM quota_usage WHERE user_id=3")) == 1


def test_unpriced_budget_wording_in_documentation():
    root = Path(__file__).resolve().parents[2]
    quotas = (root / "FEATURES.md").read_text().split("### 11.8 Print Quotas", 1)[1].split("---", 1)[0]
    assert "Prints with no estimated cost (for example from an uploaded file) are not counted and are never blocked." in quotas
    entry = next(line for line in (root / "CHANGELOG.md").read_text().splitlines() if line.startswith("- Budgets:"))
    assert entry.endswith("Prints with no estimated cost are not counted.")


@pytest.mark.parametrize("executor_kind", ["session", "connection", "cursor"])
@both_databases
def test_reopen_preserves_executor_transaction(review_db, tier_license, monkeypatch, executor_kind):
    from core import db_utils
    from modules.jobs.state_machine import transition_job
    tier_license("enterprise")
    engine = review_db.get_bind()
    monkeypatch.setattr(db_utils, "engine", engine)
    review_db.execute(text("INSERT INTO jobs(id,item_name,status,estimated_cost,charged_to_org_id) "
                           "VALUES(807,'Old print','cancelled',6,1)"))
    set_budget(review_db, 5)
    from contextlib import closing
    if executor_kind == "cursor":
        with db_utils.get_db() as conn, closing(conn.cursor()) as cursor:
            with pytest.raises(TypeError, match="Session or Connection"):
                transition_job(cursor, 807, "pending", "operator")
            conn.commit()
    else:
        with (Session(engine) if executor_kind == "session" else engine.connect()) as executor:
            with pytest.raises(OdinError) as refused:
                transition_job(executor, 807, "pending", "operator")
            assert refused.value.status == 429
            executor.commit()  # Even a caller that commits the refusal keeps the old status.
            assert executor.scalar(text("SELECT status FROM jobs WHERE id=807")) == "cancelled"
            set_budget(review_db, 6)
            connection = executor.connection() if executor_kind == "session" else executor
            order = []
            def record_order(conn, cursor, sql, params, context, many):
                sql = " ".join(sql.lower().split())
                if sql.startswith("update groups") or "for no key update" in sql:
                    order.append("budget")
                elif sql.startswith("update jobs set status="):
                    order.append("status")
            event.listen(connection, "before_cursor_execute", record_order)
            try:
                assert transition_job(executor, 807, "pending", "operator")
            finally:
                event.remove(connection, "before_cursor_execute", record_order)
            assert order == ["budget", "status"]
            assert executor.scalar(text("SELECT status FROM jobs WHERE id=807")) == "pending"
            executor.rollback()
    assert review_db.scalar(text("SELECT status FROM jobs WHERE id=807")) == "cancelled"
