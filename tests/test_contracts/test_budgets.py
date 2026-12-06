"""Monthly budget contracts across the creation routes and both supported databases."""
import ast
import json
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import date
from pathlib import Path
from threading import Event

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
    root = Path(__file__).resolve().parents[2] / "backend/modules"
    sites = []
    class Census(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            previous = self.site
            self.site = node.name
            self.generic_visit(node)
            self.site = previous

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            if isinstance(node.func, ast.Name) and node.func.id in ("charge_job_quota", "admit_budget"):
                calls.setdefault(self.site, []).append(node.func.id)
            self.generic_visit(node)

    for path in root.rglob("*.py"):
        source = path.read_text()
        if "charge_job_quota" not in source:
            continue
        calls = {}
        visitor = Census()
        visitor.site = None
        visitor.visit(ast.parse(source))
        for name, found in calls.items():
            if "charge_job_quota" in found:
                assert sorted(found) == ["admit_budget", "charge_job_quota"], (path, name)
                sites.append(name)
    assert sorted(sites) == sorted(["create_job", "create_jobs_bulk", "create_jobs_batch", "repeat_job",
                                    "schedule_from_preset", "stage_model_schedule", "schedule_generic_file",
                                    "_queue_uploaded", "queue", "_charge_student_quota"])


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
