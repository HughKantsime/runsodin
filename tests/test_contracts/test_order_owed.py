"""Replacement prints use scheduled piece counts, current plate sizes and the order lock."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select, text

from core.base import JobStatus
from core.models import AuditLog
from core.registry import registry
from modules.jobs.routes import jobs_lifecycle
from modules.orders.owed import JOB_PIECE_STATUS
from modules.orders.production import OrderFulfillmentService
from modules.organizations.services import EducationPolicyService
from tests.test_contracts.test_education_review_workflow import review_db as sqlite_db, review_session
from tests.test_contracts.test_post027_migration_033_postgres import pg_engine
from tests.test_contracts.test_product_bom_integrity import bom_client
from tests.test_contracts.test_order_production_behavior import production_order, snapshot


@pytest.fixture
def review_db(request):
    if getattr(request, "param", None) == "postgresql":
        with review_session(request.getfixturevalue("pg_engine")) as db:
            yield db
    else:
        yield request.getfixturevalue("sqlite_db")


@pytest.fixture
def order(production_order, review_db, monkeypatch):
    client, actor, order_id = production_order
    client.app.include_router(jobs_lifecycle.router)
    monkeypatch.setitem(registry._providers, "EducationPolicyProvider", EducationPolicyService())
    review_db.execute(text("UPDATE product_components SET quantity_needed=1 WHERE product_id=101"))
    review_db.execute(text("UPDATE order_items SET quantity=10 WHERE order_id=:id"), {"id": order_id})
    review_db.commit()
    return client, actor, order_id


def post(client, path):
    response = client.post(path)
    assert response.status_code == 200, response.text
    return response.json()


def owed(client, order_id):
    response = client.get(f"/orders/{order_id}/owed")
    assert response.status_code == 200, response.text
    return response.json()


def refused(client, order_id):
    view = owed(client, order_id)
    assert not view["can_queue"] and view["reason"]
    response = client.post(f"/orders/{order_id}/queue-owed")
    assert response.status_code == 409 and response.json()["detail"] == view["reason"]
    return view["reason"]


def schedule(order, db):
    client, _, order_id = order
    result = post(client, f"/orders/{order_id}/schedule")
    assert [job["quantity_on_bed"] for job in result["details"]] == [4, 4, 2]
    return [job["id"] for job in snapshot(db, order_id)["jobs"]]


def test_failed_plate_and_replacement_fulfill_exactly_once(order, review_db):
    client, _, order_id = order
    a, b, c = schedule(order, review_db)
    original = snapshot(review_db, order_id)
    assert client.post(f"/orders/{order_id}/schedule").json()["detail"] == (
        "This order has already been scheduled. Use Queue what is still owed to replace failed or cancelled prints.")
    post(client, f"/jobs/{a}/complete")
    post(client, f"/jobs/{b}/fail")
    post(client, f"/jobs/{c}/complete")
    line, = owed(client, order_id)["items"]
    component, = line["components"]
    assert [component[k] for k in ("needed", "completed", "in_hand", "lost", "owed", "jobs_needed")] == [10, 6, 0, 4, 4, 1]
    # Later product edits must not change the order's scheduled requirements.
    review_db.execute(text("UPDATE product_components SET quantity_needed=7 WHERE product_id=101"))
    review_db.commit()
    result = post(client, f"/orders/{order_id}/queue-owed")
    assert result["order_id"] == order_id and result["jobs_created"] == 1
    replacement, = result["details"]
    assert replacement["model"] == "Own model" and replacement["quantity_on_bed"] == 4
    audit = review_db.scalars(select(AuditLog).where(AuditLog.action == "order.owed_queued")).one()
    assert audit.details["components"] == [{"order_item_id": line["order_item_id"], "model_id": 101,
                                            "pieces": 4, "job_ids": [replacement["job_id"]]}]
    assert client.get(f"/orders/{order_id}").json()["items"][0]["fulfilled_quantity"] == 6
    post(client, f"/jobs/{replacement['job_id']}/complete")
    detail = client.get(f"/orders/{order_id}").json()
    assert detail["status"] == "fulfilled" and detail["items"][0]["fulfilled_quantity"] == 10
    state = snapshot(review_db, order_id)
    assert state["usage"] == original["usage"] and state["stock"] == original["stock"]
    job = state["jobs"][-1]
    assert (job["charged_to_org_id"], job["charged_to_user_id"], job["submitted_by"]) == (1, 3, 3)


def test_repeated_loss_and_current_plate_size(order, review_db):
    client, _, order_id = order
    first, *_ = schedule(order, review_db)
    post(client, f"/jobs/{first}/fail")
    review_db.execute(text("UPDATE models SET quantity_per_bed=3 WHERE id=101"))
    review_db.commit()
    result = post(client, f"/orders/{order_id}/queue-owed")
    assert [j["quantity_on_bed"] for j in result["details"]] == [3, 1]
    first_replacement = result["details"][0]["job_id"]
    post(client, f"/jobs/{first_replacement}/fail")
    component, = owed(client, order_id)["items"][0]["components"]
    assert (component["lost"], component["in_hand"], component["owed"]) == (7, 7, 3)
    assert [j["quantity_on_bed"] for j in post(client, f"/orders/{order_id}/queue-owed")["details"]] == [3]
    assert refused(client, order_id) == "Nothing owed"


def test_only_short_component_is_replaced(order, review_db):
    client, _, order_id = order
    assert client.post("/products/101/components", json={"model_id": 103, "quantity_needed": 2}).status_code == 200
    post(client, f"/orders/{order_id}/schedule")
    review_db.execute(text("UPDATE jobs SET status='cancelled' WHERE model_id=101"))
    review_db.commit()
    a, b = owed(client, order_id)["items"][0]["components"]
    assert (a["needed"], a["owed"], b["needed"], b["in_hand"], b["owed"]) == (10, 10, 20, 20, 0)
    assert {j["model"] for j in post(client, f"/orders/{order_id}/queue-owed")["details"]} == {"Own model"}


def test_every_job_state_is_classified():
    assert set(JOB_PIECE_STATUS) == set(JobStatus)
    assert {state.value for state, category in JOB_PIECE_STATUS.items() if category == "lost"} == {"rejected", "cancelled", "failed"}


@pytest.mark.parametrize("job_status", ["pending", "submitted", "scheduled", "printing", "paused"])
def test_in_hand_never_duplicates(order, review_db, job_status):
    client, _, order_id = order
    schedule(order, review_db)
    review_db.execute(text("UPDATE jobs SET status=:status"), {"status": job_status})
    review_db.commit()
    assert owed(client, order_id)["items"][0]["components"][0]["in_hand"] == 10
    assert refused(client, order_id) == "Nothing owed"


@pytest.mark.parametrize("state", ["shipped", "cancelled", "fulfilled"])
def test_closed_order_refuses(order, review_db, state):
    client, _, order_id = order
    schedule(order, review_db)
    review_db.execute(text("UPDATE jobs SET status='failed'"))
    review_db.execute(text("UPDATE orders SET status=:status WHERE id=:id"), {"status": state, "id": order_id})
    review_db.commit()
    assert state in refused(client, order_id)


@pytest.mark.parametrize("mode", ["unscheduled", "consumable_only", "historical"])
def test_no_print_requirements(order, review_db, mode):
    client, _, order_id = order
    if mode == "historical":
        item = client.get(f"/orders/{order_id}").json()["items"][0]
        assert client.post(f"/orders/{order_id}/items/{item['id']}/confirm-production", json={"quantity": 1}).status_code == 200
    if mode == "consumable_only":
        review_db.execute(text("DELETE FROM product_components WHERE product_id=101"))
        review_db.commit()
        post(client, f"/orders/{order_id}/schedule")
    reason = refused(client, order_id)
    assert {"historical": "by hand", "consumable_only": "supplies only", "unscheduled": "no scheduled"}[mode] in reason


def test_snapshot_identity_and_changed_line(order, review_db):
    client, _, order_id = order
    first, *_ = schedule(order, review_db)
    review_db.execute(text("UPDATE jobs SET status='completed',quantity_on_bed=2 WHERE id=:id"), {"id": first})
    review_db.commit()
    component, = owed(client, order_id)["items"][0]["components"]
    assert (component["completed"], component["in_hand"], component["lost"], component["owed"]) == (0, 6, 4, 4)
    review_db.execute(text("UPDATE order_items SET quantity=12 WHERE order_id=:id"), {"id": order_id})
    review_db.commit()
    assert "changed since scheduling" in refused(client, order_id)


def test_permissions_and_controlled_model(order, review_db):
    client, actor, order_id = order
    schedule(order, review_db)
    review_db.execute(text("UPDATE jobs SET status='rejected'"))
    review_db.commit()
    actor["role"] = "viewer"
    view = owed(client, order_id)
    assert view["items"][0]["components"][0]["lost"] == 10
    assert not view["can_queue"] and "permission" in view["reason"]
    assert client.post(f"/orders/{order_id}/queue-owed").status_code == 403
    actor.update(role="operator", _auth_kind="user_api_token", _token_scopes=["read"])
    assert not owed(client, order_id)["can_queue"]
    assert client.post(f"/orders/{order_id}/queue-owed").status_code == 403
    actor.update(_auth_kind="session_jwt", _token_scopes=[], group_id=2)
    assert client.get(f"/orders/{order_id}/owed").status_code == 404
    assert client.post(f"/orders/{order_id}/queue-owed").status_code == 404
    actor["group_id"] = 1
    review_db.execute(text("INSERT INTO controlled_audiences(id,name) VALUES(501,'Restricted')"))
    review_db.execute(text("INSERT INTO print_files(id,model_id,filename,org_id) VALUES(501,101,'part.3mf',1)"))
    review_db.execute(text("""INSERT INTO controlled_files(file_id,label,audience_id,printer_tag,retention_days,reason,marked_at)
        VALUES(501,'Restricted',501,'Lab',7,'Fixture','2026-01-01')"""))
    review_db.commit()
    assert "cannot view" in refused(client, order_id)
    assert owed(client, order_id)["items"][0]["components"] == []
    assert len(snapshot(review_db, order_id)["jobs"]) == 3


def test_missing_model_blocks_the_whole_order(order, review_db):
    client, _, order_id = order
    schedule(order, review_db)
    review_db.execute(text("UPDATE jobs SET status='failed'"))
    review_db.execute(text("""INSERT INTO order_production_components(order_item_id, model_id, pieces_per_unit)
        SELECT order_item_id, 909, 1 FROM order_production_items WHERE order_id=:id"""), {"id": order_id})
    review_db.commit()
    assert "missing" in refused(client, order_id)
    assert len(snapshot(review_db, order_id)["jobs"]) == 3


def test_deleted_jobs_still_have_a_snapshot(order, review_db):
    client, _, order_id = order
    review_db.execute(text("DELETE FROM product_consumables WHERE product_id=101"))
    review_db.commit()
    for job_id in schedule(order, review_db):
        response = client.delete(f"/jobs/{job_id}")
        assert response.status_code == 204, response.text
    component, = owed(client, order_id)["items"][0]["components"]
    assert (component["completed"], component["in_hand"], component["lost"], component["owed"]) == (0, 0, 10, 10)
    response = client.post(f"/orders/{order_id}/schedule")
    assert response.status_code == 409 and "Queue what is still owed" in response.json()["detail"]
    assert post(client, f"/orders/{order_id}/queue-owed")["jobs_created"] == 3


@pytest.mark.parametrize("review_db", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_concurrent_posts_queue_one_set(order, review_db, monkeypatch):
    client, _, order_id = order
    first, *_ = schedule(order, review_db)
    post(client, f"/jobs/{first}/fail")
    barrier = Barrier(2)
    original = OrderFulfillmentService.lock_orders

    def together(self, executor, ids):
        barrier.wait(timeout=10)
        return original(self, executor, ids)

    monkeypatch.setattr(OrderFulfillmentService, "lock_orders", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(f"/orders/{order_id}/queue-owed"), range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert [job["quantity_on_bed"] for job in snapshot(review_db, order_id)["jobs"]] == [4, 4, 2, 4]
