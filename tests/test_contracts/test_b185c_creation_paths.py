"""B185 part 3: all other job creation paths share the move/create printer rule."""
import hashlib
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.test_contracts.test_economic_creator_wiring import creators  # noqa: F401
from tests.test_contracts.test_education_review_workflow import review_db  # noqa: F401
from tests.test_contracts.test_replenishment_list import (  # noqa: F401
    batch, floor, numbers, plate, queue as queue_replenishment, shop,
)


@pytest.fixture
def reprint_client(review_db, tmp_path, monkeypatch):
    from core.db import get_db
    from core.dependencies import get_current_user
    from core.registry import registry
    from modules.archives.routes import archives_crud
    from modules.jobs.routes import jobs_crud
    from modules.organizations.services import EducationPolicyService

    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    source = tmp_path / "synthetic.gcode.3mf"
    with zipfile.ZipFile(source, "w") as package:
        package.writestr("Metadata/plate_1.gcode", "; Synthetic fixture, never send to hardware")
    review_db.execute(text("INSERT INTO models(id,name,org_id) VALUES(101,'Original model',1)"))
    review_db.execute(
        text(
            "INSERT INTO jobs(id,item_name,model_id,printer_id,status,charged_to_org_id,quantity,hold) "
            "VALUES(101,'Original print',101,9,'completed',1,1,0)"
        )
    )
    review_db.execute(
        text(
            "INSERT INTO print_files(id,model_id,job_id,stored_path,original_filename,plate_count) "
            "VALUES(101,101,101,:path,'synthetic.gcode.3mf',1)"
        ),
        {"path": str(source)},
    )
    review_db.execute(
        text(
            "INSERT INTO print_archives(id,job_id,printer_id,print_file_id,print_name,status,file_path,plate_count) "
            "VALUES(101,101,9,101,'Original print','completed',:path,1)"
        ),
        {"path": str(source)},
    )
    review_db.execute(
        text(
            "UPDATE print_archives SET org_id=1,ownership_state='known',"
            "ownership_source='synthetic_job_file' WHERE id=101"
        )
    )
    review_db.execute(text("INSERT INTO printers(id,name,api_type,org_id,is_active) VALUES(11,'Foreign private','bambu',2,1)"))
    review_db.commit()

    app = FastAPI()
    app.include_router(archives_crud.router)
    app.include_router(jobs_crud.router)

    def request_db():
        with Session(review_db.get_bind()) as session:
            yield session

    identity = {"id": 3, "role": "operator", "group_id": 1, "is_active": True}
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: identity
    return TestClient(app, raise_server_exceptions=False), identity, source


def _job_and_quota_counts(db, user_id=3):
    db.expire_all()
    return (
        db.execute(text("SELECT COUNT(*) FROM jobs")).scalar_one(),
        db.execute(
            text("SELECT COALESCE(SUM(jobs_used), 0) FROM quota_usage WHERE user_id=:u"),
            {"u": user_id},
        ).scalar_one(),
    )


# ---------------------------------------------------------------------------
# 1. Archive reprint (POST /archives/{archive_id}/reprint)
# ---------------------------------------------------------------------------

def test_reprint_refuses_inactive_printer_before_job_creation(reprint_client, review_db):
    client, actor, _ = reprint_client
    actor["quota_jobs"] = 5
    review_db.execute(text("UPDATE printers SET is_active=0 WHERE id=10"))
    review_db.commit()
    before = _job_and_quota_counts(review_db)

    response = client.post("/archives/101/reprint", json={"printer_id": 10})
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "Printer P1S-10 is inactive; choose an active printer"
    assert _job_and_quota_counts(review_db) == before


def test_reprint_returns_404_for_inactive_inaccessible_printer(reprint_client, review_db):
    client, _, _ = reprint_client
    review_db.execute(text("UPDATE printers SET is_active=0 WHERE id=11"))
    review_db.commit()
    before = _job_and_quota_counts(review_db)

    response = client.post("/archives/101/reprint", json={"printer_id": 11})
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "Printer not found"
    assert _job_and_quota_counts(review_db) == before


def test_reprint_to_active_printer_unchanged(reprint_client, review_db):
    client, _, _ = reprint_client
    response = client.post("/archives/101/reprint", json={"printer_id": 9})
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    review_db.expire_all()
    assert review_db.execute(
        text("SELECT printer_id, target_type, target_filter FROM jobs WHERE id=:id"),
        {"id": job_id},
    ).one() == (9, "specific", "9")


# ---------------------------------------------------------------------------
# 2. Queue staging paths via models_library (model schedule, file schedule, Studio)
# ---------------------------------------------------------------------------

@pytest.fixture
def library_creators(creators, review_db, tmp_path, monkeypatch):
    from core.registry import registry
    from modules.models_library.routes import models_crud, print_files
    from modules.organizations.services import EducationPolicyService

    client, auth, _, _ = creators
    client.app.include_router(models_crud.router, prefix="/api")
    client.app.include_router(print_files.router, prefix="/api")
    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    storage = tmp_path / "studio-b185c"
    storage.mkdir()
    monkeypatch.setenv("PRINT_FILE_STORAGE_ROOT", str(storage))
    print_files.limiter._storage.reset()

    source = tmp_path / "b185c.gcode.3mf"
    with zipfile.ZipFile(source, "w") as package:
        package.writestr("Metadata/plate_1.gcode", "; synthetic b185c plate\nG28\n")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()

    review_db.execute(text("INSERT INTO models(id,name,org_id,build_time_hours) VALUES(501,'Model Without File',1,1.0)"))
    review_db.execute(text("INSERT INTO models(id,name,org_id,build_time_hours) VALUES(502,'Model With File',1,1.0)"))
    review_db.execute(
        text(
            "INSERT INTO print_files(id,model_id,filename,original_filename,stored_path,org_id,filaments_json,file_hash,print_time_seconds) "
            "VALUES(502,502,'b185c.gcode.3mf','b185c.gcode.3mf',:path,1,'[]',:sha,3600)"
        ),
        {"path": str(source), "sha": digest},
    )
    review_db.execute(text("UPDATE models SET print_file_id=502 WHERE id=502"))
    review_db.execute(text("INSERT INTO printers(id,name,api_type,org_id,is_active,shared) VALUES(11,'Foreign-11','bambu',2,0,0)"))
    review_db.execute(text("UPDATE users SET quota_jobs=5 WHERE id=3"))
    review_db.commit()
    return client, auth, review_db, source


@pytest.mark.parametrize("model_id", [501, 502], ids=["no-file", "with-file"])
def test_model_schedule_refuses_inactive_chosen_printer_before_quota(library_creators, model_id):
    client, auth, db, _ = library_creators
    db.execute(text("UPDATE printers SET is_active=0 WHERE id=10"))
    db.commit()
    before = _job_and_quota_counts(db)

    response = client.post(f"/api/models/{model_id}/schedule?printer_id=10", headers=auth())
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "Printer P1S-10 is inactive; choose an active printer"
    assert _job_and_quota_counts(db) == before


def test_model_schedule_404_for_inactive_foreign_and_unchanged_without_printer(library_creators):
    client, auth, db, _ = library_creators
    before = _job_and_quota_counts(db)
    denied = client.post("/api/models/501/schedule?printer_id=11", headers=auth())
    assert denied.status_code == 404, denied.text
    assert denied.json()["detail"] == "Printer not found"
    assert _job_and_quota_counts(db) == before

    unpinned = client.post("/api/models/501/schedule", headers=auth())
    assert unpinned.status_code == 200, unpinned.text
    job_id = unpinned.json()["job_id"]
    db.expire_all()
    printer_id, target_type, target_filter = db.execute(
        text("SELECT printer_id, target_type, target_filter FROM jobs WHERE id=:id"),
        {"id": job_id},
    ).one()
    assert printer_id is None and target_type in (None, "specific") and target_filter is None


def test_file_schedule_refuses_inactive_printer_with_409_and_allows_no_printer(library_creators):
    client, auth, db, _ = library_creators
    db.execute(text("UPDATE printers SET is_active=0 WHERE id=10"))
    db.commit()
    before = _job_and_quota_counts(db)

    refused = client.post("/api/print-files/502/schedule?printer_id=10", headers=auth())
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == "Printer P1S-10 is inactive; choose an active printer"
    assert _job_and_quota_counts(db) == before

    denied = client.post("/api/print-files/502/schedule?printer_id=11", headers=auth())
    assert denied.status_code == 404, denied.text
    assert _job_and_quota_counts(db) == before

    unpinned = client.post("/api/print-files/502/schedule", headers=auth())
    assert unpinned.status_code == 200, unpinned.text
    db.expire_all()
    printer_id, target_type, target_filter = db.execute(
        text("SELECT printer_id, target_type, target_filter FROM jobs WHERE id=:id"),
        {"id": unpinned.json()["job_id"]},
    ).one()
    assert printer_id is None and target_type in (None, "specific") and target_filter is None


def test_studio_print_refuses_inactive_printer_with_409_and_404_for_foreign(library_creators):
    client, auth, db, _ = library_creators
    db.execute(text("UPDATE printers SET api_type='moonraker', is_active=0 WHERE id=10"))
    db.execute(text("UPDATE printers SET api_type='moonraker', is_active=0 WHERE id=11"))
    db.commit()
    before = _job_and_quota_counts(db)

    refused = client.post(
        "/api/prints",
        headers=auth(),
        data={"target_printer_id": "10"},
        files={"file": ("part.gcode", b"; synthetic\nG28\n", "application/octet-stream")},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == "Printer P1S-10 is inactive; choose an active printer"
    assert _job_and_quota_counts(db) == before

    denied = client.post(
        "/api/prints",
        headers=auth(),
        data={"target_printer_id": "11"},
        files={"file": ("part.gcode", b"; synthetic\nG28\n", "application/octet-stream")},
    )
    assert denied.status_code == 404, denied.text
    assert _job_and_quota_counts(db) == before


# ---------------------------------------------------------------------------
# 3. Replenishment queue (modules/orders/replenishment_queue.py)
# ---------------------------------------------------------------------------

def test_replenishment_queue_skips_inactive_recipe_printer_without_job_or_quota(floor):
    recipe = plate(floor)
    numbers(floor)
    db = floor["db"]
    db.execute(text("UPDATE users SET quota_jobs=5 WHERE id=3"))
    db.execute(text("UPDATE printers SET is_active=0 WHERE id=301"))
    db.commit()
    before = _job_and_quota_counts(db)

    answer = queue_replenishment(floor, [{"product_id": 101, "recipe_id": recipe["id"], "plates": 1}])
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["queued"] == []
    assert len(body["skipped"]) == 1
    assert body["skipped"][0]["product_id"] == 101
    assert body["skipped"][0]["reason"] == (
        "The recipe's printer Test X1 is inactive. Turn it back on or qualify a new recipe on another printer."
    )
    assert _job_and_quota_counts(db) == before


# ---------------------------------------------------------------------------
# 4. Repeat job (POST /jobs/{job_id}/repeat, modules/jobs/repeat.py)
# ---------------------------------------------------------------------------

def test_repeat_of_job_pinned_to_inactive_printer_creates_unpinned_copy_and_reports(reprint_client, review_db):
    client, _, _ = reprint_client
    created = client.post("/jobs", json={"item_name": "Pinned part", "printer_id": 10, "duration_hours": 1.0})
    assert created.status_code == 201, created.text
    original_id = created.json()["id"]

    review_db.execute(text("UPDATE printers SET is_active=0 WHERE id=10"))
    review_db.commit()

    repeated = client.post(f"/jobs/{original_id}/repeat")
    assert repeated.status_code == 200, repeated.text
    body = repeated.json()
    assert body["unpinned"] is True
    assert body["unpinned_reason"] == "Printer P1S-10 is inactive; choose an active printer"

    new_id = body["new_job_id"]
    review_db.expire_all()
    from modules.jobs.models import Job
    copied = review_db.get(Job, new_id)
    assert (copied.printer_id, copied.target_type, copied.target_filter, copied.ams_mapping) == (
        None, "specific", None, None,
    )
    audit = review_db.execute(
        text("SELECT action, details FROM audit_logs WHERE entity_type='job' AND entity_id=:id AND action='job.repeat_unpinned'"),
        {"id": new_id},
    ).first()
    assert audit is not None


def test_repeat_drops_inactive_printer_preference_without_reporting_an_unpin(reprint_client, review_db):
    client, _, _ = reprint_client
    review_db.execute(text("UPDATE jobs SET target_type='specific', target_filter=NULL, ams_mapping='[0]' WHERE id=101"))
    review_db.execute(text("UPDATE printers SET is_active=0 WHERE id=9"))
    review_db.commit()

    repeated = client.post("/jobs/101/repeat")
    assert repeated.status_code == 200, repeated.text
    body = repeated.json()
    assert body["message"] == "Job cloned successfully"
    assert "unpinned" not in body and "unpinned_reason" not in body

    from modules.jobs.models import Job
    copied = review_db.get(Job, body["new_job_id"])
    assert (copied.printer_id, copied.target_type, copied.target_filter, copied.ams_mapping) == (
        None, "specific", None, None,
    )
    assert review_db.execute(
        text("SELECT COUNT(*) FROM audit_logs WHERE entity_type='job' AND entity_id=:id AND action='job.repeat_unpinned'"),
        {"id": copied.id},
    ).scalar_one() == 0


@pytest.mark.parametrize("target_type,target_filter", [
    ("model", "X1C"),
    ("protocol", "moonraker"),
], ids=["model-limit", "protocol-limit"])
def test_repeat_of_job_with_printer_outside_model_or_protocol_limit_clears_printer_and_keeps_limit(
    reprint_client, review_db, target_type, target_filter,
):
    client, _, _ = reprint_client
    # Printer 9 is a Bambu A1/X1C-not-matching target: set explicit machine_type & api_type.
    review_db.execute(text("UPDATE printers SET model='A1', machine_type='A1', api_type='bambu', is_active=1 WHERE id=9"))
    review_db.execute(
        text(
            "INSERT INTO jobs(id,item_name,status,charged_to_org_id,charged_to_user_id,quantity,hold,priority,printer_id,target_type,target_filter) "
            "VALUES(850,'Limited part','completed',1,3,1,0,3,9,:tt,:tf)"
        ),
        {"tt": target_type, "tf": target_filter},
    )
    review_db.commit()

    repeated = client.post("/jobs/850/repeat")
    assert repeated.status_code == 200, repeated.text
    body = repeated.json()
    assert body["unpinned"] is True
    assert body["unpinned_reason"] == f"This job is limited to {target_filter}; change the job's printer target first"

    review_db.expire_all()
    assert review_db.execute(
        text("SELECT printer_id, target_type, target_filter FROM jobs WHERE id=:id"),
        {"id": body["new_job_id"]},
    ).one() == (None, target_type, target_filter)


@pytest.mark.parametrize("case,expected_detail", [
    ("inactive", "Printer X1C-9 is inactive; choose an active printer"),
    ("model", "This job is limited to P1S; change the job's printer target first"),
    ("protocol", "This job is limited to moonraker; change the job's printer target first"),
])
def test_repeat_of_bound_file_refuses_inactive_or_out_of_limit_printer_with_409(
    reprint_client, review_db, case, expected_detail,
):
    from core.print_file_binding import bind_file

    client, actor, _ = reprint_client
    actor["quota_jobs"] = 5
    review_db.execute(text("UPDATE printers SET name='X1C-9', model='X1C', machine_type='X1C', api_type='bambu', is_active=1 WHERE id=9"))
    review_db.commit()

    original_id = client.post("/archives/101/reprint", json={"printer_id": 9}).json()["job_id"]
    bind_file(review_db, 101, 9)
    if case == "inactive":
        review_db.execute(text("UPDATE printers SET is_active=0 WHERE id=9"))
    elif case == "model":
        review_db.execute(text("UPDATE jobs SET target_type='model', target_filter='P1S' WHERE id=:id"), {"id": original_id})
    else:
        review_db.execute(text("UPDATE jobs SET target_type='protocol', target_filter='moonraker' WHERE id=:id"), {"id": original_id})
    review_db.commit()

    before = _job_and_quota_counts(review_db)
    response = client.post(f"/jobs/{original_id}/repeat")
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == expected_detail
    assert _job_and_quota_counts(review_db) == before


def test_repeat_of_active_pinned_and_unpinned_jobs_unchanged(reprint_client, review_db):
    client, _, _ = reprint_client
    pinned_id = client.post("/jobs", json={"item_name": "Active pinned", "printer_id": 9}).json()["id"]
    unpinned_id = client.post("/jobs", json={"item_name": "Unpinned"}).json()["id"]

    r_pin = client.post(f"/jobs/{pinned_id}/repeat")
    assert r_pin.status_code == 200, r_pin.text
    assert "unpinned" not in r_pin.json()
    review_db.expire_all()
    assert review_db.execute(
        text("SELECT target_type, target_filter FROM jobs WHERE id=:id"),
        {"id": r_pin.json()["new_job_id"]},
    ).one() == ("specific", "9")

    r_free = client.post(f"/jobs/{unpinned_id}/repeat")
    assert r_free.status_code == 200, r_free.text
    assert "unpinned" not in r_free.json()
    review_db.expire_all()
    assert review_db.execute(
        text("SELECT printer_id, target_type, target_filter FROM jobs WHERE id=:id"),
        {"id": r_free.json()["new_job_id"]},
    ).one() == (None, "specific", None)


# ---------------------------------------------------------------------------
# 5. Non-pinning paths unchanged: presets and order scheduling
# ---------------------------------------------------------------------------

def test_preset_and_order_scheduling_never_pin_and_remain_unchanged(review_db, monkeypatch):
    from core.db import get_db
    from core.dependencies import get_current_user
    from core.registry import registry
    from modules.jobs.routes import presets
    from modules.orders.production import OrderFulfillmentService
    from modules.orders.routes import orders_crud
    from modules.organizations.services import EducationPolicyService

    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    monkeypatch.setitem(registry._providers, "OrderFulfillmentProvider", OrderFulfillmentService())
    review_db.execute(text("UPDATE printers SET is_active=0"))
    review_db.execute(text("INSERT INTO models(id,name,org_id,build_time_hours) VALUES(601,'Order Model',1,1.0)"))
    review_db.execute(text("INSERT INTO products(id,name,org_id) VALUES(601,'Order Product',1)"))
    review_db.execute(text("INSERT INTO product_components(product_id,model_id,quantity_needed) VALUES(601,601,1)"))
    review_db.execute(text("INSERT INTO orders(id,order_number,status,org_id) VALUES(601,'ORD-601','pending',1)"))
    review_db.execute(text("INSERT INTO order_items(id,order_id,product_id,quantity) VALUES(601,601,601,1)"))
    review_db.commit()

    app = FastAPI()
    app.include_router(presets.router)
    app.include_router(orders_crud.router)

    def request_db():
        with Session(review_db.get_bind()) as session:
            yield session

    actor = {"id": 3, "role": "operator", "group_id": 1, "is_active": True}
    app.dependency_overrides[get_db] = request_db
    app.dependency_overrides[get_current_user] = lambda: actor
    client = TestClient(app, raise_server_exceptions=False)

    created = client.post("/presets", json={"name": "Unpinned Preset", "item_name": "Widget", "quantity": 1})
    assert created.status_code == 201, created.text
    scheduled_preset = client.post(f"/presets/{created.json()['id']}/schedule")
    assert scheduled_preset.status_code == 200, scheduled_preset.text
    review_db.expire_all()
    assert review_db.execute(
        text("SELECT printer_id, target_type, target_filter FROM jobs WHERE id=:id"),
        {"id": scheduled_preset.json()["id"]},
    ).one() == (None, "specific", None)

    scheduled_order = client.post("/orders/601/schedule")
    assert scheduled_order.status_code == 200, scheduled_order.text
    assert scheduled_order.json()["jobs_created"] == 1
    review_db.expire_all()
    assert review_db.execute(
        text("SELECT printer_id, target_type, target_filter FROM jobs WHERE order_item_id=601"),
    ).one() == (None, "specific", None)
